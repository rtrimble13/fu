"""The analysis library every skill and consumer calls (ADR 0008).

Performance attribution, risk decomposition and candidate-factor evaluation are
implemented once, here, so a skill, a report and a manual analysis give the same
numbers. The functions take data, not connections (ADR 0008 §6): the caller reads a
run artifact (:mod:`fu.artifacts.reader`) or fafnir's factor API and passes frames.

Every result carries a ``context`` (model version, configuration hash, dates and run
ids) and ``limitations``: what it could not do with the data given.

Conventions
-----------
- Weights held at the close of date ``d`` earn the returns over the next session ``t``.
  Exposures are those of ``d``; total and specific returns those dated ``t``
  (``fu.run``: a row dated ``t`` carries the return over ``t`` and its specific return
  from ``t``'s regression).
- Returns are decimal, daily, and not annualized unless a name says so.
- **Linking** a period's daily contributions uses Carino's logarithmic method: day
  ``t``'s contributions are scaled by ``k_t / K`` with ``k_t = ln(1 + R_t) / R_t`` and
  ``K = ln(1 + R) / R`` (``R`` the period's compounded return; ``k = 1`` at a zero
  return), so the linked contributions add up exactly to the compounded return. For an
  active return the coefficients are ``(ln(1 + R_p,t) - ln(1 + R_b,t)) / (R_p,t - R_b,t)``
  and the same over the period, so contributions add to ``R_p - R_b``. Carino was chosen
  over Menchero's method because it is exact without an optimization step, does not
  depend on the order of the days, and every term has a closed form a reviewer can
  check by hand; its cost, a mild re-weighting of large-return days, is stated in the
  methodology.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

FloatArray = np.ndarray

#: The linked contributions must equal the period's return within this, once the daily
#: rounding is set aside (Carino linking is exact; a miss is a defect). Each day is held
#: to a bound derived from the stored exposures' float32 precision instead of a fixed
#: number: a crisis-sized day can leave 1e-8 unexplained with nothing wrong (the audit
#: before M9, minor finding 5).
ATTRIBUTION_TOLERANCE = 1e-8
#: Unit roundoff of the float32 exposures a run artifact stores (2**-24), doubled.
FLOAT32_ROUNDING = 2.0**-23


class ReconciliationError(ValueError):
    """Contributions that do not add up to the return they explain.

    Reconciliation is an invariant (ADR 0008): a break beyond what the stored
    exposures' float32 rounding can explain is a defect in the inputs (exposures,
    returns or factor returns from different runs or dates), never a figure to report.
    """


# ---------------------------------------------------------------------------
# Linking
# ---------------------------------------------------------------------------
def _log_ratio(r: FloatArray) -> FloatArray:
    """``ln(1 + r) / r``, with its limit 1 at ``r = 0``."""
    r = np.asarray(r, dtype=float)
    out = np.ones_like(r)
    nz = np.abs(r) > 1e-12
    out[nz] = np.log1p(r[nz]) / r[nz]
    return out


def carino_coefficients(
    portfolio: FloatArray, benchmark: FloatArray | None = None
) -> tuple[FloatArray, float]:
    """Each day's scaling ``k_t / K``, and the linked total the scaled sum reaches.

    Without a benchmark the total is the compounded portfolio return; with one it is
    the arithmetic active return ``R_p - R_b`` of the compounded returns.
    """
    rp = np.asarray(portfolio, dtype=float)
    big_p = float(np.prod(1.0 + rp) - 1.0)
    if benchmark is None:
        k = _log_ratio(rp)
        big_k = float(_log_ratio(np.array([big_p]))[0])
        return k / big_k, big_p
    rb = np.asarray(benchmark, dtype=float)
    big_b = float(np.prod(1.0 + rb) - 1.0)
    diff = rp - rb
    k = np.empty_like(rp)
    for i in range(len(rp)):
        if abs(diff[i]) > 1e-12:
            k[i] = (math.log1p(rp[i]) - math.log1p(rb[i])) / diff[i]
        else:
            k[i] = 1.0 / (1.0 + rp[i])
    if abs(big_p - big_b) > 1e-12:
        big_k = (math.log1p(big_p) - math.log1p(big_b)) / (big_p - big_b)
    else:
        big_k = 1.0 / (1.0 + big_p)
    return k / big_k, big_p - big_b


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _weights_on(holdings: pd.DataFrame, day: Any) -> tuple[pd.Series, Any]:
    """The weights held at ``day``: the latest holdings on or before it."""
    dates = holdings["date"]
    eligible = dates[dates <= day]
    if eligible.empty:
        return pd.Series(dtype=float), None
    held = eligible.max()
    rows = holdings[holdings["date"] == held]
    return rows.groupby("security_id")["weight"].sum(), held


def _factor_columns(
    rows: pd.DataFrame, styles: tuple[str, ...], industry_codes: tuple[str, ...]
) -> np.ndarray:
    """Exposures to the model's factor list (market, industries, styles) per row."""
    n = len(rows)
    x = np.zeros((n, 1 + len(industry_codes) + len(styles)))
    x[:, 0] = 1.0
    position = {c: 1 + i for i, c in enumerate(industry_codes)}
    codes = rows["industry_code"].to_numpy(dtype=object)
    for i, c in enumerate(codes):
        j = position.get(c) if c is not None else None
        if j is not None:
            x[i, j] = 1.0
    x[:, 1 + len(industry_codes) :] = rows[list(styles)].to_numpy(dtype=float)
    return x


