"""Factor-model diagnostics: exposures, returns and risk (ADR 0008; bias statistics, ADR 0007).

A run computes its diagnostics as it goes (:class:`RunDiagnostics`, fed by
:func:`fu.run.compute_run`) and writes them as rows of ``diagnostic.parquet``, the
shape of fafnir's ``factor.diagnostic``: ``date`` (null for a whole-run statistic),
``scope``, ``name``, ``factor_code`` (null for a model-wide statistic), ``value``,
``threshold`` and ``breached``. Rows are summaries per date and per run, never per
security, so their number grows with sessions and factors, not with the universe.

Thresholds are configuration (:class:`DiagnosticsConfig`), separate from the model's.
They decide what is flagged, not what is computed, so they are not in the model's hash:
changing a threshold does not make a new model version. They are in the run's identity,
because the artifact records the thresholds and breaches it was written with: the
configuration's hash is one of the run's inputs (a ``fu_diagnostics`` lineage block in
the manifest), so the same inputs with another threshold are another run.

The catalogue (names as written; "date" rows are one per session, "run" rows one per
run; "style" rows carry the style's factor code, "factor" rows any factor's):

Exposure, per date, model-wide: ``covered_count``, ``estu_count``,
``estu_count_change`` (relative change on the previous session), ``max_abs_estu_cap_mean``
and ``max_abs_estu_std_dev`` (over styles: the cap-weighted ESTU mean, which should be 0,
and the equal-weighted ESTU standard deviation's distance from 1), ``max_vif`` (over
styles, on the ESTU, weights the square root of cap), ``max_winsor_hit_rate`` (over the
styles' descriptors: the share of covered values clipped; reported, judged per style
since 2026-12-20), ``thin_industries`` (model
industries with ESTU members but fewer than ``thin_industry_members``),
``estu_cap_share_carried_back`` (ESTU cap on a carried-back industry code) and
``estu_cap_share_estimated`` (ESTU cap on estimated fundamental knowledge dates).
Exposure, per date, per style: ``imputed_share`` (of the style's ESTU values) and
``winsor_hit_rate`` (the highest share of covered values clipped among the style's
descriptors; written only under a configuration with a ``winsor_hit_rate`` rule, so an
artifact from before it reproduces). A rule may name one factor (``factor_code``),
which then takes precedence over the general rule of that name for its rows.
Exposure, per run, per style: ``estu_skew_mean``, ``estu_kurtosis_mean`` (excess),
``exposure_autocorrelation_mean`` (each session's cross-sectional correlation with the
previous session's, on names in both), ``exposure_turnover_mean`` (the mean absolute
change of a name's exposure from the previous session), ``vif_mean``,
``max_abs_correlation_mean`` (with any other style) and ``winsor_hit_rate_mean`` (the
run's mean of ``winsor_hit_rate``, the style's highest descriptor, from configuration
version 4; before it, the mean over the style's descriptors).

Return, per date, model-wide: ``share_abs_t_gt_2``, ``bp_p_value`` (Koenker's
Breusch-Pagan on the regression's residuals), ``max_cooks_distance``,
``share_high_cooks`` (Cook's distance above ``4 / n``), ``constraint_residual`` (the
cap-share-weighted sum of the industry returns, which the constraint makes 0, with the
shares derived from the regression weights rather than taken from the estimator) and
``pure_factor_max_error`` (the largest entry of ``Omega X R - R``: each pure-factor
portfolio's exposure to the constrained factors, against 1 to its own and 0 to the
others; a consistency check of the estimator's algebra, which an independent solve in
the tests guards). Return, per run, per factor: ``t_abs_gt_2_share``, ``volatility_annualized``,
``return_autocorrelation``, ``ljung_box_p_value``, ``cumulative_return``. Return, per
factor and calendar year: ``cumulative_return_year``, the factor's return compounded
over the year, dated the year's last session. From configuration version 4 it is
written only for a year the run holds whole, from its first session (or the model's
first) to its last, so that a dated row never depends on where runs start and stop; a
daily run, a monthly chunk and a run's partial first or last year write none. Before
version 4 it was written for every year the run touched, over the run's own sessions.
Return, per run, model-wide: ``sessions_estimated``, ``r2_mean``,
``adj_r2_mean``, ``condition_number_max``, ``bp_reject_share`` (days with a
Breusch-Pagan p-value below 0.01) and ``index_consistency_max_error`` (stored index
levels against the stored factor returns).

Risk, per run, per factor: ``bias_statistic`` and ``bias_observations``: the standard
deviation of ``f_k(t) / sigma_k(t-1)`` over the run, ``sigma_k`` the covariance
forecast's volatility at the previous close. Risk, per run, model-wide: the same for
two test portfolios held at the previous close, ``bias_statistic_cap_weighted_estu`` and
``bias_statistic_equal_weighted_estu`` (and ``..._observations``), each forecast with
the factor covariance and the specific risk; per date, each portfolio's standardized
return ``bias_z_<portfolio>``; per run, ``bias_missing_weight_max_<portfolio>`` and
``bias_sessions_skipped_<portfolio>``. The portfolios' members are chosen at the
previous close (ESTU names with a cap, industry, exposures and specific risk), never by
whether they have a return at ``t``; an imputed delisting return counts, and a member
with no usable return keeps its weight and adds nothing (ADR 0007, amendment). A
correctly specified forecast gives a statistic near 1; the threshold is
``bias_z * sqrt(2 / T)`` around 1, applied once ``T >= bias_min_observations``.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

import numpy as np

from fu.diagnostics import regression as generic

FloatArray = np.ndarray


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
#: How a rule compares a value with its threshold.
KINDS = ("above", "abs_above", "below", "bias")


@dataclass(frozen=True)
class Rule:
    scope: str
    name: str
    kind: str
    threshold: float
    #: A rule for one factor's rows (``factor_code``) only; it takes precedence over the
    #: rule of the same scope and name for every factor. Left out of the recorded
    #: configuration when ``None``, so a configuration with no such rule hashes as before.
    factor_code: str | None = None

    def breached(self, value: float | None, observations: float | None = None) -> bool:
        if value is None or not math.isfinite(value):
            return False
        if self.kind == "above":
            return value > self.threshold
        if self.kind == "abs_above":
            return abs(value) > self.threshold
        if self.kind == "below":
            return value < self.threshold
        raise ValueError(f"rule kind {self.kind} needs its own evaluation")


#: The default thresholds. Each is an alert, not a model setting (module docstring).
DEFAULT_RULES: tuple[Rule, ...] = (
    Rule("exposure", "estu_count_change", "abs_above", 0.10),
    Rule("exposure", "max_abs_estu_cap_mean", "above", 1e-6),
    Rule("exposure", "max_abs_estu_std_dev", "above", 1e-6),
    Rule("exposure", "max_vif", "above", 10.0),
    # The winsor hit rate is judged per style (``winsor_hit_rate``), not over the
    # model's highest; ``max_winsor_hit_rate`` is still computed. Each threshold is the
    # style's highest day over version 4's full history (7,037 sessions, 1999-01-04 to
    # 2026-12-23) plus 15%, rounded up to a whole percent (ADR 0008, amendment
    # 2026-12-27). The general rule is for a style that is not in the list.
    Rule("exposure", "winsor_hit_rate", "above", 0.10),
    Rule("exposure", "winsor_hit_rate", "above", 0.07, "beta"),
    Rule("exposure", "winsor_hit_rate", "above", 0.04, "dividend_yield"),
    Rule("exposure", "winsor_hit_rate", "above", 0.34, "earnings_yield"),
    Rule("exposure", "winsor_hit_rate", "above", 0.18, "growth"),
    Rule("exposure", "winsor_hit_rate", "above", 0.29, "investment"),
    Rule("exposure", "winsor_hit_rate", "above", 0.23, "leverage"),
    Rule("exposure", "winsor_hit_rate", "above", 0.15, "liquidity"),
    Rule("exposure", "winsor_hit_rate", "above", 0.17, "momentum"),
    Rule("exposure", "winsor_hit_rate", "above", 0.51, "nonlinear_size"),
    Rule("exposure", "winsor_hit_rate", "above", 0.23, "profitability"),
    Rule("exposure", "winsor_hit_rate", "above", 0.29, "residual_volatility"),
    Rule("exposure", "winsor_hit_rate", "above", 0.15, "short_term_reversal"),
    Rule("exposure", "winsor_hit_rate", "above", 0.16, "size"),
    Rule("exposure", "winsor_hit_rate", "above", 0.17, "value"),
    Rule("exposure", "estu_cap_share_carried_back", "above", 0.05),
    Rule("exposure", "imputed_share", "above", 0.50),
    Rule("return", "share_high_cooks", "above", 0.10),
    # One security dominating the day's regression: a real event or a bad price or cap.
    # 22 of the full history's 7,036 sessions are above it (the same amendment).
    Rule("return", "max_cooks_distance", "above", 3.0),
    Rule("return", "constraint_residual", "abs_above", 1e-10),
    Rule("return", "pure_factor_max_error", "above", 1e-8),
    Rule("return", "condition_number_max", "above", 1e6),
    Rule("return", "index_consistency_max_error", "above", 1e-9),
)

#: The names a bias rule applies to.
BIAS_NAMES = (
    "bias_statistic",
    "bias_statistic_cap_weighted_estu",
    "bias_statistic_equal_weighted_estu",
)


@dataclass(frozen=True)
class DiagnosticsConfig:
    """The diagnostics' settings and thresholds, versioned (module docstring)."""

    #: Version 4 changes two run-level computations, not a threshold (ADR 0008,
    #: amendment 2026-12-22): ``winsor_hit_rate_mean`` is the run's mean of the judged
    #: per-date ``winsor_hit_rate``, and ``cumulative_return_year`` is written only for
    #: a calendar year the run holds whole. A configuration recorded before it keeps
    #: the earlier computations, so its artifact reproduces (:meth:`since`). Version 5
    #: changes thresholds only (ADR 0008, amendment 2026-12-27).
    version: str = "5"
    rules: tuple[Rule, ...] = DEFAULT_RULES
    #: A bias statistic is judged only on this many observations or more.
    bias_min_observations: int = 60
    #: The bias band's half-width in standard errors: ``bias_z * sqrt(2 / T)``.
    bias_z: float = 2.0
    ljung_box_lags: int = 5
    #: A Breusch-Pagan p-value below this counts as a rejection in ``bp_reject_share``.
    bp_alpha: float = 0.01
    #: An industry with ESTU members but fewer than this is thin.
    thin_industry_members: int = 20
    #: Sessions in a year, for annualized volatility.
    annualization: int = 252
    #: A test-portfolio session whose members without a usable return weigh more than
    #: this is left out of the portfolio bias statistic (and counted).
    bias_max_missing_weight: float = 0.05

    def rule(self, scope: str, name: str, factor_code: str | None = None) -> Rule | None:
        """The rule for a row: one naming its factor first, else the general one."""
        general = None
        for r in self.rules:
            if r.scope == scope and r.name == name:
                if r.factor_code is None:
                    general = general or r
                elif factor_code is not None and r.factor_code == factor_code:
                    return r
        return general

    def since(self, version: int) -> bool:
        """Whether this configuration is ``version`` or later: what it computes, not
        only what it flags, changed in versions 2 and 4."""
        try:
            return int(self.version) >= version
        except ValueError as exc:
            raise ValueError(
                f"diagnostics configuration version {self.version!r} is not a number"
            ) from exc

    def has_rule(self, scope: str, name: str) -> bool:
        return any(r.scope == scope and r.name == name for r in self.rules)

    def as_dict(self) -> dict[str, Any]:
        doc = asdict(self)
        doc["rules"] = [
            {k: v for k, v in asdict(r).items() if k != "factor_code" or v is not None}
            for r in self.rules
        ]
        return doc

    def sha256(self) -> str:
        text = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def bias_threshold(self, observations: int) -> float | None:
        if observations < self.bias_min_observations or observations < 2:
            return None
        return self.bias_z * math.sqrt(2.0 / observations)

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> DiagnosticsConfig:
        base = cls()
        unknown = set(doc) - set(base.as_dict())
        if unknown:
            raise ValueError(f"unknown diagnostics settings: {', '.join(sorted(unknown))}")
        rules = base.rules
        if "rules" in doc:
            parsed = []
            for r in doc["rules"]:
                if r.get("kind") not in KINDS or r.get("kind") == "bias":
                    raise ValueError(f"rule {r}: kind must be above, abs_above or below")
                unknown_keys = set(r) - {"scope", "name", "kind", "threshold", "factor_code"}
                if unknown_keys:
                    raise ValueError(f"rule {r}: unknown key(s) {', '.join(sorted(unknown_keys))}")
                code = r.get("factor_code")
                parsed.append(
                    Rule(
                        str(r["scope"]),
                        str(r["name"]),
                        str(r["kind"]),
                        float(r["threshold"]),
                        None if code is None else str(code),
                    )
                )
            rules = tuple(parsed)
        scalars = {k: v for k, v in doc.items() if k != "rules"}
        return cls(**{**asdict(base), **scalars, "rules": rules})


