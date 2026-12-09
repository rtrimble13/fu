"""The macro diagnostics layer (ADR 0011, decisions 5 to 7 and 9 to 13).

This layer knows indicators and fu's model, so unlike the generic layers it imports fu.
Like :mod:`fu.analysis` its functions take data, not connections (ADR 0008, decision 6):
:mod:`fu.macro` reads the indicators through :mod:`fu.data` and the factor returns from
run artifacts or fafnir, and passes frames here. Every procedure is the generic
layers' (:mod:`fu.diagnostics.timeseries` for inference, stationarity, persistence,
forecast evaluation, cycles, multiple testing and breaks; :mod:`fu.diagnostics.regression`
for variance inflation and the condition number), called, never copied.

The month-end grid
------------------
Everything is on calendar months, keyed by the month's last calendar day (fafnir's
``month_end`` grid date). A factor's monthly return is its daily returns compounded,
``prod(1 + r) - 1``, over every session of the month; a month in which the factor has no
return on a session of the calendar is missing for that factor, never compounded over
the sessions present (:func:`monthly_factor_returns`). Only months wholly inside the
range asked for are used (:func:`whole_months`). An indicator's value for month ``m`` is
its real-time value on fafnir's month-end grid: as known on the month's last session,
with any change taken by fafnir within one vintage (ADR 0011, decision 11). fu never
differences an indicator.

Alignment, fixed here and held by tests:

- **Betas** (:func:`factor_betas`, :func:`security_betas_at`): the return over month
  ``m`` against the indicator as known at the end of month ``m``. Contemporaneous
  co-movement, labelled so: not a forecast.

What every result states (ADR 0011, decisions 6, 7 and 12)
----------------------------------------------------------
Its read mode, that it is in-sample, the share of its indicator
observations by ``vintage_source`` (and the ``lag_rule`` share among them), the share
``dated_by_rule``, and whether ``lag_rule`` values were included before their
``realtime_start``. A grid of tests reports its family size and Benjamini-Hochberg and
Romano-Wolf adjusted p-values; a finding is never presented on its unadjusted p-value
alone, so rolling and security-level estimates carry no p-value at all.

Refusals
--------
A generic procedure's :class:`~fu.diagnostics.timeseries.TimeSeriesInputError`, a sample
with a missing month inside it, too few observations: each raises
:class:`~fu.errors.InputError` (exit 3) naming what it was computing. A label (``USREC``,
``USRECM``) passed as a regressor is :class:`~fu.errors.UsageError` (exit 2): labels are
never regressors (decision 13). The one exception is a rolling window (factor or
security level), which is a row of its table with the reason in ``refused``: a window
in which a policy rate sits at zero is a fact about that window, not a broken input.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from fu.diagnostics import regression as generic
from fu.diagnostics import timeseries as ts
from fu.errors import InputError, UsageError

#: NBER's recession labels in fafnir. Read only as evaluation labels (decision 13).
LABEL_CODES = ("USREC", "USRECM")
#: How every result conditioned on an NBER label is labelled (decision 13).
EX_POST = "ex post (NBER dates, known with hindsight)"
IN_SAMPLE = "in-sample"
CONTEMPORANEOUS = (
    "contemporaneous: the return over month m against the indicator as known at the end "
    "of month m; co-movement, not a forecast"
)
BREAKS_NOT_ROBUST = (
    "not robust: Bai-Perron's F tests here assume serially uncorrelated, homoskedastic "
    "errors (robust=false); do not act on these break dates until the HAC-robust version "
    "(rtrimble13/fu#25) is built"
)
#: The fixed specification of ``fu macro series``. Recorded with every result.
SERIES_SPEC: dict[str, Any] = {
    "adf": {
        "trend": "c",
        "lags": "aic",
        "max_lags": "min(floor(12 (n/100)^(1/4)), n/2 - 2) (Schwert's rule, capped by the "
        "generic layer's limit)",
    },
    "kpss": {"trend": "c", "lags": "l4"},
    "ar1": {"constant": True},
    "bai_perron": {
        "z": "a constant and the series' own first lag: y[t] on 1, y[t-1]",
        "scale": "the series standardized, (y - mean) / sd, first: the break dates and F "
        "statistics do not change",
        "trim": 0.15,
        "max_breaks": "min(5, floor(n / floor(0.15 n)) - 1)",
        "alpha": 0.05,
        "robust": False,
    },
    "concordance": {
        "indicator_state": "1 where the indicator's value (in its stated transform) is below "
        "zero, else 0",
        "lags": "nw1994: floor(4 (n/100)^(2/9))",
    },
}
_BH_Q = 0.05  # benjamini_hochberg needs a level; only its adjusted p-values are reported


# ---------------------------------------------------------------------------
# Indicators named with their transforms
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class IndicatorSpec:
    """An indicator as a regressor: a series and the transform fafnir applies."""

    code: str
    transform: str

    @property
    def key(self) -> str:
        return f"{self.code}:{self.transform}"


def parse_indicators(text: str, transforms: Sequence[str]) -> tuple[IndicatorSpec, ...]:
    """``CODE:TRANSFORM,...`` (each transform stated: a level of a trending series in a
    regression is the classic spurious regression, so none is defaulted). A label code
    is refused: labels are never regressors (decision 13)."""
    specs: list[IndicatorSpec] = []
    for item in (part.strip() for part in text.split(",")):
        if not item:
            continue
        code, sep, transform = item.partition(":")
        if not sep or not code or not transform:
            raise UsageError(
                f"indicator {item!r}: write CODE:TRANSFORM, the transform one of "
                f"{', '.join(transforms)}; none is a default"
            )
        if transform not in transforms:
            raise UsageError(
                f"indicator {item!r}: transform is one of {', '.join(transforms)}, "
                f"not {transform!r}"
            )
        specs.append(IndicatorSpec(code, transform))
    if not specs:
        raise UsageError("name at least one indicator: --indicators CODE:TRANSFORM,...")
    keys = [s.key for s in specs]
    if len(set(keys)) != len(keys):
        raise UsageError("an indicator is named twice")
    refuse_labels(s.code for s in specs)
    return tuple(specs)


def refuse_labels(codes: Any) -> None:
    """Refuse a label used as a regressor or as a series under study (decision 13)."""
    found = sorted({str(c) for c in codes} & set(LABEL_CODES))
    if found:
        raise UsageError(
            f"{', '.join(found)} is an NBER recession label: labels are read only as "
            "evaluation labels (--nber), never as regressors (ADR 0011, decision 13)"
        )


# ---------------------------------------------------------------------------
# The month-end grid
# ---------------------------------------------------------------------------
def month_end(d: date) -> date:
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def whole_months(start: date, end: date) -> list[date]:
    """The calendar months wholly inside ``[start, end]``, by their last day."""
    out: list[date] = []
    first = start if start.day == 1 else month_end(start) + timedelta(days=1)
    while True:
        last = month_end(first)
        if last > end:
            return out
        out.append(last)
        first = last + timedelta(days=1)


def monthly_factor_returns(
    daily: pd.DataFrame, sessions: Sequence[date], months: Sequence[date]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Each factor's return per month, compounded over every session of the month.

    ``daily`` has ``date``, ``factor_code`` and ``factor_return``; ``sessions`` is the
    calendar (the sessions the model estimates on); ``months`` the month-ends wanted.
    A factor's month is its daily returns compounded, ``prod(1 + r) - 1``, if it has a
    return on every session of that month in the calendar, and missing (NaN) otherwise.
    A return dated on a day that is not a session is refused. Returns the months x
    factors frame and, per factor, the months complete and missing.
    """
    cal = sorted(set(sessions))
    per_month: dict[date, list[date]] = {}
    for d in cal:
        per_month.setdefault(month_end(d), []).append(d)
    wanted = list(months)
    for m in wanted:
        if m not in per_month:
            raise InputError(f"the calendar has no session in the month ending {m}")
    frame = daily[["date", "factor_code", "factor_return"]].copy()
    stray = sorted(set(frame["date"]) - set(cal))
    if stray:
        raise InputError(
            f"{len(stray)} factor returns dated on a day that is not a session of the "
            f"calendar (first {stray[0]})"
        )
    frame["month"] = [month_end(d) for d in frame["date"]]
    frame = frame[frame["month"].isin(set(wanted))]
    factors = sorted(set(daily["factor_code"]))
    out = pd.DataFrame(np.nan, index=pd.Index(wanted, name="month"), columns=factors)
    complete = dict.fromkeys(factors, 0)
    for (m, code), g in frame.groupby(["month", "factor_code"], sort=True):
        if len(g) == len(per_month[m]) and set(g["date"]) == set(per_month[m]):
            ordered = g.sort_values("date")["factor_return"].to_numpy(dtype=float)
            out.loc[m, code] = float(np.prod(1.0 + ordered) - 1.0)
            complete[code] += 1
    report = pd.DataFrame(
        {
            "factor_code": factors,
            "months_complete": [complete[f] for f in factors],
            "months_missing": [len(wanted) - complete[f] for f in factors],
        }
    )
    return out, report