# ---------------------------------------------------------------------------
# Performance attribution
# ---------------------------------------------------------------------------
@dataclass
class Attribution:
    context: dict[str, Any]
    total_return: float  # compounded portfolio return (active: R_p - R_b)
    portfolio_return: float
    benchmark_return: float | None
    contributions: dict[str, float]  # per factor, linked
    groups: dict[str, float]  # market, industry, style, specific, unattributed
    daily: pd.DataFrame
    reconciliation: dict[str, float]
    limitations: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "context": self.context,
            "total_return": self.total_return,
            "portfolio_return": self.portfolio_return,
            "benchmark_return": self.benchmark_return,
            "contributions": self.contributions,
            "groups": self.groups,
            "reconciliation": self.reconciliation,
            "limitations": self.limitations,
        }


def performance_attribution(
    holdings: pd.DataFrame,
    exposures: pd.DataFrame,
    factor_returns: pd.DataFrame,
    styles: tuple[str, ...],
    industry_codes: tuple[str, ...],
    *,
    benchmark: pd.DataFrame | None = None,
    context: dict[str, Any] | None = None,
    first_observed: dict[str, Any] | None = None,
) -> Attribution:
    """A portfolio's (or active) return over the period, split by factor and specific.

    ``holdings`` (and ``benchmark``): ``date``, ``security_id``, ``weight`` at that
    close; between holdings dates the latest weights are held. ``exposures``: the run
    artifact's exposure rows (styles, ``industry_code``, ``total_return``,
    ``specific_return``, ``imputed``). ``factor_returns``: ``factor_code``, ``date``,
    ``factor_return``.

    Each day the held names split three ways: **attributed** (exposures at ``d``, a
    total and a specific return at ``t``), whose return is the factors' part plus the
    specific part exactly; **unattributed** (a return but no specific return: a return
    spanning a halt, a name outside the coverage universe), whose return is reported
    as such; and **missing** (no return at ``t``), which contributes nothing and is
    listed. Factor and specific contributions plus the unattributed return equal the
    portfolio's return each day, and once linked, over the period.

    Consecutive exposure dates are taken as consecutive sessions, so a read that
    skips one would attribute across the gap and drop a day's return. A factor
    return dated strictly between two exposure dates shows the gap, and is refused
    (``ValueError``); so is a session with no factor return for a factor the
    portfolio is exposed to. A session missing from both reads cannot be seen here:
    the caller reads both over the same calendar.
    """
    context = dict(context or {})
    limitations: list[str] = []
    factor_codes = ("market", *industry_codes, *styles)
    sessions = np.sort(exposures["date"].unique())
    f_table = factor_returns.pivot_table(
        index="date", columns="factor_code", values="factor_return", aggfunc="first"
    )
    by_date = {d: g.set_index("security_id") for d, g in exposures.groupby("date", sort=False)}
    first_holding = holdings["date"].min()
    return_dates = np.sort(f_table.index.to_numpy())
    for d, t in zip(sessions[:-1], sessions[1:], strict=True):
        if d < first_holding:
            continue
        between = return_dates[(return_dates > d) & (return_dates < t)]
        if len(between):
            raise ValueError(
                f"the exposures skip {len(between)} session(s) the factor returns have, "
                f"first {pd.Timestamp(between[0]).date()} (between "
                f"{pd.Timestamp(d).date()} and {pd.Timestamp(t).date()}); attributing "
                "across the gap would drop its return. Read the exposures for every session."
            )
    records: list[dict[str, Any]] = []
    missing_names = 0
    unattributed_names = 0
    imputed_names = 0
    carried = False
    for i in range(len(sessions) - 1):
        d, t = sessions[i], sessions[i + 1]
        if d < first_holding:
            continue
        w, held = _weights_on(holdings, d)
        if w.empty:
            continue
        carried |= held != d
        b = None
        if benchmark is not None:
            b, _ = _weights_on(benchmark, d)
        names = w.index if b is None else w.index.union(b.index)
        a = w.reindex(names, fill_value=0.0)
        if b is not None:
            a = a - b.reindex(names, fill_value=0.0)
        exp_d = by_date.get(d, pd.DataFrame()).reindex(names).rename_axis("security_id")
        ret_t = by_date.get(t, pd.DataFrame()).reindex(names).rename_axis("security_id")
        r = (
            ret_t["total_return"].to_numpy(dtype=float)
            if len(ret_t)
            else np.full(len(names), np.nan)
        )
        u = (
            ret_t["specific_return"].to_numpy(dtype=float)
            if len(ret_t)
            else np.full(len(names), np.nan)
        )
        has_exp = (
            exp_d["covered"].fillna(False).astype(bool).to_numpy()
            if len(exp_d) and "covered" in exp_d
            else np.zeros(len(names), bool)
        )
        attributed = has_exp & np.isfinite(r) & np.isfinite(u)
        unattributed = np.isfinite(r) & ~attributed
        missing = ~np.isfinite(r)
        missing_names += int(missing.sum())
        unattributed_names += int(unattributed.sum())
        if len(exp_d) and "imputed" in exp_d:
            imputed_names += int(((exp_d["imputed"].fillna(0).to_numpy() != 0) & attributed).sum())

        f = (
            f_table.reindex(columns=list(factor_codes)).loc[t].to_numpy(dtype=float)
            if t in f_table.index
            else np.full(len(factor_codes), np.nan)
        )
        x_rows = (
            _factor_columns(exp_d[attributed].reset_index(), styles, industry_codes)
            if attributed.any()
            else np.zeros((0, len(factor_codes)))
        )
        wa = a.to_numpy()[attributed]
        x_port = np.nansum(x_rows * wa[:, None], axis=0) if len(wa) else np.zeros(len(factor_codes))
        absent = [
            c
            for c, fv, xv in zip(factor_codes, f, x_port, strict=True)
            if not np.isfinite(fv) and xv != 0.0
        ]
        if absent:
            raise ValueError(
                f"no factor return on {pd.Timestamp(t).date()} for {absent[0]!r}"
                + (f" and {len(absent) - 1} more" if len(absent) > 1 else "")
                + ", which the portfolio is exposed to; its contribution is unknown, not zero"
            )
        contrib = np.where(np.isfinite(f), x_port * np.nan_to_num(f), 0.0)
        specific = float(np.dot(wa, u[attributed]))
        unattr = float(np.dot(a.to_numpy()[unattributed], r[unattributed]))
        r_safe = np.where(np.isfinite(r), r, 0.0)
        rp = float(np.dot(w.reindex(names, fill_value=0.0).to_numpy(), r_safe))
        rb = (
            float(np.dot(b.reindex(names, fill_value=0.0).to_numpy(), r_safe))
            if b is not None
            else None
        )
        total = rp - (rb or 0.0)
        rec = {"date": t, "portfolio": rp, "benchmark": rb, "total": total}
        rec.update({c: float(v) for c, v in zip(factor_codes, contrib, strict=True)})
        rec.update({f"x_{c}": float(v) for c, v in zip(factor_codes, x_port, strict=True)})
        rec["specific"] = specific
        rec["unattributed"] = unattr
        rec["error"] = total - float(contrib.sum()) - specific - unattr
        # What the stored exposures' float32 rounding can leave unexplained: each
        # exposure is off by at most its unit roundoff, so the day's factor part by at
        # most this (plus float64 summation noise). Anything beyond it is a defect.
        scale_d = float(np.sum(np.abs(wa)[:, None] * np.abs(x_rows) * np.abs(np.nan_to_num(f))))
        rec["rounding_bound"] = FLOAT32_ROUNDING * scale_d + 1e-15 * (1.0 + abs(total))
        if abs(rec["error"]) > rec["rounding_bound"]:
            raise ReconciliationError(
                f"attribution on {t}: factor, specific and unattributed parts miss the "
                f"return by {rec['error']:.3e}, beyond the stored exposures' rounding "
                f"({rec['rounding_bound']:.3e}); the inputs do not belong together"
            )
        records.append(rec)

    if not records:
        raise ValueError("no session in the exposures follows a holdings date")
    daily = pd.DataFrame(records)
    portfolio = daily["portfolio"].to_numpy()
    bench = daily["benchmark"].to_numpy(dtype=float) if benchmark is not None else None
    scale, linked_total = carino_coefficients(portfolio, bench)
    contributions = {c: float(np.dot(scale, daily[c].to_numpy())) for c in factor_codes}
    groups = {
        "market": contributions["market"],
        "industry": float(sum(contributions[c] for c in industry_codes)),
        "style": float(sum(contributions[c] for c in styles)),
        "specific": float(np.dot(scale, daily["specific"].to_numpy())),
        "unattributed": float(np.dot(scale, daily["unattributed"].to_numpy())),
    }
    # What the period's groups leave unexplained: the stored exposures' float32
    # rounding, linked (``rounding``); with it, the linking itself must be exact.
    rounding = float(np.dot(scale, daily["error"].to_numpy()))
    linked_error = linked_total - sum(groups.values())
    if abs(linked_error - rounding) > ATTRIBUTION_TOLERANCE:
        raise ReconciliationError(
            f"the linked contributions miss the period's return by "
            f"{linked_error - rounding:.3e} beyond the daily rounding"
        )
    pr = float(np.prod(1.0 + portfolio) - 1.0)
    br = None if bench is None else float(np.prod(1.0 + bench) - 1.0)

    if missing_names:
        limitations.append(f"{missing_names} holding-days had no return; they contribute nothing")
    if unattributed_names:
        limitations.append(
            f"{unattributed_names} holding-days had a return but no specific return "
            "(a return spanning a halt, or a name outside the coverage universe); "
            "reported as unattributed"
        )
    if imputed_names:
        limitations.append(f"{imputed_names} attributed holding-days carry an imputed exposure")
    if carried:
        limitations.append("weights were carried forward between holdings dates (held constant)")
    start = daily["date"].min()
    for code, first in (first_observed or {}).items():
        if first is not None and pd.Timestamp(first) > pd.Timestamp(start):
            limitations.append(f"{code} is not fully observed until {first}")
    if first_observed is None:
        limitations.append("first fully observed dates were not supplied, so not checked")
    context.setdefault("period_from", str(start))
    context.setdefault("period_to", str(daily["date"].max()))
    return Attribution(
        context=context,
        total_return=linked_total,
        portfolio_return=pr,
        benchmark_return=br,
        contributions=contributions,
        groups=groups,
        daily=daily,
        reconciliation={
            "daily_max_abs_error": float(np.max(np.abs(daily["error"].to_numpy()))),
            "linked_error": float(linked_error),
            "rounding": rounding,
            "linking_error": float(linked_error - rounding),
            "tolerance": ATTRIBUTION_TOLERANCE,
            "daily_rounding_bound": float(daily["rounding_bound"].max()),
        },
        limitations=limitations,
    )