DEFAULT_DIAGNOSTICS = DiagnosticsConfig()


def lineage_block(config: DiagnosticsConfig, read_at: str) -> dict[str, Any]:
    """The manifest input recording the diagnostics configuration a run used."""
    return {
        "read": "fu_diagnostics",
        "relations": [f"fu-diagnostics:{config.version}"],
        "sources": [
            {
                "relation": "fu_diagnostics",
                "max_ingestion_run_id": None,
                "latest_loaded_at": None,
                "sha256": config.sha256(),
                "configuration": config.as_dict(),
            }
        ],
        "read_at": read_at,
        "fafnir_version": "none",
        "args": {"version": config.version},
    }


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------
@dataclass
class DiagnosticRow:
    date: date | None
    scope: str
    name: str
    factor_code: str | None
    value: float | None
    threshold: float | None = None
    breached: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "scope": self.scope,
            "name": self.name,
            "factor_code": self.factor_code,
            "value": self.value,
            "threshold": self.threshold,
            "breached": self.breached,
        }


def _num(value: float | None) -> float | None:
    if value is None:
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def judge(row: DiagnosticRow, config: DiagnosticsConfig, observations: int | None = None) -> None:
    """Set the row's threshold and breach under ``config`` (in place)."""
    if row.name in BIAS_NAMES:
        thr = config.bias_threshold(observations or 0)
        row.threshold = thr  # breached when abs(value - 1) > threshold
        row.breached = bool(
            thr is not None and row.value is not None and abs(row.value - 1.0) > thr
        )
        return
    rule = config.rule(row.scope, row.name, row.factor_code)
    if rule is None:
        row.threshold, row.breached = None, False
        return
    row.threshold = rule.threshold
    row.breached = rule.breached(row.value)


