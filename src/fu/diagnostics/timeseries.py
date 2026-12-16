"""Generic time-series diagnostics (ADR 0011, decisions 1 to 4).

Arrays in, statistics out. Like ``fu.diagnostics.regression``, this module imports
nothing else from fu, so it can be lifted out as its own package when a second consumer
exists; a test holds it to that. It is written on numpy and scipy only. Every table it
reads (MacKinnon's response surfaces, the KPSS critical values, Bai and Perron's
critical values) is held here, with its source cited beside it.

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
:func:`stationary_bootstrap_indices` and :func:`column_means`). Breaks:
:func:`bai_perron`, :func:`bai_perron_robust` (HAC-robust tests, Bai and Perron 2003a),
:func:`cusum`.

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


def _scaled_for_rank(design: FloatArray) -> FloatArray | None:
    """``design`` with its units removed, for a rank check; None if a column is zero.

    When a column is a non-zero constant, every other column is centred first (which
    leaves the rank unchanged: ``[1, x]`` and ``[1, x - mean x]`` span the same
    space), then every column is divided by its norm. The rank of the result does not
    depend on the units of any column or, beside a constant, on its level: a level of
    1e8 that moves by 1 is not mistaken for the constant (ADR 0011, amendment for #25).
    """
    a = np.array(design, dtype=float, copy=True)
    constant = [j for j in range(a.shape[1]) if np.ptp(a[:, j]) == 0 and a[0, j] != 0]
    if constant:
        for j in range(a.shape[1]):
            if j not in constant:
                a[:, j] -= a[:, j].mean()
    norms = np.linalg.norm(a, axis=0)
    if np.any(norms == 0):
        return None
    return np.asarray(a / norms)


def _check_bp_rank(z: FloatArray) -> None:
    """Bai-Perron's check of ``z``, made on ``z`` as its SSRs are computed.

    :func:`_segment_ssr` centres every other column when ``z`` holds a constant, so the
    rank is judged on that centred design with each column scaled to unit length
    (:func:`_scaled_for_rank`): it does not depend on a column's units or, beside the
    constant, its level (ADR 0011, amendment for #25). The message is
    :func:`_check_full_rank`'s.
    """
    scaled = _scaled_for_rank(z)
    # A zero column (the only case without a scaled design) is rank deficient as it is.
    rank = int(np.linalg.matrix_rank(z if scaled is None else scaled))
    if rank < z.shape[1]:
        raise TimeSeriesInputError(
            f"z is rank deficient (rank {rank} of {z.shape[1]} columns): a regressor is "
            "constant or collinear with the others"
        )


def _check_full_rank(design: FloatArray, what: str) -> None:
    """Refuse a design that is rank deficient as given, at numpy's default tolerance.

    Every procedure that computes on its design as given checks it as given: the
    tolerance is relative to the largest singular value, so a level far from zero in
    its own units can be refused, and that is kept on purpose, because those
    computations are not centred (a scale-free check let ``ols_newey_west`` on a level
    1e9 from zero through to a NaN standard error). Bai-Perron's dates, computed on
    centred columns, are checked by :func:`_check_bp_rank` instead.
    """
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


# --------------------------------------------------------------------------------------
# Structural breaks: Bai-Perron and CUSUM

# Bai, J. and Perron, P. (2003b), "Critical values for multiple structural change
# tests", Econometrics Journal 6, 72-78: asymptotic critical values, simulated from the
# limiting processes. For each trimming eps, four blocks of ten rows (significance 10%,
# 5%, 2.5%, 1%); within a block, row q = 1..10, the regressors whose coefficients
# change. Columns:
#   _BP_SUP_F         supF_T(k), k = 1 .. the most breaks eps allows (9, 8, 5, 3, 2)
#   _BP_SEQUENTIAL_F  supF_T(l+1 | l), l = 0 .. 9 (column l + 1; l = 0 is supF_T(1))
#   _BP_DOUBLE_MAX    UDmax and WDmax, over at most M breaks (M = 5, 5, 5, 3, 2)
# Transcribed from the tables Perron distributes with the R package mbreaks 1.0.1
# (Nguyen, Yamamoto and Perron, MIT licence; R/SysData/*.csv, identical to its
# R/sysdata.rda). The tests check entries against the published tables. The F
# statistics these apply to are divided by the number of breaks k, not by k q (the
# scale of Perron's own ``pftest``; the tables grow with q accordingly).
_BP_SUP_F: dict[str, str] = {
    "0.05": """
 8.02  7.87  7.07  6.61  6.14  5.74  5.40  5.09  4.81
11.02 10.48  9.61  8.99  8.50  8.06  7.66  7.32  7.01
13.43 12.73 11.76 11.04 10.49 10.02  9.59  9.21  8.86
15.53 14.65 13.63 12.91 12.33 11.79 11.34 10.93 10.55
17.42 16.45 15.44 14.69 14.05 13.51 13.02 12.59 12.18
19.38 18.15 17.17 16.39 15.74 15.18 14.63 14.18 13.74
21.23 19.93 18.75 17.98 17.28 16.69 16.16 15.69 15.24
22.92 21.56 20.43 19.58 18.84 18.21 17.69 17.19 16.70
24.75 23.15 21.98 21.12 20.37 19.72 19.13 18.58 18.09
26.13 24.70 23.48 22.57 21.83 21.16 20.57 20.03 19.55
 9.63  8.78  7.85  7.21  6.69  6.23  5.86  5.51  5.20
12.89 11.60 10.46  9.71  9.12  8.65  8.19  7.79  7.46
15.37 13.84 12.64 11.83 11.15 10.61 10.14  9.71  9.32
17.60 15.84 14.63 13.71 12.99 12.42 11.91 11.49 11.04
19.50 17.60 16.40 15.52 14.79 14.19 13.63 13.16 12.70
21.59 19.61 18.23 17.27 16.50 15.86 15.29 14.77 14.30
23.50 21.30 19.83 18.91 18.10 17.43 16.83 16.28 15.79
25.22 23.03 21.48 20.46 19.66 18.97 18.37 17.80 17.30
27.08 24.55 23.16 22.08 21.22 20.49 19.90 19.29 18.79
28.49 26.17 24.59 23.59 22.71 21.93 21.34 20.74 20.17
11.17  9.81  8.52  7.79  7.22  6.70  6.27  5.92  5.56
14.53 12.64 11.20 10.29  9.69  9.10  8.64  8.18  7.80
17.17 14.91 13.44 12.49 11.75 11.13 10.62 10.14  9.72
19.35 16.85 15.44 14.43 13.64 13.01 12.46 11.94 11.49
21.47 18.75 17.26 16.13 15.40 14.75 14.19 13.66 13.17
23.73 20.80 19.15 18.07 17.21 16.49 15.84 15.29 14.78
25.23 22.54 20.85 19.68 18.79 18.03 17.38 16.79 16.31
27.21 24.20 22.41 21.29 20.39 19.63 18.98 18.34 17.78
29.13 25.92 24.14 22.97 21.98 21.28 20.59 19.98 19.39
30.67 27.52 25.69 24.47 23.45 22.71 21.95 21.34 20.79
13.58 10.95  9.37  8.50  7.85  7.21  6.75  6.33  5.98
16.64 13.78 12.06 11.00 10.28  9.65  9.11  8.66  8.22
19.25 16.27 14.48 13.40 12.56 11.80 11.22 10.67 10.19
21.20 18.21 16.43 15.21 14.45 13.70 13.04 12.48 12.02
23.99 20.18 18.19 17.09 16.14 15.34 14.81 14.26 13.72
25.95 22.18 20.29 18.93 17.97 17.20 16.54 15.94 15.35
28.01 24.07 21.89 20.68 19.68 18.81 18.10 17.49 16.96
29.60 25.66 23.44 22.22 21.22 20.40 19.66 19.03 18.46
31.66 27.42 25.13 24.01 23.06 22.18 21.35 20.63 19.94
33.62 29.14 26.90 25.58 24.44 23.49 22.75 22.09 21.47
""",
    "0.10": """
 7.42  6.93  6.09  5.44  4.85  4.32  3.83  3.22
10.37  9.43  8.48  7.68  7.02  6.37  5.77  4.98
12.77 11.61 10.53  9.69  8.94  8.21  7.49  6.57
14.81 13.56 12.36 11.43 10.61  9.86  9.04  8.01
16.65 15.32 14.06 13.10 12.20 11.40 10.54  9.40
18.65 17.01 15.75 14.70 13.78 12.92 11.98 10.80
20.34 18.71 17.26 16.19 15.26 14.35 13.40 12.13
22.01 20.32 18.90 17.75 16.79 15.82 14.80 13.45
23.79 21.88 20.43 19.28 18.22 17.24 16.19 14.77
25.29 23.33 21.89 20.71 19.63 18.59 17.50 16.00
 9.10  7.92  6.84  6.03  5.37  4.80  4.23  3.58
12.25 10.58  9.29  8.37  7.62  6.90  6.21  5.41
14.60 12.82 11.46 10.41  9.59  8.80  8.01  7.03
16.76 14.72 13.30 12.25 11.29 10.42  9.58  8.46
18.68 16.50 15.07 13.93 13.00 12.10 11.16  9.96
20.76 18.32 16.81 15.67 14.65 13.68 12.63 11.34
22.62 20.04 18.45 17.19 16.14 15.11 14.09 12.71
24.34 21.69 20.01 18.74 17.66 16.65 15.54 14.07
26.20 23.36 21.63 20.32 19.19 18.09 16.89 15.40
27.64 24.87 23.11 21.79 20.58 19.47 18.29 16.70
10.56  8.90  7.55  6.64  5.88  5.22  4.61  3.90
13.86 11.63 10.14  9.05  8.17  7.40  6.63  5.73
16.55 13.90 12.35 11.12 10.19  9.28  8.43  7.40
18.62 15.88 14.22 12.96 11.94 11.05 10.06  8.93
20.59 17.71 16.02 14.68 13.67 12.71 11.68 10.42
23.05 19.69 17.82 16.47 15.31 14.24 13.20 11.89
24.65 21.34 19.41 18.13 16.90 15.84 14.67 13.25
26.50 22.98 20.95 19.69 18.52 17.35 16.15 14.67
28.25 24.73 22.68 21.29 20.01 18.76 17.56 16.00
29.80 26.37 24.27 22.71 21.42 20.21 18.94 17.33
13.00 10.14  8.42  7.31  6.48  5.74  5.05  4.28
16.19 12.90 11.12  9.87  8.84  8.01  7.18  6.18
18.72 15.38 13.38 11.97 10.93  9.94  8.99  7.85
20.75 17.24 15.30 13.93 12.78 11.67 10.64  9.47
23.12 18.93 16.91 15.61 14.42 13.31 12.30 11.00
25.50 21.15 19.04 17.48 16.19 15.11 13.88 12.55
27.19 22.97 20.68 19.14 17.81 16.59 15.43 13.92
29.01 24.51 22.40 20.68 19.41 18.08 16.83 15.30
30.81 26.30 23.95 22.33 20.88 19.56 18.35 16.79
32.80 28.24 25.63 23.83 22.32 21.04 19.73 18.10
""",
    "0.15": """
 7.04  6.28  5.21  4.41  3.47
 9.81  8.63  7.54  6.51  5.27
12.08 10.75  9.51  8.29  6.90
14.26 12.60 11.21  9.97  8.37
16.14 14.37 12.90 11.50  9.79
17.97 16.02 14.45 13.00 11.19
19.70 17.67 16.04 14.55 12.59
21.41 19.16 17.47 15.88 13.89
23.06 20.82 19.07 17.38 15.23
24.65 22.26 20.42 18.73 16.54
 8.58  7.22  5.96  4.99  3.91
11.47  9.75  8.36  7.19  5.85
13.98 11.99 10.39  9.05  7.46
16.19 13.77 12.17 10.79  9.09
18.23 15.62 13.93 12.38 10.52
20.08 17.37 15.58 13.90 11.94
21.87 18.98 17.23 15.55 13.40
23.70 20.62 18.69 16.96 14.77
25.65 22.35 20.18 18.40 16.11
27.03 23.80 21.62 19.79 17.44
10.18  8.14  6.72  5.51  4.34
12.96 10.75  9.15  7.81  6.38
15.76 13.13 11.23  9.72  8.03
18.13 14.99 13.06 11.55  9.66
19.95 16.92 14.98 13.25 11.21
22.15 18.62 16.50 14.68 12.63
24.20 20.40 18.25 16.41 14.18
25.77 21.97 19.71 17.91 15.52
27.69 23.68 21.28 19.29 16.88
29.27 24.99 22.74 20.81 18.26
12.29  9.36  7.60  6.19  4.91
15.37 12.15 10.27  8.65  7.00
18.26 14.45 12.16 10.56  8.71
20.23 16.55 14.26 12.42 10.53
22.40 18.37 16.16 14.25 12.14
24.45 20.06 17.57 15.73 13.44
26.71 21.87 19.42 17.44 15.02
28.51 23.58 20.96 19.00 16.56
30.62 25.32 22.72 20.38 17.87
32.16 26.82 24.41 22.09 19.27
""",
    "0.20": """
 6.72  5.59  4.37
 9.37  7.91  6.43
11.59  9.93  8.21
13.72 11.70  9.90
15.51 13.46 11.50
17.39 15.05 12.91
19.11 16.67 14.46
20.86 18.16 15.88
22.38 19.71 17.30
23.95 21.13 18.65
 8.22  6.53  5.08
10.98  8.98  7.13
13.47 11.09  9.12
15.67 12.94 10.78
17.66 14.69 12.45
19.55 16.35 13.91
21.33 18.14 15.55
23.19 19.58 17.10
24.91 21.23 18.58
26.38 22.62 19.91
 9.77  7.49  5.73
12.59 10.00  7.92
15.28 12.25  9.91
17.67 14.11 11.66
19.51 15.96 13.49
21.47 17.66 14.97
23.36 19.41 16.56
25.26 20.94 18.03
26.96 22.69 19.51
28.62 24.04 20.96
11.94  8.77  6.58
14.92 11.30  8.95
17.60 13.40 10.91
19.82 15.74 12.99
21.75 17.21 14.60
23.80 19.25 16.29
26.16 21.03 17.81
27.71 22.71 19.37
29.67 24.43 20.74
31.38 25.73 22.34
""",
    "0.25": """
 6.35  4.88
 8.96  7.06
11.17  9.01
13.22 10.74
14.98 12.39
16.77 13.96
18.45 15.53
20.15 16.91
21.69 18.42
23.29 19.84
 7.86  5.80
10.55  8.17
13.04 10.16
15.19 11.91
17.12 13.65
18.97 15.38
20.75 16.97
22.56 18.43
24.18 19.93
25.77 21.34
 9.32  6.69
12.21  9.16
14.66 11.22
17.04 13.00
18.96 14.86
20.93 16.53
22.85 18.25
24.56 19.68
26.31 21.38
27.80 22.79
11.44  7.92
14.34 10.30
17.08 12.55
19.22 14.65
21.51 16.18
23.12 18.10
25.67 19.91
27.10 21.41
29.12 23.23
30.86 24.51
""",
}
_BP_SEQUENTIAL_F: dict[str, str] = {
    "0.05": """
 8.02  9.56 10.45 11.07 11.65 12.07 12.47 12.70 13.07 13.34
11.02 12.79 13.72 14.45 14.90 15.35 15.81 16.12 16.44 16.58
13.43 15.26 16.38 17.07 17.52 17.91 18.35 18.61 18.92 19.19
15.53 17.54 18.55 19.30 19.80 20.15 20.48 20.73 20.94 21.10
17.42 19.38 20.46 21.37 21.96 22.47 22.77 23.23 23.56 23.81
19.38 21.51 22.81 23.64 24.19 24.59 24.86 25.27 25.53 25.87
21.23 23.41 24.51 25.07 25.75 26.30 26.74 27.06 27.46 27.70
22.92 25.15 26.38 27.09 27.77 28.15 28.61 28.90 29.19 29.49
24.75 26.99 28.11 29.03 29.69 30.18 30.61 30.93 31.14 31.46
26.13 28.40 29.68 30.62 31.25 31.81 32.37 32.78 33.09 33.53
 9.63 11.14 12.16 12.83 13.45 14.05 14.29 14.50 14.69 14.88
12.89 14.50 15.42 16.16 16.61 17.02 17.27 17.55 17.76 17.97
15.37 17.15 17.97 18.72 19.23 19.59 19.94 20.31 21.05 21.20
17.60 19.33 20.22 20.75 21.15 21.55 21.90 22.27 22.63 22.83
19.50 21.43 22.57 23.33 23.90 24.34 24.62 25.14 25.34 25.51
21.59 23.72 24.66 25.29 25.89 26.36 26.84 27.10 27.26 27.40
23.50 25.17 26.34 27.19 27.96 28.25 28.64 28.84 28.97 29.14
25.22 27.18 28.21 28.99 29.54 30.05 30.45 30.79 31.29 31.75
27.08 29.10 30.24 30.99 31.48 32.46 32.71 32.89 33.15 33.43
28.49 30.65 31.90 32.83 33.57 34.27 34.53 35.01 35.33 35.65
11.17 12.88 14.05 14.50 15.03 15.37 15.56 15.73 16.02 16.39
14.53 16.19 17.02 17.55 17.98 18.15 18.46 18.74 18.98 19.22
17.17 18.75 19.61 20.31 21.33 21.59 21.78 22.07 22.41 22.73
19.35 20.76 21.60 22.27 22.84 23.44 23.74 24.14 24.36 24.54
21.47 23.34 24.37 25.14 25.58 25.79 25.96 26.39 26.60 26.84
23.73 25.41 26.37 27.10 27.42 28.02 28.39 28.75 29.13 29.44
25.23 27.24 28.25 28.84 29.14 29.72 30.41 30.76 31.09 31.43
27.21 29.01 30.09 30.79 31.80 32.50 32.81 32.86 33.20 33.60
29.13 31.04 32.48 32.89 33.47 33.98 34.25 34.74 34.88 35.07
30.67 32.87 34.27 35.01 35.86 36.32 36.65 36.90 37.15 37.41
13.58 15.03 15.62 16.39 16.60 16.90 17.04 17.27 17.32 17.61
16.64 17.98 18.66 19.22 20.03 20.87 20.97 21.19 21.43 21.74
19.25 21.33 22.01 22.73 23.13 23.48 23.70 23.79 23.84 24.59
21.20 22.84 24.04 24.54 24.96 25.36 25.51 25.58 25.63 25.88
23.99 25.58 26.32 26.84 27.39 27.86 27.90 28.32 28.38 28.39
25.95 27.42 28.60 29.44 30.18 30.52 30.64 30.99 31.25 31.33
28.01 29.14 30.61 31.43 32.56 32.75 32.90 33.25 33.25 33.85
29.60 31.80 32.84 33.60 34.23 34.57 34.75 35.01 35.50 35.65
31.66 33.47 34.60 35.07 35.49 37.08 37.12 37.23 37.47 37.68
33.62 35.86 36.68 37.41 38.20 38.70 38.91 39.09 39.11 39.12
""",
    "0.10": """
 7.42  9.05  9.97 10.49 10.91 11.29 11.86 12.26 12.57 12.84
10.37 12.19 13.20 13.79 14.37 14.68 15.07 15.42 15.81 16.09
12.77 14.54 15.64 16.46 16.94 17.35 17.68 17.93 18.35 18.55
14.81 16.70 17.84 18.51 19.13 19.50 19.93 20.15 20.46 20.67
16.65 18.61 19.74 20.46 21.04 21.56 21.96 22.46 22.72 22.96
18.65 20.63 22.03 22.90 23.57 24.08 24.38 24.73 25.10 25.29
20.34 22.55 23.84 24.59 24.97 25.48 26.18 26.48 26.86 26.97
22.01 24.24 25.49 26.31 26.98 27.55 27.92 28.16 28.64 28.89
23.79 26.14 27.34 28.16 28.83 29.33 29.86 30.23 30.46 30.74
25.29 27.59 28.75 29.71 30.35 30.99 31.41 31.82 32.25 32.61
 9.10 10.55 11.36 12.35 12.97 13.45 13.88 14.12 14.45 14.51
12.25 13.83 14.73 15.46 16.13 16.55 16.82 17.07 17.34 17.58
14.60 16.53 17.43 17.98 18.61 19.02 19.25 19.61 19.94 20.35
16.76 18.56 19.53 20.24 20.72 21.13 21.55 21.83 22.08 22.40
18.68 20.57 21.60 22.55 23.00 23.63 24.13 24.48 24.82 25.14
20.76 23.01 24.14 24.77 25.48 25.89 26.25 26.77 26.96 27.14
22.62 24.64 25.57 26.54 27.04 27.51 28.14 28.44 28.74 28.87
24.34 26.42 27.66 28.25 28.99 29.34 29.86 30.29 30.50 30.68
26.20 28.23 29.44 30.31 30.77 31.35 31.91 32.60 32.71 32.86
27.64 29.78 31.02 31.90 32.71 33.32 33.95 34.29 34.52 34.81
10.56 12.37 13.46 14.13 14.51 14.88 15.37 15.47 15.62 15.79
13.86 15.51 16.55 17.07 17.58 17.98 18.19 18.55 18.92 19.02
16.55 17.99 19.06 19.65 20.35 21.40 21.57 21.76 22.07 22.53
18.62 20.30 21.18 21.86 22.40 22.83 23.42 23.63 23.77 24.14
20.59 22.57 23.66 24.50 25.14 25.46 25.77 25.87 26.02 26.34
23.05 24.79 25.91 26.80 27.14 27.42 27.85 28.10 28.55 28.89
24.65 26.56 27.53 28.51 28.87 29.08 29.43 29.85 30.35 30.68
26.50 28.29 29.36 30.34 30.68 31.82 32.42 32.64 32.82 33.08
28.25 30.31 31.41 32.60 32.86 33.39 33.79 34.00 34.35 34.75
29.80 31.90 33.34 34.31 34.81 35.65 36.23 36.36 36.65 36.72
13.00 14.51 15.44 15.73 16.39 16.60 16.78 16.90 16.99 17.04
16.19 17.58 18.31 18.98 19.63 20.09 20.30 20.87 20.97 21.13
18.72 20.35 21.60 22.35 22.96 23.37 23.53 23.71 23.79 23.84
20.75 22.40 23.55 24.13 24.54 24.96 25.11 25.50 25.56 25.58
23.12 25.14 25.79 26.32 26.60 26.96 27.39 27.51 27.75 27.75
25.50 27.14 27.92 28.75 29.44 30.12 30.18 30.29 30.52 30.64
27.19 28.87 29.51 30.43 31.38 32.56 32.62 32.87 32.90 33.25
29.01 30.68 32.52 32.86 33.27 34.10 34.26 34.38 34.57 34.72
30.81 32.86 33.92 34.60 35.07 35.66 37.08 37.12 37.22 37.23
32.80 34.81 36.32 36.65 37.15 38.20 38.60 38.70 38.80 39.09
""",
    "0.15": """
 7.04  8.51  9.41 10.04 10.58 11.03 11.43 11.75 12.01 12.20
 9.81 11.40 12.29 12.90 13.47 13.98 14.36 14.70 15.11 15.28
12.08 13.91 14.96 15.68 16.35 16.81 17.24 17.51 17.87 18.12
14.26 16.11 17.31 18.00 18.45 18.84 19.22 19.61 19.92 20.07
16.14 18.14 19.10 19.84 20.50 20.96 21.42 21.68 21.95 22.28
17.97 20.01 21.16 22.08 22.64 23.02 23.35 23.70 24.10 24.37
19.70 21.79 22.87 24.06 24.68 25.10 25.66 25.97 26.29 26.50
21.41 23.62 24.74 25.63 26.39 26.73 27.29 27.56 28.06 28.46
23.06 25.54 26.68 27.60 28.25 28.79 29.19 29.52 29.94 30.43
24.65 26.92 28.26 29.18 29.88 30.40 30.90 31.40 31.75 32.03
 8.58 10.13 11.14 11.83 12.25 12.66 13.08 13.35 13.75 13.89
11.47 12.95 14.03 14.85 15.29 15.80 16.16 16.44 16.77 16.84
13.98 15.72 16.83 17.61 18.14 18.74 19.09 19.41 19.68 19.77
16.19 18.11 18.93 19.64 20.19 20.54 21.21 21.42 21.72 21.97
18.23 19.91 20.99 21.71 22.37 22.77 23.15 23.42 24.04 24.42
20.08 22.11 23.04 23.77 24.43 24.75 24.96 25.22 25.61 25.93
21.87 24.17 25.13 26.03 26.65 27.06 27.37 27.90 28.18 28.36
23.70 25.75 26.81 27.65 28.48 28.80 29.08 29.30 29.50 29.69
25.65 27.66 28.91 29.67 30.52 30.96 31.48 31.77 31.94 32.33
27.03 29.24 30.45 31.45 32.12 32.50 32.84 33.12 33.22 33.85
10.18 11.86 12.66 13.40 13.89 14.32 14.73 14.89 15.22 15.29
12.96 14.92 15.81 16.51 16.84 17.18 17.61 17.84 18.32 18.76
15.76 17.70 18.87 19.42 19.77 20.45 20.57 20.82 21.51 22.00
18.13 19.70 20.66 21.46 21.97 22.52 22.79 22.82 23.03 23.13
19.95 21.72 22.81 23.47 24.42 24.83 25.28 25.59 25.98 26.29
22.15 23.79 24.76 25.22 25.93 26.58 26.99 27.11 27.40 27.76
24.20 26.03 27.06 27.91 28.36 28.72 29.17 29.43 29.66 30.00
25.77 27.72 28.80 29.33 29.69 30.02 30.46 30.74 30.90 31.07
27.69 29.67 31.00 31.78 32.33 33.06 33.51 33.68 34.16 34.58
29.27 31.47 32.54 33.15 33.85 34.32 34.45 34.76 34.94 35.15
12.29 13.89 14.80 15.28 15.76 16.27 16.63 16.77 16.81 17.01
15.37 16.84 17.72 18.67 19.17 19.46 19.74 19.93 20.12 20.53
18.26 19.77 20.75 21.98 22.46 22.69 22.93 23.11 23.12 23.15
20.23 21.97 22.80 23.06 23.76 24.55 24.85 25.11 25.53 25.57
22.40 24.42 25.53 26.17 26.53 26.77 26.96 27.10 27.35 27.37
24.45 25.93 27.09 27.56 28.20 29.61 29.62 30.27 30.45 30.56
26.71 28.36 29.30 29.86 30.52 30.89 30.95 31.03 31.11 31.17
28.51 29.69 30.65 31.03 31.87 32.42 32.67 33.00 33.11 33.45
30.62 32.33 33.51 34.28 34.94 35.71 36.03 36.34 36.48 36.49
32.16 33.85 34.58 35.14 36.15 36.76 36.92 37.37 37.87 37.96
""",
    "0.20": """
 6.72  8.13  9.07  9.66 10.17 10.59 10.95 11.28 11.64 11.89
 9.37 10.92 11.90 12.50 12.89 13.38 13.84 14.15 14.41 14.66
11.59 13.43 14.43 15.16 15.72 16.24 16.69 16.95 17.32 17.42
13.72 15.59 16.67 17.53 18.17 18.52 18.84 19.12 19.43 19.67
15.51 17.59 18.76 19.43 20.02 20.53 20.91 21.21 21.59 21.70
17.39 19.49 20.65 21.37 22.07 22.57 22.90 23.12 23.38 23.63
19.11 21.24 22.42 23.20 24.13 24.68 25.00 25.31 25.76 26.03
20.86 23.09 24.30 25.14 25.76 26.27 26.59 27.06 27.41 27.58
22.38 24.80 26.10 26.88 27.47 28.05 28.40 28.79 29.16 29.51
23.95 26.33 27.50 28.50 29.13 29.52 30.07 30.43 30.87 31.17
 8.22  9.71 10.66 11.34 11.93 12.30 12.68 12.92 13.21 13.61
10.98 12.55 13.46 14.22 14.78 15.37 15.81 16.13 16.44 16.69
13.47 15.25 16.36 17.08 17.51 18.08 18.44 18.89 19.01 19.35
15.67 17.61 18.54 19.21 19.80 20.22 20.53 21.06 21.31 21.55
17.66 19.50 20.63 21.40 21.72 22.19 22.72 23.01 23.24 23.67
19.55 21.44 22.64 23.19 23.75 24.28 24.46 24.75 24.96 25.02
21.33 23.31 24.75 25.38 26.10 26.47 26.87 27.15 27.37 27.74
23.19 25.23 26.39 27.19 27.63 28.09 28.49 28.70 28.83 29.02
24.91 26.92 28.10 28.93 29.64 30.29 30.87 31.09 31.39 31.67
26.38 28.56 29.62 30.48 31.23 31.96 32.20 32.38 32.72 32.90
 9.77 11.34 12.31 12.99 13.61 13.87 14.25 14.37 14.73 14.86
12.59 14.22 15.39 16.14 16.69 17.00 17.18 17.53 17.65 17.83
15.28 17.08 18.10 18.91 19.35 19.70 20.00 20.21 20.53 20.72
17.67 19.22 20.25 21.19 21.55 21.88 22.18 22.52 22.77 22.82
19.51 21.42 22.28 23.04 23.67 24.20 24.47 24.79 24.94 25.28
21.47 23.21 24.28 24.76 25.02 25.70 26.07 26.43 26.73 26.95
23.36 25.47 26.47 27.20 27.74 28.21 28.40 28.63 29.09 29.29
25.26 27.19 28.10 28.70 29.02 29.41 29.62 29.91 30.11 30.46
26.96 28.98 30.34 31.13 31.67 31.89 32.26 32.84 33.14 33.51
28.62 30.50 31.97 32.39 32.90 33.20 33.90 34.33 34.53 34.76
11.94 13.61 14.31 14.80 15.26 15.76 15.87 16.23 16.33 16.63
14.92 16.69 17.41 17.72 18.27 19.06 19.17 19.23 19.54 19.74
17.60 19.35 20.02 20.64 21.23 21.98 22.19 22.54 22.90 22.93
19.82 21.55 22.27 22.80 23.06 23.76 23.97 24.55 24.78 24.85
21.75 23.67 24.60 25.18 25.76 26.29 26.42 26.53 26.65 26.67
23.80 25.02 26.24 26.77 27.27 27.76 28.12 28.48 28.56 28.80
26.16 27.74 28.50 29.17 29.66 30.52 30.66 30.89 30.93 30.95
27.71 29.02 29.71 30.20 30.78 31.03 31.80 32.42 32.42 32.47
29.67 31.67 32.52 33.28 33.81 34.81 35.22 35.54 35.71 36.03
31.38 32.90 34.12 34.68 35.00 36.15 36.76 36.92 37.14 37.37
""",
    "0.25": """
 6.35  7.79  8.70  9.22  9.71 10.06 10.45 10.89 11.16 11.30
 8.96 10.50 11.47 12.13 12.56 12.94 13.29 13.76 14.03 14.22
11.17 12.96 13.96 14.58 15.13 15.54 15.93 16.47 16.79 16.96
13.22 15.16 16.14 16.94 17.52 17.97 18.34 18.67 18.84 19.04
14.98 16.98 18.12 18.87 19.47 19.90 20.47 20.74 21.00 21.44
16.77 18.88 20.03 20.83 21.41 21.83 22.28 22.58 22.83 23.04
18.45 20.69 21.81 22.73 23.49 24.19 24.60 24.87 25.08 25.60
20.15 22.51 23.56 24.42 25.11 25.61 25.95 26.43 26.59 26.90
21.69 24.08 25.45 26.19 26.79 27.33 27.78 28.23 28.54 28.99
23.29 25.72 26.97 27.69 28.55 29.13 29.48 29.90 30.30 30.75
 7.86  9.29 10.12 10.93 11.37 11.82 12.20 12.65 12.79 13.09
10.55 12.19 12.97 13.84 14.32 14.92 15.28 15.48 15.87 16.34
13.04 14.65 15.60 16.51 17.08 17.39 17.76 18.08 18.32 18.72
15.19 17.00 18.10 18.72 19.14 19.63 20.10 20.50 20.98 21.23
17.12 18.94 20.02 20.81 21.45 21.72 22.10 22.69 22.98 23.15
18.97 20.89 21.92 22.66 23.09 23.42 23.96 24.28 24.46 24.75
20.75 22.78 24.24 24.93 25.66 26.03 26.28 26.56 26.87 27.21
22.56 24.54 25.71 26.50 27.01 27.51 27.74 28.09 28.48 28.70
24.18 26.28 27.42 28.27 29.03 29.67 30.34 30.79 30.93 31.13
25.77 27.75 29.18 30.02 30.83 31.40 31.92 32.20 32.38 32.72
 9.32 10.94 11.86 12.66 13.09 13.51 13.85 14.16 14.37 14.70
12.21 13.85 14.94 15.48 16.34 16.55 16.80 16.82 17.06 17.34
14.66 16.56 17.40 18.12 18.72 19.01 19.40 19.73 20.02 20.50
17.04 18.73 19.64 20.52 21.23 21.71 21.95 22.24 22.56 22.79
18.96 20.83 21.75 22.69 23.15 23.82 24.20 24.43 24.77 24.83
20.93 22.70 23.49 24.35 24.75 25.02 25.58 25.83 26.30 26.68
22.85 24.93 26.05 26.66 27.21 27.75 27.99 28.36 28.61 29.09
24.56 26.51 27.52 28.10 28.70 29.01 29.46 29.69 29.93 30.11
26.31 28.28 29.67 30.81 31.13 31.73 32.26 32.84 33.14 33.28
27.80 30.07 31.40 32.20 32.72 33.00 33.20 34.02 34.37 34.68
11.44 13.09 14.02 14.63 14.89 15.29 15.76 16.13 16.17 16.23
14.34 16.34 16.81 17.18 17.61 17.83 17.85 18.32 18.67 19.06
17.08 18.72 19.58 20.45 20.72 21.27 21.98 22.46 22.54 22.57
19.22 21.23 22.07 22.61 22.89 23.17 23.77 23.97 24.55 24.78
21.51 23.15 24.36 24.82 25.18 25.76 25.98 26.42 26.43 26.53
23.12 24.75 25.73 26.58 26.99 27.44 27.56 28.00 28.12 28.56
25.67 27.21 28.21 28.80 29.43 29.86 30.38 30.55 30.71 30.89
27.10 28.70 29.53 30.02 30.74 31.01 31.80 32.42 32.42 32.47
29.12 31.13 32.52 33.25 33.62 34.65 34.81 35.22 35.54 35.71
30.86 32.72 33.54 34.58 34.94 35.58 36.15 36.91 36.92 37.14
""",
}
_BP_DOUBLE_MAX: dict[str, str] = {
    "0.05": """
 8.78  9.14
11.69 12.33
14.05 14.76
16.17 16.95
17.94 18.85
19.92 20.89
21.79 22.81
23.53 24.55
25.19 26.40
26.66 27.79
10.17 10.91
13.27 14.19
15.80 16.82
17.88 19.07
19.74 20.95
21.90 23.27
23.77 25.02
25.51 26.83
27.28 28.78
28.75 30.16
11.52 12.53
14.69 16.04
17.36 18.79
19.51 20.89
21.57 23.04
23.83 25.22
25.46 26.92
27.32 28.98
29.20 30.82
30.84 32.46
13.74 15.02
16.79 18.11
19.38 20.81
21.25 22.81
24.00 25.46
26.07 27.63
28.02 29.57
29.60 31.32
31.72 33.32
33.86 35.47
""",
    "0.10": """
 8.05  8.63
10.86 11.71
13.26 14.14
15.23 16.27
17.06 18.14
19.06 20.22
20.76 22.03
22.42 23.71
24.24 25.66
25.64 27.05
 9.52 10.39
12.59 13.66
14.85 16.07
17.00 18.38
18.91 20.30
21.01 22.55
22.80 24.34
24.56 26.10
26.48 27.99
27.82 29.46
10.83 12.06
14.15 15.33
16.64 18.04
18.75 20.30
20.68 22.22
23.25 24.66
24.75 26.47
26.54 28.24
28.33 30.02
29.90 31.58
13.07 14.53
16.19 17.80
18.75 20.42
20.75 22.35
23.16 24.81
25.55 27.28
27.23 28.87
29.01 30.62
30.81 32.74
32.82 34.51
""",
    "0.15": """
 7.46  8.20
10.16 11.15
12.40 13.58
14.58 15.88
16.49 17.80
18.23 19.66
20.00 21.46
21.70 23.31
23.38 24.99
24.90 26.62
 8.88  9.91
11.70 12.81
14.23 15.59
16.37 17.83
18.42 19.96
20.30 21.86
22.04 23.81
23.87 25.63
25.81 27.53
27.23 29.06
10.39 11.67
13.18 14.58
15.87 17.41
18.24 19.82
20.10 21.76
22.27 23.97
24.26 26.10
25.88 27.80
27.78 29.78
29.36 31.47
12.37 13.83
15.41 17.01
18.26 19.86
20.39 21.95
22.49 24.50
24.55 26.68
26.75 28.76
28.51 30.40
30.62 32.71
32.17 34.25
""",
    "0.20": """
 6.96  7.67
 9.66 10.46
11.84 12.79
13.94 15.05
15.74 16.80
17.62 18.76
19.30 20.56
21.09 22.45
22.55 24.00
24.17 25.60
 8.43  9.27
11.16 12.15
13.66 14.73
15.79 17.04
17.76 19.11
19.69 21.04
21.46 22.76
23.28 24.68
25.04 26.40
26.51 28.02
 9.94 10.93
12.68 13.87
15.31 16.65
17.73 19.12
19.59 20.84
21.56 23.09
23.40 25.03
25.31 26.91
27.02 28.54
28.67 30.31
12.02 13.16
14.92 16.52
17.60 18.89
19.90 21.27
21.75 23.39
23.80 25.17
26.16 27.71
27.71 29.30
29.67 31.67
31.40 32.99
""",
    "0.25": """
 6.55  7.09
 9.16  9.80
11.31 12.01
13.36 14.16
15.12 15.93
16.94 17.92
18.60 19.61
20.30 21.38
21.81 22.81
23.43 24.43
 8.01  8.69
10.67 11.49
13.15 13.99
15.28 16.13
17.14 18.11
19.10 20.02
20.84 21.81
22.62 23.60
24.28 25.40
25.80 27.01
 9.37 10.24
12.25 13.02
14.67 15.64
17.13 18.17
18.97 19.92
20.97 22.08
22.89 24.38
24.61 25.76
26.38 27.55
27.91 29.13
11.50 12.27
14.34 15.41
17.08 18.03
19.22 20.34
21.51 22.39
23.12 24.27
25.67 26.77
27.12 28.29
29.12 30.57
30.87 32.20
""",
}

_BP_TRIMS = ("0.05", "0.10", "0.15", "0.20", "0.25")
_BP_LEVELS = (0.10, 0.05, 0.025, 0.01)
_BP_DOUBLE_MAX_M = {"0.05": 5, "0.10": 5, "0.15": 5, "0.20": 3, "0.25": 2}


def _bp_table(text: str) -> FloatArray:
    rows = [[float(v) for v in line.split()] for line in text.strip().splitlines()]
    a = np.asarray(rows)
    return a.reshape(4, 10, a.shape[1])


_BP_CV: dict[str, dict[str, FloatArray]] = {
    "sup_f": {trim: _bp_table(text) for trim, text in _BP_SUP_F.items()},
    "sequential": {trim: _bp_table(text) for trim, text in _BP_SEQUENTIAL_F.items()},
    "double_max": {trim: _bp_table(text) for trim, text in _BP_DOUBLE_MAX.items()},
}


def _bp_trim_key(trim: float) -> str:
    for key in _BP_TRIMS:
        if abs(trim - float(key)) < 1e-12:
            return key
    raise TimeSeriesInputError(
        f"trim must be one of {', '.join(_BP_TRIMS)} (the trimmings Bai and Perron "
        f"tabulate), not {trim}"
    )


def _bp_level_index(alpha: float) -> int:
    for i, level in enumerate(_BP_LEVELS):
        if abs(alpha - level) < 1e-12:
            return i
    raise TimeSeriesInputError(
        f"alpha must be one of {_BP_LEVELS} (the levels Bai and Perron tabulate), not {alpha}"
    )


def bai_perron_critical_value(
    table: Literal["sup_f", "sequential", "ud_max", "wd_max"],
    *,
    trim: float,
    q: int,
    alpha: float,
    breaks: int | None = None,
) -> float:
    """A critical value from Bai and Perron (2003b).

    ``"sup_f"`` with ``breaks=k`` is supF_T(k)'s; ``"sequential"`` with
    ``breaks=l + 1`` is supF_T(l+1 | l)'s; ``"ud_max"`` and ``"wd_max"`` are the double
    maximum tests' over the table's own maximum number of breaks (``breaks`` is then
    not given). Raises for a combination the tables do not hold: nothing is
    extrapolated.
    """
    key = _bp_trim_key(trim)
    level = _bp_level_index(alpha)
    nq = _int_arg(q, "q", 1)
    if nq > 10:
        raise TimeSeriesInputError(f"the tables cover q = 1 .. 10 changing regressors, not {nq}")
    if table in ("ud_max", "wd_max"):
        if breaks is not None:
            raise TimeSeriesInputError("the double maximum tables take no number of breaks")
        return float(_BP_CV["double_max"][key][level, nq - 1, 0 if table == "ud_max" else 1])
    if table not in ("sup_f", "sequential"):
        raise TimeSeriesInputError(f"no Bai-Perron table named {table!r}")
    cv = _BP_CV[table][key]
    if breaks is None:
        raise TimeSeriesInputError(f"the {table} table needs the number of breaks")
    k = _int_arg(breaks, "breaks", 1)
    if k > cv.shape[2]:
        raise TimeSeriesInputError(
            f"the {table} table for trimming {key} covers 1 .. {cv.shape[2]} breaks, not {k}"
        )
    return float(cv[level, nq - 1, k - 1])


def _segment_ssr(y: FloatArray, z: FloatArray, h: int) -> FloatArray:
    """``S[i, j]``: the SSR of OLS of ``y[i..j]`` on ``z[i..j]``, for ``j - i + 1 >= h``.

    Infinite where the segment is shorter than ``h``. Cross-products are accumulated
    forward from each start (never as differences of long running sums); when ``z``
    holds a constant column, ``y`` and the other columns are first centred, which
    leaves every SSR unchanged and keeps the sums small.
    """
    n, q = z.shape
    has_constant = any(np.ptp(z[:, j]) == 0 and z[0, j] != 0 for j in range(q))
    if has_constant:
        y = y - y.mean()
        z = np.column_stack(
            [z[:, j] if np.ptp(z[:, j]) == 0 else z[:, j] - z[:, j].mean() for j in range(q)]
        )
    scale = max(float(y @ y), np.finfo(float).tiny)
    out = np.full((n, n), np.inf)
    for i in range(n - h + 1):
        zi, yi = z[i:], y[i:]
        zz = np.cumsum(zi[:, :, None] * zi[:, None, :], axis=0)[h - 1 :]
        zy = np.cumsum(zi * yi[:, None], axis=0)[h - 1 :]
        yy = np.cumsum(yi * yi)[h - 1 :]
        # The check is on the moment matrices scaled to unit diagonal, so it does not
        # depend on the units of a column (ADR 0011, amendment for #25); the solve below
        # is on the matrices as they are.
        diag = np.einsum("tii->ti", zz)
        safe = np.where(diag > 0, diag, 1.0)
        root = np.sqrt(safe)
        eig = np.linalg.eigvalsh(zz / (root[:, :, None] * root[:, None, :]))
        singular = (eig[:, 0] <= 1e-10 * eig[:, -1]) | np.any(diag <= 0, axis=1)
        if np.any(singular):
            end = i + h - 1 + int(np.argmax(singular))
            raise TimeSeriesInputError(
                f"the regressors are rank deficient on observations {i}..{end}, a segment "
                "at least as long as the minimum; the break model is not identified"
            )
        coef = np.linalg.solve(zz, zy[:, :, None])[:, :, 0]
        ssr = yy - np.sum(coef * zy, axis=1)
        if np.any(ssr < -1e-9 * scale):
            raise TimeSeriesInputError("segment sums of squares lost precision; rescale y and z")
        out[i, i + h - 1 :] = np.maximum(ssr, 0.0)
    return out


def _optimal_partitions(s: FloatArray, max_breaks: int) -> list[tuple[float, tuple[int, ...]]]:
    """Global SSR minimizers for 1 .. ``max_breaks`` breaks, by dynamic programming.

    Bai and Perron (2003a): with ``best_m[j]`` the least SSR of ``y[0..j]`` in ``m + 1``
    segments, ``best_m[j] = min_c best_{m-1}[c - 1] + S[c, j]``. Returns, for each
    ``m``, the least SSR of the whole sample and the break indices (the first
    observation of each new regime). Ties go to the earliest break.
    """
    n = s.shape[0]
    best = s[0].copy()
    starts: list[np.ndarray] = []
    out: list[tuple[float, tuple[int, ...]]] = []
    for _ in range(max_breaks):
        total = best[:-1, None] + s[1:, :]
        choice = np.argmin(total, axis=0)
        best = total[choice, np.arange(n)]
        starts.append(choice + 1)
        cut: list[int] = []
        j = n - 1
        for start in reversed(starts):
            c = int(start[j])
            cut.append(c)
            j = c - 1
        out.append((float(best[n - 1]), tuple(sorted(cut))))
    return out


@dataclass(frozen=True)
class BreakTest:
    """One Bai-Perron test against its critical value at the result's ``alpha``.

    For supF_T(k), ``breaks`` is ``k`` and ``break_indices`` the global minimizer with
    ``k`` breaks. For the sequential supF_T(l+1 | l), ``breaks`` is ``l + 1`` and
    ``break_indices`` the ``l`` global breaks plus the added one; ``statistic`` is None
    when no segment is long enough (``2 h``) to hold another break. ``bandwidths`` are
    the automatic bandwidths of the HAC long-run covariances behind a robust statistic:
    one per regime with regime-specific variances, else one for the sample (for a
    sequential test, for the segment it was computed on); empty when not robust.
    """

    breaks: int
    statistic: float | None
    critical_value: float
    rejected: bool
    break_indices: tuple[int, ...]
    bandwidths: tuple[float, ...]


@dataclass(frozen=True)
class BaiPerronResult:
    """Bai and Perron's multiple-break analysis of a pure structural change model.

    ``y_t = z_t' delta_j + u_t`` in regime ``j``; every coefficient may change at each
    break. ``ssr[m]`` is the least SSR with ``m`` breaks (``m = 0 .. max_breaks``),
    ``partitions[m - 1]`` its break indices. A break index is the first observation of
    a new regime (0-based), which equals Bai and Perron's 1-based date ``T_j`` of the
    last observation of the regime before it. ``sup_f`` holds supF_T(k) for
    ``k = 1 .. max_breaks``; ``ud_max`` and ``wd_max`` are over ``k = 1 ..
    double_max_breaks``, the maximum the tables assume, and are None when
    ``max_breaks`` is smaller. ``sequential`` holds supF_T(l+1 | l) at the global
    ``l``-break partitions. ``n_breaks`` is chosen by the sequential tests at ``alpha``
    (Bai and Perron 1998, 2003a): add a break while supF_T(l+1 | l) rejects, starting
    from supF_T(1). ``break_indices`` are the global minimizer for ``n_breaks``.

    ``robust`` says how the F statistics were formed. False (:func:`bai_perron`): errors
    serially uncorrelated and homoskedastic, one variance across regimes. True
    (:func:`bai_perron_robust`): a HAC long-run covariance of the scores, with
    ``prewhiten``, ``regime_variances``, ``kernel`` and ``bandwidth_rule`` recording the
    caller's options. The break dates do not depend on it: they are the global SSR
    minimizers either way.
    """

    n_obs: int
    n_regressors: int
    trim: float
    min_segment: int
    max_breaks: int
    alpha: float
    ssr: tuple[float, ...]
    partitions: tuple[tuple[int, ...], ...]
    sup_f: tuple[BreakTest, ...]
    ud_max: float | None
    ud_max_critical_value: float | None
    wd_max: float | None
    wd_max_critical_value: float | None
    double_max_breaks: int
    sequential: tuple[BreakTest, ...]
    n_breaks: int
    break_indices: tuple[int, ...]
    distribution: str
    assumptions: str
    #: False from :func:`bai_perron`: the F statistics assume serially uncorrelated,
    #: homoskedastic errors, so on autocorrelated macro series they find too many
    #: breaks, and a caller reports this beside every break date (ADR 0011, amendment
    #: of 2026-12-09, accepted by the owner). True from :func:`bai_perron_robust`.
    robust: bool
    #: AR(1) prewhitening of the scores before the kernel estimate; None when not robust.
    prewhiten: bool | None
    #: Error variances (long-run covariances, when robust) estimated regime by regime;
    #: False for one across regimes, which is always the case when not robust.
    regime_variances: bool
    #: The HAC kernel and the bandwidth rule; None when not robust.
    kernel: str | None
    bandwidth_rule: str | None


# --------------------------------------------------------------------------------------
# The HAC long-run covariance behind the robust Bai-Perron (rtrimble13/fu#25)

Kernel = Literal["quadratic-spectral"]
BandwidthRule = Literal["andrews-ar1"]

#: Andrews (1991): the quadratic-spectral kernel's constant in the AR(1) plug-in
#: bandwidth ``1.3221 (alpha(2) T)^(1/5)``, as in Perron's ``bandw``.
_QS_BANDWIDTH_CONSTANT = 1.3221
#: An AR(1) or VAR(1) root this close to 1 leaves the bandwidth or the recolouring
#: undefined to working precision: refused, not computed.
_UNIT_ROOT_TOLERANCE = 1e-8


def _qs_kernel(x: FloatArray) -> FloatArray:
    """The quadratic-spectral kernel at ``x > 0`` (Andrews 1991).

    ``k(x) = 25 / (12 pi^2 x^2) (sin(6 pi x/5) / (6 pi x/5) - cos(6 pi x/5))``, written
    with ``d = 6 pi x / 5`` as ``3 (sin d / d - cos d) / d^2`` (Perron's ``kern``). Below
    ``d = 1e-3`` its Taylor series ``1 - d^2/10 + d^4/280`` is used instead: the two
    agree to rounding there, and the closed form loses digits to cancellation.
    """
    d: FloatArray = 6.0 * math.pi * np.asarray(x, dtype=float) / 5.0
    out: FloatArray = np.empty_like(d)
    small = d < 1e-3
    ds = d[small]
    out[small] = 1.0 - ds * ds / 10.0 + ds**4 / 280.0
    dl = d[~small]
    out[~small] = 3.0 * (np.sin(dl) / dl - np.cos(dl)) / (dl * dl)
    return out


def _andrews_ar1_bandwidth(v: FloatArray) -> float:
    """Andrews' (1991) AR(1) plug-in bandwidth for the quadratic-spectral kernel.

    Each column of ``v`` (``T`` rows) is fitted as an AR(1) without a constant,
    ``rho_a`` with innovation variance ``sigma_a^2 = SSR / (T - 1)``; then
    ``alpha(2) = sum 4 rho_a^2 sigma_a^4 / (1 - rho_a)^8 / sum sigma_a^4 / (1 - rho_a)^4``
    with every column weighted equally, and the bandwidth is
    ``1.3221 (alpha(2) T)^(1/5)``. Equal weights, no constant in the AR(1) and the
    ``T - 1`` divisor follow Perron's ``bandw`` (mbreaks, ``Utilities.R``).
    """
    n, d = v.shape
    num = 0.0
    den = 0.0
    for a in range(d):
        current, lagged = v[1:, a], v[:-1, a]
        sxx = float(lagged @ lagged)
        if sxx == 0.0:
            raise TimeSeriesInputError(
                "a column of the scores is zero; its AR(1) bandwidth is undefined"
            )
        rho = float(lagged @ current) / sxx
        if abs(1.0 - rho) <= _UNIT_ROOT_TOLERANCE:
            raise TimeSeriesInputError(
                f"a column of the scores has an AR(1) coefficient of {rho:.10g}, a unit "
                "root: Andrews' bandwidth is undefined"
            )
        e = current - rho * lagged
        s2 = float(e @ e) / (n - 1)
        num += 4.0 * rho * rho * s2 * s2 / (1.0 - rho) ** 8
        den += s2 * s2 / (1.0 - rho) ** 4
    if den <= 0.0:
        raise TimeSeriesInputError("the scores have no variation; their bandwidth is undefined")
    bandwidth = float(_QS_BANDWIDTH_CONSTANT * (num / den * n) ** 0.2)
    if not math.isfinite(bandwidth):
        raise TimeSeriesInputError("the scores' AR(1) bandwidth is not finite")
    return bandwidth


def _kernel_long_run(v: FloatArray) -> tuple[FloatArray, float]:
    """``(sum_t v_t v_t' + sum_j k(j/S) (Gamma_j + Gamma_j')) / (T - d)`` and ``S``.

    ``Gamma_j = sum_t v_{t+j} v_t'`` over every lag ``j = 1 .. T - 1`` (the
    quadratic-spectral kernel has no truncation), ``k`` the quadratic-spectral kernel,
    ``S`` Andrews' AR(1) plug-in bandwidth, and the divisor ``T - d`` (``d`` columns)
    Perron's small-sample correction (``jhatpr``). A bandwidth of exactly zero (every
    column's AR(1) coefficient zero) weights every lag by the kernel's limit, zero.
    """
    n, d = v.shape
    if n - d < 1:
        raise TimeSeriesInputError(
            f"{n} scores are too few for a long-run covariance of {d} columns"
        )
    bandwidth = _andrews_ar1_bandwidth(v)
    lags = np.arange(1, n, dtype=float)
    weights = np.zeros(n - 1) if bandwidth == 0.0 else _qs_kernel(lags / bandwidth)
    out = v.T @ v
    for lag in range(1, n):
        gamma = v[lag:].T @ v[:-lag]
        out = out + weights[lag - 1] * (gamma + gamma.T)
    return np.asarray(out / (n - d)), bandwidth


def _hac(scores: FloatArray, prewhiten: bool) -> tuple[FloatArray, float]:
    """The long-run covariance of ``scores`` (``z_t u_t``), and the bandwidth used.

    Without prewhitening, :func:`_kernel_long_run` of the scores. With it (Andrews and
    Monahan 1992): a VAR(1) without a constant, ``v_t = B v_{t-1} + v*_t``, fitted
    equation by equation by OLS; the kernel estimate ``J*`` of its residuals (bandwidth
    from them); recoloured, ``(I - B)^-1 J* (I - B)^-1'``. As Perron's ``correct``: no
    constant in the VAR and no bound on ``B``'s eigenvalues (Andrews and Monahan's
    0.97 adjustment is not applied); an eigenvalue within 1e-8 of 1 is refused.
    """
    if not prewhiten:
        return _kernel_long_run(scores)
    d = scores.shape[1]
    lagged, current = scores[:-1], scores[1:]
    scaled = _scaled_for_rank(lagged)
    if lagged.shape[0] <= d or scaled is None or int(np.linalg.matrix_rank(scaled)) < d:
        raise TimeSeriesInputError(
            "the scores cannot be prewhitened: their lagged values are rank deficient"
        )
    # Column a holds equation a's coefficients; by least squares rather than Perron's
    # normal equations, which agree to rounding and lose less of it.
    coef = np.linalg.lstsq(lagged, current, rcond=None)[0]
    b = coef.T
    if np.min(np.abs(1.0 - np.linalg.eigvals(b))) <= _UNIT_ROOT_TOLERANCE:
        raise TimeSeriesInputError(
            "the prewhitening VAR(1) of the scores has a unit root; it cannot be recoloured"
        )
    inner, bandwidth = _kernel_long_run(current - lagged @ coef)
    recolour = np.linalg.inv(np.eye(d) - b)
    return np.asarray(recolour @ inner @ recolour.T), bandwidth


@dataclass(frozen=True)
class _RobustOptions:
    prewhiten: bool
    regime_variances: bool


def _robust_f(
    y: FloatArray, z: FloatArray, breaks: tuple[int, ...], opts: _RobustOptions
) -> tuple[float, tuple[float, ...]]:
    """The HAC-robust F statistic for ``breaks`` against none, and its bandwidths.

    Bai and Perron (1998, 2003a), as Perron's ``pftest`` and ``pvdel`` with ``p = 0``
    (pure structural change), ``robust = 1`` and ``hetdat = 1``: with ``delta`` the
    regimes' OLS coefficients, ``R`` their successive differences and
    ``V = (Zbar'Zbar)^-1 H (Zbar'Zbar)^-1``, ``H`` block diagonal with
    ``T_j Omega_j`` for regime ``j`` of ``T_j`` observations,
    ``F = (T - (k + 1) q) / (T k) delta' R' (R V R')^-1 R delta``. ``Omega_j`` is the
    HAC long-run covariance of ``z_t u_t`` over regime ``j`` (regime-specific variances,
    ``hetvar = 1``) or over the whole sample (``hetvar = 0``), ``u_t`` the residuals of
    the regimes' fits. Divided by ``k`` as the non-robust supF(k), so the same tables
    apply (ADR 0011, amendment item 12).
    """
    n, q = z.shape
    k = len(breaks)
    bounds = (0, *breaks, n)
    segments = list(zip(bounds[:-1], bounds[1:], strict=True))
    deltas: list[FloatArray] = []
    inverses: list[FloatArray] = []
    resid = np.empty(n)
    for a, e in segments:
        beta, res, xtx_inv = _ols_fit(y[a:e], z[a:e])
        deltas.append(beta)
        inverses.append(xtx_inv)
        resid[a:e] = res
    middles: list[FloatArray] = []
    bandwidths: list[float] = []
    if opts.regime_variances:
        for a, e in segments:
            if not np.any(resid[a:e]):
                raise TimeSeriesInputError(
                    f"the regime of observations {a}..{e - 1} is fitted exactly (y is "
                    "constant in it, or z fits it); its long-run variance is undefined, so "
                    "the robust F statistic is too"
                )
            omega, bw = _hac(z[a:e] * resid[a:e, None], opts.prewhiten)
            middles.append((e - a) * omega)
            bandwidths.append(bw)
    else:
        omega, bw = _hac(z * resid[:, None], opts.prewhiten)
        middles = [(e - a) * omega for a, e in segments]
        bandwidths.append(bw)
    dim = (k + 1) * q
    v = np.zeros((dim, dim))
    for j, (inv, mid) in enumerate(zip(inverses, middles, strict=True)):
        v[j * q : (j + 1) * q, j * q : (j + 1) * q] = inv @ mid @ inv
    rsub = np.zeros((k, k + 1))
    for j in range(k):
        rsub[j, j] = -1.0
        rsub[j, j + 1] = 1.0
    r = np.kron(rsub, np.eye(q))
    diff = r @ np.concatenate(deltas)
    try:
        wald = float(diff @ np.linalg.solve(r @ v @ r.T, diff))
    except np.linalg.LinAlgError as exc:
        raise TimeSeriesInputError(
            "the HAC covariance of the coefficient differences is singular; the robust F "
            "statistic is undefined"
        ) from exc
    if not math.isfinite(wald) or wald < 0.0:
        raise TimeSeriesInputError(
            "the HAC covariance of the coefficient differences is not positive definite; "
            "the robust F statistic is undefined"
        )
    return (n - (k + 1) * q) / (n * k) * wald, tuple(bandwidths)


# --------------------------------------------------------------------------------------
# Bai-Perron: the dates, the tests, and the two ways of forming the F statistics


def _sequential_f(
    s: FloatArray,
    breaks: tuple[int, ...],
    n: int,
    h: int,
    q: int,
    f_at: Callable[[int, int, int, float, float], tuple[float, tuple[float, ...]]],
) -> tuple[float | None, int | None, tuple[float, ...]]:
    """supF_T(l+1 | l): the largest one-break F over the segments of a partition.

    In each segment at least ``2 h`` long the added break is the segment's one-break
    SSR minimizer, and ``f_at(a, e, c, ssr0, ssr1)`` forms the F statistic for a break
    at ``c`` in ``[a, e)``, as Perron's ``spflp1``.
    """
    bounds = (0, *breaks, n)
    best: tuple[float, int, tuple[float, ...]] | None = None
    for a, e in zip(bounds[:-1], bounds[1:], strict=True):
        length = e - a
        if length < 2 * h:
            continue
        cand = np.arange(a + h, e - h + 1)
        split = s[a, cand - 1] + s[cand, e - 1]
        pick = int(np.argmin(split))
        ssr1 = float(split[pick])
        ssr0 = float(s[a, e - 1])
        if ssr1 <= 0:
            raise TimeSeriesInputError("a segment fits exactly; its F statistic is undefined")
        f, bandwidths = f_at(a, e, int(cand[pick]), ssr0, ssr1)
        if best is None or f > best[0]:
            best = (f, int(cand[pick]), bandwidths)
    if best is None:
        return None, None, ()
    return best


def _bai_perron(
    y: object,
    z: object,
    *,
    max_breaks: int,
    trim: float,
    alpha: float,
    robust: _RobustOptions | None,
) -> BaiPerronResult:
    yv = _series(y, "y")
    n = len(yv)
    zv = _regressors(z, n, "z")
    q = zv.shape[1]
    if q == 0:
        raise TimeSeriesInputError("z must hold at least one regressor (ones for a mean shift)")
    key = _bp_trim_key(trim)
    level = _bp_level_index(alpha)
    if q > 10:
        raise TimeSeriesInputError(f"the critical values cover q = 1 .. 10, not {q}")
    m_max = _int_arg(max_breaks, "max_breaks", 1)
    table_max = _BP_CV["sup_f"][key].shape[2]
    if m_max > table_max:
        raise TimeSeriesInputError(
            f"with trimming {key} the tables cover at most {table_max} breaks, not {m_max}"
        )
    h = int(math.floor(float(key) * n))
    if h <= q:
        raise TimeSeriesInputError(
            f"the minimum segment floor({key} x {n}) = {h} must exceed the {q} regressors"
        )
    if robust is not None and robust.prewhiten and h < q + 2:
        raise TimeSeriesInputError(
            f"the minimum segment floor({key} x {n}) = {h} must exceed the {q} regressors "
            "by two to prewhiten a regime's scores"
        )
    if (m_max + 1) * h > n:
        raise TimeSeriesInputError(
            f"{n} observations cannot hold {m_max + 1} segments of {h} (trimming {key})"
        )
    _check_bp_rank(zv)
    if robust is not None:
        # The HAC sandwich is computed on z as given (Perron's bandwidth is defined on
        # those scores), so z is also checked as given, as every such procedure is.
        _check_full_rank(zv, "z as given, on which the robust statistics are computed")
    s = _segment_ssr(yv, zv, h)
    ssr0 = float(s[0, n - 1])
    if ssr0 <= 0:
        raise TimeSeriesInputError("y is fitted exactly without breaks; the tests are undefined")
    parts = _optimal_partitions(s, m_max)
    sup_f: list[BreakTest] = []
    for k, (ssr_k, cut) in enumerate(parts, start=1):
        if ssr_k <= 0:
            raise TimeSeriesInputError(f"y is fitted exactly with {k} breaks; F is undefined")
        bandwidths: tuple[float, ...] = ()
        if robust is None:
            f = ((ssr0 - ssr_k) / k) / (ssr_k / (n - (k + 1) * q))
        else:
            f, bandwidths = _robust_f(yv, zv, cut, robust)
        cv = float(_BP_CV["sup_f"][key][level, q - 1, k - 1])
        sup_f.append(BreakTest(k, f, cv, f > cv, cut, bandwidths))
    m_dmax = _BP_DOUBLE_MAX_M[key]
    ud = ud_cv = wd = wd_cv = None
    if m_max >= m_dmax:
        fs = np.array([t.statistic for t in sup_f[:m_dmax]], dtype=float)
        cvs = _BP_CV["sup_f"][key][level, q - 1, :m_dmax]
        ud = float(fs.max())
        wd = float(np.max(cvs[0] / cvs * fs))
        ud_cv = float(_BP_CV["double_max"][key][level, q - 1, 0])
        wd_cv = float(_BP_CV["double_max"][key][level, q - 1, 1])

    def f_at(a: int, e: int, c: int, s0: float, s1: float) -> tuple[float, tuple[float, ...]]:
        if robust is None:
            return (s0 - s1) / (s1 / (e - a - 2 * q)), ()
        return _robust_f(yv[a:e], zv[a:e], (c - a,), robust)

    sequential: list[BreakTest] = [sup_f[0]]
    for ell in range(1, m_max):
        stat, new, bws = _sequential_f(s, parts[ell - 1][1], n, h, q, f_at)
        cv = float(_BP_CV["sequential"][key][level, q - 1, ell])
        cut = parts[ell - 1][1] if new is None else tuple(sorted((*parts[ell - 1][1], new)))
        sequential.append(BreakTest(ell + 1, stat, cv, stat is not None and stat > cv, cut, bws))
    n_breaks = 0
    for test in sequential:
        if not test.rejected:
            break
        n_breaks += 1
    if robust is None:
        assumptions = "errors serially uncorrelated and homoskedastic, one variance across regimes"
    else:
        assumptions = (
            "errors may be serially correlated and heteroskedastic: F statistics from a HAC "
            "long-run covariance of z_t u_t (quadratic-spectral kernel, Andrews' AR(1) "
            "plug-in bandwidth, "
            + (
                "the scores prewhitened by a VAR(1) and recoloured"
                if robust.prewhiten
                else "no prewhitening"
            )
            + "), "
            + (
                "regime-specific long-run covariances"
                if robust.regime_variances
                else "one long-run covariance across regimes"
            )
            + ", regime-specific moment matrices of z; no lagged dependent variable in z"
        )
    return BaiPerronResult(
        n_obs=n,
        n_regressors=q,
        trim=float(key),
        min_segment=h,
        max_breaks=m_max,
        alpha=float(_BP_LEVELS[level]),
        ssr=(ssr0, *(p[0] for p in parts)),
        partitions=tuple(p[1] for p in parts),
        sup_f=tuple(sup_f),
        ud_max=ud,
        ud_max_critical_value=ud_cv,
        wd_max=wd,
        wd_max_critical_value=wd_cv,
        double_max_breaks=m_dmax,
        sequential=tuple(sequential),
        n_breaks=n_breaks,
        break_indices=parts[n_breaks - 1][1] if n_breaks else (),
        distribution=(
            "Bai-Perron (1998) non-standard limits; asymptotic critical values from Bai and "
            f"Perron (2003b), trimming {key}, q = {q}"
        ),
        assumptions=assumptions,
        robust=robust is not None,
        prewhiten=None if robust is None else robust.prewhiten,
        regime_variances=False if robust is None else robust.regime_variances,
        kernel=None if robust is None else "quadratic-spectral",
        bandwidth_rule=None if robust is None else "andrews-ar1",
    )


def bai_perron(
    y: object, z: object, *, max_breaks: int, trim: float, alpha: float
) -> BaiPerronResult:
    """Bai and Perron's (1998, 2003a) multiple structural break tests and estimates.

    ``z`` is the full ``(n, q)`` design whose coefficients may change (a column of ones
    alone is a mean-shift model); there are no regressors with constant coefficients.
    The minimum segment is ``h = floor(trim n)`` observations, as in Perron's code.
    Break dates minimize the total SSR globally, by dynamic programming over the SSR
    of every admissible segment.

    The tests assume errors that are serially uncorrelated and homoskedastic with one
    variance across regimes: ``sigma^2`` is estimated from the alternative's residuals,
    and supF_T(k) = ``((SSR_0 - SSR_k) / k) / (SSR_k / (n - (k + 1) q))``. A persistent
    series meets this only with its own lags in ``z`` (Bai and Perron allow lagged
    dependent variables when errors are uncorrelated). :func:`bai_perron_robust` is the
    version robust to serial correlation and heteroskedasticity.

    Raises for a trimming, ``q``, ``alpha`` or number of breaks the tables do not
    cover, for ``h <= q``, for a sample too short for ``max_breaks + 1`` segments of
    ``h``, and for a design rank deficient on any segment of ``h`` observations.
    """
    return _bai_perron(y, z, max_breaks=max_breaks, trim=trim, alpha=alpha, robust=None)


def bai_perron_robust(
    y: object,
    z: object,
    *,
    max_breaks: int,
    trim: float,
    alpha: float,
    prewhiten: bool,
    regime_variances: bool,
    kernel: Kernel,
    bandwidth: BandwidthRule,
) -> BaiPerronResult:
    """Bai and Perron's tests robust to serially correlated, heteroskedastic errors.

    Bai and Perron's (2003a) ``robust`` option, as Perron's code (mbreaks, ``pftest``,
    ``spflp1``, ``pvdel``, ``correct``) computes it for a pure structural change model.
    The break dates, the minimum segment, the partitions and the sequential procedure
    are :func:`bai_perron`'s, from the same global SSR minimizers; only the F
    statistics change. Each is a Wald statistic on the differences of the regimes'
    coefficients, evaluated at those dates, with a HAC covariance (:func:`_robust_f`),
    scaled by ``(T - (k + 1) q) / (T k)`` so Bai and Perron's tables apply unchanged.

    Every option is stated: ``prewhiten`` (an AR(1), here a VAR(1) of the scores,
    before the kernel estimate, then recoloured; Andrews and Monahan 1992),
    ``regime_variances`` (a long-run covariance per regime, Perron's ``hetvar = 1``,
    or one for the whole sample), ``kernel`` (``"quadratic-spectral"``, the only one
    built) and ``bandwidth`` (``"andrews-ar1"``, Andrews' 1991 AR(1) plug-in, the only
    rule built). The moment matrices of ``z`` are always regime-specific (Perron's
    ``hetdat = 1``, the only value his code allows with ``robust = 1``).

    ``z`` must not hold a lagged dependent variable: with serially correlated errors
    its OLS coefficient is inconsistent, and Perron's documentation says not to use
    the robust option with one. The statistics are invariant to an affine change of
    ``y`` when ``z`` holds a constant, but not to a linear change of ``z``'s columns,
    because Andrews' bandwidth weights each column of the scores equally.

    Raises where :func:`bai_perron` does, for an option that is not stated or not
    built, for a minimum segment too short to prewhiten (``h < q + 2``), and where a
    long-run covariance is undefined (a unit root in the scores' AR(1) or VAR(1), a
    singular covariance of the coefficient differences).
    """
    for name, value in (("prewhiten", prewhiten), ("regime_variances", regime_variances)):
        if not isinstance(value, bool):
            raise TimeSeriesInputError(f"{name} must be stated, True or False, not {value!r}")
    if kernel != "quadratic-spectral":
        raise TimeSeriesInputError(
            f"kernel {kernel!r} is not built; state 'quadratic-spectral' (Andrews 1991, the "
            "kernel of Bai and Perron's robust tests)"
        )
    if bandwidth != "andrews-ar1":
        raise TimeSeriesInputError(
            f"bandwidth rule {bandwidth!r} is not built; state 'andrews-ar1' (Andrews' 1991 "
            "AR(1) plug-in)"
        )
    return _bai_perron(
        y,
        z,
        max_breaks=max_breaks,
        trim=trim,
        alpha=alpha,
        robust=_RobustOptions(prewhiten=prewhiten, regime_variances=regime_variances),
    )


# Brown, Durbin and Evans (1975), "Techniques for testing the constancy of regression
# relationships over time", JRSS B 37(2), 149-192, section 2.3: the boundary lines
# +/- a [sqrt(T-k) + 2 (r-k) / sqrt(T-k)] cross with probability alpha for these a.
_CUSUM_A = {0.10: 0.850, 0.05: 0.948, 0.01: 1.143}


@dataclass(frozen=True)
class CusumResult:
    """The CUSUM of recursive residuals (Brown, Durbin and Evans 1975).

    ``recursive_residuals[j]`` is observation ``k + j``'s one-step prediction error from
    the OLS fit on observations ``0 .. k+j-1``, scaled to the errors' variance.
    ``path[j]`` is their cumulative sum divided by ``sigma``, the sample standard
    deviation of the recursive residuals (Harvey's choice, as statsmodels and gretl;
    Brown, Durbin and Evans divide by ``sqrt(SSR / (T - k))``). ``boundary[j]`` is
    ``a (sqrt(N) + 2 (j + 1) / sqrt(N))``, ``N = T - k``; the path crosses at level
    ``alpha`` if ``|path|`` exceeds it anywhere. ``statistic`` is
    ``max_j |path[j]| / (sqrt(N) (1 + 2 (j + 1) / N))``, which exceeds ``a`` exactly
    when the path crosses; ``p_value`` is ``2 [1 - Phi(3 s) + exp(-4 s^2) Phi(s)]``,
    twice the one-sided probability that Brownian motion crosses the line
    ``s (1 + 2 t)`` on ``[0, 1]`` (a Bonferroni bound, tight at conventional levels),
    capped at 1. ``first_crossing`` is the 0-based observation where it first crosses.
    """

    recursive_residuals: FloatArray
    path: FloatArray
    boundary: FloatArray
    statistic: float
    critical_value: float
    p_value: float
    crossed: bool
    first_crossing: int | None
    alpha: float
    distribution: str
    n_obs: int
    n_regressors: int


def cusum(y: object, x: object, *, alpha: float) -> CusumResult:
    """CUSUM test of the stability of OLS of ``y`` on ``x``; see :class:`CusumResult`.

    ``x`` is the full design (include a column of ones for a constant). Its first ``k``
    rows must be of full rank, to start the recursion. ``alpha`` is 0.10, 0.05 or 0.01,
    the levels Brown, Durbin and Evans give ``a`` for.
    """
    yv = _series(y, "y")
    n = len(yv)
    xv = _regressors(x, n, "x")
    k = xv.shape[1]
    if k == 0:
        raise TimeSeriesInputError("x must hold at least one regressor")
    a = None
    for level, value in _CUSUM_A.items():
        if abs(alpha - level) < 1e-12:
            a = value
    if a is None:
        raise TimeSeriesInputError(f"alpha must be one of {tuple(_CUSUM_A)}, not {alpha}")
    if n - k < 3:
        raise TimeSeriesInputError(f"{n} observations leave fewer than 3 recursive residuals")
    _check_full_rank(xv[:k], f"the first {k} rows of x (where the recursion starts)")
    w = np.empty(n - k)
    for r in range(k, n):
        q_, r_ = np.linalg.qr(xv[:r])
        beta = np.linalg.solve(r_, q_.T @ yv[:r])
        g = np.linalg.solve(r_.T, xv[r])
        w[r - k] = (yv[r] - xv[r] @ beta) / math.sqrt(1.0 + float(g @ g))
    sigma = float(w.std(ddof=1))
    if sigma == 0:
        raise TimeSeriesInputError("the recursive residuals are constant; the test is undefined")
    big_n = n - k
    path = np.cumsum(w) / sigma
    j = np.arange(1, big_n + 1)
    shape = math.sqrt(big_n) * (1.0 + 2.0 * j / big_n)
    stat = float(np.max(np.abs(path) / shape))
    over = np.abs(path) > a * shape
    p = 2.0 * (
        1.0 - stats.norm.cdf(3.0 * stat) + math.exp(-4.0 * stat * stat) * stats.norm.cdf(stat)
    )
    return CusumResult(
        recursive_residuals=_frozen(w),
        path=_frozen(path),
        boundary=_frozen(a * shape),
        statistic=stat,
        critical_value=a,
        p_value=float(min(1.0, p)),
        crossed=bool(over.any()),
        first_crossing=int(k + np.argmax(over)) if over.any() else None,
        alpha=float(alpha),
        distribution=(
            "Brownian motion crossing the line a (1 + 2t): a from Brown, Durbin and Evans "
            "(1975); p-value twice the one-sided crossing probability"
        ),
        n_obs=n,
        n_regressors=k,
    )