@dataclass
class MonthlyIndicators:
    """Indicators on the month-end grid, with each value's provenance.

    ``values`` is months x keys (``CODE:TRANSFORM``), NaN where nothing is known or a
    strict gap; ``vintage_source`` and ``dated_by_rule`` hold each value's flags.
    ``label`` is the read mode as stated (``real time``, ``latest (revised)``, with the
    ``lag_rule`` marking when included).
    """

    values: pd.DataFrame
    vintage_source: pd.DataFrame
    dated_by_rule: pd.DataFrame
    mode: str
    label: str
    include_lag_rule: bool
    summaries: list[dict[str, Any]] = field(default_factory=list)

    @property
    def keys(self) -> list[str]:
        return list(self.values.columns)


def monthly_indicators(
    reads: Sequence[Any],
    specs: Sequence[IndicatorSpec],
    months: Sequence[date],
    last_sessions: Mapping[date, date] | None = None,
) -> MonthlyIndicators:
    """Pivot month-end-grid indicator reads (:class:`fu.data.IndicatorRead`) to months.

    Every read must be on the month-end grid and of one mode. Where ``last_sessions``
    (month-end to the calendar's last session of the month) is given, a row whose
    session is not that month's last session is refused: the indicator would not be the
    one known when the month's return is complete.
    """
    if not reads:
        raise InputError("no indicator read")
    modes = {r.request.mode for r in reads}
    labels = {r.summary["label"] for r in reads}
    if len(modes) != 1 or len(labels) != 1:
        raise InputError("indicator reads of different modes cannot make one panel")
    if any(r.request.grid != "month_end" for r in reads):
        raise InputError("the macro diagnostics read indicators on the month-end grid")
    index = pd.Index(list(months), name="month")
    keys = [s.key for s in specs]
    values = pd.DataFrame(np.nan, index=index, columns=keys)
    sources = pd.DataFrame(None, index=index, columns=keys, dtype=object)
    dated = pd.DataFrame(False, index=index, columns=keys)
    wanted = {s.key for s in specs}
    seen: set[str] = set()
    gaps: dict[str, list[Any]] = {}
    for read in reads:
        transform = read.request.transform
        for row in read.table.to_pylist():
            key = f"{row['code']}:{transform}"
            if key not in wanted:
                continue
            seen.add(key)
            m = row["grid_date"]
            if m not in values.index:
                continue
            if last_sessions is not None and row["session_date"] != last_sessions.get(m):
                raise InputError(
                    f"{key} on the month-end grid for {m} is as known on "
                    f"{row['session_date']}, but the calendar's last session of that month "
                    f"is {last_sessions.get(m)}: the indicator and the factor returns would "
                    "not be aligned"
                )
            if row["value"] is None or not math.isfinite(row["value"]):
                if row.get("strict_gap"):
                    gaps.setdefault(key, []).append(m)
                continue
            values.loc[m, key] = float(row["value"])
            sources.loc[m, key] = row["vintage_source"]
            dated.loc[m, key] = bool(row["dated_by_rule"])
    missing = sorted(wanted - seen)
    if missing:
        raise InputError(f"no value of {', '.join(missing)} on the month-end grid in the range")
    refuse_strict_gaps(gaps)
    first = reads[0]
    return MonthlyIndicators(
        values=values,
        vintage_source=sources,
        dated_by_rule=dated,
        mode=first.request.mode,
        label=first.summary["label"],
        include_lag_rule=bool(first.request.include_lag_rule),
        summaries=[dict(r.summary) for r in reads],
    )