def rejudge(rows: list[dict[str, Any]], config: DiagnosticsConfig) -> list[dict[str, Any]]:
    """Rows read back from an artifact, judged again under ``config``."""
    obs = {
        (r["name"].removesuffix("_observations"), r["factor_code"]): r["value"]
        for r in rows
        if r["name"].endswith("_observations") and r["value"] is not None
    }
    bias_obs = {
        (r["name"], r["factor_code"]): obs.get(
            ("bias" if r["name"] == "bias_statistic" else r["name"], r["factor_code"])
        )
        for r in rows
        if r["name"] in BIAS_NAMES
    }
    out = []
    for r in rows:
        row = DiagnosticRow(
            r["date"], r["scope"], r["name"], r["factor_code"], r["value"], None, False
        )
        judge(row, config, int(bias_obs.get((r["name"], r["factor_code"])) or 0))
        out.append(row.as_dict())
    return out


# ---------------------------------------------------------------------------
# The collector a run feeds
# ---------------------------------------------------------------------------
def _cap_weighted_mean(x: FloatArray, cap: FloatArray) -> float:
    return float(np.dot(cap, x) / cap.sum()) if cap.sum() > 0 else float("nan")


def _moments(x: FloatArray) -> tuple[float, float, float]:
    """Equal-weighted standard deviation, skew and excess kurtosis."""
    if len(x) < 3:
        return float("nan"), float("nan"), float("nan")
    d = x - x.mean()
    sd = float(np.sqrt(np.mean(d * d)))
    if sd == 0:
        return 0.0, float("nan"), float("nan")
    z = d / sd
    return sd, float(np.mean(z**3)), float(np.mean(z**4) - 3.0)