# ---------------------------------------------------------------------------
# Risk decomposition
# ---------------------------------------------------------------------------
@dataclass
class RiskDecomposition:
    context: dict[str, Any]
    total_variance: float  # annualized
    factor_variance: float
    specific_variance: float
    factors: pd.DataFrame  # exposure, contribution to variance, share, marginal to risk
    securities: pd.DataFrame  # top contributors
    reconciliation: dict[str, float]
    limitations: list[str] = field(default_factory=list)

    @property
    def total_risk(self) -> float:
        return math.sqrt(max(self.total_variance, 0.0))

    def as_dict(self) -> dict[str, Any]:
        return {
            "context": self.context,
            "total_risk": self.total_risk,
            "total_variance": self.total_variance,
            "factor_variance": self.factor_variance,
            "specific_variance": self.specific_variance,
            "factors": self.factors.to_dict(orient="records"),
            "top_securities": self.securities.to_dict(orient="records"),
            "reconciliation": self.reconciliation,
            "limitations": self.limitations,
        }


def risk_decomposition(
    holdings: pd.Series,
    exposures: pd.DataFrame,
    covariance: FloatArray,
    styles: tuple[str, ...],
    industry_codes: tuple[str, ...],
    *,
    benchmark: pd.Series | None = None,
    annualization: int = 252,
    top: int = 10,
    context: dict[str, Any] | None = None,
) -> RiskDecomposition:
    """Total (or active) risk split into factor and specific parts, at one close.

    ``holdings`` and ``benchmark``: weights indexed by ``security_id``. ``exposures``:
    the artifact's rows at that close (styles, ``industry_code``, ``specific_risk``, the
    daily specific volatility forecast). ``covariance``: the factor covariance at that
    close, daily, over ``(market, industries, styles)`` in that order. Variances are
    annualized by ``annualization``.

    With active weights ``a``: factor exposures ``x = X'a``; factor variance ``x'Fx``;
    specific variance ``sum a_i^2 s_i^2``; each factor's contribution ``x_k (Fx)_k`` and
    each security's ``a_i (XFx)_i + a_i^2 s_i^2``, both summing to the total variance.
    A factor's marginal contribution to risk is ``(Fx)_k / sigma``.
    """
    context = dict(context or {})
    limitations: list[str] = []
    names = holdings.index if benchmark is None else holdings.index.union(benchmark.index)
    a = holdings.reindex(names, fill_value=0.0)
    if benchmark is not None:
        a = a - benchmark.reindex(names, fill_value=0.0)
    rows = exposures.set_index("security_id").reindex(names).rename_axis("security_id")
    usable = (
        rows["industry_code"].notna()
        & rows["specific_risk"].notna()
        & rows[list(styles)].notna().all(axis=1)
    ).to_numpy()
    if (~usable).any():
        dropped = float(np.abs(a.to_numpy()[~usable]).sum())
        limitations.append(
            f"{int((~usable).sum())} names (absolute weight {dropped:.4g}) have no exposures "
            "or specific risk at this close and are left out"
        )
    a_u = a.to_numpy()[usable]
    r_u = rows[usable].reset_index()
    x = _factor_columns(r_u, styles, industry_codes)
    s = r_u["specific_risk"].to_numpy(dtype=float)
    f = np.asarray(covariance, dtype=float)
    xp = x.T @ a_u
    fx = f @ xp
    factor_var = float(xp @ fx) * annualization
    spec_contrib = (a_u**2) * (s**2) * annualization
    specific_var = float(spec_contrib.sum())
    total_var = factor_var + specific_var
    sigma = math.sqrt(total_var) if total_var > 0 else float("nan")
    factor_contrib = xp * fx * annualization
    codes = ("market", *industry_codes, *styles)
    factors = pd.DataFrame(
        {
            "factor_code": codes,
            "exposure": xp,
            "contribution_to_variance": factor_contrib,
            "share_of_variance": factor_contrib / total_var if total_var > 0 else np.nan,
            "marginal_contribution_to_risk": fx * annualization / sigma,
        }
    )
    sec_contrib = a_u * (x @ fx) * annualization + spec_contrib
    securities = (
        pd.DataFrame(
            {
                "security_id": r_u["security_id"].to_numpy(),
                "weight": a_u,
                "contribution_to_variance": sec_contrib,
                "specific_contribution": spec_contrib,
                "share_of_variance": sec_contrib / total_var if total_var > 0 else np.nan,
            }
        )
        .assign(_abs=lambda df: df["contribution_to_variance"].abs())
        .sort_values(["_abs", "security_id"], ascending=[False, True])
        .drop(columns="_abs")
        .head(top)
        .reset_index(drop=True)
    )
    if int(
        (
            r_u["specific_risk_structural"]
            if "specific_risk_structural" in r_u
            else pd.Series(dtype=bool)
        )
        .fillna(False)
        .sum()
    ):
        limitations.append("some specific risks are structural (short own history)")
    return RiskDecomposition(
        context=context,
        total_variance=total_var,
        factor_variance=factor_var,
        specific_variance=specific_var,
        factors=factors,
        securities=securities,
        reconciliation={
            "factor_sum_error": float(factor_contrib.sum() + specific_var - total_var),
            "security_sum_error": float(sec_contrib.sum() - total_var),
        },
        limitations=limitations,
    )


