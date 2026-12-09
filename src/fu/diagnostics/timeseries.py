"""Generic time-series diagnostics (ADR 0011, decisions 1 to 4).

Arrays in, statistics out. Like ``fu.diagnostics.regression``, this module imports
nothing else from fu, so it can be lifted out as its own package when a second consumer
exists; a test holds it to that. It is written on numpy and scipy only. Every table it
reads (MacKinnon's response surfaces, the KPSS critical values) is held here, with
its source cited beside it.

What every function promises
----------------------------
- **It refuses rather than guesses.** A NaN or infinite value, a sample too short for
  the lags asked, a constant or collinear regressor, a lag rule or table entry that does
  not exist: each raises :class:`TimeSeriesInputError` (a ``ValueError``) saying which
  assumption the input breaks. Nothing returns a number on broken assumptions, and
  nothing drops or fills an observation silently.
- **It says what it computed.** Every result is a frozen dataclass naming its statistic,
  its p-value or critical value, the reference distribution (and, for a value read from
  a table, the table's source), the number of observations used and the lags,
  bandwidth or horizon. A p-value that a table can only bound says so
  (``p_value_bound``).
- **Nothing is defaulted that changes a number.** Lags, trend terms, horizons, trimming,
  significance levels, seeds and block lengths are keyword arguments the caller states.
  A lag rule is used only when named, and the result records the rule.
- **It is deterministic.** No function touches a global random state. The one that
  resamples (:func:`romano_wolf`) takes an explicit seed and block length, and draws
  from ``numpy.random.default_rng(seed)``; the same arrays and arguments give the same
  result, bit for bit, on the same library versions.

Alignment
---------
Predictive functions take a dependent series and a predictor of the same length,
already aligned by the caller: ``y[t]`` is the value realized *after* ``x[t]`` is known
(for a return, the return over the period that starts when ``x[t]`` is observed). A
forecast ``f[t]`` is the forecast of ``y[t]`` made with data usable before ``y[t]``.

Catalogue
---------
Inference: :func:`ols_newey_west`, :func:`ols_hodrick`, :func:`newey_west_lags`.
Stationarity: :func:`adf`, :func:`kpss`. Persistence: :func:`ar1`, :func:`stambaugh`.
Causality: :func:`granger`. Forecast evaluation: :func:`campbell_thompson`,
:func:`clark_west`, :func:`diebold_mariano`. Cycles: :func:`concordance`. Multiple
testing: :func:`benjamini_hochberg`, :func:`romano_wolf` (with
:func:`stationary_bootstrap_indices` and :func:`column_means`). Structural
breaks follow (EI-7.3, issue #14).

Variance inflation and the condition number are not repeated here: they stay in
``fu.diagnostics.regression`` and the macro layer calls them there (ADR 0011,
decision 1). This module only refuses a design that is exactly rank deficient.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import numpy as np
from scipy import stats

FloatArray = np.ndarray

Trend = Literal["n", "c", "ct"]
Alternative = Literal["two-sided", "greater"]


class TimeSeriesInputError(ValueError):
    """The input visibly breaks an assumption of the procedure asked for."""


# --------------------------------------------------------------------------------------
# Validation helpers


def _frozen(a: FloatArray) -> FloatArray:
    out = np.array(a, copy=True)
    out.setflags(write=False)
    return out


def _series(a: object, name: str) -> FloatArray:
    y = np.asarray(a, dtype=float)
    if y.ndim != 1:
        raise TimeSeriesInputError(f"{name} must be one-dimensional, not of shape {y.shape}")
    if not np.all(np.isfinite(y)):
        raise TimeSeriesInputError(
            f"{name} holds NaN or infinite values; nothing here drops or fills an observation"
        )
    return y


def _regressors(x: object, n: int, name: str) -> FloatArray:
    """``x`` as an ``(n, k)`` array, ``k`` possibly zero (``x`` None)."""
    if x is None:
        return np.empty((n, 0))
    a = np.asarray(x, dtype=float)
    if a.ndim == 1:
        a = a[:, None]
    if a.ndim != 2 or a.shape[0] != n:
        raise TimeSeriesInputError(f"{name} must have {n} rows, one per observation")
    if not np.all(np.isfinite(a)):
        raise TimeSeriesInputError(f"{name} holds NaN or infinite values")
    return a


def _check_varying(x: FloatArray, name: str) -> None:
    for j in range(x.shape[1]):
        if np.ptp(x[:, j]) == 0:
            raise TimeSeriesInputError(
                f"column {j} of {name} is constant over the sample; a constant is already "
                "in the regression, so its coefficient is not identified"
            )


def _check_full_rank(design: FloatArray, what: str) -> None:
    rank = int(np.linalg.matrix_rank(design))
    if rank < design.shape[1]:
        raise TimeSeriesInputError(
            f"{what} is rank deficient (rank {rank} of {design.shape[1]} columns): a "
            "regressor is constant or collinear with the others"
        )


def _with_constant(x: FloatArray) -> FloatArray:
    return np.column_stack([np.ones(len(x)), x])


def _int_arg(value: object, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int | np.integer):
        raise TimeSeriesInputError(f"{name} must be an integer, not {value!r}")
    if int(value) < minimum:
        raise TimeSeriesInputError(f"{name} must be at least {minimum}, not {value}")
    return int(value)


def _ols_fit(y: FloatArray, design: FloatArray) -> tuple[FloatArray, FloatArray, FloatArray]:
    """Coefficients, residuals and ``(X'X)^-1`` of an OLS fit, by QR of the design."""
    q, r = np.linalg.qr(design)
    beta = np.linalg.solve(r, q.T @ y)
    r_inv = np.linalg.solve(r, np.eye(r.shape[0]))
    xtx_inv = r_inv @ r_inv.T
    return beta, y - design @ beta, xtx_inv


def _ssr(y: FloatArray, design: FloatArray) -> float:
    _, resid, _ = _ols_fit(y, design)
    return float(resid @ resid)


# --------------------------------------------------------------------------------------
# Inference: OLS with Newey-West and Hodrick standard errors


@dataclass(frozen=True)
class OLSResult:
    """An OLS regression with heteroskedasticity- and autocorrelation-robust inference.

    ``coefficients[0]`` is the constant; the rest follow the columns of ``x``. Each
    coefficient's ``t_stats`` and two-sided ``p_values`` test it against zero under
    ``distribution``. ``lags`` is the Newey-West truncation lag (for Hodrick's errors,
    ``horizon - 1``, the overlap of the summed returns); ``lag_rule`` says how it was
    chosen. ``n_obs`` is the number of observations in the regression.
    """

    coefficients: FloatArray
    std_errors: FloatArray
    t_stats: FloatArray
    p_values: FloatArray
    covariance: FloatArray
    r_squared: float
    n_obs: int
    n_regressors: int
    lags: int
    lag_rule: str
    horizon: int
    se_method: str
    distribution: str


def newey_west_lags(n_obs: int) -> int:
    """Newey and West's (1994) rule of thumb for the Bartlett kernel's lag.

    ``floor(4 (n / 100)^(2/9))``: the starting bandwidth of their plug-in procedure, and
    the lag most software uses when none is stated.
    """
    n = _int_arg(n_obs, "n_obs", 1)
    return int(math.floor(4.0 * (n / 100.0) ** (2.0 / 9.0)))


def _bartlett_meat(scores: FloatArray, lags: int) -> FloatArray:
    """``sum_t s_t s_t' + sum_l (1 - l/(L+1)) sum_t (s_t s_{t-l}' + s_{t-l} s_t')``."""
    meat = scores.T @ scores
    for lag in range(1, lags + 1):
        gamma = scores[lag:].T @ scores[:-lag]
        meat += (1.0 - lag / (lags + 1.0)) * (gamma + gamma.T)
    return np.asarray(meat)


def _resolve_nw_lags(lags: int | str, n: int) -> tuple[int, str]:
    if isinstance(lags, str):
        if lags != "nw1994":
            raise TimeSeriesInputError(
                f"lag rule {lags!r} is not known; state an integer or 'nw1994' "
                "(floor(4 (n/100)^(2/9)), Newey and West 1994)"
            )
        return newey_west_lags(n), "nw1994: floor(4 (n/100)^(2/9))"
    return _int_arg(lags, "lags", 0), "stated"


def ols_newey_west(y: object, x: object | None, *, lags: int | str) -> OLSResult:
    """OLS of ``y`` on a constant and ``x``, with Newey-West (1987) standard errors.

    The covariance is ``n/(n-k) (X'X)^-1 S (X'X)^-1`` with ``S`` the Bartlett-weighted
    sum of the scores' autocovariances up to ``lags`` (weights ``1 - l/(L+1)``), and
    the t-statistics are referred to Student's t with ``n - k`` degrees of freedom:
    both as Stata's ``newey`` does, and conservative in small samples. ``lags`` is an
    integer or ``"nw1994"`` (:func:`newey_west_lags`); ``lags=0`` gives White's
    heteroskedasticity-consistent errors with the same ``n/(n-k)`` factor. ``x`` holds
    no constant (one is added); ``x=None`` regresses on the constant alone (a mean
    with a HAC standard error).

    Raises if a regressor is constant or the design rank deficient, or if
    ``n - k`` is not larger than ``lags`` and at least 2.
    """
    yv = _series(y, "y")
    n = len(yv)
    xv = _regressors(x, n, "x")
    _check_varying(xv, "x")
    design = _with_constant(xv)
    k = design.shape[1]
    nlags, rule = _resolve_nw_lags(lags, n)
    if n - k < 2 or n - k <= nlags:
        raise TimeSeriesInputError(
            f"{n} observations are too few for {k} coefficients and {nlags} lags: "
            "n - k must be at least 2 and larger than the lags"
        )
    _check_full_rank(design, "the design (a constant and x)")
    beta, resid, xtx_inv = _ols_fit(yv, design)
    if np.linalg.norm(resid) <= 1e-12 * np.linalg.norm(yv):
        raise TimeSeriesInputError(
            "y is fitted exactly (to rounding); its standard errors are undefined"
        )
    meat = _bartlett_meat(design * resid[:, None], nlags)
    cov = (n / (n - k)) * (xtx_inv @ meat @ xtx_inv)
    se = np.sqrt(np.diag(cov))
    t = beta / se
    dof = n - k
    p = 2.0 * stats.t.sf(np.abs(t), dof)
    tss = float(np.sum((yv - yv.mean()) ** 2))
    r2 = 1.0 - float(resid @ resid) / tss if tss > 0 else 0.0
    return OLSResult(
        coefficients=_frozen(beta),
        std_errors=_frozen(se),
        t_stats=_frozen(t),
        p_values=_frozen(p),
        covariance=_frozen(cov),
        r_squared=r2,
        n_obs=n,
        n_regressors=k,
        lags=nlags,
        lag_rule=rule,
        horizon=1,
        se_method="Newey-West (1987), Bartlett kernel, n/(n-k) small-sample factor",
        distribution=f"Student t({dof}), two-sided",
    )


def ols_hodrick(returns: object, x: object, *, horizon: int) -> OLSResult:
    """A long-horizon predictive regression with Hodrick's (1992) 1B standard errors.

    ``returns[t]`` is the one-period return realized after ``x[t]`` is known. The
    dependent variable is the ``h``-period sum ``y_t = r[t] + ... + r[t+h-1]`` for
    ``t = 0 .. T-h``, regressed by OLS on a constant and ``x[t]``; consecutive
    ``y_t`` overlap by ``h - 1`` periods.

    Hodrick's 1B covariance, computed under the null of no predictability, sums the
    regressors instead of the overlapping errors:
    ``V = (X'X)^-1 (sum_t w_t w_t') (X'X)^-1`` with
    ``w_t = e[t] (X_t + X_{t-1} + ... + X_{t-h+1})`` for ``t = h-1 .. T-1``,
    ``X_t = (1, x[t])`` and ``e[t] = r[t] - mean(r)``, the one-period residual under
    the null. It is asymptotically normal, and the t-statistics are referred to the
    standard normal. With ``h = 1`` it is White's covariance with the null's
    residuals.

    Raises unless ``T - h + 1`` (the regression's observations) exceeds the
    coefficients by at least 2.
    """
    rv = _series(returns, "returns")
    n_all = len(rv)
    xv = _regressors(x, n_all, "x")
    if xv.shape[1] == 0:
        raise TimeSeriesInputError("a predictive regression needs at least one predictor")
    _check_varying(xv, "x")
    h = _int_arg(horizon, "horizon", 1)
    if np.ptp(rv) == 0:
        raise TimeSeriesInputError("the returns are constant; the regression is undefined")
    n = n_all - h + 1
    design_all = _with_constant(xv)
    k = design_all.shape[1]
    if n - k < 2:
        raise TimeSeriesInputError(
            f"{n_all} periods leave {n} overlapping {h}-period observations, too few for "
            f"{k} coefficients"
        )
    design = design_all[:n]
    _check_full_rank(design, "the design (a constant and x)")
    csum = np.concatenate([[0.0], np.cumsum(rv)])
    yh = csum[h : h + n] - csum[:n]
    beta, resid, xtx_inv = _ols_fit(yh, design)
    e = rv - rv.mean()
    dcum = np.vstack([np.zeros((1, k)), np.cumsum(design_all, axis=0)])
    t_idx = np.arange(h - 1, n_all)
    summed = dcum[t_idx + 1] - dcum[t_idx + 1 - h]
    w = summed * e[t_idx, None]
    cov = xtx_inv @ (w.T @ w) @ xtx_inv
    se = np.sqrt(np.diag(cov))
    t = beta / se
    p = 2.0 * stats.norm.sf(np.abs(t))
    tss = float(np.sum((yh - yh.mean()) ** 2))
    r2 = 1.0 - float(resid @ resid) / tss if tss > 0 else 0.0
    return OLSResult(
        coefficients=_frozen(beta),
        std_errors=_frozen(se),
        t_stats=_frozen(t),
        p_values=_frozen(p),
        covariance=_frozen(cov),
        r_squared=r2,
        n_obs=n,
        n_regressors=k,
        lags=h - 1,
        lag_rule="horizon - 1 (overlap of the summed returns)",
        horizon=h,
        se_method="Hodrick (1992) 1B, under the null of no predictability",
        distribution="standard normal (asymptotic), two-sided",
    )


# --------------------------------------------------------------------------------------
# Stationarity: ADF with MacKinnon's p-values and critical values; KPSS

# MacKinnon, J. G. (1994), "Approximate asymptotic distribution functions for unit-root
# and cointegration tests", Journal of Business & Economic Statistics 12(2), 167-176:
# Table 3 (small p) and Table 4 (large p), the rows for N = 1 (one series, the ADF
# case), and the cut-offs tau* (where the two approximations meet), tau_min and
# tau_max (the range the response surface was fitted on). The p-value is
# Phi(g(tau)), g the polynomial below with its coefficients in increasing order. The
# large-p coefficients are printed in the paper scaled by (1, 10, 10, 100); they are
# held here unscaled.
_MACKINNON_1994: dict[str, dict[str, tuple[float, ...]]] = {
    "n": {
        "cutoffs": (-1.04, -19.04, math.inf),
        "small": (0.6344, 1.2378, 3.2496e-2),
        "large": (0.4797, 9.3557e-1, -0.6999e-1, 3.3066e-2),
    },
    "c": {
        "cutoffs": (-1.61, -18.83, 2.74),
        "small": (2.1659, 1.4412, 3.8269e-2),
        "large": (1.7339, 9.3202e-1, -1.2745e-1, -1.0368e-2),
    },
    "ct": {
        "cutoffs": (-2.89, -16.18, 0.70),
        "small": (3.2512, 1.6047, 4.9588e-2),
        "large": (2.5261, 6.1654e-1, -3.7956e-1, -6.0285e-2),
    },
}

# MacKinnon, J. G. (2010), "Critical values for cointegration tests", Queen's
# University Economics Department Working Paper 1227, Table 2, N = 1: the finite-sample
# critical value at level a is c_inf + c1/T + c2/T^2 + c3/T^3, T the observations in
# the ADF regression. Columns: c_inf, c1, c2, c3; rows 1%, 5%, 10%.
_MACKINNON_2010: dict[str, dict[str, tuple[float, float, float, float]]] = {
    "n": {
        "1%": (-2.56574, -2.2358, -3.627, 0.0),
        "5%": (-1.94100, -0.2686, -3.365, 31.223),
        "10%": (-1.61682, 0.2656, -2.714, 25.364),
    },
    "c": {
        "1%": (-3.43035, -6.5393, -16.786, -79.433),
        "5%": (-2.86154, -2.8903, -4.234, -40.040),
        "10%": (-2.56677, -1.5384, -2.809, 0.0),
    },
    "ct": {
        "1%": (-3.95877, -9.0531, -28.428, -134.155),
        "5%": (-3.41049, -4.3904, -9.036, -45.374),
        "10%": (-3.12705, -2.5856, -3.925, -22.380),
    },
}

_TREND_TERMS = {"n": 0, "c": 1, "ct": 2}


def _trend_columns(n: int, trend: str) -> FloatArray:
    if trend == "n":
        return np.empty((n, 0))
    if trend == "c":
        return np.ones((n, 1))
    return np.column_stack([np.ones(n), np.arange(1.0, n + 1.0)])


def _check_trend(trend: str, allowed: tuple[str, ...]) -> str:
    if trend not in allowed:
        raise TimeSeriesInputError(f"trend must be one of {allowed}, not {trend!r}")
    return trend


def mackinnon_p_value(tau: float, trend: Trend) -> tuple[float, Literal["upper", "lower"] | None]:
    """MacKinnon's (1994) asymptotic p-value of an ADF statistic, and its bound.

    Outside the range the response surface was fitted on, the table says only that the
    p-value is below (``tau < tau_min``: reported as 0.0, an upper bound) or above
    (``tau > tau_max``: reported as 1.0, a lower bound) what it can resolve; the second
    element says which.
    """
    _check_trend(trend, ("n", "c", "ct"))
    table = _MACKINNON_1994[trend]
    star, tau_min, tau_max = table["cutoffs"]
    if tau > tau_max:
        return 1.0, "lower"
    if tau < tau_min:
        return 0.0, "upper"
    coef = table["small"] if tau <= star else table["large"]
    return float(stats.norm.cdf(np.polyval(coef[::-1], tau))), None


def mackinnon_critical_values(trend: Trend, n_obs: float) -> dict[str, float]:
    """MacKinnon's (2010) critical values at 1%, 5% and 10% for ``n_obs`` observations.

    ``n_obs=math.inf`` gives the asymptotic values.
    """
    _check_trend(trend, ("n", "c", "ct"))
    out = {}
    for level, (c0, c1, c2, c3) in _MACKINNON_2010[trend].items():
        if math.isinf(n_obs):
            out[level] = c0
        else:
            u = 1.0 / n_obs
            out[level] = c0 + c1 * u + c2 * u * u + c3 * u**3
    return out


@dataclass(frozen=True)
class UnitRootResult:
    """A unit-root (ADF) or stationarity (KPSS) test.

    ``critical_values`` maps a significance level (``"5%"``) to the value the
    statistic is compared with. ``p_value_bound`` is None when ``p_value`` is a point
    value (computed or interpolated), ``"upper"`` when the table can only say the
    p-value is at most ``p_value``, ``"lower"`` when at least. ``n_obs`` is the number
    of observations in the test's regression; ``lags`` the augmenting lags (ADF) or the
    Bartlett bandwidth of the long-run variance (KPSS); ``lag_rule`` how they were
    chosen.
    """

    test: str
    null_hypothesis: str
    statistic: float
    p_value: float
    p_value_bound: Literal["upper", "lower"] | None
    critical_values: dict[str, float]
    distribution: str
    trend: str
    n_obs: int
    lags: int
    lag_rule: str


def _adf_design(y: FloatArray, lags: int, trend: str, n_use: int) -> tuple[FloatArray, FloatArray]:
    """The ADF regression on the last ``n_use`` differences.

    Columns: ``y_{t-1}``, ``dy_{t-1} .. dy_{t-lags}``, then the deterministic terms.
    """
    dy = np.diff(y)
    n_dy = len(dy)
    rows = np.arange(n_dy - n_use, n_dy)
    cols = [y[rows]]
    for j in range(1, lags + 1):
        cols.append(dy[rows - j])
    det = _trend_columns(n_use, trend)
    design = np.column_stack([*cols, det]) if det.shape[1] else np.column_stack(cols)
    return dy[rows], design


def _info_criterion(ssr: float, n: int, k: int, which: str) -> float:
    penalty = 2.0 * k if which == "aic" else math.log(n) * k
    return n * math.log(ssr / n) + penalty


def adf(
    y: object,
    *,
    trend: Trend,
    lags: int | Literal["aic", "bic"],
    max_lags: int | None = None,
) -> UnitRootResult:
    """The augmented Dickey-Fuller test (Said and Dickey 1984) of a unit root in ``y``.

    The regression is ``dy_t = rho y_{t-1} + sum_{j<=p} d_j dy_{t-j} + D_t + e_t`` with
    ``D_t`` none (``trend="n"``), a constant (``"c"``) or a constant and a linear trend
    (``"ct"``); the statistic is the t-ratio of ``rho``. The p-value is MacKinnon's
    (1994) asymptotic response surface; the critical values are MacKinnon's (2010) for
    the regression's number of observations.

    ``lags`` is the number of augmenting lags, or ``"aic"`` / ``"bic"``: every lag from
    0 to ``max_lags`` is fitted on the same sample (the last ``n - 1 - max_lags``
    differences), the one with the smallest criterion (``n log(SSR/n) + penalty``) is
    kept, the first on a tie, and it is refitted on all the differences it allows. The
    lags may be at most ``n/2 - (deterministic terms) - 1``, so the regression keeps
    about half the sample.
    """
    yv = _series(y, "y")
    _check_trend(trend, ("n", "c", "ct"))
    n = len(yv)
    cap = n // 2 - _TREND_TERMS[trend] - 1
    if cap < 0:
        raise TimeSeriesInputError(f"{n} observations are too few for an ADF regression")
    if np.ptp(np.diff(yv)) == 0:
        raise TimeSeriesInputError("y moves by the same step every period; the test is undefined")
    if isinstance(lags, str):
        if lags not in ("aic", "bic"):
            raise TimeSeriesInputError(f"lags must be an integer, 'aic' or 'bic', not {lags!r}")
        if max_lags is None:
            raise TimeSeriesInputError("choosing lags by an information criterion needs max_lags")
        top = _int_arg(max_lags, "max_lags", 0)
        if top > cap:
            raise TimeSeriesInputError(
                f"max_lags {top} exceeds n/2 - (deterministic terms) - 1 = {cap} for {n} "
                "observations"
            )
        n_common = n - 1 - top
        best: tuple[float, int] | None = None
        for lag in range(top + 1):
            dep, design = _adf_design(yv, lag, trend, n_common)
            _check_full_rank(design, "the ADF regression")
            crit = _info_criterion(_ssr(dep, design), n_common, design.shape[1], lags)
            if best is None or crit < best[0]:
                best = (crit, lag)
        assert best is not None
        used = best[1]
        rule = f"{lags} over 0..{top} on a common sample of {n_common}"
    else:
        if max_lags is not None:
            raise TimeSeriesInputError("max_lags is only used with lags='aic' or 'bic'")
        used = _int_arg(lags, "lags", 0)
        if used > cap:
            raise TimeSeriesInputError(
                f"{used} lags exceed n/2 - (deterministic terms) - 1 = {cap} for {n} observations"
            )
        rule = "stated"
    n_obs = n - 1 - used
    dep, design = _adf_design(yv, used, trend, n_obs)
    _check_full_rank(design, "the ADF regression")
    beta, resid, xtx_inv = _ols_fit(dep, design)
    s2 = float(resid @ resid) / (n_obs - design.shape[1])
    tau = float(beta[0] / math.sqrt(s2 * xtx_inv[0, 0]))
    p, bound = mackinnon_p_value(tau, trend)
    return UnitRootResult(
        test="augmented Dickey-Fuller",
        null_hypothesis="a unit root",
        statistic=tau,
        p_value=p,
        p_value_bound=bound,
        critical_values=mackinnon_critical_values(trend, n_obs),
        distribution=(
            "Dickey-Fuller tau, left tail: p-value from MacKinnon (1994) Tables 3-4 (N=1), "
            "critical values from MacKinnon (2010) Table 2 (N=1)"
        ),
        trend=trend,
        n_obs=n_obs,
        lags=used,
        lag_rule=rule,
    )


# Kwiatkowski, Phillips, Schmidt and Shin (1992), "Testing the null hypothesis of
# stationarity against the alternative of a unit root", Journal of Econometrics 54,
# 159-178, Table 1: upper-tail asymptotic critical values of eta_mu (level) and
# eta_tau (trend) at 10%, 5%, 2.5% and 1%.
_KPSS_LEVELS = (0.10, 0.05, 0.025, 0.01)
_KPSS_CRITICAL = {
    "c": (0.347, 0.463, 0.574, 0.739),
    "ct": (0.119, 0.146, 0.176, 0.216),
}


def kpss(
    y: object, *, trend: Literal["c", "ct"], lags: int | Literal["l4", "l12"]
) -> UnitRootResult:
    """The KPSS test (Kwiatkowski et al. 1992) of level or trend stationarity.

    ``y`` is regressed on a constant (``trend="c"``, level stationarity) or a constant
    and a trend (``"ct"``); with ``S_t`` the partial sums of the residuals ``e``, the
    statistic is ``sum S_t^2 / (n^2 s^2)``, ``s^2`` the Bartlett-weighted long-run
    variance of ``e`` with bandwidth ``lags`` (KPSS eq. 10). ``lags`` is an integer or
    KPSS's rule ``"l4"`` (``floor(4 (n/100)^(1/4))``) or ``"l12"``
    (``floor(12 (n/100)^(1/4))``).

    The p-value is interpolated linearly in KPSS's Table 1, between 0.10 and 0.01;
    beyond the table it is reported at the edge with ``p_value_bound`` saying which
    side (``"lower"``: the p-value is at least 0.10; ``"upper"``: at most 0.01).
    """
    yv = _series(y, "y")
    _check_trend(trend, ("c", "ct"))
    n = len(yv)
    if isinstance(lags, str):
        scale = {"l4": 4.0, "l12": 12.0}.get(lags)
        if scale is None:
            raise TimeSeriesInputError(f"lags must be an integer, 'l4' or 'l12', not {lags!r}")
        bandwidth = int(math.floor(scale * (n / 100.0) ** 0.25))
        rule = f"{lags}: floor({int(scale)} (n/100)^(1/4)) (KPSS 1992)"
    else:
        bandwidth = _int_arg(lags, "lags", 0)
        rule = "stated"
    k = _TREND_TERMS[trend]
    if n - k < 2 or bandwidth >= n - k:
        raise TimeSeriesInputError(
            f"{n} observations are too few for a bandwidth of {bandwidth} after {k} "
            "deterministic terms"
        )
    design = _trend_columns(n, trend)
    _, resid, _ = _ols_fit(yv, design)
    if float(resid @ resid) == 0.0:
        raise TimeSeriesInputError("y is exactly its deterministic terms; the test is undefined")
    eta = float(np.sum(np.cumsum(resid) ** 2)) / n**2
    s2 = float(_bartlett_meat(resid[:, None], bandwidth)[0, 0]) / n
    if s2 <= 0:
        raise TimeSeriesInputError("the long-run variance estimate is not positive")
    stat = eta / s2
    crit = _KPSS_CRITICAL[trend]
    p = float(np.interp(stat, crit, _KPSS_LEVELS))
    bound: Literal["upper", "lower"] | None = None
    if stat < crit[0]:
        bound = "lower"
    elif stat > crit[-1]:
        bound = "upper"
    return UnitRootResult(
        test="KPSS",
        null_hypothesis="level stationarity" if trend == "c" else "trend stationarity",
        statistic=stat,
        p_value=p,
        p_value_bound=bound,
        critical_values={f"{lvl * 100:g}%": c for lvl, c in zip(_KPSS_LEVELS, crit, strict=True)},
        distribution=(
            "KPSS eta, upper tail: critical values from Kwiatkowski et al. (1992) Table 1, "
            "p-value interpolated linearly between them"
        ),
        trend=trend,
        n_obs=n,
        lags=bandwidth,
        lag_rule=rule,
    )


# --------------------------------------------------------------------------------------
# Persistence: AR(1), half-life, Kendall's and Stambaugh's corrections


@dataclass(frozen=True)
class AR1Result:
    """The AR(1) coefficient of a series and its half-life.

    ``rho`` is the OLS coefficient of ``x[t]`` on a constant and ``x[t-1]``, with its
    conventional standard error. ``rho_kendall`` is Kendall's (1954) first-order bias
    correction, ``rho + (1 + 3 rho) / T``. ``half_life`` is ``ln(1/2) / ln(rho)``
    periods: ``None`` when ``rho <= 0`` (no monotone decay, so no half-life) and
    ``math.inf`` when ``rho >= 1`` (no decay). ``n_obs`` is ``T``, the pairs in the
    regression. This is an estimate, not a test: test a unit root with :func:`adf`.
    """

    rho: float
    rho_std_error: float
    rho_kendall: float
    half_life: float | None
    half_life_kendall: float | None
    n_obs: int
    lags: int
    distribution: str


def _half_life(rho: float) -> float | None:
    if rho <= 0:
        return None
    if rho >= 1:
        return math.inf
    return math.log(0.5) / math.log(rho)


def ar1(x: object) -> AR1Result:
    """AR(1) persistence of ``x`` with Kendall's bias correction; see :class:`AR1Result`."""
    xv = _series(x, "x")
    n = len(xv) - 1
    if n < 4:
        raise TimeSeriesInputError(
            f"an AR(1) needs at least 5 observations (4 pairs), not {len(xv)}"
        )
    lagged = xv[:-1]
    if np.ptp(lagged) == 0:
        raise TimeSeriesInputError("x is constant; its autoregression is not identified")
    design = _with_constant(lagged[:, None])
    beta, resid, xtx_inv = _ols_fit(xv[1:], design)
    s2 = float(resid @ resid) / (n - 2)
    rho = float(beta[1])
    rho_k = rho + (1.0 + 3.0 * rho) / n
    return AR1Result(
        rho=rho,
        rho_std_error=math.sqrt(s2 * xtx_inv[1, 1]),
        rho_kendall=rho_k,
        half_life=_half_life(rho),
        half_life_kendall=_half_life(rho_k),
        n_obs=n,
        lags=1,
        distribution="none: a point estimate; Kendall (1954) bias -(1 + 3 rho)/T",
    )


@dataclass(frozen=True)
class StambaughResult:
    """A predictive slope corrected for a persistent predictor (Stambaugh 1999).

    In ``y[t] = a + b x[t] + u`` and ``x[t+1] = c + rho x[t] + v``, the OLS slope's
    bias is ``E[b_hat - b] = gamma E[rho_hat - rho]``, ``gamma = cov(u, v) / var(v)``,
    and ``E[rho_hat - rho] = -(1 + 3 rho) / T`` to first order (Kendall 1954). So
    ``slope_corrected = slope + gamma (1 + 3 rho) / T`` and ``bias`` is the subtracted
    estimate ``-gamma (1 + 3 rho) / T``, with ``rho`` and ``gamma`` the sample values.
    ``n_obs`` is ``T``, the periods in both regressions. A point estimate, not a test:
    its inference is the predictive regression's (:func:`ols_newey_west`,
    :func:`ols_hodrick`).
    """

    slope: float
    slope_corrected: float
    bias: float
    rho: float
    gamma: float
    n_obs: int
    lags: int
    distribution: str


def stambaugh(y: object, x: object) -> StambaughResult:
    """Stambaugh's correction of the slope of ``y`` on a persistent predictor ``x``.

    ``y[t]`` is realized after ``x[t]`` (see the module's alignment). Both regressions
    use the ``T = n - 1`` periods ``t = 0 .. n-2``, where the next value of ``x`` is
    observed; ``y[n-1]`` has no ``x[n]`` to pair with and is not used.
    """
    yv = _series(y, "y")
    xv = _series(x, "x")
    if len(yv) != len(xv):
        raise TimeSeriesInputError("y and x must have the same length")
    n = len(xv) - 1
    if n < 4:
        raise TimeSeriesInputError(f"at least 5 observations are needed, not {len(xv)}")
    lagged = xv[:-1]
    if np.ptp(lagged) == 0:
        raise TimeSeriesInputError("x is constant; the slope is not identified")
    design = _with_constant(lagged[:, None])
    b, u, _ = _ols_fit(yv[:-1], design)
    r, v, _ = _ols_fit(xv[1:], design)
    vv = float(v @ v)
    if vv == 0:
        raise TimeSeriesInputError("x follows its AR(1) exactly; gamma is undefined")
    gamma = float(u @ v) / vv
    rho = float(r[1])
    bias = -gamma * (1.0 + 3.0 * rho) / n
    return StambaughResult(
        slope=float(b[1]),
        slope_corrected=float(b[1]) - bias,
        bias=bias,
        rho=rho,
        gamma=gamma,
        n_obs=n,
        lags=1,
        distribution="none: a bias-corrected point estimate (Stambaugh 1999, Kendall 1954)",
    )


# --------------------------------------------------------------------------------------
# Causality


@dataclass(frozen=True)
class FTestResult:
    """An F-test: statistic, p-value, its degrees of freedom and the sample."""

    statistic: float
    p_value: float
    df_num: int
    df_denom: int
    distribution: str
    n_obs: int
    lags: int


def granger(y: object, x: object, *, lags: int) -> FTestResult:
    """Whether ``x`` Granger-causes ``y`` (Granger 1969), by an F-test on stated lags.

    The unrestricted regression is ``y_t`` on a constant, ``y_{t-1..t-p}`` and
    ``x_{t-1..t-p}``; the restricted one drops the lags of ``x``. Both use the
    ``N = n - p`` observations ``t = p .. n-1``, and
    ``F = ((SSR_r - SSR_u) / p) / (SSR_u / (N - 2p - 1))``, F with ``(p, N - 2p - 1)``
    degrees of freedom.
    """
    yv = _series(y, "y")
    xv = _series(x, "x")
    if len(yv) != len(xv):
        raise TimeSeriesInputError("y and x must have the same length")
    p = _int_arg(lags, "lags", 1)
    n = len(yv) - p
    df_denom = n - 2 * p - 1
    if df_denom < 1:
        raise TimeSeriesInputError(f"{len(yv)} observations are too few for {p} lags of two series")
    rows = np.arange(p, len(yv))
    ylags = np.column_stack([yv[rows - j] for j in range(1, p + 1)])
    xlags = np.column_stack([xv[rows - j] for j in range(1, p + 1)])
    restricted = _with_constant(ylags)
    unrestricted = np.column_stack([restricted, xlags])
    _check_varying(ylags, "the lags of y")
    _check_varying(xlags, "the lags of x")
    _check_full_rank(unrestricted, "the unrestricted Granger regression")
    ssr_r = _ssr(yv[rows], restricted)
    ssr_u = _ssr(yv[rows], unrestricted)
    if ssr_u <= 0:
        raise TimeSeriesInputError("the unrestricted regression fits exactly; F is undefined")
    f = ((ssr_r - ssr_u) / p) / (ssr_u / df_denom)
    return FTestResult(
        statistic=float(f),
        p_value=float(stats.f.sf(f, p, df_denom)),
        df_num=p,
        df_denom=df_denom,
        distribution=f"F({p}, {df_denom})",
        n_obs=n,
        lags=p,
    )


# --------------------------------------------------------------------------------------
# Forecast evaluation


@dataclass(frozen=True)
class ForecastTestResult:
    """A test comparing two forecasts' losses (Clark-West, Diebold-Mariano).

    ``statistic`` is compared with ``distribution``; ``alternative`` says which tail.
    ``mean_differential`` is the mean of the series the test averages. ``n_obs`` is the
    number of forecasts evaluated; ``lags`` the autocovariances in the variance;
    ``horizon`` the forecast horizon the lags follow from, when the test needs one.
    """

    test: str
    statistic: float
    p_value: float
    alternative: str
    distribution: str
    mean_differential: float
    n_obs: int
    lags: int
    horizon: int | None


@dataclass(frozen=True)
class OutOfSampleResult:
    """Campbell and Thompson's (2008) out-of-sample R-squared, with Clark-West beside it.

    ``r2_oos = 1 - sum (y - f)^2 / sum (y - ybar)^2`` over ``t = first .. n-1``, with
    ``ybar_t`` the mean of ``y[0 .. t-1]`` (the expanding historical mean). Positive
    when the forecast beats the historical mean. ``clark_west`` tests the same pair of
    forecasts (the mean is nested in the forecasting model). Out of sample by
    construction: the caller's forecasts must use only data usable before each
    ``y[t]`` (ADR 0011, decision 7).
    """

    r2_oos: float
    clark_west: ForecastTestResult
    n_obs: int
    first: int
    benchmark: str


def _aligned(arrays: dict[str, object]) -> list[FloatArray]:
    out = [_series(a, name) for name, a in arrays.items()]
    if len({len(a) for a in out}) != 1:
        raise TimeSeriesInputError(f"{', '.join(arrays)} must have the same length")
    return out


def clark_west(
    actual: object, restricted: object, unrestricted: object, *, lags: int
) -> ForecastTestResult:
    """Clark and West's (2007) test of equal accuracy of two nested models' forecasts.

    ``restricted`` is the smaller (nested) model's forecast, ``unrestricted`` the
    larger one's. With ``f_t = (y - r)^2 - [(y - u)^2 - (r - u)^2]`` the statistic is
    the t-ratio of the mean of ``f``, its variance by Newey-West with ``lags`` lags
    (``h - 1`` for ``h``-step forecasts, Clark and West's recommendation; 0 for one
    step gives the ordinary standard error); see :func:`ols_newey_west` for the
    estimator. One-sided, against the larger model being more accurate, referred to the
    standard normal as Clark and West do.
    """
    y, r, u = _aligned({"actual": actual, "restricted": restricted, "unrestricted": unrestricted})
    f = (y - r) ** 2 - ((y - u) ** 2 - (r - u) ** 2)
    if np.ptp(f) == 0:
        raise TimeSeriesInputError(
            "the adjusted loss differential is constant; the forecasts are not comparable"
        )
    fit = ols_newey_west(f, None, lags=lags)
    t = float(fit.t_stats[0])
    return ForecastTestResult(
        test="Clark-West (2007)",
        statistic=t,
        p_value=float(stats.norm.sf(t)),
        alternative="greater: the unrestricted model's forecast is more accurate",
        distribution="standard normal, upper tail",
        mean_differential=float(fit.coefficients[0]),
        n_obs=len(f),
        lags=fit.lags,
        horizon=None,
    )


def campbell_thompson(y: object, forecast: object, *, first: int, lags: int) -> OutOfSampleResult:
    """The out-of-sample R-squared of ``forecast`` against the expanding mean of ``y``.

    ``y`` is the whole series, ``forecast[t]`` the forecast of ``y[t]`` made before it.
    Forecasts are evaluated for ``t = first .. n-1``; values of ``forecast`` before
    ``first`` are not read (and may be NaN). The benchmark at ``t`` is the mean of
    ``y[0 .. t-1]``, so ``first`` must be at least 2. ``lags`` is passed to
    :func:`clark_west`. Campbell and Thompson's restrictions on the forecast (a
    non-negative equity premium, a sign on the slope) are the caller's, applied to
    ``forecast`` before the call: they are not applied here.
    """
    yv = _series(y, "y")
    fv = np.asarray(forecast, dtype=float)
    if fv.ndim != 1 or len(fv) != len(yv):
        raise TimeSeriesInputError("forecast must be one-dimensional and as long as y")
    start = _int_arg(first, "first", 2)
    n = len(yv)
    if n - start < 3:
        raise TimeSeriesInputError(
            f"evaluating from {start} leaves {n - start} forecasts; at least 3 are needed"
        )
    f_eval = _series(fv[start:], "forecast (from first)")
    y_eval = yv[start:]
    ybar = (np.cumsum(yv)[start - 1 : n - 1]) / np.arange(start, n)
    sse_model = float(np.sum((y_eval - f_eval) ** 2))
    sse_mean = float(np.sum((y_eval - ybar) ** 2))
    if sse_mean == 0:
        raise TimeSeriesInputError("y equals its historical mean throughout; R2 is undefined")
    return OutOfSampleResult(
        r2_oos=1.0 - sse_model / sse_mean,
        clark_west=clark_west(y_eval, ybar, f_eval, lags=lags),
        n_obs=n - start,
        first=start,
        benchmark="expanding historical mean of y[0 .. t-1]",
    )


def diebold_mariano(
    actual: object,
    forecast_1: object,
    forecast_2: object,
    *,
    horizon: int,
    loss: Literal["squared", "absolute"],
) -> ForecastTestResult:
    """Diebold and Mariano's (1995) test with Harvey, Leybourne and Newbold's correction.

    ``d_t = L(y - f1) - L(y - f2)``. Its long-run variance is
    ``gamma_0 + 2 sum_{k=1}^{h-1} gamma_k`` (autocovariances about the mean with
    divisor ``T``, truncated at ``h - 1`` without weights, as Diebold and Mariano
    propose for ``h``-step forecasts); ``DM = mean(d) / sqrt(V / T)``. Harvey,
    Leybourne and Newbold (1997) multiply it by
    ``sqrt((T + 1 - 2h + h(h-1)/T) / T)`` and refer it to Student's t with ``T - 1``
    degrees of freedom; that corrected value is ``statistic``, two-sided. A positive
    statistic means forecast 1 has the larger loss. For nested models use
    :func:`clark_west` instead.

    Raises if the truncated variance is not positive (it can be negative for
    ``h > 1``), rather than reporting a number from it.
    """
    y, f1, f2 = _aligned({"actual": actual, "forecast_1": forecast_1, "forecast_2": forecast_2})
    h = _int_arg(horizon, "horizon", 1)
    if loss not in ("squared", "absolute"):
        raise TimeSeriesInputError(f"loss must be 'squared' or 'absolute', not {loss!r}")
    e1, e2 = y - f1, y - f2
    d = (e1**2 - e2**2) if loss == "squared" else (np.abs(e1) - np.abs(e2))
    t_obs = len(d)
    if t_obs < h + 2:
        raise TimeSeriesInputError(f"{t_obs} forecasts are too few for horizon {h}")
    dc = d - d.mean()
    v = float(dc @ dc) / t_obs
    for k in range(1, h):
        v += 2.0 * float(dc[k:] @ dc[:-k]) / t_obs
    if v <= 0:
        raise TimeSeriesInputError(
            "the loss differential's truncated long-run variance is not positive; "
            "the Diebold-Mariano statistic is undefined"
        )
    dm = float(d.mean()) / math.sqrt(v / t_obs)
    scale = (t_obs + 1 - 2 * h + h * (h - 1) / t_obs) / t_obs
    if scale <= 0:
        raise TimeSeriesInputError(f"horizon {h} is too long for {t_obs} forecasts")
    stat = dm * math.sqrt(scale)
    return ForecastTestResult(
        test=f"Diebold-Mariano (1995), {loss} loss, Harvey-Leybourne-Newbold (1997) corrected",
        statistic=stat,
        p_value=float(2.0 * stats.t.sf(abs(stat), t_obs - 1)),
        alternative="two-sided: the forecasts are not equally accurate",
        distribution=f"Student t({t_obs - 1}), two-sided",
        mean_differential=float(d.mean()),
        n_obs=t_obs,
        lags=h - 1,
        horizon=h,
    )


# --------------------------------------------------------------------------------------
# Cycles: Harding-Pagan concordance


@dataclass(frozen=True)
class ConcordanceResult:
    """Harding and Pagan's concordance of two binary state series, and its test.

    ``concordance`` is the share of periods both series are in the same state.
    ``independent_concordance`` is what it would be if they were independent with the
    same state frequencies, ``m_x m_y + (1 - m_x)(1 - m_y)``. ``correlation`` is the
    states' correlation ``rho_S``; the test of ``rho_S = 0`` (Harding and Pagan 2006) is
    the t-ratio of the slope of ``s_y / sd(s_y)`` on a constant and ``s_x / sd(s_x)``
    with Newey-West errors at ``lags`` lags (:func:`ols_newey_west`), which the serial
    dependence of states requires.
    """

    concordance: float
    independent_concordance: float
    correlation: float
    statistic: float
    p_value: float
    distribution: str
    n_obs: int
    lags: int


def concordance(s_x: object, s_y: object, *, lags: int) -> ConcordanceResult:
    """Harding-Pagan (2002, 2006) concordance of two 0/1 state series; see the result."""
    sx, sy = _aligned({"s_x": s_x, "s_y": s_y})
    for name, s in (("s_x", sx), ("s_y", sy)):
        if not np.all((s == 0.0) | (s == 1.0)):
            raise TimeSeriesInputError(f"{name} must hold only 0 and 1")
        if np.ptp(s) == 0:
            raise TimeSeriesInputError(f"{name} never changes state; concordance is uninformative")
    c = float(np.mean(sx * sy + (1.0 - sx) * (1.0 - sy)))
    mx, my = float(sx.mean()), float(sy.mean())
    fit = ols_newey_west(sy / sy.std(), sx / sx.std(), lags=lags)
    return ConcordanceResult(
        concordance=c,
        independent_concordance=mx * my + (1.0 - mx) * (1.0 - my),
        correlation=float(fit.coefficients[1]),
        statistic=float(fit.t_stats[1]),
        p_value=float(fit.p_values[1]),
        distribution=fit.distribution,
        n_obs=len(sx),
        lags=fit.lags,
    )


# --------------------------------------------------------------------------------------
# Multiple testing: Benjamini-Hochberg; Romano-Wolf over a stationary bootstrap


@dataclass(frozen=True)
class BenjaminiHochbergResult:
    """Benjamini and Hochberg's (1995) false-discovery-rate control over a family.

    ``adjusted_p_values[i]`` is the smallest FDR level at which hypothesis ``i`` is
    rejected: ``min_{j >= rank(i)} min(1, m p_(j) / j)``. ``rejected`` marks those at or
    below ``q``. The control holds for independent p-values and under positive
    regression dependence (Benjamini and Yekutieli 2001). ``family_size`` is ``m``.
    """

    adjusted_p_values: FloatArray
    rejected: np.ndarray
    q: float
    family_size: int
    distribution: str


def benjamini_hochberg(p_values: object, *, q: float) -> BenjaminiHochbergResult:
    """The Benjamini-Hochberg step-up procedure at FDR level ``q``; see the result."""
    p = _series(p_values, "p_values")
    if len(p) == 0:
        raise TimeSeriesInputError("the family is empty")
    if np.any((p < 0) | (p > 1)):
        raise TimeSeriesInputError("p-values must lie in [0, 1]")
    if not 0 < q < 1:
        raise TimeSeriesInputError(f"q must lie in (0, 1), not {q}")
    m = len(p)
    order = np.argsort(p, kind="stable")
    scaled = p[order] * m / np.arange(1, m + 1)
    stepped = np.minimum(1.0, np.minimum.accumulate(scaled[::-1])[::-1])
    adjusted = np.empty(m)
    adjusted[order] = stepped
    return BenjaminiHochbergResult(
        adjusted_p_values=_frozen(adjusted),
        rejected=_frozen(adjusted <= q),
        q=float(q),
        family_size=m,
        distribution="none: a step-up rule on the family's p-values",
    )


def stationary_bootstrap_indices(
    n: int, *, block_length: float, n_boot: int, seed: int
) -> np.ndarray:
    """Row indices for ``n_boot`` stationary-bootstrap resamples (Politis and Romano 1994).

    Each resample of length ``n`` is a sequence of blocks with independent geometric
    lengths of mean ``block_length``, each starting at a uniformly drawn row and
    wrapping around the end of the sample. Draws come from
    ``numpy.random.default_rng(seed)`` alone, in a fixed order: the same arguments give
    the same indices.
    """
    size = _int_arg(n, "n", 2)
    boots = _int_arg(n_boot, "n_boot", 1)
    if isinstance(seed, bool) or not isinstance(seed, int | np.integer) or seed < 0:
        raise TimeSeriesInputError(f"seed must be a non-negative integer, not {seed!r}")
    if not math.isfinite(block_length) or not 1.0 <= block_length <= size:
        raise TimeSeriesInputError(
            f"block_length must lie between 1 and the sample size {size}, not {block_length}"
        )
    rng = np.random.default_rng(int(seed))
    starts = rng.integers(0, size, size=(boots, size))
    new_block = rng.random(size=(boots, size)) < 1.0 / block_length
    new_block[:, 0] = True
    positions = np.arange(size)
    last_start = np.maximum.accumulate(np.where(new_block, positions, 0), axis=1)
    first_row = np.take_along_axis(starts, last_start, axis=1)
    return np.asarray((first_row + positions - last_start) % size)


def column_means(data: FloatArray) -> tuple[FloatArray, FloatArray]:
    """Each column's mean and its standard error ``sd / sqrt(T)``: a Romano-Wolf statistic.

    The standard error ignores serial correlation; that is harmless for the bootstrap
    (it studentizes the original and each resample the same way) but means the
    unadjusted ``t`` is not itself a valid test.
    """
    a = np.asarray(data, dtype=float)
    if a.ndim == 1:
        a = a[:, None]
    return a.mean(axis=0), a.std(axis=0, ddof=1) / math.sqrt(a.shape[0])


@dataclass(frozen=True)
class RomanoWolfResult:
    """Romano and Wolf's (2005) step-down control of the family-wise error rate.

    ``statistics[k] = estimate_k / std_error_k`` tests ``theta_k = 0``.
    ``adjusted_p_values`` are the step-down adjusted p-values (Romano and Wolf 2016):
    hypothesis ``k`` is rejected at FWER level ``alpha`` exactly when its adjusted
    p-value is at most ``alpha``. ``bootstrap_p_values`` are the single-test bootstrap
    p-values, unadjusted. Both are ``(1 + count) / (1 + n_boot)``, so neither is ever
    zero. ``seed`` and ``block_length`` are recorded so the caller can store them.
    """

    estimates: FloatArray
    std_errors: FloatArray
    statistics: FloatArray
    adjusted_p_values: FloatArray
    bootstrap_p_values: FloatArray
    alternative: str
    family_size: int
    n_obs: int
    n_boot: int
    block_length: float
    seed: int
    distribution: str


Statistic = Callable[[FloatArray], tuple[FloatArray, FloatArray]]


def _checked_statistic(
    statistic: Statistic, data: FloatArray, k: int | None
) -> tuple[FloatArray, FloatArray]:
    est, se = statistic(data)
    est = np.asarray(est, dtype=float).ravel()
    se = np.asarray(se, dtype=float).ravel()
    if est.shape != se.shape or (k is not None and est.shape != (k,)):
        raise TimeSeriesInputError("statistic must return estimates and std errors of one shape")
    if not (np.all(np.isfinite(est)) and np.all(np.isfinite(se)) and np.all(se > 0)):
        raise TimeSeriesInputError(
            "statistic returned a non-finite estimate or a non-positive standard error"
            + ("" if k is None else " on a bootstrap resample")
        )
    return est, se


def romano_wolf(
    data: object,
    statistic: Statistic,
    *,
    seed: int,
    block_length: float,
    n_boot: int,
    alternative: Alternative,
) -> RomanoWolfResult:
    """Romano-Wolf step-down adjusted p-values over a stationary bootstrap of ``data``.

    ``data`` has one row per period; rows are resampled jointly, so the dependence
    across hypotheses is kept, and in blocks (:func:`stationary_bootstrap_indices`), so
    serial dependence is too. ``statistic(rows)`` returns each hypothesis's estimate and
    standard error (:func:`column_means` tests the means of the columns). On resample
    ``b`` the centred statistic is ``(theta*_k - theta_k) / se*_k``.

    The step-down, in the efficient form of Romano and Wolf (2016): order the
    hypotheses by their statistic, largest first (absolute values when
    ``alternative="two-sided"``; ``"greater"`` tests ``theta_k > 0``). The ``j``-th
    gets ``(1 + #{b : max over the hypotheses from j on of the centred statistics
    >= its statistic}) / (1 + n_boot)``, and its adjusted p-value is the largest of
    those from 1 to ``j``.

    ``n_boot`` is at least 99. A resample on which the statistic is not finite, or its
    standard error not positive, raises: it is not dropped.
    """
    rows = np.asarray(data, dtype=float)
    if rows.ndim not in (1, 2) or not np.all(np.isfinite(rows)):
        raise TimeSeriesInputError("data must be a 1- or 2-dimensional array of finite values")
    if alternative not in ("two-sided", "greater"):
        raise TimeSeriesInputError(
            f"alternative must be 'two-sided' or 'greater', not {alternative!r}"
        )
    boots = _int_arg(n_boot, "n_boot", 99)
    n = len(rows)
    est, se = _checked_statistic(statistic, rows, None)
    k = len(est)
    idx = stationary_bootstrap_indices(n, block_length=block_length, n_boot=boots, seed=seed)
    centred = np.empty((boots, k))
    for b in range(boots):
        est_b, se_b = _checked_statistic(statistic, rows[idx[b]], k)
        centred[b] = (est_b - est) / se_b
    t = est / se
    if alternative == "two-sided":
        observed, draws = np.abs(t), np.abs(centred)
    else:
        observed, draws = t, centred
    order = np.argsort(-observed, kind="stable")
    # max over the hypotheses ranked j..k-1, for every j: a reversed running maximum
    tail_max = np.maximum.accumulate(draws[:, order][:, ::-1], axis=1)[:, ::-1]
    step = (1.0 + np.sum(tail_max >= observed[order], axis=0)) / (1.0 + boots)
    adjusted_sorted = np.maximum.accumulate(step)
    adjusted = np.empty(k)
    adjusted[order] = adjusted_sorted
    single = (1.0 + np.sum(draws >= observed, axis=0)) / (1.0 + boots)
    return RomanoWolfResult(
        estimates=_frozen(est),
        std_errors=_frozen(se),
        statistics=_frozen(t),
        adjusted_p_values=_frozen(adjusted),
        bootstrap_p_values=_frozen(single),
        alternative=alternative,
        family_size=k,
        n_obs=n,
        n_boot=boots,
        block_length=float(block_length),
        seed=int(seed),
        distribution=(
            "stationary bootstrap (Politis and Romano 1994) of the studentized statistics; "
            "Romano-Wolf (2005) step-down maximum"
        ),
    )