@dataclass
class _Mean:
    total: float = 0.0
    count: int = 0

    def add(self, value: float) -> None:
        if math.isfinite(value):
            self.total += value
            self.count += 1

    def value(self) -> float | None:
        return self.total / self.count if self.count else None


@dataclass
class _Bias:
    zs: list[float] = field(default_factory=list)
    missing_weight_max: float = 0.0  # the largest member weight with no usable return
    sessions_skipped: int = 0  # sessions left out: too much weight with no return

    def add(self, z: float) -> None:
        if math.isfinite(z):
            self.zs.append(z)

    def statistic(self) -> float | None:
        if len(self.zs) < 2:
            return None
        return float(np.std(np.asarray(self.zs), ddof=1))


@dataclass
class RunDiagnostics:
    """Accumulates one run's diagnostics; :meth:`rows` returns them judged."""

    config: DiagnosticsConfig
    codes: tuple[str, ...]  # the model's factor list, in position order
    style_codes: tuple[str, ...]
    industry_codes: tuple[str, ...]  # position order of the model industries
    style_descriptors: dict[str, tuple[str, ...]]
    #: The calendar years the run holds every session of (``fu.run._whole_years``);
    #: from version 4, the only years ``cumulative_return_year`` is written for.
    whole_years: tuple[int, ...] = ()
    _rows: list[DiagnosticRow] = field(default_factory=list)
    _prev_estu_count: int | None = None
    _prev_exposures: dict[int, FloatArray] | None = None
    _style_mean: dict[str, dict[str, _Mean]] = field(default_factory=dict)
    _bp_days: int = 0
    _bp_rejects: int = 0
    _factor_bias: dict[str, _Bias] = field(default_factory=dict)
    _portfolio_bias: dict[str, _Bias] = field(default_factory=dict)

    def __post_init__(self) -> None:
        names = (
            "estu_skew_mean",
            "estu_kurtosis_mean",
            "exposure_autocorrelation_mean",
            "exposure_turnover_mean",
            "vif_mean",
            "max_abs_correlation_mean",
            "winsor_hit_rate_mean",
        )
        self._style_mean = {n: {s: _Mean() for s in self.style_codes} for n in names}
        self._factor_bias = {c: _Bias() for c in self.codes}
        self._portfolio_bias = {"cap_weighted_estu": _Bias(), "equal_weighted_estu": _Bias()}

    def _add(
        self, day: date | None, scope: str, name: str, value: float | None, code: str | None = None
    ) -> None:
        self._rows.append(DiagnosticRow(day, scope, name, code, _num(value)))

    # -- exposures, at each close --------------------------------------------------
    def seed(
        self, ids: np.ndarray, exposures: FloatArray, in_estu: np.ndarray, cap: FloatArray
    ) -> None:
        """The previous close's cross-section, for a run that starts from stored state.

        The per-date statistics that compare a session with the one before it (the ESTU
        count's change, exposure persistence) then agree with a single longer run.
        """
        estu = in_estu & np.isfinite(cap) & (cap > 0)
        self._prev_estu_count = int(estu.sum()) or None
        self._prev_exposures = {int(i): exposures[k] for k, i in enumerate(ids) if estu[k]}

    def cross_section(
        self,
        day: date,
        ids: np.ndarray,
        exposures: FloatArray,
        industry: np.ndarray,
        in_estu: np.ndarray,
        cap: FloatArray,
        imputed_mask: np.ndarray,
        carried_back: np.ndarray,
        estimated: np.ndarray,
        winsor_hits: dict[str, int],
    ) -> None:
        estu = in_estu & np.isfinite(cap) & (cap > 0)
        n_estu = int(estu.sum())
        self._add(day, "exposure", "covered_count", float(len(ids)))
        self._add(day, "exposure", "estu_count", float(n_estu))
        if self._prev_estu_count:
            change = n_estu / self._prev_estu_count - 1.0
            self._add(day, "exposure", "estu_count_change", change)
        self._prev_estu_count = n_estu or None

        cap_e = cap[estu]
        if n_estu:
            total_cap = cap_e.sum()
            self._add(
                day,
                "exposure",
                "estu_cap_share_carried_back",
                float(cap_e[carried_back[estu]].sum() / total_cap),
            )
            self._add(
                day,
                "exposure",
                "estu_cap_share_estimated",
                float(cap_e[estimated[estu]].sum() / total_cap),
            )
        counts = np.bincount(industry[estu & (industry >= 0)], minlength=len(self.industry_codes))
        thin = int(np.sum((counts > 0) & (counts < self.config.thin_industry_members)))
        self._add(day, "exposure", "thin_industries", float(thin))

        max_mean, max_sd = 0.0, 0.0
        have_moments = False
        for j, style in enumerate(self.style_codes):
            x = exposures[:, j]
            ok = estu & np.isfinite(x)
            bit = (np.right_shift(imputed_mask, j) & 1).astype(bool)
            if ok.any():
                self._add(day, "exposure", "imputed_share", float(np.mean(bit[ok])), style)
                have_moments = True
                mean = _cap_weighted_mean(x[ok], cap[ok])
                sd, skew, kurt = _moments(x[ok])
                max_mean = max(max_mean, abs(mean))
                max_sd = max(max_sd, abs(sd - 1.0))
                self._style_mean["estu_skew_mean"][style].add(skew)
                self._style_mean["estu_kurtosis_mean"][style].add(kurt)
            if not self.config.since(4):
                # Before version 4 the run-level row averaged the style's descriptors,
                # while the judged per-date row takes the highest (the audit before
                # M9, R2-4). Kept so that an artifact recorded under it reproduces.
                descriptors = self.style_descriptors.get(style, ())
                hits = [winsor_hits[d] for d in descriptors if d in winsor_hits]
                if hits and len(ids):
                    self._style_mean["winsor_hit_rate_mean"][style].add(
                        sum(hits) / (len(hits) * len(ids))
                    )
        if have_moments:
            self._add(day, "exposure", "max_abs_estu_cap_mean", max_mean)
            self._add(day, "exposure", "max_abs_estu_std_dev", max_sd)
        per_style: dict[str, float] = {}
        for style in self.style_codes:
            clipped = [
                winsor_hits[d] for d in self.style_descriptors.get(style, ()) if d in winsor_hits
            ]
            if clipped and len(ids):
                per_style[style] = max(clipped) / len(ids)
                if self.config.since(4):
                    # The run's mean of the row the thresholds judge (ADR 0008,
                    # amendments 2026-12-21 and 2026-12-22).
                    self._style_mean["winsor_hit_rate_mean"][style].add(per_style[style])
        if per_style:
            self._add(day, "exposure", "max_winsor_hit_rate", max(per_style.values()))
            # Per style only where the configuration judges it, so an artifact written
            # before these rows existed reproduces with its recorded configuration.
            if self.config.has_rule("exposure", "winsor_hit_rate"):
                for style, rate in per_style.items():
                    self._add(day, "exposure", "winsor_hit_rate", rate, style)

        # Collinearity among the styles on the ESTU (weights the square root of cap).
        full = estu & np.all(np.isfinite(exposures), axis=1)
        varying = (
            [j for j in range(len(self.style_codes)) if np.ptp(exposures[full, j]) > 0]
            if full.sum()
            else []
        )
        if full.sum() > len(varying) + 2 and len(varying) >= 2:
            xs = exposures[np.ix_(full, varying)]
            vif = generic.variance_inflation_factors(xs, np.sqrt(cap[full]))
            finite = vif[np.isfinite(vif)]
            self._add(day, "exposure", "max_vif", float(finite.max()) if finite.size else None)
            corr = np.corrcoef(xs, rowvar=False)
            np.fill_diagonal(corr, 0.0)
            for i, j in enumerate(varying):
                style = self.style_codes[j]
                self._style_mean["vif_mean"][style].add(float(vif[i]))
                self._style_mean["max_abs_correlation_mean"][style].add(
                    float(np.max(np.abs(corr[i])))
                )

        # Persistence: each style against the previous session, on names in both.
        current = {int(i): exposures[k] for k, i in enumerate(ids) if estu[k]}
        if self._prev_exposures is not None:
            common = sorted(set(current) & set(self._prev_exposures))
            if len(common) >= 3:
                a = np.array([self._prev_exposures[i] for i in common])
                b = np.array([current[i] for i in common])
                for j, style in enumerate(self.style_codes):
                    ok = np.isfinite(a[:, j]) & np.isfinite(b[:, j])
                    if ok.sum() >= 3 and np.ptp(a[ok, j]) > 0 and np.ptp(b[ok, j]) > 0:
                        self._style_mean["exposure_autocorrelation_mean"][style].add(
                            float(np.corrcoef(a[ok, j], b[ok, j])[0, 1])
                        )
                        self._style_mean["exposure_turnover_mean"][style].add(
                            float(np.mean(np.abs(b[ok, j] - a[ok, j])))
                        )
        self._prev_exposures = current

    # -- the regression, each session ----------------------------------------------
    def regression(self, day: date, t_stat: FloatArray, design: Any) -> None:
        t = t_stat[np.isfinite(t_stat)]
        if t.size:
            self._add(day, "return", "share_abs_t_gt_2", float(np.mean(np.abs(t) > 2.0)))
        if design is None:
            return
        a = design.x @ design.restrict  # full column rank; its first column is the constant
        bp = generic.breusch_pagan(design.resid, a[:, 1:], design.weight)
        self._add(day, "return", "bp_p_value", bp.p_value)
        if math.isfinite(bp.p_value):
            self._bp_days += 1
            self._bp_rejects += int(bp.p_value < self.config.bp_alpha)
        infl = generic.influence(a, design.resid, design.weight)
        cooks = infl.cooks_distance[np.isfinite(infl.cooks_distance)]
        if cooks.size:
            n = len(design.resid)
            self._add(day, "return", "max_cooks_distance", float(cooks.max()))
            self._add(day, "return", "share_high_cooks", float(np.mean(cooks > 4.0 / n)))
        m = design.n_industries
        industry_f = design.factor_return[1 : 1 + m]
        # The constraint checked with shares derived here, not the estimator's: the
        # regression weight is the square root of cap, so the industries' cap shares are
        # their dummies' weighted sums of the squared weights. A weight that is not the
        # square root of cap, or shares from other rows, shows as a residual.
        w2 = np.asarray(design.weight, float) ** 2
        shares = design.x[:, 1 : 1 + m].T @ w2 / w2.sum()
        self._add(day, "return", "constraint_residual", float(np.dot(shares, industry_f)))
        # A consistency check of the estimator's own algebra (it holds for any weights);
        # the independent guard is the KKT test in tests/test_audit_fixes.py.
        error = design.omega @ a - design.restrict
        self._add(day, "return", "pure_factor_max_error", float(np.max(np.abs(error))))

    # -- risk: forecasts at the previous close against today's returns ---------------
    def factor_bias(self, factor_return: FloatArray, covariance: FloatArray | None) -> None:
        if covariance is None:
            return
        vol = np.sqrt(np.clip(np.diag(covariance), 0.0, None))
        for k, code in enumerate(self.codes):
            if np.isfinite(factor_return[k]) and vol[k] > 0:
                self._factor_bias[code].add(float(factor_return[k] / vol[k]))

    def portfolio_bias(
        self,
        day: date,
        exposures: FloatArray,
        industry: np.ndarray,
        in_estu: np.ndarray,
        cap: FloatArray,
        specific_vol: FloatArray,
        returns: FloatArray,
        usable_return: np.ndarray,
        covariance: FloatArray | None,
    ) -> None:
        """The two test portfolios, held at the previous close (module docstring).

        Members are chosen from what was known at the previous close only: the ESTU
        names with a cap, an industry, exposures and a specific risk forecast; never by
        whether they had a return at ``t`` (ADR 0007, amendment 2026-12-04, the owner's
        decision on the audit's minor finding 2). An imputed delisting return counts. A
        member with no usable return keeps its weight and adds nothing to the realized
        return; that weight is recorded, and a session where it exceeds
        ``bias_max_missing_weight`` is left out of the statistic and counted.
        """
        if covariance is None:
            return
        names = (
            in_estu
            & np.isfinite(cap)
            & (cap > 0)
            & (industry >= 0)
            & np.all(np.isfinite(exposures), axis=1)
            & np.isfinite(specific_vol)
        )
        if names.sum() < 2:
            return
        n_ind = len(self.industry_codes)
        k = len(self.codes)
        x = np.zeros((int(names.sum()), k))
        x[:, 0] = 1.0
        ind = industry[names]
        x[np.arange(len(ind)), 1 + ind] = 1.0
        x[:, 1 + n_ind :] = exposures[names]
        for label, raw in (
            ("cap_weighted_estu", cap[names]),
            ("equal_weighted_estu", np.ones(int(names.sum()))),
        ):
            h = raw / raw.sum()
            xp = x.T @ h
            var = float(xp @ covariance @ xp + np.sum(h**2 * specific_vol[names] ** 2))
            have = usable_return[names] & np.isfinite(returns[names])
            missing = float(h[~have].sum())
            bias = self._portfolio_bias[label]
            bias.missing_weight_max = max(bias.missing_weight_max, missing)
            if missing > self.config.bias_max_missing_weight:
                bias.sessions_skipped += 1
                continue
            realized = float(np.dot(h[have], returns[names][have]))
            if var > 0:
                z = realized / math.sqrt(var)
                bias.add(z)
                self._add(day, "risk", f"bias_z_{label}", z)

    # -- the end of the run ---------------------------------------------------------
    def rows(
        self,
        factor_returns: dict[str, list[Any]],
        regression_stats: dict[str, list[Any]],
        index_levels: dict[str, list[Any]],
    ) -> list[dict[str, Any]]:
        """Every row, run-level statistics included, judged under the configuration.

        The run-level statistics are computed from the tables as the run writes them
        (their columns as lists), so what they describe is what was stored.
        """
        for name, per_style in self._style_mean.items():
            for style, mean in per_style.items():
                self._add(None, "exposure", name, mean.value(), style)

        self._return_rows(factor_returns, regression_stats, index_levels)

        observations: dict[tuple[str, str | None], int] = {}
        for code, bias in self._factor_bias.items():
            n = len(bias.zs)
            if n:
                self._add(None, "risk", "bias_statistic", bias.statistic(), code)
                self._add(None, "risk", "bias_observations", float(n), code)
                observations[("bias_statistic", code)] = n
        for label, bias in self._portfolio_bias.items():
            n = len(bias.zs)
            if n:
                name = f"bias_statistic_{label}"
                self._add(None, "risk", name, bias.statistic())
                self._add(None, "risk", f"{name}_observations", float(n))
                observations[(name, None)] = n
            if n or bias.sessions_skipped:
                self._add(None, "risk", f"bias_missing_weight_max_{label}", bias.missing_weight_max)
                self._add(
                    None,
                    "risk",
                    f"bias_sessions_skipped_{label}",
                    float(bias.sessions_skipped),
                )

        for row in self._rows:
            judge(row, self.config, observations.get((row.name, row.factor_code)))
        return [r.as_dict() for r in self._rows]

    def _return_rows(
        self,
        factor_returns: dict[str, list[Any]],
        regression_stats: dict[str, list[Any]],
        index_levels: dict[str, list[Any]],
    ) -> None:
        by_code: dict[str, list[tuple[date, float, float]]] = {c: [] for c in self.codes}
        for code, day, f, t in zip(
            factor_returns["factor_code"],
            factor_returns["date"],
            factor_returns["factor_return"],
            factor_returns["t_stat"],
            strict=True,
        ):
            by_code.setdefault(code, []).append((day, float(f), float(t)))
        for code in self.codes:
            series = sorted(by_code.get(code, []))
            if not series:
                continue
            f = np.array([s[1] for s in series])
            t = np.array([s[2] for s in series])
            tt = t[np.isfinite(t)]
            self._add(
                None,
                "return",
                "t_abs_gt_2_share",
                float(np.mean(np.abs(tt) > 2.0)) if tt.size else None,
                code,
            )
            vol = (
                float(np.std(f, ddof=1)) * math.sqrt(self.config.annualization)
                if len(f) > 1
                else None
            )
            self._add(None, "return", "volatility_annualized", vol, code)
            self._add(None, "return", "return_autocorrelation", generic.autocorrelation(f), code)
            lb = generic.ljung_box(f, self.config.ljung_box_lags)
            self._add(None, "return", "ljung_box_p_value", lb.p_value, code)
            self._add(None, "return", "cumulative_return", float(np.prod(1.0 + f) - 1.0), code)
            years: dict[int, list[tuple[date, float]]] = {}
            for day, value, _ in series:
                years.setdefault(day.year, []).append((day, value))
            whole_only = self.config.since(4)
            for year, items in years.items():
                if whole_only and year not in self.whole_years:
                    # A year the run holds only part of: its sessions' compounded
                    # return is not the year's, and would change with where runs
                    # start and stop (the audit before M9, R2-3).
                    continue
                last = max(d for d, _ in items)
                cum = float(np.prod([1.0 + v for _, v in items]) - 1.0)
                self._add(last, "return", "cumulative_return_year", cum, code)

        n_days = len(regression_stats["date"])
        self._add(None, "return", "sessions_estimated", float(n_days))
        if n_days:
            r2 = np.array(regression_stats["r2"], dtype=float)
            adj = np.array(regression_stats["adj_r2"], dtype=float)
            cond = np.array(regression_stats["condition_number"], dtype=float)
            self._add(None, "return", "r2_mean", float(np.nanmean(r2)))
            self._add(None, "return", "adj_r2_mean", float(np.nanmean(adj)))
            self._add(None, "return", "condition_number_max", float(np.nanmax(cond)))
        if self._bp_days:
            self._add(None, "return", "bp_reject_share", self._bp_rejects / self._bp_days)

        # Stored index levels against the stored factor returns.
        stored = {
            (c, d): float(f)
            for c, d, f in zip(
                factor_returns["factor_code"],
                factor_returns["date"],
                factor_returns["factor_return"],
                strict=True,
            )
        }
        levels: dict[str, list[tuple[date, float]]] = {}
        for c, d, level in zip(
            index_levels["factor_code"], index_levels["date"], index_levels["level"], strict=True
        ):
            levels.setdefault(c, []).append((d, float(level)))
        worst = 0.0
        compared = 0
        for c, level_series in levels.items():
            level_series.sort()
            for (_, before), (day, after) in zip(level_series, level_series[1:], strict=False):
                f = stored.get((c, day))
                implied = after / before - 1.0 if before else float("nan")
                if f is None:
                    # No return that day: the level must not move.
                    err = abs(after - before) / abs(before) if before else float("nan")
                else:
                    err = abs(implied - f)
                if math.isfinite(err):
                    worst = max(worst, err)
                    compared += 1
        if compared:
            self._add(None, "return", "index_consistency_max_error", worst)