# ---------------------------------------------------------------------------
# Portfolio and active exposures
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PortfolioExposures:
    """A portfolio's (and benchmark's, and active) exposures, per date and factor.

    ``factors``: one row per ``date`` and ``factor_code`` (market, industries, styles):
    ``portfolio``, ``benchmark`` and ``active`` exposures (``active = portfolio -
    benchmark`` exactly; both null without a benchmark), ``portfolio_covered_basis`` (the
    portfolio exposure divided by its covered weight: the exposure as if the uncovered
    weight held the covered names' average) and ``portfolio_imputed_weight`` (weight of
    names whose exposure to that style was imputed). ``coverage``: per date and side,
    total weight, covered weight, the covered share, and the weight on names with any
    imputed exposure. ``uncovered``: every held name with no exposure that date.
    """

    context: dict[str, Any]
    factors: pd.DataFrame
    coverage: pd.DataFrame
    uncovered: pd.DataFrame
    limitations: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        def records(df: pd.DataFrame) -> list[dict[str, Any]]:
            out = df.astype(object).where(df.notna(), None)
            return [{k: _plain(v) for k, v in r.items()} for r in out.to_dict(orient="records")]

        return {
            "context": self.context,
            "factors": records(self.factors),
            "coverage": records(self.coverage),
            "uncovered": records(self.uncovered),
            "limitations": list(self.limitations),
        }