def refuse_strict_gaps(gaps: Mapping[str, Sequence[Any]]) -> None:
    """Refuse a strict read that left out values known only by the lag rule.

    Such a value exists, dated by the lag rule before its ``realtime_start``; a strict
    read withholds it (fafnir's ``strict_gap``). Starting the sample after those months,
    or skipping them, would be fu deciding which data the result rests on, so it is
    refused (exit 3): the caller either includes them, marked ``dated_by_rule``, or
    narrows the range (ADR 0011, decision 12 and its amendment for EI-7.5).
    """
    if not gaps:
        return
    parts = [
        f"{key}: {len(ms)} month(s) from {min(ms)} to {max(ms)}" for key, ms in sorted(gaps.items())
    ]
    raise InputError(
        "a strict read withholds values known only by the lag rule before their "
        "realtime_start (strict_gap) in the range: "
        + "; ".join(parts)
        + ". Pass --include-lag-rule to use them, marked dated_by_rule, or start the "
        "range after them",
        problems=parts,
    )


def observation_shares(
    vintage_source: pd.DataFrame, dated_by_rule: pd.DataFrame, months: Sequence[Any], keys: Any
) -> dict[str, Any]:
    """The share of the indicator observations a result used by ``vintage_source`` (and
    the ``lag_rule`` share), and the share ``dated_by_rule`` (decision 12)."""
    sub = vintage_source.loc[list(months), list(keys)].to_numpy(dtype=object).ravel()
    marks = dated_by_rule.loc[list(months), list(keys)].to_numpy(dtype=bool).ravel()
    used = np.array([s is not None for s in sub], dtype=bool)
    n = int(used.sum())
    counts: dict[str, int] = {}
    for s in sub[used]:
        counts[str(s)] = counts.get(str(s), 0) + 1
    share = {k: counts[k] / n for k in sorted(counts)} if n else {}
    return {
        "indicator_observations": n,
        "vintage_source_share": share,
        "lag_rule_share": share.get("lag_rule", 0.0),
        "dated_by_rule_share": float(marks[used].sum()) / n if n else 0.0,
    }


def contiguous_sample(observed: pd.Series, what: str) -> list[Any]:
    """The months from the first to the last where ``observed`` holds, refusing a missing
    month between them: the HAC errors and the AR(1) take
    consecutive rows to be consecutive months."""
    idx = [m for m, ok in observed.items() if ok]
    if not idx:
        raise InputError(f"{what}: no month in the range has every series observed")
    pos = list(observed.index)
    lo, hi = pos.index(idx[0]), pos.index(idx[-1])
    gaps = [m for m in pos[lo : hi + 1] if not observed[m]]
    if gaps:
        raise InputError(
            f"{what}: {len(gaps)} month(s) inside the sample lack a value (first {gaps[0]}); "
            "nothing is filled or skipped, so narrow the range or the series",
            problems=[str(g) for g in gaps[:12]],
        )
    return pos[lo : hi + 1]