# ---------------------------------------------------------------------------
# Reading an artifact's diagnostics back: breaches and a report
# ---------------------------------------------------------------------------
def breaches(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The breached rows, as JSON-ready dictionaries, in a stable order."""
    out = [
        {
            "date": None if r["date"] is None else str(r["date"]),
            "scope": r["scope"],
            "name": r["name"],
            "factor_code": r["factor_code"],
            "value": r["value"],
            "threshold": r["threshold"],
        }
        for r in rows
        if r["breached"]
    ]
    return sorted(
        out, key=lambda b: (b["scope"], b["name"], b["factor_code"] or "", b["date"] or "")
    )


def report_markdown(
    manifest: dict[str, Any], rows: list[dict[str, Any]], config: DiagnosticsConfig
) -> str:
    """A report for people: the run, its breaches, and the run-level statistics."""
    model = manifest.get("model") or {}
    found = breaches(rows)
    lines = [
        f"# Diagnostics: run {manifest['run_id']}",
        "",
        f"- Model: {model.get('name')} version {model.get('version')} "
        f"(configuration {str(model.get('config_hash'))[:12]})",
        f"- Sessions: {manifest['date_from']} to {manifest['date_to']}",
        f"- Diagnostics configuration: version {config.version} ({config.sha256()[:12]})",
        f"- Breaches: {len(found)}",
        "",
    ]
    if found:
        lines += ["## Breaches", "", "| Date | Scope | Name | Factor | Value | Threshold |"]
        lines += ["|---|---|---|---|---|---|"]
        for b in found[:200]:
            lines.append(
                f"| {b['date'] or 'run'} | {b['scope']} | {b['name']} | {b['factor_code'] or ''} "
                f"| {_fmt(b['value'])} | {_fmt(b['threshold'])} |"
            )
        if len(found) > 200:
            lines.append(f"| … | | {len(found) - 200} more | | | |")
        lines.append("")
    run_rows = [r for r in rows if r["date"] is None]
    for scope in ("exposure", "return", "risk"):
        scoped = sorted(
            (r for r in run_rows if r["scope"] == scope),
            key=lambda r: (r["name"], r["factor_code"] or ""),
        )
        if not scoped:
            continue
        lines += [
            f"## Run-level {scope} statistics",
            "",
            "| Name | Factor | Value |",
            "|---|---|---|",
        ]
        lines += [
            f"| {r['name']} | {r['factor_code'] or ''} | {_fmt(r['value'])} |" for r in scoped
        ]
        lines.append("")
    return "\n".join(lines)


def _fmt(value: float | None) -> str:
    if value is None:
        return "–"
    return f"{value:.6g}"