def _plain(v: Any) -> Any:
    if isinstance(v, (np.generic,)):
        return v.item()
    if isinstance(v, (pd.Timestamp, np.datetime64)):
        return str(pd.Timestamp(v).date())
    return v


def portfolio_exposures(
    holdings: pd.DataFrame,
    exposures: pd.DataFrame,
    styles: tuple[str, ...],
    industry_codes: tuple[str, ...],
    *,
    benchmark: pd.DataFrame | None = None,
    dates: list[Any] | None = None,
    context: dict[str, Any] | None = None,
    first_observed: dict[str, Any] | None = None,
) -> PortfolioExposures:
    """A portfolio's exposure to every factor on each date, and the benchmark's and active.

    ``holdings`` (and ``benchmark``): ``date``, ``security_id``, ``weight`` at that
    close; on a date between holdings dates the latest weights on or before it are held,
    as in :func:`performance_attribution`. ``exposures``: the artifact's (or ``duk factor
    exposures``') rows: ``security_id``, ``date``, the styles, ``industry_code``,
    ``covered`` and ``imputed`` (bit i = the i-th style in ``styles``' order).
    ``dates``: the dates to report (default: every exposure date on or after the first
    holdings date).

    **Weights are not renormalised.** A factor's portfolio exposure is the weight-sum of
    the covered names' exposures, ``sum_i w_i x_ik``; a held name with no exposure that
    date adds nothing and is listed in ``uncovered``, and its weight shows in
    ``coverage``. The market exposure is therefore the covered weight. The exposure as
    if the uncovered weight held the covered names' average is given beside it,
    ``portfolio_covered_basis``, but never in its place. A covered name with no value
    for one style (a style absent that date) adds nothing to that style, and the
    limitation says so. Active exposure is portfolio minus benchmark, computed from
    those raw sums.
    """
    context = dict(context or {})
    limitations: list[str] = []
    codes = ("market", *industry_codes, *styles)
    by_date = {d: g.set_index("security_id") for d, g in exposures.groupby("date", sort=False)}
    first_holding = holdings["date"].min()
    report = [d for d in sorted(by_date) if d >= first_holding] if dates is None else sorted(dates)
    factor_rows: list[dict[str, Any]] = []
    coverage_rows: list[dict[str, Any]] = []
    uncovered_rows: list[dict[str, Any]] = []
    absent_notes: set[str] = set()
    early_notes: set[str] = set()
    carried = False

    def side(w: pd.Series, rows: pd.DataFrame, label: str, d: Any) -> dict[str, Any]:
        names = w.index
        r = rows.reindex(names)
        covered = (
            r["covered"].fillna(False).astype(bool).to_numpy()
            if len(r) and "covered" in r
            else np.zeros(len(names), bool)
        )
        weights = w.to_numpy(dtype=float)
        for sid, wt in zip(names[~covered], weights[~covered], strict=True):
            uncovered_rows.append({"date": d, "side": label, "security_id": sid, "weight": wt})
        wc = weights[covered]
        rc = r[covered].reset_index()
        x = _factor_columns(rc, styles, industry_codes) if len(rc) else np.zeros((0, len(codes)))
        x = np.where(np.isfinite(x), x, 0.0)
        mask = (
            rc["imputed"].fillna(0).to_numpy(dtype=np.int64)
            if len(rc) and "imputed" in rc
            else np.zeros(len(rc), np.int64)
        )
        style_imputed = {s: float(wc[(mask >> bit) & 1 == 1].sum()) for bit, s in enumerate(styles)}
        any_imputed = float(wc[mask != 0].sum())
        total = float(weights.sum())
        cov_w = float(wc.sum())
        coverage_rows.append(
            {
                "date": d,
                "side": label,
                "names": len(names),
                "covered_names": int(covered.sum()),
                "total_weight": total,
                "covered_weight": cov_w,
                "covered_share": cov_w / total if total else float("nan"),
                "imputed_weight": any_imputed,
                "imputed_share": any_imputed / cov_w if cov_w else float("nan"),
            }
        )
        for s in styles:
            if len(rc) and rc[s].isna().any():
                absent_notes.add(s)
        return {
            "exposure": x.T @ wc if len(wc) else np.zeros(len(codes)),
            "covered_weight": cov_w,
            "style_imputed": style_imputed,
        }

    for d in report:
        w, held = _weights_on(holdings, d)
        if w.empty:
            continue
        carried |= held != d
        rows = by_date.get(d, pd.DataFrame(columns=["covered"])).copy()
        p = side(w, rows, "portfolio", d)
        b = None
        if benchmark is not None:
            bw, _ = _weights_on(benchmark, d)
            b = side(bw, rows, "benchmark", d)
        for k, code in enumerate(codes):
            pe = float(p["exposure"][k])
            be = float(b["exposure"][k]) if b is not None else None
            factor_rows.append(
                {
                    "date": d,
                    "factor_code": code,
                    "portfolio": pe,
                    "benchmark": be,
                    "active": pe - be if be is not None else None,
                    "portfolio_covered_basis": (
                        pe / p["covered_weight"] if p["covered_weight"] else float("nan")
                    ),
                    "portfolio_imputed_weight": p["style_imputed"].get(code, 0.0),
                }
            )
            first = (first_observed or {}).get(code)
            if first is not None and pd.Timestamp(d) < pd.Timestamp(first):
                early_notes.add(code)
    factors = pd.DataFrame(
        factor_rows,
        columns=[
            "date",
            "factor_code",
            "portfolio",
            "benchmark",
            "active",
            "portfolio_covered_basis",
            "portfolio_imputed_weight",
        ],
    )
    coverage = pd.DataFrame(
        coverage_rows,
        columns=[
            "date",
            "side",
            "names",
            "covered_names",
            "total_weight",
            "covered_weight",
            "covered_share",
            "imputed_weight",
            "imputed_share",
        ],
    )
    uncovered = pd.DataFrame(uncovered_rows, columns=["date", "side", "security_id", "weight"])
    if len(uncovered):
        limitations.append(
            f"{uncovered['security_id'].nunique()} held names have no exposure on some date "
            "(weight in coverage, names in uncovered); exposures are not renormalised for them"
        )
    if len(coverage) and (coverage["imputed_weight"] > 0).any():
        limitations.append("some held names' exposures are imputed (weight in coverage)")
    for s in sorted(absent_notes):
        limitations.append(f"style {s} has no value for some covered names on some date")
    for s in sorted(early_notes):
        limitations.append(f"factor {s} is reported before its first fully observed date")
    if carried:
        limitations.append("on some dates the latest earlier holdings were used")
    return PortfolioExposures(
        context=context,
        factors=factors,
        coverage=coverage,
        uncovered=uncovered,
        limitations=limitations,
    )