def _call(what: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """A generic procedure; its refusal is an input error (exit 3) naming the call."""
    try:
        return fn(*args, **kwargs)
    except ts.TimeSeriesInputError as exc:
        raise InputError(f"{what}: {exc}") from exc


def resolve_lags(lags: int | str, n: int) -> tuple[int, str]:
    """A stated Newey-West lag, or ``nw1994`` resolved for ``n`` observations."""
    if lags == "nw1994":
        return ts.newey_west_lags(n), "nw1994: floor(4 (n/100)^(2/9))"
    if isinstance(lags, bool) or not isinstance(lags, int) or lags < 0:
        raise UsageError(f"--lags is a non-negative integer or nw1994, not {lags!r}")
    return int(lags), "stated"


# ---------------------------------------------------------------------------
# Shrinkage (Vasicek's form) and multiple testing
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Shrinkage:
    """Raw estimates shrunk toward ``target`` (Vasicek's form, ADR 0011 decision 5).

    ``dispersion_variance`` is ``max(0, mean (b - target)^2 - mean se^2)``: the spread of
    the raw estimates about the target net of their average sampling variance, floored
    at zero. Each weight on the raw estimate is ``dispersion_variance /
    (dispersion_variance + se^2)``, and ``shrunk = target + weight (b - target)``. A
    floored dispersion gives every weight 0: the spread is all noise, and every estimate
    is the target.
    """

    target: float
    raw_dispersion: float
    mean_sampling_variance: float
    dispersion_variance: float
    floored: bool
    weights: np.ndarray
    shrunk: np.ndarray
    n: int


def vasicek(raw: np.ndarray, se: np.ndarray, target: float) -> Shrinkage:
    b = np.asarray(raw, dtype=float)
    s = np.asarray(se, dtype=float)
    if b.shape != s.shape or b.ndim != 1 or len(b) < 2:
        raise InputError("shrinkage needs at least two estimates and their standard errors")
    if not (np.all(np.isfinite(b)) and np.all(np.isfinite(s)) and np.all(s > 0)):
        raise InputError("shrinkage needs finite estimates and positive standard errors")
    raw_disp = float(np.mean((b - target) ** 2))
    msv = float(np.mean(s**2))
    tau2 = max(0.0, raw_disp - msv)
    w = tau2 / (tau2 + s**2)
    return Shrinkage(
        target=float(target),
        raw_dispersion=raw_disp,
        mean_sampling_variance=msv,
        dispersion_variance=tau2,
        floored=raw_disp - msv <= 0.0,
        weights=w,
        shrunk=target + w * (b - target),
        n=len(b),
    )


@dataclass(frozen=True)
class Bootstrap:
    """The Romano-Wolf bootstrap's arguments, all stated by the caller (decision 3)."""

    seed: int
    block_length: float
    n_boot: int

    def as_dict(self) -> dict[str, Any]:
        return {"seed": self.seed, "block_length": self.block_length, "n_boot": self.n_boot}


def adjusted_p_values(
    what: str,
    p_values: np.ndarray,
    data: np.ndarray,
    statistic: Callable[[np.ndarray], tuple[np.ndarray, np.ndarray]],
    bootstrap: Bootstrap,
) -> dict[str, Any]:
    """Benjamini-Hochberg and Romano-Wolf over one family (decision 6)."""
    bh = _call(f"{what}: Benjamini-Hochberg", ts.benjamini_hochberg, p_values, q=_BH_Q)
    rw = _call(
        f"{what}: Romano-Wolf",
        ts.romano_wolf,
        data,
        statistic,
        seed=bootstrap.seed,
        block_length=bootstrap.block_length,
        n_boot=bootstrap.n_boot,
        alternative="two-sided",
    )
    return {
        "family_size": int(bh.family_size),
        "bh": np.asarray(bh.adjusted_p_values),
        "rw": np.asarray(rw.adjusted_p_values),
        "rw_single": np.asarray(rw.bootstrap_p_values),
        "rw_statistics": np.asarray(rw.statistics),
        "rw_distribution": rw.distribution,
    }


def _shares_columns(frame: pd.DataFrame, shares: dict[str, Any]) -> None:
    frame["indicator_observations"] = shares["indicator_observations"]
    frame["vintage_source_share"] = json.dumps(shares["vintage_source_share"], sort_keys=True)
    frame["lag_rule_share"] = shares["lag_rule_share"]
    frame["dated_by_rule_share"] = shares["dated_by_rule_share"]


def _stamp(frame: pd.DataFrame, ind: MonthlyIndicators, sample: str) -> pd.DataFrame:
    frame["read_mode"] = ind.label
    frame["lag_rule_included"] = ind.include_lag_rule
    frame["sample"] = sample
    return frame


# ---------------------------------------------------------------------------
# Collinearity among indicators
# ---------------------------------------------------------------------------
def collinearity(x: np.ndarray, keys: Sequence[str]) -> dict[str, Any]:
    """Variance inflation of each indicator against the others, and the condition number
    of the indicators standardized to mean 0 and standard deviation 1 (so it measures
    collinearity, not units), both by :mod:`fu.diagnostics.regression`."""
    a = np.asarray(x, dtype=float)
    sd = a.std(axis=0)
    if np.any(sd == 0):
        return {"vif": dict.fromkeys(keys), "condition_number": None, "refused": "a constant"}
    vif = generic.variance_inflation_factors(a)
    cond = generic.condition_number((a - a.mean(axis=0)) / sd)
    return {
        "vif": {k: float(v) for k, v in zip(keys, vif, strict=True)},
        "condition_number": float(cond),
        "refused": None,
    }


# ---------------------------------------------------------------------------
# Macro betas of factor returns (EI-7.5)
# ---------------------------------------------------------------------------
@dataclass
class BetasResult:
    rolling: pd.DataFrame
    full_sample: pd.DataFrame
    collinearity: pd.DataFrame
    summary: dict[str, Any]


def _nw_betas(y: np.ndarray, x: np.ndarray, lags: int) -> tuple[np.ndarray, np.ndarray]:
    fit = ts.ols_newey_west(y, x, lags=lags)
    return np.asarray(fit.coefficients[1:]), np.asarray(fit.std_errors[1:])


def nw_slopes(y: np.ndarray, x: np.ndarray, lags: int) -> tuple[np.ndarray, np.ndarray]:
    """Every column of ``y`` regressed on a constant and ``x``: the slopes and their
    Newey-West standard errors, ``(q, p)`` arrays for ``q`` regressors and ``p``
    columns.

    The same estimator as :func:`fu.diagnostics.timeseries.ols_newey_west` (Bartlett
    kernel, ``n/(n-k)`` factor), computed for many dependent series at once: the
    variance of slope ``j`` is ``n/(n-k) a_j' S a_j`` with ``a_j`` row ``j`` of
    ``(X'X)^-1``, which is the Bartlett-weighted autocovariance sum of the scalar series
    ``e_t (a_j . X_t)``. It serves the bootstrap resamples, where one call replaces
    hundreds; a test holds it to ``ols_newey_west``. It refuses what that refuses.
    """
    yv = np.asarray(y, dtype=float)
    if yv.ndim == 1:
        yv = yv[:, None]
    xv = np.asarray(x, dtype=float)
    if xv.ndim == 1:
        xv = xv[:, None]
    n = yv.shape[0]
    design = np.column_stack([np.ones(n), xv])
    k = design.shape[1]
    if n - k < 2 or n - k <= lags:
        raise ts.TimeSeriesInputError(
            f"{n} observations are too few for {k} coefficients and {lags} lags"
        )
    if np.any(np.ptp(xv, axis=0) == 0) or int(np.linalg.matrix_rank(design)) < k:
        raise ts.TimeSeriesInputError("a regressor is constant or collinear with the others")
    q, r = np.linalg.qr(design)
    beta = np.linalg.solve(r, q.T @ yv)
    r_inv = np.linalg.solve(r, np.eye(k))
    xtx_inv = r_inv @ r_inv.T
    resid = yv - design @ beta
    loads = design @ xtx_inv[1:].T  # n x (k - 1): a_j . X_t
    se = np.empty((k - 1, yv.shape[1]))
    for j in range(k - 1):
        u = resid * loads[:, [j]]
        total = np.sum(u * u, axis=0)
        for lag in range(1, lags + 1):
            total = total + 2.0 * (1.0 - lag / (lags + 1.0)) * np.sum(u[lag:] * u[:-lag], axis=0)
        se[j] = np.sqrt((n / (n - k)) * total)
    return beta[1:], se


def factor_betas(
    returns: pd.DataFrame,
    indicators: MonthlyIndicators,
    *,
    window: int,
    lags: int | str,
    bootstrap: Bootstrap,
) -> BetasResult:
    """Macro betas of factor returns: rolling and over the whole sample, raw and shrunk.

    ``returns`` is months x factors (:func:`monthly_factor_returns`). Each regression is
    of one factor's monthly return on a constant and every indicator jointly, with
    Newey-West errors at ``lags``. Rolling: for every month ``m`` with ``window`` months
    up to it, the betas over those months, shrunk toward zero across factors per
    indicator (:func:`vasicek`); a window with a missing value, or one a generic
    procedure refuses, is a row with its reason in ``refused``. Rolling rows carry no
    p-value: they are estimates, not tests. Whole sample: the contiguous months where
    every factor and indicator is observed, the same regressions in-sample, shrunk, with
    the family's Benjamini-Hochberg and Romano-Wolf adjusted p-values.
    """
    if window < 3:
        raise UsageError("--window is at least 3 months")
    keys = indicators.keys
    factors = list(returns.columns)
    if not factors:
        raise InputError("no factor returns in the range")
    months = list(returns.index)
    xv = indicators.values.loc[months, keys]
    rows: list[dict[str, Any]] = []
    coll_rows: list[dict[str, Any]] = []
    for i in range(window - 1, len(months)):
        win = months[i - window + 1 : i + 1]
        m = months[i]
        x = xv.loc[win].to_numpy(dtype=float)
        shares = observation_shares(indicators.vintage_source, indicators.dated_by_rule, win, keys)
        x_ok = bool(np.all(np.isfinite(x)))
        if x_ok:
            col = collinearity(x, keys)
            for k in keys:
                coll_rows.append(
                    {
                        "scope": "window",
                        "month": m,
                        "indicator": k,
                        "vif": col["vif"][k],
                        "condition_number": col["condition_number"],
                        "refused": col["refused"],
                    }
                )
        n_lags, _ = resolve_lags(lags, window)
        est: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        refused: dict[str, str] = {}
        for f in factors:
            y = returns.loc[win, f].to_numpy(dtype=float)
            if not x_ok:
                refused[f] = "an indicator has no value in a month of the window"
            elif not np.all(np.isfinite(y)):
                refused[f] = "the factor's return is missing in a month of the window"
            else:
                try:
                    est[f] = _nw_betas(y, x, n_lags)
                except ts.TimeSeriesInputError as exc:
                    refused[f] = str(exc)
        shrink: dict[str, Shrinkage] = {}
        ok = [f for f in factors if f in est]
        for j, k in enumerate(keys):
            if len(ok) >= 2:
                shrink[k] = vasicek(
                    np.array([est[f][0][j] for f in ok]), np.array([est[f][1][j] for f in ok]), 0.0
                )
        for f in factors:
            for j, k in enumerate(keys):
                row: dict[str, Any] = {
                    "month": m,
                    "window_start": win[0],
                    "factor_code": f,
                    "indicator": k,
                    "n_obs": window,
                    "lags": n_lags,
                    "raw_beta": None,
                    "std_error": None,
                    "shrunk_beta": None,
                    "shrink_weight": None,
                    "target": 0.0,
                    "dispersion_variance": None,
                    "refused": refused.get(f),
                }
                if f in est:
                    row["raw_beta"] = float(est[f][0][j])
                    row["std_error"] = float(est[f][1][j])
                    s = shrink.get(k)
                    if s is not None:
                        pos = ok.index(f)
                        row["shrunk_beta"] = float(s.shrunk[pos])
                        row["shrink_weight"] = float(s.weights[pos])
                        row["dispersion_variance"] = s.dispersion_variance
                    else:
                        row["refused"] = "fewer than two factors estimated: no dispersion"
                row.update(
                    {
                        "indicator_observations": shares["indicator_observations"],
                        "vintage_source_share": json.dumps(
                            shares["vintage_source_share"], sort_keys=True
                        ),
                        "lag_rule_share": shares["lag_rule_share"],
                        "dated_by_rule_share": shares["dated_by_rule_share"],
                    }
                )
                rows.append(row)
    rolling = _stamp(pd.DataFrame(rows), indicators, IN_SAMPLE)

    # The whole sample: every factor and indicator observed, contiguous.
    observed = returns[factors].notna().all(axis=1) & xv.notna().all(axis=1)
    sample = contiguous_sample(observed, "macro betas over the whole sample")
    n = len(sample)
    x = xv.loc[sample].to_numpy(dtype=float)
    r = returns.loc[sample, factors].to_numpy(dtype=float)
    n_lags, lag_rule = resolve_lags(lags, n)
    fits = []
    for c, f in enumerate(factors):
        fits.append(_call(f"macro betas of {f}", ts.ols_newey_west, r[:, c], x, lags=n_lags))
    kk = len(keys)
    p = np.array([fit.p_values[1 + j] for fit in fits for j in range(kk)])

    def statistic(rows_: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        b, s = nw_slopes(rows_[:, : len(factors)], rows_[:, len(factors) :], n_lags)
        return b.T.ravel(), s.T.ravel()  # factor-major, as p

    adj = adjusted_p_values("macro betas", p, np.column_stack([r, x]), statistic, bootstrap)
    shares = observation_shares(indicators.vintage_source, indicators.dated_by_rule, sample, keys)
    full_rows: list[dict[str, Any]] = []
    shrink_full = {
        k: vasicek(
            np.array([fit.coefficients[1 + j] for fit in fits]),
            np.array([fit.std_errors[1 + j] for fit in fits]),
            0.0,
        )
        if len(factors) >= 2
        else None
        for j, k in enumerate(keys)
    }
    for c, (f, fit) in enumerate(zip(factors, fits, strict=True)):
        for j, k in enumerate(keys):
            s = shrink_full[k]
            pos = c * kk + j
            full_rows.append(
                {
                    "factor_code": f,
                    "indicator": k,
                    "raw_beta": float(fit.coefficients[1 + j]),
                    "std_error": float(fit.std_errors[1 + j]),
                    "t_stat": float(fit.t_stats[1 + j]),
                    "p_value": float(fit.p_values[1 + j]),
                    "bh_adjusted_p": float(adj["bh"][pos]),
                    "rw_adjusted_p": float(adj["rw"][pos]),
                    "rw_bootstrap_p": float(adj["rw_single"][pos]),
                    "family_size": adj["family_size"],
                    "shrunk_beta": None if s is None else float(s.shrunk[c]),
                    "shrink_weight": None if s is None else float(s.weights[c]),
                    "target": 0.0,
                    "dispersion_variance": None if s is None else s.dispersion_variance,
                    "dispersion_floored": None if s is None else s.floored,
                    "r_squared": float(fit.r_squared),
                    "n_obs": int(fit.n_obs),
                    "lags": int(fit.lags),
                    "sample_start": sample[0],
                    "sample_end": sample[-1],
                }
            )
    full = pd.DataFrame(full_rows)
    _shares_columns(full, shares)
    _stamp(full, indicators, IN_SAMPLE)
    col = collinearity(x, keys)
    for k in keys:
        coll_rows.append(
            {
                "scope": "whole_sample",
                "month": sample[-1],
                "indicator": k,
                "vif": col["vif"][k],
                "condition_number": col["condition_number"],
                "refused": col["refused"],
            }
        )
    coll = pd.DataFrame(coll_rows)
    summary = {
        "alignment": CONTEMPORANEOUS,
        "read_mode": indicators.label,
        "lag_rule_included": indicators.include_lag_rule,
        "window_months": window,
        "factors": factors,
        "indicators": keys,
        "rolling": {
            "sample": IN_SAMPLE,
            "windows": len(months) - window + 1 if len(months) >= window else 0,
            "estimates": int(rolling["raw_beta"].notna().sum()) if len(rolling) else 0,
            "refused": int(rolling["refused"].notna().sum()) if len(rolling) else 0,
            "note": "rolling estimates carry no p-value: inference is on the whole-sample family",
        },
        "whole_sample": {
            "sample": IN_SAMPLE,
            "start": sample[0],
            "end": sample[-1],
            "months": n,
            "lags": n_lags,
            "lag_rule": lag_rule,
            "family_size": adj["family_size"],
            "romano_wolf": {**bootstrap.as_dict(), "distribution": adj["rw_distribution"]},
            "collinearity": {"vif": col["vif"], "condition_number": col["condition_number"]},
            **shares,
        },
        "shrinkage": (
            "Vasicek's form toward zero across factors, per indicator and window: weight "
            "tau2 / (tau2 + se^2), tau2 = max(0, mean b^2 - mean se^2)"
        ),
    }
    return BetasResult(rolling, full, coll, summary)


# ---------------------------------------------------------------------------
# Candidate macro betas of securities (EI-7.5)
# ---------------------------------------------------------------------------
def security_betas_at(
    month: date,
    window_returns: pd.DataFrame,
    x: np.ndarray,
    keys: Sequence[str],
    cross_section: pd.DataFrame,
    styles: Sequence[str],
    lags: int | str,
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Candidate macro betas of the ESTU at the end of ``month``, shrunk, with their
    coverage, dispersion and collinearity against the model's styles.

    ``window_returns`` is the window's months x securities (monthly compounded total
    returns, NaN where a month is incomplete); ``x`` the window's indicators;
    ``cross_section`` the month's last session (``security_id``, ``in_estu``,
    ``market_cap`` and the styles). A security has a beta if it is in the ESTU with a
    positive cap at the month's end and has a return in every month of the window; its
    betas are the Newey-West regression of its return on every indicator jointly. Per
    indicator the betas are shrunk toward their cap-weighted mean (:func:`vasicek`).
    Coverage is the share of ESTU names and ESTU cap with a beta; dispersion the spread
    of the raw betas about the target against their average sampling error; collinearity
    the variance inflation of the shrunk candidate against the styles, and the condition
    number of the standardized candidate and styles, both weighted by the square root of
    cap as the model's regression is. No p-value is reported (decision 6).
    """
    n = window_returns.shape[0]
    n_lags, _ = resolve_lags(lags, n)
    cs = cross_section.set_index("security_id")
    cap = cs["market_cap"].astype(float)
    estu = cs.index[(cs["in_estu"].astype(bool)) & np.isfinite(cap) & (cap > 0)]
    n_estu = len(estu)
    cap_estu = float(cap.loc[estu].sum()) if n_estu else 0.0
    base = {"month": month, "n_estu": n_estu, "cap_estu": cap_estu, "window_months": n}

    def refused_rows(reason: str) -> list[dict[str, Any]]:
        return [
            {
                **base,
                "indicator": k,
                "n_beta": 0,
                "share_names": 0.0,
                "share_cap": 0.0,
                "refused": reason,
            }
            for k in keys
        ]

    empty = pd.DataFrame()
    if not np.all(np.isfinite(x)):
        return empty, refused_rows("an indicator has no value in a month of the window")
    have = [s for s in estu if s in window_returns.columns and window_returns[s].notna().all()]
    betas: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    failed = 0
    for s in have:
        try:
            betas[int(s)] = _nw_betas(window_returns[s].to_numpy(dtype=float), x, n_lags)
        except ts.TimeSeriesInputError:
            failed += 1
    ids = sorted(betas)
    if len(ids) < 2:
        return empty, refused_rows("fewer than two ESTU securities with a full window")
    w_cap = cap.loc[ids].to_numpy(dtype=float)
    out_rows: list[pd.DataFrame] = []
    coverage: list[dict[str, Any]] = []
    for j, k in enumerate(keys):
        raw = np.array([betas[i][0][j] for i in ids])
        se = np.array([betas[i][1][j] for i in ids])
        target = float(np.dot(w_cap, raw) / w_cap.sum())
        sh = vasicek(raw, se, target)
        out_rows.append(
            pd.DataFrame(
                {
                    "month": month,
                    "security_id": np.array(ids, dtype=np.int64),
                    "indicator": k,
                    "raw_beta": raw,
                    "std_error": se,
                    "shrunk_beta": sh.shrunk,
                    "shrink_weight": sh.weights,
                    "target": target,
                    "market_cap": w_cap,
                }
            )
        )
        coll = _style_collinearity(sh.shrunk, ids, cs, styles)
        coverage.append(
            {
                **base,
                "indicator": k,
                "n_beta": len(ids),
                "share_names": len(ids) / n_estu,
                "share_cap": float(w_cap.sum()) / cap_estu,
                "n_refused_by_procedure": failed,
                "target": target,
                "dispersion_sd": math.sqrt(sh.raw_dispersion),
                "mean_sampling_se": math.sqrt(sh.mean_sampling_variance),
                "dispersion_variance": sh.dispersion_variance,
                "signal_share": (
                    sh.dispersion_variance / sh.raw_dispersion if sh.raw_dispersion > 0 else None
                ),
                "dispersion_floored": sh.floored,
                "vif_against_styles": coll["vif"],
                "condition_number_with_styles": coll["condition_number"],
                "collinearity_names": coll["n"],
                "refused": coll["refused"],
            }
        )
    return pd.concat(out_rows, ignore_index=True), coverage


def _style_collinearity(
    candidate: np.ndarray, ids: Sequence[int], cs: pd.DataFrame, styles: Sequence[str]
) -> dict[str, Any]:
    if not styles:
        return {"vif": None, "condition_number": None, "n": 0, "refused": "no style columns"}
    sty = cs.loc[list(ids), list(styles)].to_numpy(dtype=float)
    cap = cs.loc[list(ids), "market_cap"].to_numpy(dtype=float)
    ok = np.all(np.isfinite(sty), axis=1)
    varying = [i for i in range(sty.shape[1]) if ok.sum() and np.ptp(sty[ok, i]) > 0]
    cols = np.column_stack([candidate[ok], sty[ok][:, varying]])
    n = int(ok.sum())
    if n <= cols.shape[1] + 2 or not varying or np.ptp(cols[:, 0]) == 0:
        return {
            "vif": None,
            "condition_number": None,
            "n": n,
            "refused": "too few names with every style, or nothing varies",
        }
    w = np.sqrt(cap[ok])
    vif = generic.variance_inflation_factors(cols, w)
    c0 = cols[:, 0]
    mean = float(np.dot(cap[ok], c0) / cap[ok].sum())
    std = cols.copy()
    std[:, 0] = (c0 - mean) / c0.std()
    return {
        "vif": float(vif[0]),
        "condition_number": float(generic.condition_number(std, w)),
        "n": n,
        "refused": None,
    }


# ---------------------------------------------------------------------------
# An indicator's own properties (macro series)
# ---------------------------------------------------------------------------
def _adf_max_lags(n: int) -> int:
    return max(0, min(int(math.floor(12.0 * (n / 100.0) ** 0.25)), n // 2 - 2))


def series_properties(what: str, y: np.ndarray) -> dict[str, Any]:
    """ADF, KPSS and AR(1) of one series, by :data:`SERIES_SPEC`."""
    y = np.asarray(y, dtype=float)
    a = _call(f"{what}: ADF", ts.adf, y, trend="c", lags="aic", max_lags=_adf_max_lags(len(y)))
    k = _call(f"{what}: KPSS", ts.kpss, y, trend="c", lags="l4")
    r = _call(f"{what}: AR(1)", ts.ar1, y)
    return {
        "n_obs": len(y),
        "adf_statistic": a.statistic,
        "adf_p_value": a.p_value,
        "adf_p_value_bound": a.p_value_bound,
        "adf_lags": a.lags,
        "adf_lag_rule": a.lag_rule,
        "adf_critical_5pct": a.critical_values["5%"],
        "kpss_statistic": k.statistic,
        "kpss_p_value": k.p_value,
        "kpss_p_value_bound": k.p_value_bound,
        "kpss_bandwidth": k.lags,
        "ar1_rho": r.rho,
        "ar1_rho_std_error": r.rho_std_error,
        "ar1_rho_kendall": r.rho_kendall,
        "half_life": r.half_life,
        "half_life_kendall": r.half_life_kendall,
    }


def series_breaks(what: str, y: np.ndarray, dates: Sequence[Any]) -> dict[str, Any]:
    """Bai-Perron on ``y[t]`` against a constant and ``y[t-1]`` (:data:`SERIES_SPEC`).
    Non-robust, and every result says so.

    The series is standardized first, ``(y - mean) / sd``: the break dates and the F
    statistics are invariant to an affine change of ``y`` (every segment's SSR scales
    by the same factor), and the generic procedure's rank check compares the lagged
    level with the constant column, so a series far from zero in its own units (a
    level in thousands) would otherwise be refused as rank deficient when it is not.
    """
    y = np.asarray(y, dtype=float)
    sd = float(np.std(y))
    if not np.isfinite(sd) or sd == 0.0:
        raise InputError(f"{what}: the series is constant; it has no breaks to test")
    y = (y - float(np.mean(y))) / sd
    n = len(y) - 1
    h = int(math.floor(0.15 * n))
    if h <= 2:
        raise InputError(
            f"{what}: {len(y)} observations are too few for Bai-Perron with a 15% trimming "
            "and two regressors"
        )
    m_max = max(1, min(5, n // h - 1))
    z = np.column_stack([np.ones(n), y[:-1]])
    bp = _call(
        f"{what}: Bai-Perron", ts.bai_perron, y[1:], z, max_breaks=m_max, trim=0.15, alpha=0.05
    )
    dated = list(dates)[1:]
    return {
        "n_obs": bp.n_obs,
        "max_breaks": bp.max_breaks,
        "min_segment": bp.min_segment,
        "n_breaks": bp.n_breaks,
        "break_dates": [dated[i] for i in bp.break_indices],
        "sup_f_1": bp.sup_f[0].statistic,
        "sup_f_1_critical": bp.sup_f[0].critical_value,
        "ud_max": bp.ud_max,
        "robust": bool(bp.robust),
        "assumptions": bp.assumptions,
        "label": BREAKS_NOT_ROBUST,
    }


def nber_concordance(what: str, values: np.ndarray, labels: np.ndarray) -> dict[str, Any]:
    """Harding-Pagan concordance of the indicator's state (1 where it is below zero) with
    the NBER label, labelled ex post."""
    state = (np.asarray(values, dtype=float) < 0.0).astype(float)
    lab = np.asarray(labels, dtype=float)
    if np.ptp(state) == 0:
        raise InputError(
            f"{what}: the indicator's state (value below zero) never changes over the sample, "
            "so its concordance with NBER's dates says nothing; read it in a transform that "
            "changes sign (diff, pct, log_diff, yoy) or leave out --nber"
        )
    n_lags = ts.newey_west_lags(len(state))
    c = _call(f"{what}: concordance", ts.concordance, state, lab, lags=n_lags)
    return {
        "concordance": c.concordance,
        "independent_concordance": c.independent_concordance,
        "correlation": c.correlation,
        "statistic": c.statistic,
        "p_value": c.p_value,
        "distribution": c.distribution,
        "n_obs": c.n_obs,
        "lags": c.lags,
        "label": EX_POST,
    }