# ---------------------------------------------------------------------------
# Candidate-factor evaluation (the research path, ADR 0009)
# ---------------------------------------------------------------------------
def _wls_resid(y: FloatArray, z: FloatArray, w: FloatArray) -> FloatArray:
    sw = np.sqrt(w)
    beta, *_ = np.linalg.lstsq(z * sw[:, None], y * sw, rcond=None)
    out: FloatArray = y - z @ beta
    return out


def _summary(values: list[float], annualize: int | None = None) -> dict[str, Any]:
    v = np.asarray([x for x in values if math.isfinite(x)], dtype=float)
    n = len(v)
    if n == 0:
        return {"mean": None, "std": None, "t_stat": None, "n": 0}
    mean = float(v.mean())
    sd = float(v.std(ddof=1)) if n > 1 else float("nan")
    t = mean / sd * math.sqrt(n) if n > 1 and sd > 0 else float("nan")
    out: dict[str, Any] = {
        "mean": mean,
        "std": sd if math.isfinite(sd) else None,
        "t_stat": t if math.isfinite(t) else None,
        "n": n,
    }
    if annualize:
        out["mean_annualized"] = mean * annualize
        out["volatility_annualized"] = sd * math.sqrt(annualize) if math.isfinite(sd) else None
    return out


def evaluate_candidate(
    candidate: pd.DataFrame,
    exposures: pd.DataFrame,
    styles: tuple[str, ...],
    *,
    horizons: tuple[int, ...] = (1, 5, 21),
    quantiles: int = 5,
    annualization: int = 252,
    min_names: int = 20,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The research path for a candidate factor against a model run (ADR 0009).

    ``candidate``: ``date``, ``security_id``, ``value``, known at that close.
    ``exposures``: the run artifact's rows (styles, ``industry_code``, ``in_estu``,
    ``regression_weight``, ``total_return``, ``specific_return``).

    On each date ``d`` the universe is the ESTU names with a candidate value, exposures
    and a weight in the next session's regression (the weight is the square root of cap
    at ``d``; it exists only for names with a usable return at ``t``, a selection on
    ``t`` the methodology states). The candidate is residualized against the model's
    industries and styles by that weighted regression and scaled to unit standard
    deviation: what is left is what the model does not already span. Then:

    - **IC and rank IC** of the residual exposure with the specific return over the
      next ``h`` sessions (non-overlapping dates for ``h > 1``): mean, t-statistic and
      their decay by horizon;
    - **quantile spread**: top minus bottom quantile's mean next-session specific return;
    - **return net of the model**: the weighted slope of the next session's specific
      returns on the residual exposure (the factor return the candidate would earn
      beside the model), and **incremental R-squared**, the share of the next session's
      weighted total-return variance it adds;
    - **variance inflation** of the candidate against the model's factors, its mean
      correlation with each style, and **turnover**: the residual exposure's day-to-day
      autocorrelation and the share of the top quantile replaced each day.

    No promotion decision is made here: the skill or the person applies their bar.
    """
    context = dict(context or {})
    limitations: list[str] = []
    sessions = np.sort(exposures["date"].unique())
    pos = {d: i for i, d in enumerate(sessions)}
    by_date = {d: g.set_index("security_id") for d, g in exposures.groupby("date", sort=False)}
    cand = {
        d: g.set_index("security_id")["value"] for d, g in candidate.groupby("date", sort=False)
    }
    specific = exposures.pivot_table(
        index="date", columns="security_id", values="specific_return", aggfunc="first"
    )
    resid_by_date: dict[Any, pd.Series] = {}
    net, incr, vif, autocorr, top_turnover, coverage = [], [], [], [], [], []
    spread: list[float] = []
    corr_style: dict[str, list[float]] = {s: [] for s in styles}
    skipped = 0
    prev_z: pd.Series | None = None
    prev_top: set[int] | None = None
    for i in range(len(sessions) - 1):
        d, t = sessions[i], sessions[i + 1]
        c = cand.get(d)
        rows_d = by_date.get(d)
        rows_t = by_date.get(t)
        if c is None or rows_d is None or rows_t is None:
            continue
        estu = rows_d[rows_d["in_estu"].fillna(False).astype(bool)]
        w = rows_t["regression_weight"].reindex(estu.index)
        cv = c.reindex(estu.index)
        ok = (
            cv.notna()
            & w.notna()
            & estu["industry_code"].notna()
            & estu[list(styles)].notna().all(axis=1)
        )
        coverage.append(float(cv.notna().mean()) if len(cv) else float("nan"))
        if ok.sum() < max(min_names, len(styles) + quantiles + 2):
            skipped += 1
            prev_z, prev_top = None, None
            continue
        ids = estu.index[ok.to_numpy()]
        y = cv[ok].to_numpy(dtype=float)
        ww = w[ok].to_numpy(dtype=float)
        dummies = pd.get_dummies(estu.loc[ok, "industry_code"]).to_numpy(dtype=float)
        xs = estu.loc[ok, list(styles)].to_numpy(dtype=float)
        z_design = np.column_stack([dummies, xs])
        raw = _wls_resid(y, z_design, ww)
        ybar = float(np.dot(ww, y) / ww.sum())
        tss_c = float(np.dot(ww, (y - ybar) ** 2))
        if tss_c > 0:
            r2_aux = 1.0 - float(np.dot(ww, raw**2)) / tss_c
            vif.append(1.0 / (1.0 - r2_aux) if r2_aux < 1 else float("inf"))
        for j, s in enumerate(styles):
            if np.ptp(xs[:, j]) > 0 and np.ptp(y) > 0:
                corr_style[s].append(float(np.corrcoef(y, xs[:, j])[0, 1]))
        sd = float(np.std(raw))
        if sd == 0:
            skipped += 1
            continue
        z = pd.Series(raw / sd, index=ids)
        resid_by_date[d] = z

        u_t = rows_t["specific_return"].reindex(ids).to_numpy(dtype=float)
        r_t = rows_t["total_return"].reindex(ids).to_numpy(dtype=float)
        good = np.isfinite(u_t) & np.isfinite(r_t)
        if good.sum() > 2:
            zz, uu, wv, rr = z.to_numpy()[good], u_t[good], ww[good], r_t[good]
            szz = float(np.dot(wv, zz * zz))
            szu = float(np.dot(wv, zz * uu))
            net.append(szu / szz)
            rbar = float(np.dot(wv, rr) / wv.sum())
            tss = float(np.dot(wv, (rr - rbar) ** 2))
            if tss > 0:
                incr.append(szu * szu / szz / tss)
            q = pd.qcut(pd.Series(zz).rank(method="first"), quantiles, labels=False)
            top_mean = float(np.mean(uu[q.to_numpy() == quantiles - 1]))
            bottom_mean = float(np.mean(uu[q.to_numpy() == 0]))
            spread.append(top_mean - bottom_mean)
        cut = z.quantile(1.0 - 1.0 / quantiles)
        top_now = set(int(k) for k in z.index[z >= cut])
        if prev_z is not None:
            common = z.index.intersection(prev_z.index)
            if len(common) > 2:
                autocorr.append(float(np.corrcoef(z[common], prev_z[common])[0, 1]))
        if prev_top:
            top_turnover.append(len(top_now - prev_top) / max(len(top_now), 1))
        prev_z, prev_top = z, top_now

    ic: dict[str, Any] = {}
    for h in horizons:
        ics, rics = [], []
        for d, z in resid_by_date.items():
            i = pos[d]
            if h > 1 and i % h:
                continue
            window = sessions[i + 1 : i + 1 + h]
            if len(window) < h:
                continue
            fwd = specific.reindex(index=window, columns=z.index)
            if fwd.isna().all(axis=None):
                continue
            total = fwd.sum(axis=0, min_count=h)
            ok = total.notna().to_numpy()
            if ok.sum() < 3:
                continue
            zz, ff = z.to_numpy()[ok], total.to_numpy()[ok]
            if np.ptp(zz) == 0 or np.ptp(ff) == 0:
                continue
            ics.append(float(np.corrcoef(zz, ff)[0, 1]))
            rics.append(float(stats.spearmanr(zz, ff).statistic))
        ic[str(h)] = {"ic": _summary(ics), "rank_ic": _summary(rics)}

    if skipped:
        limitations.append(f"{skipped} dates had too few names to evaluate and were skipped")
    mean_cov = float(np.nanmean(coverage)) if coverage else float("nan")
    if math.isfinite(mean_cov) and mean_cov < 0.8:
        limitations.append(f"the candidate covers {mean_cov:.0%} of the ESTU on average")
    if not resid_by_date:
        limitations.append("no date could be evaluated")
    return {
        "context": context,
        "dates_evaluated": len(resid_by_date),
        "estu_coverage_mean": mean_cov if math.isfinite(mean_cov) else None,
        "ic_by_horizon": ic,
        "quantile_spread": _summary(spread, annualization),
        "return_net_of_model": _summary(net, annualization),
        "incremental_r2_mean": float(np.mean(incr)) if incr else None,
        "vif_mean": float(np.mean(vif)) if vif else None,
        "correlation_with_styles": {
            s: (float(np.mean(v)) if v else None) for s, v in corr_style.items()
        },
        "exposure_autocorrelation_mean": float(np.mean(autocorr)) if autocorr else None,
        "top_quantile_turnover_mean": float(np.mean(top_turnover)) if top_turnover else None,
        "limitations": limitations,
    }
