"""The generic time-series layer against published and independent reference values.

ADR 0011, decisions 1 to 4. Every procedure is checked against a value computed
elsewhere: a published table or example, another program's output recorded with its
source (Stata, R, gretl), or statsmodels, which is a test-only dependency (Gate B,
2026-12-06) and the independent reference for HAC, ADF, KPSS, Granger,
Benjamini-Hochberg and CUSUM. Procedures statsmodels does not cover are checked
against a published value where one can be reproduced, against an independent
implementation written here from the paper's formula, and by seeded simulations with
a known truth. Its import isolation is tested in ``test_stubs.py``.

Simulations are seeded and small enough to keep the file to a few seconds; each
rejection-rate check is held to a binomial bound, not to a loosened point value.
"""

from __future__ import annotations

import itertools
import math
import warnings
from collections.abc import Callable

import numpy as np
import pytest
from scipy import signal, stats

from fu.diagnostics import timeseries as ts

sm = pytest.importorskip("statsmodels.api")
from statsmodels.datasets import macrodata  # noqa: E402
from statsmodels.stats import sandwich_covariance  # noqa: E402
from statsmodels.stats.diagnostic import recursive_olsresiduals  # noqa: E402
from statsmodels.stats.multitest import multipletests  # noqa: E402
from statsmodels.tsa.api import VAR  # noqa: E402
from statsmodels.tsa.stattools import adfuller, grangercausalitytests, kpss  # noqa: E402


@pytest.fixture(scope="module")
def macro() -> dict[str, np.ndarray]:
    """statsmodels' bundled US macro data (1959Q1-2009Q3), the series the references use."""
    d = macrodata.load_pandas().data
    return {c: d[c].to_numpy(dtype=float) for c in d.columns}


def _binomial_upper(n: int, p: float, level: float = 0.999) -> int:
    """The count a Binomial(n, p) exceeds with probability at most ``1 - level``."""
    return int(stats.binom.ppf(level, n, p))


# --------------------------------------------------------------------------------------
# OLS with Newey-West and Hodrick errors


def test_newey_west_matches_statas_newey(macro: dict[str, np.ndarray]) -> None:
    """Stata: ``newey g_realinv g_realgdp L.realint, lag(4)`` on the macro data.

    Values as recorded in statsmodels' test results (results_macro_ols_robust.py,
    ``results_newey4``); Stata applies n/(n-k) and refers t to t(199), as fu does.
    """
    g_inv = 400 * np.diff(np.log(macro["realinv"]))
    g_gdp = 400 * np.diff(np.log(macro["realgdp"]))
    lint = macro["realint"][:-1]
    r = ts.ols_newey_west(g_inv, np.column_stack([g_gdp, lint]), lags=4)
    stata_b = [-9.4816727746549, 4.3742216647032, -0.61399696947899]
    stata_se = [1.1859338087713, 0.33125644884286, 0.29582347593197]
    stata_p = [1.036821797e-13, 5.282334606e-29, 0.03922090940364]
    assert r.coefficients == pytest.approx(stata_b, rel=1e-11)
    assert r.std_errors == pytest.approx(stata_se, rel=1e-10)
    assert r.p_values == pytest.approx(stata_p, rel=1e-8)
    assert r.n_obs == 202 and r.lags == 4 and r.distribution == "Student t(199), two-sided"


@pytest.mark.parametrize("lags", [0, 3, 8])
def test_newey_west_matches_statsmodels(lags: int) -> None:
    rng = np.random.default_rng(11)
    x = rng.normal(size=(150, 2))
    e = np.convolve(rng.normal(size=152), [1.0, 0.6, 0.3], "valid")
    y = 0.5 + x @ [0.3, -0.2] + e * (1 + 0.5 * np.abs(x[:, 0]))
    ours = ts.ols_newey_west(y, x, lags=lags)
    ref = sm.OLS(y, sm.add_constant(x)).fit(
        cov_type="HAC", cov_kwds={"maxlags": lags, "use_correction": True}, use_t=True
    )
    np.testing.assert_allclose(ours.coefficients, ref.params, rtol=1e-12)
    np.testing.assert_allclose(ours.covariance, ref.cov_params(), rtol=1e-11)
    np.testing.assert_allclose(ours.p_values, ref.pvalues, rtol=1e-9)


def test_newey_west_lag_rule_is_stated_and_recorded() -> None:
    assert ts.newey_west_lags(100) == 4
    assert ts.newey_west_lags(500) == math.floor(4 * 5 ** (2 / 9))
    y = np.random.default_rng(1).normal(size=500)
    r = ts.ols_newey_west(y, None, lags="nw1994")
    assert r.lags == 5 and r.lag_rule.startswith("nw1994")
    with pytest.raises(ts.TimeSeriesInputError, match="lag rule"):
        ts.ols_newey_west(y, None, lags="auto")


def _hodrick_by_loops(r: np.ndarray, x: np.ndarray, h: int) -> np.ndarray:
    """Hodrick's (1992) 1B covariance written out term by term (Ang and Bekaert 2007, eq. 5).

    ``y_t = r_{t+1} + .. + r_{t+h}`` on ``(1, x_t)``;
    ``S = sum_t eps_{t+1}^2 (sum_{i<h} X_{t-i})(sum_{i<h} X_{t-i})'`` with
    ``eps_{t+1} = r_{t+1} - mean(r)``, ``V = Z^-1 S Z^-1``, ``Z = sum_t X_t X_t'``.
    """
    big_t = len(r)
    n = big_t - h + 1
    design = [np.array([1.0, x[t]]) for t in range(big_t)]
    z = sum(np.outer(design[t], design[t]) for t in range(n))
    eps = [r[t] - sum(r) / big_t for t in range(big_t)]
    s = np.zeros((2, 2))
    for t in range(h - 1, big_t):
        summed = sum(design[t - i] for i in range(h))
        s += eps[t] ** 2 * np.outer(summed, summed)
    z_inv = np.linalg.inv(z)
    return np.asarray(z_inv @ s @ z_inv)


@pytest.mark.parametrize("h", [1, 3, 12])
def test_hodrick_covariance_matches_the_formula_written_out(h: int) -> None:
    rng = np.random.default_rng(5)
    x = np.cumsum(rng.normal(size=90)) * 0.1
    r = 0.01 + 0.05 * rng.normal(size=90)
    ours = ts.ols_hodrick(r, x, horizon=h)
    np.testing.assert_allclose(ours.covariance, _hodrick_by_loops(r, x, h), rtol=1e-11)
    summed = np.array([r[t : t + h].sum() for t in range(90 - h + 1)])
    slope = np.polyfit(x[: 90 - h + 1], summed, 1)
    assert ours.coefficients == pytest.approx(slope[::-1], rel=1e-10)
    assert ours.n_obs == 90 - h + 1 and ours.horizon == h and ours.lags == h - 1


def test_hodrick_with_one_period_is_whites_covariance_with_the_nulls_residuals() -> None:
    rng = np.random.default_rng(6)
    x = rng.normal(size=60)
    r = rng.normal(size=60)
    design = np.column_stack([np.ones(60), x])
    e = r - r.mean()
    bread = np.linalg.inv(design.T @ design)
    white = bread @ (design.T * e**2) @ design @ bread
    np.testing.assert_allclose(ts.ols_hodrick(r, x, horizon=1).covariance, white, rtol=1e-12)


def test_hodrick_holds_its_size_where_overlapping_newey_west_does_not() -> None:
    """A persistent predictor and unpredictable returns: the null is true.

    Hodrick's 1B errors were built for this case; Newey-West with ``h - 1`` lags is
    known to over-reject in it (Ang and Bekaert 2007). 300 seeded samples of 240
    periods, horizon 12, predictor AR(1) at 0.95.
    """
    rng = np.random.default_rng(20261209)
    reps, big_t, h = 300, 240, 12
    hodrick = newey = 0
    for _ in range(reps):
        shocks = rng.normal(size=big_t + 100)
        x = np.zeros(big_t + 100)
        for t in range(1, big_t + 100):
            x[t] = 0.95 * x[t - 1] + shocks[t]
        x = x[100:]
        r = rng.normal(size=big_t)
        hodrick += ts.ols_hodrick(r, x, horizon=h).p_values[1] < 0.05
        summed = np.convolve(r, np.ones(h), "valid")
        newey += ts.ols_newey_west(summed, x[: len(summed)], lags=h - 1).p_values[1] < 0.05
    assert hodrick <= _binomial_upper(reps, 0.05)
    assert newey > _binomial_upper(reps, 0.05)


# --------------------------------------------------------------------------------------
# ADF and KPSS


@pytest.mark.parametrize(
    ("series", "trend", "lags", "stat", "p", "stat_tol", "p_rel"),
    [
        # Stata ``dfuller``, as recorded in statsmodels' test_stattools.py (CheckADF):
        # statistic and p-value to eight significant figures or decimals.
        ("realgdp", "c", 4, 0.97505319, 0.99399563, 1e-8, 1e-8),
        ("realgdp", "ct", 4, -1.8566374, 0.67682968, 1e-8, 1e-8),
        ("infl", "c", 1, -4.3346988, 0.00038661, 2.5e-7, 5e-6),
        ("infl", "ct", 1, -4.425093, 0.00199633, 2.5e-7, 5e-6),
    ],
)
def test_adf_matches_statas_dfuller(
    macro: dict[str, np.ndarray],
    series: str,
    trend: str,
    lags: int,
    stat: float,
    p: float,
    stat_tol: float,
    p_rel: float,
) -> None:
    """Stata held these series in single precision (its default ``float`` type). On
    the double-precision data fu's statistic is 1.6e-6 from Stata's on realgdp; on the
    data rounded to single precision, as Stata held it, 6e-9, so the comparison is on
    the rounded data.

    infl stays 1.8e-7 from Stata's statistic (relative 4e-8, the eighth significant
    figure) and 3e-6 relative from its p-value, whichever precision the data are in;
    the p-value gap is larger than the statistic's gap explains, so it is in Stata's
    evaluation of MacKinnon's surface, not in the regression. statsmodels agrees with fu
    to 1e-10 on the same series (``test_adf_matches_statsmodels``); the tolerances
    below are those measured gaps, rounded up, not a loosening to make a test pass.
    """
    y = macro[series].astype(np.float32).astype(float)
    r = ts.adf(y, trend=trend, lags=lags)  # type: ignore[arg-type]
    assert r.statistic == pytest.approx(stat, abs=stat_tol)
    assert r.p_value == pytest.approx(p, rel=p_rel)
    assert r.p_value_bound is None
    assert r.n_obs == len(macro[series]) - 1 - lags


@pytest.mark.parametrize("trend", ["n", "c", "ct"])
@pytest.mark.parametrize("lags", [0, 2, 6, "aic", "bic"])
def test_adf_matches_statsmodels(macro: dict[str, np.ndarray], trend: str, lags: object) -> None:
    """tbilrate with up to 8 lags: the criteria disagree (AIC picks 7, BIC 3)."""
    y = macro["tbilrate"]
    with warnings.catch_warnings():  # statsmodels announces a change of return type
        warnings.simplefilter("ignore")
        if isinstance(lags, str):
            ours = ts.adf(y, trend=trend, lags=lags, max_lags=8)  # type: ignore[arg-type]
            ref = adfuller(y, regression=trend, maxlag=8, autolag=lags.upper())
        else:
            ours = ts.adf(y, trend=trend, lags=lags)  # type: ignore[arg-type]
            ref = adfuller(y, regression=trend, maxlag=lags, autolag=None)
    assert ours.statistic == pytest.approx(ref[0], rel=1e-10)
    assert ours.p_value == pytest.approx(ref[1], rel=1e-9, abs=1e-15)
    assert ours.lags == ref[2] and ours.n_obs == ref[3]
    for level in ("1%", "5%", "10%"):
        assert ours.critical_values[level] == pytest.approx(ref[4][level], rel=1e-12)


def test_adf_lag_choice_differs_by_criterion(macro: dict[str, np.ndarray]) -> None:
    y = macro["tbilrate"]
    assert ts.adf(y, trend="c", lags="aic", max_lags=8).lags == 7
    assert ts.adf(y, trend="c", lags="bic", max_lags=8).lags == 3


def test_mackinnon_tables_reproduce_mackinnons_own_critical_values() -> None:
    """Two separate fits by MacKinnon agree: the 1994 p-value surface at the 2010
    asymptotic critical values gives their levels. They were fitted to different
    simulations, so they agree to about 1e-4, not exactly."""
    published = {  # MacKinnon (2010) Table 2, N = 1, asymptotic (tau_inf)
        "n": {"1%": -2.56574, "5%": -1.94100, "10%": -1.61682},
        "c": {"1%": -3.43035, "5%": -2.86154, "10%": -2.56677},
        "ct": {"1%": -3.95877, "5%": -3.41049, "10%": -3.12705},
    }
    for trend, values in published.items():
        assert ts.mackinnon_critical_values(trend, math.inf) == values  # type: ignore[arg-type]
        for level, tau in values.items():
            p, bound = ts.mackinnon_p_value(tau, trend)  # type: ignore[arg-type]
            assert bound is None
            assert p == pytest.approx(float(level[:-1]) / 100, abs=2e-4)


def test_mackinnon_p_value_beyond_the_surface_is_a_bound() -> None:
    assert ts.mackinnon_p_value(-25.0, "c") == (0.0, "upper")
    assert ts.mackinnon_p_value(3.0, "c") == (1.0, "lower")


@pytest.mark.parametrize(("trend", "stat"), [("c", 5.0169), ("ct", 1.1828)])
def test_kpss_matches_r_tseries(macro: dict[str, np.ndarray], trend: str, stat: float) -> None:
    """R: ``tseries::kpss.stat(realgdp, "Level"/"Trend")`` with 3 lags, as recorded in
    statsmodels' test_stattools.py (TestKPSS); four decimals published."""
    r = ts.kpss(macro["realgdp"], trend=trend, lags=3)  # type: ignore[arg-type]
    assert r.statistic == pytest.approx(stat, abs=5e-5)
    assert r.p_value == 0.01 and r.p_value_bound == "upper"


@pytest.mark.parametrize("trend", ["c", "ct"])
@pytest.mark.parametrize("lags", [0, 4, 12])
def test_kpss_matches_statsmodels(macro: dict[str, np.ndarray], trend: str, lags: int) -> None:
    y = macro["infl"]
    ours = ts.kpss(y, trend=trend, lags=lags)  # type: ignore[arg-type]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ref = kpss(y, trend, nlags=lags)
    assert ours.statistic == pytest.approx(ref[0], rel=1e-12)
    assert ours.p_value == pytest.approx(ref[1], rel=1e-12)
    assert ours.lags == ref[2]


def test_kpss_holds_the_published_critical_values_and_its_bandwidth_rules() -> None:
    """Kwiatkowski et al. (1992), Table 1; their l4 and l12 bandwidths."""
    y = np.random.default_rng(2).normal(size=250)
    level = ts.kpss(y, trend="c", lags="l4")
    trend = ts.kpss(y, trend="ct", lags="l12")
    assert level.critical_values == {"10%": 0.347, "5%": 0.463, "2.5%": 0.574, "1%": 0.739}
    assert trend.critical_values == {"10%": 0.119, "5%": 0.146, "2.5%": 0.176, "1%": 0.216}
    assert level.lags == math.floor(4 * 2.5**0.25) == 5
    assert trend.lags == math.floor(12 * 2.5**0.25) == 15


# --------------------------------------------------------------------------------------
# Persistence


def test_ar1_and_half_life_by_hand() -> None:
    x = np.array([1.0, 0.9, 1.2, 0.7, 0.8, 0.5, 0.65, 0.4])
    slope, _ = np.polyfit(x[:-1], x[1:], 1)
    r = ts.ar1(x)
    assert r.rho == pytest.approx(slope, rel=1e-12)
    assert r.rho_kendall == pytest.approx(slope + (1 + 3 * slope) / 7, rel=1e-12)
    assert r.half_life == pytest.approx(math.log(0.5) / math.log(slope), rel=1e-12)
    assert r.n_obs == 7


def test_half_life_is_undefined_or_infinite_where_there_is_no_monotone_decay() -> None:
    assert ts.ar1(np.array([1.0, -1.0, 0.9, -0.8, 1.1, -1.0, 0.9])).half_life is None
    assert ts.ar1(np.arange(10.0) ** 1.5).half_life == math.inf


def test_kendall_and_stambaugh_corrections_remove_the_small_sample_bias() -> None:
    """Simulated predictive regressions with a persistent predictor and a true slope of 0.

    Kendall (1954): ``E[rho_hat - rho] ~ -(1 + 3 rho) / T``. Stambaugh (1999): the slope's
    bias is ``gamma`` times that, with ``gamma = cov(u, v) / var(v)`` = -0.9 here. 2,000
    seeded samples of 100 periods, rho = 0.9: the Monte Carlo standard errors are about
    1e-3, and the bounds below are several of them wide.
    """
    rng = np.random.default_rng(1999)
    reps, big_t, rho = 2000, 100, 0.9
    chol = np.linalg.cholesky(np.array([[1.0, -0.9], [-0.9, 1.0]]))
    slopes, corrected, rhos = [], [], []
    for _ in range(reps):
        shocks = rng.normal(size=(big_t + 51, 2)) @ chol.T
        x = np.zeros(big_t + 51)
        for t in range(1, big_t + 51):
            x[t] = rho * x[t - 1] + shocks[t, 1]
        x = x[50:]
        y = np.append(shocks[51:, 0], 0.0)  # y[t] = u_{t+1}; the last is never read
        s = ts.stambaugh(y, x)
        slopes.append(s.slope)
        corrected.append(s.slope_corrected)
        rhos.append(s.rho)
    t_eff = big_t
    kendall = -(1 + 3 * rho) / t_eff
    assert np.mean(rhos) - rho == pytest.approx(kendall, abs=0.005)
    predicted = -0.9 * kendall
    assert np.mean(slopes) == pytest.approx(predicted, abs=0.005)
    assert abs(np.mean(corrected)) < 0.15 * abs(np.mean(slopes))


def test_stambaugh_by_hand() -> None:
    rng = np.random.default_rng(8)
    x = np.cumsum(rng.normal(size=30))
    y = rng.normal(size=30)
    s = ts.stambaugh(y, x)
    b = np.polyfit(x[:-1], y[:-1], 1)
    r = np.polyfit(x[:-1], x[1:], 1)
    u = y[:-1] - np.polyval(b, x[:-1])
    v = x[1:] - np.polyval(r, x[:-1])
    gamma = (u @ v) / (v @ v)
    assert s.slope == pytest.approx(b[0], rel=1e-10)
    assert s.slope_corrected == pytest.approx(b[0] + gamma * (1 + 3 * r[0]) / 29, rel=1e-10)


# --------------------------------------------------------------------------------------
# Granger


def test_granger_matches_r_lmtest(macro: dict[str, np.ndarray]) -> None:
    """R: ``lmtest::grangertest`` of real GDP growth causing real consumption growth, 2
    lags: F = 0.243097, p = 0.7844328, df (2, 195); as recorded in statsmodels'
    test_stattools.py (TestGrangerCausality)."""
    g = np.diff(np.log(np.column_stack([macro["realgdp"], macro["realcons"]])), axis=0)
    r = ts.granger(g[:, 1], g[:, 0], lags=2)
    assert r.statistic == pytest.approx(0.243097, abs=5e-7)
    assert r.p_value == pytest.approx(0.7844328, abs=5e-8)
    assert (r.df_num, r.df_denom) == (2, 195)


@pytest.mark.parametrize("lags", [1, 4])
def test_granger_matches_statsmodels(macro: dict[str, np.ndarray], lags: int) -> None:
    y = np.diff(np.log(macro["realinv"]))
    x = macro["tbilrate"][1:]
    ours = ts.granger(y, x, lags=lags)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ref = grangercausalitytests(np.column_stack([y, x]), [lags])[lags][0]["ssr_ftest"]
    assert ours.statistic == pytest.approx(ref[0], rel=1e-10)
    assert ours.p_value == pytest.approx(ref[1], rel=1e-9)
    assert ours.df_denom == ref[2] and ours.df_num == ref[3]


# --------------------------------------------------------------------------------------
# Forecast evaluation


def test_campbell_thompson_by_hand() -> None:
    y = np.array([0.02, -0.01, 0.03, 0.01, -0.02, 0.04, 0.00])
    f = np.array([np.nan, np.nan, 0.01, 0.015, 0.0, 0.02, 0.01])
    r = ts.campbell_thompson(y, f, first=2, lags=0)
    means = [y[:t].mean() for t in range(2, 7)]
    num = sum((y[t] - f[t]) ** 2 for t in range(2, 7))
    den = sum((y[t] - means[t - 2]) ** 2 for t in range(2, 7))
    assert r.r2_oos == pytest.approx(1 - num / den, rel=1e-12)
    assert r.n_obs == 5 and r.first == 2


@pytest.mark.parametrize("lags", [0, 2])
def test_clark_west_is_the_hac_t_ratio_of_the_adjusted_differential(lags: int) -> None:
    """Clark and West (2007), eq. (2.1)-(2.2), against statsmodels' Newey-West regression
    of the adjusted differential on a constant (with the n/(n-k) factor fu applies)."""
    rng = np.random.default_rng(9)
    y = rng.normal(size=120)
    restricted = 0.1 * rng.normal(size=120)
    unrestricted = 0.4 * y + 0.5 * rng.normal(size=120)
    r = ts.clark_west(y, restricted, unrestricted, lags=lags)
    f = (y - restricted) ** 2 - ((y - unrestricted) ** 2 - (restricted - unrestricted) ** 2)
    ref = sm.OLS(f, np.ones(120)).fit(
        cov_type="HAC", cov_kwds={"maxlags": lags, "use_correction": True}
    )
    assert r.statistic == pytest.approx(float(ref.tvalues[0]), rel=1e-11)
    assert r.p_value == pytest.approx(stats.norm.sf(float(ref.tvalues[0])), rel=1e-11)


def _diebold_mariano_by_loops(e1: list[float], e2: list[float], h: int) -> float:
    """Diebold and Mariano (1995) eq. (8) with Harvey, Leybourne and Newbold (1997) eq. (9)."""
    d = [a * a - b * b for a, b in zip(e1, e2, strict=True)]
    t = len(d)
    mean = sum(d) / t

    def gamma(k: int) -> float:
        return sum((d[i] - mean) * (d[i - k] - mean) for i in range(k, t)) / t

    v = gamma(0) + 2 * sum(gamma(k) for k in range(1, h))
    dm = mean / math.sqrt(v / t)
    return dm * math.sqrt((t + 1 - 2 * h + h * (h - 1) / t) / t)


@pytest.mark.parametrize("h", [1, 3])
def test_diebold_mariano_matches_the_formula_written_out(h: int) -> None:
    rng = np.random.default_rng(10)
    y = rng.normal(size=80)
    f1 = 0.3 * y + rng.normal(size=80)
    f2 = 0.6 * y + rng.normal(size=80)
    r = ts.diebold_mariano(y, f1, f2, horizon=h, loss="squared")
    expected = _diebold_mariano_by_loops(list(y - f1), list(y - f2), h)
    assert r.statistic == pytest.approx(expected, rel=1e-12)
    assert r.p_value == pytest.approx(2 * stats.t.sf(abs(expected), 79), rel=1e-12)
    assert r.lags == h - 1 and r.n_obs == 80


def test_diebold_mariano_refuses_a_negative_variance() -> None:
    # absolute errors alternate, so d_t = +1, -1, +1, ...: gamma_0 + 2 gamma_1 < 0
    y = np.zeros(20)
    f1 = np.tile([1.0, 0.0], 10)
    f2 = np.tile([0.0, 1.0], 10)
    with pytest.raises(ts.TimeSeriesInputError, match="not positive"):
        ts.diebold_mariano(y, f1, f2, horizon=2, loss="absolute")


# --------------------------------------------------------------------------------------
# Harding-Pagan concordance


def test_concordance_by_hand_and_harding_pagans_identity() -> None:
    """Harding and Pagan (2002): C = 1 + 2 rho sd_x sd_y + 2 m_x m_y - m_x - m_y."""
    sx = np.array([1, 1, 0, 0, 1, 0, 1, 1, 0, 0, 0, 1], dtype=float)
    sy = np.array([1, 0, 0, 0, 1, 1, 1, 1, 0, 1, 0, 1], dtype=float)
    r = ts.concordance(sx, sy, lags=0)
    agree = sum(int(a == b) for a, b in zip(sx, sy, strict=True))
    assert r.concordance == pytest.approx(agree / 12, rel=1e-15)
    mx, my = sx.mean(), sy.mean()
    identity = 1 + 2 * r.correlation * sx.std() * sy.std() + 2 * mx * my - mx - my
    assert r.concordance == pytest.approx(identity, rel=1e-12)
    assert r.correlation == pytest.approx(np.corrcoef(sx, sy)[0, 1], rel=1e-12)


def test_concordance_test_is_the_hac_t_ratio_of_the_standardized_regression() -> None:
    rng = np.random.default_rng(12)
    latent = np.cumsum(rng.normal(size=200))
    sx = (latent > np.median(latent)).astype(float)
    sy = (np.roll(latent, 3) + rng.normal(size=200) > np.median(latent)).astype(float)
    r = ts.concordance(sx, sy, lags=6)
    ref = sm.OLS(sy / sy.std(), sm.add_constant(sx / sx.std())).fit(
        cov_type="HAC", cov_kwds={"maxlags": 6, "use_correction": True}
    )
    assert r.statistic == pytest.approx(float(ref.tvalues[1]), rel=1e-10)


# --------------------------------------------------------------------------------------
# Benjamini-Hochberg


def test_benjamini_hochberg_reproduces_the_papers_example() -> None:
    """Benjamini and Hochberg (1995), section 4: fifteen p-values from a study of
    myocardial infarction; at q = 0.05 the procedure rejects the four smallest (where
    Bonferroni rejects three)."""
    p = np.array(
        [0.0201, 0.0001, 0.0004, 0.0019, 0.0095, 0.0278, 0.0298, 0.0344, 0.0459, 0.3240]
        + [0.4262, 0.5719, 0.6528, 0.7590, 1.000]
    )
    r = ts.benjamini_hochberg(p, q=0.05)
    assert set(np.flatnonzero(r.rejected)) == {1, 2, 3, 4}
    assert r.family_size == 15


def test_benjamini_hochberg_matches_statsmodels() -> None:
    p = np.random.default_rng(13).uniform(size=40) ** 3
    ours = ts.benjamini_hochberg(p, q=0.1)
    rejected, adjusted, *_ = multipletests(p, alpha=0.1, method="fdr_bh")
    np.testing.assert_allclose(ours.adjusted_p_values, adjusted, rtol=1e-14)
    assert np.array_equal(ours.rejected, rejected)


def test_benjamini_hochberg_finds_planted_effects_and_controls_the_fdr() -> None:
    """50 hypotheses, 5 with a true effect; 400 seeded families. FDR at most q m0 / m,
    the bound Benjamini and Hochberg prove for independent tests."""
    rng = np.random.default_rng(1995)
    q, m, m1, reps = 0.10, 50, 5, 400
    fdp, power = [], []
    for _ in range(reps):
        z = rng.normal(size=m)
        z[:m1] += 4.0
        r = ts.benjamini_hochberg(stats.norm.sf(z), q=q)
        false = int(r.rejected[m1:].sum())
        fdp.append(false / max(int(r.rejected.sum()), 1))
        power.append(r.rejected[:m1].mean())
    se = np.std(fdp) / math.sqrt(reps)
    assert np.mean(fdp) <= q * (m - m1) / m + 3 * se
    assert np.mean(power) > 0.9


# --------------------------------------------------------------------------------------
# Stationary bootstrap and Romano-Wolf


def test_stationary_bootstrap_draws_blocks_of_the_stated_mean_length() -> None:
    idx = ts.stationary_bootstrap_indices(500, block_length=8.0, n_boot=200, seed=4)
    assert idx.shape == (200, 500) and idx.min() >= 0 and idx.max() < 500
    continues = idx[:, 1:] == (idx[:, :-1] + 1) % 500
    # a block continues with probability 1 - 1/8, plus a fresh start that happens to
    # land on the next row (1/500)
    expected = (1 - 1 / 8) + (1 / 8) / 500
    assert continues.mean() == pytest.approx(expected, abs=0.005)


def test_stationary_bootstrap_uses_only_its_seed() -> None:
    a = ts.stationary_bootstrap_indices(100, block_length=5.0, n_boot=10, seed=7)
    np.random.seed(1)  # the global state must not matter
    b = ts.stationary_bootstrap_indices(100, block_length=5.0, n_boot=10, seed=7)
    c = ts.stationary_bootstrap_indices(100, block_length=5.0, n_boot=10, seed=8)
    assert np.array_equal(a, b) and not np.array_equal(a, c)


def _ar1_panel(rng: np.random.Generator, n: int, k: int, phi: float) -> np.ndarray:
    e = rng.normal(size=(n + 50, k))
    out = np.zeros_like(e)
    for t in range(1, n + 50):
        out[t] = phi * out[t - 1] + e[t]
    return out[50:]


def test_romano_wolf_is_identical_for_one_seed_and_differs_for_another() -> None:
    data = _ar1_panel(np.random.default_rng(14), 120, 4, 0.3)
    kw = {"block_length": 6.0, "n_boot": 199, "alternative": "two-sided"}
    a = ts.romano_wolf(data, ts.column_means, seed=1, **kw)  # type: ignore[arg-type]
    b = ts.romano_wolf(data, ts.column_means, seed=1, **kw)  # type: ignore[arg-type]
    c = ts.romano_wolf(data, ts.column_means, seed=2, **kw)  # type: ignore[arg-type]
    assert np.array_equal(a.adjusted_p_values, b.adjusted_p_values)
    assert np.array_equal(a.bootstrap_p_values, b.bootstrap_p_values)
    assert not np.array_equal(a.adjusted_p_values, c.adjusted_p_values)
    assert (a.seed, a.block_length, a.n_boot) == (1, 6.0, 199)


def test_romano_wolf_matches_the_step_down_written_out() -> None:
    """Romano and Wolf (2005), Algorithm 3.1, on the same bootstrap draws: at each step
    the critical value is the bootstrap max over the hypotheses not yet rejected, and
    the rejected set at level alpha must equal those with adjusted p-value <= alpha."""
    rng = np.random.default_rng(15)
    data = _ar1_panel(rng, 150, 6, 0.2) + np.array([0.5, 0.3, 0.2, 0.0, 0.0, -0.25])
    seed, b_len, boots = 3, 5.0, 499
    r = ts.romano_wolf(
        data, ts.column_means, seed=seed, block_length=b_len, n_boot=boots, alternative="two-sided"
    )
    est, se = ts.column_means(data)
    t = np.abs(est / se)
    idx = ts.stationary_bootstrap_indices(150, block_length=b_len, n_boot=boots, seed=seed)
    draws = np.array(
        [np.abs((ts.column_means(data[i])[0] - est) / ts.column_means(data[i])[1]) for i in idx]
    )
    for alpha in (0.01, 0.05, 0.10, 0.20):
        active = set(range(6))
        rejected: set[int] = set()
        while True:
            if not active:
                break
            mx = draws[:, sorted(active)].max(axis=1)
            new = {k for k in active if (1 + np.sum(mx >= t[k])) / (1 + boots) <= alpha}
            if not new:
                break
            rejected |= new
            active -= new
        assert rejected == set(np.flatnonzero(r.adjusted_p_values <= alpha)), alpha
    assert np.all(r.adjusted_p_values >= r.bootstrap_p_values)


def test_romano_wolf_of_one_hypothesis_is_its_bootstrap_p_value() -> None:
    data = np.random.default_rng(16).normal(size=(80, 1)) + 0.2
    r = ts.romano_wolf(
        data, ts.column_means, seed=5, block_length=1.0, n_boot=299, alternative="greater"
    )
    assert r.adjusted_p_values[0] == r.bootstrap_p_values[0]


def test_romano_wolf_finds_a_planted_effect_and_controls_the_family_wise_error() -> None:
    """Ten serially correlated series, one with a true mean of 0.5 (a third of its
    long-run standard deviation); 120 seeded samples of 150 periods, 199 resamples
    each. The family-wise error over the nine nulls must stay within a binomial bound
    of 5%, and the effect be found."""
    rng = np.random.default_rng(2005)
    reps, n, k = 120, 150, 10
    family_errors = found = 0
    for rep in range(reps):
        data = _ar1_panel(rng, n, k, 0.3)
        data[:, 0] += 0.5
        r = ts.romano_wolf(
            data, ts.column_means, seed=rep, block_length=5.0, n_boot=199, alternative="two-sided"
        )
        family_errors += bool(np.any(r.adjusted_p_values[1:] <= 0.05))
        found += bool(r.adjusted_p_values[0] <= 0.05)
    assert family_errors <= _binomial_upper(reps, 0.05)
    assert found >= 0.9 * reps


def test_romano_wolf_refuses_a_degenerate_resample() -> None:
    data = np.zeros((40, 2))
    data[0] = 1.0  # a resample that misses row 0 has a zero standard error

    def stat(rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return ts.column_means(rows)

    with pytest.raises(ts.TimeSeriesInputError, match="bootstrap resample"):
        ts.romano_wolf(data, stat, seed=0, block_length=2.0, n_boot=99, alternative="two-sided")


# --------------------------------------------------------------------------------------
# Bai-Perron


def test_bai_perron_critical_values_are_the_published_ones() -> None:
    """Bai and Perron (1998) Table II / (2003b) Tables 1-3, trimming 0.15, q = 1:
    supF(1) at 10/5/2.5/1%, supF(2|1) at 5%, UDmax and WDmax at 5%."""
    cv = ts.bai_perron_critical_value
    assert [cv("sup_f", trim=0.15, q=1, alpha=a, breaks=1) for a in (0.10, 0.05, 0.025, 0.01)] == [
        7.04,
        8.58,
        10.18,
        12.29,
    ]
    assert cv("sequential", trim=0.15, q=1, alpha=0.05, breaks=2) == 10.13
    assert cv("sequential", trim=0.15, q=1, alpha=0.05, breaks=1) == 8.58
    assert cv("ud_max", trim=0.15, q=1, alpha=0.05) == 8.88
    assert cv("wd_max", trim=0.15, q=1, alpha=0.05) == 9.91
    with pytest.raises(ts.TimeSeriesInputError):
        cv("sup_f", trim=0.15, q=1, alpha=0.05, breaks=6)
    with pytest.raises(ts.TimeSeriesInputError):
        cv("sup_f", trim=0.12, q=1, alpha=0.05, breaks=1)
    with pytest.raises(ts.TimeSeriesInputError, match="needs the number"):
        cv("sup_f", trim=0.15, q=1, alpha=0.05)


def test_bai_perron_tables_are_ordered_as_critical_values_must_be() -> None:
    """A transcription check: every table rises with the significance (10% to 1%) and
    with q; supF(l+1 | l) rises with l."""
    for name in ("sup_f", "sequential", "double_max"):
        for table in ts._BP_CV[name].values():
            assert np.all(np.diff(table, axis=0) > 0)
            assert np.all(np.diff(table, axis=1) > 0)
    for table in ts._BP_CV["sequential"].values():
        assert np.all(np.diff(table, axis=2) >= 0)
    shapes = {k: v.shape[2] for k, v in ts._BP_CV["sup_f"].items()}
    assert shapes == {"0.05": 9, "0.10": 8, "0.15": 5, "0.20": 3, "0.25": 2}


# The U.S. ex-post real interest rate, quarterly, 1961Q1-1986Q3 (Garcia and Perron 1996),
# the series Bai and Perron (2003a) analyse; as distributed with the R package mbreaks.
_REAL_RATE = """
1.99132 0.00403 2.27 0.84833 1.89112 -0.28 3.68431 1.62478 1.21599 1.28373 1.70141
3.16687 2.32779 2.26202 1.91218 3.53196 -0.31777 3.44694 1.52422 0.74268 1.31541
0.36646 3.59562 3.6574 0.97494 -0.5328 1.12681 0.31123 0.57834 1.08163 0.24977 0.23792
-0.32653 1.14733 1.19323 2.58962 0.01195 2.63842 0.42092 2.58823 -2.19809 2.89548
1.8213 0.86332 0.67496 0.34435 1.22762 -2.83991 -1.8163 -2.22965 -1.58457 -6.31184
-2.46258 -5.61479 -3.53887 1.0178 -1.58875 -1.85396 -0.2567 2.42226 -1.29502 -0.48977
1.21167 -4.85498 -3.599 0.17094 1.51603 -1.85304 -5.60478 -1.25767 0.96658 -3.09451
-5.26773 -4.03154 -1.76618 -5.73978 3.83047 0.52007 -0.18033 3.82808 3.01171 2.75289
11.74184 9.91701 3.03444 10.15143 9.29177 6.87498 2.43675 4.37202 6.77774 4.16692
5.65037 5.17734 9.41206 3.77006 4.24568 4.53154 3.39706 8.93951 4.20825 3.43461
4.30529
"""


def test_bai_perron_reproduces_the_published_real_rate_breaks() -> None:
    """Bai and Perron (2003a, JAE), the real rate's mean-shift model with trimming 0.15:
    the global SSR minimizer with three breaks dates them 1966:4, 1972:3 and 1980:3,
    observations 24, 47 and 79 (1-based, the last of each regime), which is fu's break
    index (the 0-based first observation of the next regime)."""
    y = np.array([float(v) for v in _REAL_RATE.split()])
    assert len(y) == 103
    r = ts.bai_perron(y, np.ones((103, 1)), max_breaks=5, trim=0.15, alpha=0.05)
    assert r.min_segment == 15
    assert r.partitions[2] == (24, 47, 79)
    # The owner's decision of 2026-12-09: every result says it is not robust to
    # serially correlated or heteroskedastic errors.
    assert r.robust is False
    assert "serially uncorrelated" in r.assumptions


def _brute_force_partition(
    y: np.ndarray, z: np.ndarray, m: int, h: int
) -> tuple[float, tuple[int, ...]]:
    n = len(y)
    best: tuple[float, tuple[int, ...]] = (math.inf, ())
    for cut in itertools.combinations(range(h, n - h + 1), m):
        bounds = (0, *cut, n)
        if any(b - a < h for a, b in zip(bounds[:-1], bounds[1:], strict=True)):
            continue
        ssr = 0.0
        for a, b in zip(bounds[:-1], bounds[1:], strict=True):
            coef, *_ = np.linalg.lstsq(z[a:b], y[a:b], rcond=None)
            ssr += float(np.sum((y[a:b] - z[a:b] @ coef) ** 2))
        if ssr < best[0] - 1e-12:
            best = (ssr, cut)
    return best


def test_bai_perron_dynamic_programme_finds_the_global_minimum() -> None:
    """Against every admissible partition, by least squares, for one and two breaks in a
    regression with a changing constant and slope."""
    rng = np.random.default_rng(17)
    n = 40
    x = rng.normal(size=n)
    y = 0.5 * x + rng.normal(size=n)
    y[15:] += 1.0 + 0.8 * x[15:]
    y[28:] -= 1.5
    z = np.column_stack([np.ones(n), x])
    r = ts.bai_perron(y, z, max_breaks=2, trim=0.15, alpha=0.05)
    for m in (1, 2):
        ssr, cut = _brute_force_partition(y, z, m, r.min_segment)
        assert r.partitions[m - 1] == cut
        assert r.ssr[m] == pytest.approx(ssr, rel=1e-10)


def test_bai_perron_statistics_by_hand() -> None:
    """supF(k) = ((SSR_0 - SSR_k) / k) / (SSR_k / (n - (k+1) q)), and supF(2|1) is the
    largest one-break F over the two segments of the one-break partition."""
    rng = np.random.default_rng(18)
    y = rng.normal(size=60)
    y[30:] += 1.2
    z = np.ones((60, 1))
    r = ts.bai_perron(y, z, max_breaks=2, trim=0.20, alpha=0.05)
    ssr0 = float(np.sum((y - y.mean()) ** 2))
    for k in (1, 2):
        f = ((ssr0 - r.ssr[k]) / k) / (r.ssr[k] / (60 - (k + 1)))
        assert r.sup_f[k - 1].statistic == pytest.approx(f, rel=1e-10)
    (b,) = r.partitions[0]
    h = r.min_segment
    best = -math.inf
    for a, e in ((0, b), (b, 60)):
        if e - a < 2 * h:
            continue
        seg = y[a:e]
        s0 = float(np.sum((seg - seg.mean()) ** 2))
        for c in range(h, len(seg) - h + 1):
            s1 = float(
                np.sum((seg[:c] - seg[:c].mean()) ** 2) + np.sum((seg[c:] - seg[c:].mean()) ** 2)
            )
            best = max(best, (s0 - s1) / (s1 / (len(seg) - 2)))
    assert r.sequential[1].statistic == pytest.approx(best, rel=1e-10)


def test_bai_perron_finds_planted_breaks_at_their_dates() -> None:
    """Two mean shifts of two standard deviations at observations 50 and 100 of 150.
    In 40 seeded series the sequential tests at 5% choose two breaks in at least 36,
    and when they do, both dates are within 5 observations of the truth (Bai and
    Perron's dates are consistent at rate 1/n in the break fraction)."""
    rng = np.random.default_rng(1998)
    right = 0
    for _ in range(40):
        y = rng.normal(size=150)
        y[50:] += 2.0
        y[100:] += 2.0
        r = ts.bai_perron(y, np.ones((150, 1)), max_breaks=5, trim=0.15, alpha=0.05)
        if r.n_breaks == 2:
            assert np.max(np.abs(np.array(r.break_indices) - [50, 100])) <= 5
            right += 1
    assert right >= 36


def test_bai_perron_finds_no_break_in_a_stable_series_beyond_its_level() -> None:
    """300 seeded series of 120 independent normals: the sequential procedure at 5%
    picks at least one break no more often than a binomial bound on 5% allows."""
    rng = np.random.default_rng(2003)
    reps = 300
    found = sum(
        ts.bai_perron(
            rng.normal(size=120), np.ones((120, 1)), max_breaks=5, trim=0.15, alpha=0.05
        ).n_breaks
        > 0
        for _ in range(reps)
    )
    assert found <= _binomial_upper(reps, 0.05)


# --------------------------------------------------------------------------------------
# The HAC-robust Bai-Perron (rtrimble13/fu#25)

_QS_AR1 = {"kernel": "quadratic-spectral", "bandwidth": "andrews-ar1"}


def _robust(
    y: np.ndarray,
    z: np.ndarray,
    *,
    max_breaks: int,
    trim: float = 0.15,
    prewhiten: bool = True,
    regime_variances: bool = True,
) -> ts.BaiPerronResult:
    return ts.bai_perron_robust(
        y,
        z,
        max_breaks=max_breaks,
        trim=trim,
        alpha=0.05,
        prewhiten=prewhiten,
        regime_variances=regime_variances,
        kernel="quadratic-spectral",
        bandwidth="andrews-ar1",
    )


# mbreaks 1.0.1's vignette (vignette.html, as rendered with the package):
# ``mdl('rate', data=real, eps1=0.15)``, whose defaults are m = 5, robust = 1,
# prewhit = 1, hetdat = 1 and hetvar = 1 (``mdl.R``). "Sup F" and "Seq supF" as printed,
# three decimals; supF(5|4) is printed 0.000 because no segment of the four-break
# partition can hold another (Perron's ``spflp1`` returns 0 there). This is Perron's
# code's output, not Bai and Perron's (2003a) published table, which this test does not
# hold (ADR 0011, amendment for #25, item 9).
_MBREAKS_REAL_RATE_SUP_F = (57.906, 43.014, 33.323, 24.771, 18.326)
_MBREAKS_REAL_RATE_SEQUENTIAL = (57.906, 33.927, 14.725, 0.033)


def test_robust_bai_perron_reproduces_perrons_code_on_the_real_rate() -> None:
    """The real rate's mean-shift model with Perron's defaults for the robust tests
    (prewhitened, regime-specific variances), against mbreaks' printed output: every
    supF(k) and supF(l+1 | l) to its three decimals, and UDmax the largest supF."""
    y = np.array([float(v) for v in _REAL_RATE.split()])
    r = _robust(y, np.ones((103, 1)), max_breaks=5)
    assert [round(t.statistic, 3) for t in r.sup_f if t.statistic is not None] == list(
        _MBREAKS_REAL_RATE_SUP_F
    )
    seq = [t.statistic for t in r.sequential]
    assert [round(s, 3) for s in seq[:4] if s is not None] == list(_MBREAKS_REAL_RATE_SEQUENTIAL)
    assert seq[4] is None
    assert r.ud_max == pytest.approx(57.906, abs=5e-4)
    # The dates are the global SSR minimizers, the non-robust ones.
    assert (
        r.partitions
        == ts.bai_perron(y, np.ones((103, 1)), max_breaks=5, trim=0.15, alpha=0.05).partitions
    )
    assert r.robust is True and r.prewhiten is True and r.regime_variances is True
    assert (r.kernel, r.bandwidth_rule) == ("quadratic-spectral", "andrews-ar1")
    assert "serially correlated" in r.assumptions
    assert len(r.sup_f[1].bandwidths) == 3  # one per regime
    assert all(b > 0 for b in r.sup_f[1].bandwidths)


# Bai and Perron's own table for the real rate under the robust tests: Table 8 of
# "Computation and Analysis of Multiple Structural-Change Models", Cahier 9807,
# Département de sciences économiques, Université de Montréal, September 1998
# (https://hdl.handle.net/1866/457), the working-paper version of Bai and Perron
# (2003a). Its specification is the one tested here: z = {1}, q = 1, p = 0, h = 15,
# M = 5, the quadratic-spectral kernel with Andrews' AR(1) bandwidth, residuals
# prewhitened by a VAR(1), the sequential tests at 5%. Printed to two decimals; the row
# the table labels supF(4|2) is supF(4|3) (it follows supF(3|2)). The journal version's
# table was not read (ADR 0011, amendment for #25's published table).
_BP1998_REAL_RATE_SUP_F = (59.42, 44.17, 33.96, 24.94, 18.46)
_BP1998_REAL_RATE_UD_MAX = _BP1998_REAL_RATE_WD_MAX = 59.42
_BP1998_REAL_RATE_SEQUENTIAL = (34.31, 14.32, 0.03)  # supF(2|1), (3|2), (4|3)
_BP1998_REAL_RATE_MEANS = (1.82, 0.87, -1.80, 5.64)
_BP1998_REAL_RATE_DATES = ("66:4", "72:3", "80:3")  # T_1..T_3, the last quarter of a regime


def test_robust_bai_perron_against_bai_and_perrons_published_table() -> None:
    """Issue #25, criterion 2, against Bai and Perron's Table 8 (1998 working paper).

    Reproduced exactly: the three break dates, the number of breaks the sequential
    tests choose at 5%, every test's verdict at 5% (the table stars supF(1..5), UDmax,
    WDmax, supF(2|1) and supF(3|2), not supF(4|3)), and the four regime means to the
    printed two decimals.

    Not reproduced exactly, and recorded here rather than hidden: the statistics. fu
    (equal to Perron's current code, mbreaks 1.0.1, to three decimals) gives supF(1..5)
    = 57.906, 43.014, 33.323, 24.771, 18.326, between 0.7% and 2.6% below the printed
    59.42, 44.17, 33.96, 24.94, 18.46; and supF(2|1), (3|2), (4|3) = 33.927, 14.725,
    0.033 against 34.31, 14.32, 0.03 (-1.1%, +2.8%, and 0.003 in a value printed to two
    decimals). The cause is not established; the 1998 table came from the GAUSS program
    of that date. The bound below is the largest gap measured, so a change that moves a
    statistic further from the paper fails."""
    y = np.array([float(v) for v in _REAL_RATE.split()])
    r = _robust(y, np.ones((103, 1)), max_breaks=5)
    # The dates: 0-based first observation of each new regime; 1961Q1 is index 0.
    quarters = tuple(f"{(1961 * 4 + i - 1) // 4 % 100}:{(i - 1) % 4 + 1}" for i in r.break_indices)
    assert r.n_breaks == 3 and quarters == _BP1998_REAL_RATE_DATES
    bounds = (0, *r.break_indices, 103)
    means = tuple(
        round(float(y[a:b].mean()), 2) for a, b in zip(bounds[:-1], bounds[1:], strict=True)
    )
    assert means == _BP1998_REAL_RATE_MEANS
    assert all(t.rejected for t in r.sup_f)
    assert [t.rejected for t in r.sequential[1:4]] == [True, True, False]
    assert r.ud_max is not None and r.ud_max_critical_value is not None
    assert r.wd_max is not None and r.wd_max_critical_value is not None
    assert r.ud_max > r.ud_max_critical_value and r.wd_max > r.wd_max_critical_value
    # The statistics, within the recorded gap (relative, or 0.005 absolute near zero).
    pairs = [
        *zip([t.statistic for t in r.sup_f], _BP1998_REAL_RATE_SUP_F, strict=True),
        (r.ud_max, _BP1998_REAL_RATE_UD_MAX),
        (r.wd_max, _BP1998_REAL_RATE_WD_MAX),
        *zip([t.statistic for t in r.sequential[1:4]], _BP1998_REAL_RATE_SEQUENTIAL, strict=True),
    ]
    for ours, printed in pairs:
        assert ours is not None
        assert abs(ours - printed) <= max(0.029 * printed, 0.005), (ours, printed)


def test_robust_bai_perron_holds_its_size_where_the_plain_one_over_rejects() -> None:
    """Issue #25, criterion 3. 300 seeded series of n = 360 from a stationary AR(1),
    rho = 0.5, with no break (a mean-shift model, trimming 0.15). supF(1) at 5% with
    Perron's defaults (prewhitened, regime-specific variances) rejects no more often than
    a Binomial(300, 0.05) count exceeds with probability 0.001 (28); the non-robust
    supF(1) on the same series rejects far beyond it.

    Measured beside this test, not in it: other seeds gave 16 and 18 robust rejections of
    300 (this one 25), and 1000 replications at n = 360 gave 7.4%, at n = 480 7.0% (600
    replications), at n = 120 13.7%; with independent errors at n = 120, 9.9%. The
    robust test is oversized in samples of this length, if far less than the non-robust
    one (50% and more): ADR 0011, amendment for #25, item 8."""
    rng = np.random.default_rng(2003)
    n, reps, rho = 360, 300, 0.5
    ones = np.ones((n, 1))
    robust = plain = 0
    for _ in range(reps):
        y = signal.lfilter([1.0], [1.0, -rho], rng.normal(size=n + 100))[100:]
        robust += _robust(y, ones, max_breaks=1).sup_f[0].rejected
        plain += ts.bai_perron(y, ones, max_breaks=1, trim=0.15, alpha=0.05).sup_f[0].rejected
    bound = _binomial_upper(reps, 0.05)
    assert robust <= bound
    assert plain > 4 * bound


@pytest.mark.parametrize(("prewhiten", "regime_variances"), [(False, False), (True, True)])
def test_robust_f_approaches_the_plain_f_without_serial_correlation(
    prewhiten: bool, regime_variances: bool
) -> None:
    """With independent, homoskedastic errors every option estimates the same variance,
    so the robust F at a break approaches the non-robust F as n grows. Checked at the
    planted break (the statistic's own function, without the search for dates, so the
    largest n stays fast), over 12 seeded series per n: the mean of |F_robust / F - 1|
    falls from n = 100 to 1600 to 6400, and is below 0.03 at 6400 (measured: about 0.15,
    0.03, 0.015; it shrinks like 1/sqrt(n))."""

    def gap(n: int, seed: int) -> float:
        rng = np.random.default_rng(seed)
        y = rng.normal(size=n)
        c = n // 2
        y[c:] += 0.5
        f, _ = ts._robust_f(
            y, np.ones((n, 1)), (c,), ts._RobustOptions(prewhiten, regime_variances)
        )
        ssr0 = float(np.sum((y - y.mean()) ** 2))
        ssr1 = float(np.sum((y[:c] - y[:c].mean()) ** 2) + np.sum((y[c:] - y[c:].mean()) ** 2))
        return abs(f / ((ssr0 - ssr1) / (ssr1 / (n - 2))) - 1.0)

    means = [float(np.mean([gap(n, s) for s in range(12)])) for n in (100, 1600, 6400)]
    assert means[0] > means[1] > means[2]
    assert means[2] < 0.03


def test_robust_dates_are_the_global_ssr_minimizers() -> None:
    """The robust option changes the tests, never the dates: the partitions and their
    SSRs are the non-robust ones bit for bit, and the chosen breaks are the global
    minimizer for the number chosen; in a mean shift and in a regression with a slope."""
    rng = np.random.default_rng(25)
    n = 150
    x = rng.normal(size=n)
    for z in (np.ones((n, 1)), np.column_stack([np.ones(n), x])):
        y = signal.lfilter([1.0], [1.0, -0.4], rng.normal(size=n)) + 0.5 * x
        y[60:] += 1.5
        plain = ts.bai_perron(y, z, max_breaks=4, trim=0.15, alpha=0.05)
        for pw, rv in itertools.product((True, False), repeat=2):
            r = _robust(y, z, max_breaks=4, prewhiten=pw, regime_variances=rv)
            assert r.partitions == plain.partitions
            assert r.ssr == plain.ssr
            assert r.break_indices == (r.partitions[r.n_breaks - 1] if r.n_breaks else ())


@pytest.mark.parametrize(("prewhiten", "regime_variances"), [(True, True), (False, False)])
def test_robust_statistics_do_not_depend_on_the_units_of_y(
    prewhiten: bool, regime_variances: bool
) -> None:
    """With a constant in z, every robust statistic is unchanged when y is rescaled and
    shifted: the residuals scale, the long-run variances scale by the square, and the
    AR(1) coefficients and bandwidths do not move."""
    rng = np.random.default_rng(26)
    n = 120
    x = rng.normal(size=n)
    y = signal.lfilter([1.0], [1.0, -0.3], rng.normal(size=n))
    y[70:] += 1.0
    for z in (np.ones((n, 1)), np.column_stack([np.ones(n), x])):
        a = _robust(y, z, max_breaks=5, prewhiten=prewhiten, regime_variances=regime_variances)
        b = _robust(
            250.0 - 4.0e3 * y,
            z,
            max_breaks=5,
            prewhiten=prewhiten,
            regime_variances=regime_variances,
        )
        stats_a = [t.statistic for t in (*a.sup_f, *a.sequential)]
        stats_b = [t.statistic for t in (*b.sup_f, *b.sequential)]
        assert [s is None for s in stats_b] == [s is None for s in stats_a]
        assert [s for s in stats_b if s is not None] == pytest.approx(
            [s for s in stats_a if s is not None], rel=1e-9
        )
        assert b.wd_max == pytest.approx(a.wd_max, rel=1e-9)
        assert [w for t in b.sup_f for w in t.bandwidths] == pytest.approx(
            [w for t in a.sup_f for w in t.bandwidths], rel=1e-9
        )
        assert (b.n_breaks, b.break_indices) == (a.n_breaks, a.break_indices)


def _qs_weights_andrews(bandwidth: float) -> Callable[[int], np.ndarray]:
    """Andrews' (1991) quadratic-spectral kernel as he writes it,
    25 / (12 pi^2 x^2) (sin(6 pi x / 5) / (6 pi x / 5) - cos(6 pi x / 5)), as weights for
    statsmodels' S_hac_simple (lag 0 first)."""

    def weights(nlags: int) -> np.ndarray:
        x = np.arange(1, nlags + 1) / bandwidth
        a = 6.0 * np.pi * x / 5.0
        w = 25.0 / (12.0 * np.pi**2 * x**2) * (np.sin(a) / a - np.cos(a))
        return np.r_[1.0, w]

    return weights


def _andrews_bandwidth_by_statsmodels(v: np.ndarray) -> float:
    """Andrews' (1991) AR(1) plug-in for the QS kernel, each column's AR(1) without a
    constant fitted by statsmodels' OLS, innovation variance SSR / (T - 1), equal
    weights: 1.3221 (alpha(2) T)^(1/5)."""
    t = v.shape[0]
    num = den = 0.0
    for a in range(v.shape[1]):
        fit = sm.OLS(v[1:, a], v[:-1, a]).fit()
        rho, s2 = float(fit.params[0]), float(fit.ssr) / (t - 1)
        num += 4.0 * rho**2 * s2**2 / (1.0 - rho) ** 8
        den += s2**2 / (1.0 - rho) ** 4
    return 1.3221 * (num / den * t) ** 0.2


def _hac_by_statsmodels(v: np.ndarray, prewhiten: bool) -> np.ndarray:
    """The long-run covariance rebuilt from statsmodels: the kernel sum by S_hac_simple
    (every lag, Andrews' QS weights), the VAR(1) prewhitening by statsmodels' VAR without
    a trend, recoloured by (I - B)^-1; divided by T - d as Perron's jhatpr."""
    d = v.shape[1]
    if prewhiten:
        if d == 1:  # statsmodels' VAR needs two series; one is an AR(1) by OLS
            ar = sm.OLS(v[1:, 0], v[:-1, 0]).fit()
            b, e = np.asarray(ar.params).reshape(1, 1), np.asarray(ar.resid)[:, None]
        else:
            fit = VAR(v).fit(1, trend="n")
            b, e = fit.coefs[0], np.asarray(fit.resid)
        inner = sandwich_covariance.S_hac_simple(
            e,
            nlags=len(e) - 1,
            weights_func=_qs_weights_andrews(_andrews_bandwidth_by_statsmodels(e)),
        ) / (len(e) - d)
        recolour = np.linalg.inv(np.eye(d) - b)
        return np.asarray(recolour @ inner @ recolour.T)
    bw = _andrews_bandwidth_by_statsmodels(v)
    return np.asarray(
        sandwich_covariance.S_hac_simple(v, nlags=len(v) - 1, weights_func=_qs_weights_andrews(bw))
        / (len(v) - d)
    )


@pytest.mark.parametrize("prewhiten", [False, True])
def test_hac_long_run_covariance_matches_statsmodels_where_it_reaches(prewhiten: bool) -> None:
    """statsmodels has no quadratic-spectral kernel, no Andrews bandwidth and no
    recolouring, so it is the reference for what it does cover: the kernel-weighted sum
    of autocovariances (S_hac_simple, with Andrews' QS weights written out here), the
    AR(1) fits behind the bandwidth (OLS) and the prewhitening VAR(1) (VAR, no trend;
    OLS for one column).
    Two- and one-column scores, autocorrelated, as z_t u_t would be."""
    rng = np.random.default_rng(27)
    n = 140
    e = signal.lfilter([1.0], [1.0, -0.6], rng.normal(size=n))
    x = signal.lfilter([1.0], [1.0, -0.3], rng.normal(size=n))
    for v in (e[:, None], np.column_stack([e, x * e])):
        got, bw = ts._hac(v, prewhiten)
        assert got == pytest.approx(_hac_by_statsmodels(v, prewhiten), rel=1e-10)
        if not prewhiten:
            assert bw == pytest.approx(_andrews_bandwidth_by_statsmodels(v), rel=1e-12)


@pytest.mark.parametrize(
    ("prewhiten", "regime_variances"), list(itertools.product((True, False), repeat=2))
)
def test_robust_f_is_the_wald_statistic_written_out(
    prewhiten: bool, regime_variances: bool
) -> None:
    """Bai and Perron's robust F with two breaks in a regression with a slope (q = 2),
    written out as Perron's pftest and pvdel form it: OLS on the block-diagonal design
    Zbar, R the successive differences, V = (Zbar'Zbar)^-1 H (Zbar'Zbar)^-1 with H block
    diagonal in T_j Omega_j (Omega_j from statsmodels, by regime or over the sample),
    F = (T - (k+1) q) / (T k) (R delta)' (R V R')^-1 (R delta)."""
    rng = np.random.default_rng(28)
    n, q, breaks = 120, 2, (40, 85)
    x = rng.normal(size=n)
    z = np.column_stack([np.ones(n), x])
    y = signal.lfilter([1.0], [1.0, -0.4], rng.normal(size=n)) + 0.3 * x
    y[40:] += 1.0
    bounds = (0, *breaks, n)
    zbar = np.zeros((n, 3 * q))
    for j, (a, e) in enumerate(itertools.pairwise(bounds)):
        zbar[a:e, j * q : (j + 1) * q] = z[a:e]
    delta, *_ = np.linalg.lstsq(zbar, y, rcond=None)
    u = y - zbar @ delta
    blocks = []
    for a, e in itertools.pairwise(bounds):
        scores = z[a:e] * u[a:e, None] if regime_variances else z * u[:, None]
        blocks.append((e - a) * _hac_by_statsmodels(scores, prewhiten))
    h = np.zeros((3 * q, 3 * q))
    for j, blk in enumerate(blocks):
        h[j * q : (j + 1) * q, j * q : (j + 1) * q] = blk
    inv = np.linalg.inv(zbar.T @ zbar)
    v = inv @ h @ inv
    r = np.kron(np.array([[-1.0, 1.0, 0.0], [0.0, -1.0, 1.0]]), np.eye(q))
    rd = r @ delta
    expected = (n - 3 * q) / (n * 2) * float(rd @ np.linalg.solve(r @ v @ r.T, rd))
    got, bws = ts._robust_f(y, z, breaks, ts._RobustOptions(prewhiten, regime_variances))
    assert got == pytest.approx(expected, rel=1e-9)
    assert len(bws) == (3 if regime_variances else 1)


def test_the_bai_perron_rank_check_does_not_depend_on_units() -> None:
    """ADR 0011, amendment for #25. Bai-Perron's dates are computed on centred columns,
    so its rank check is made there, scale-free: a lagged level 1e8 from zero, or in
    units of 1e-9, gives the same dates and statistics as the level itself (before,
    the first was refused as rank deficient). Procedures that compute on their design as
    given keep the check as given: ols_newey_west still refuses a regressor 1e9 from
    zero, which a scale-free check let through to a NaN standard error, and so does the
    robust Bai-Perron, whose HAC sandwich is computed on z as given."""
    rng = np.random.default_rng(51)
    y = np.r_[rng.normal(0.0, 1.0, 60), rng.normal(3.0, 1.0, 60)]
    base = ts.bai_perron(
        y[1:], np.column_stack([np.ones(119), y[:-1]]), max_breaks=5, trim=0.15, alpha=0.05
    )
    for lagged in (1e8 + y[:-1], 1e-9 * y[:-1]):
        r = ts.bai_perron(
            y[1:], np.column_stack([np.ones(119), lagged]), max_breaks=5, trim=0.15, alpha=0.05
        )
        assert r.partitions == base.partitions
        assert [t.statistic for t in r.sup_f] == pytest.approx(
            [t.statistic for t in base.sup_f], rel=1e-8
        )
    x = rng.normal(size=120)
    with pytest.raises(ts.TimeSeriesInputError, match="rank deficient"):
        ts.ols_newey_west(0.3 * x + rng.normal(size=120), 1e9 + x, lags=2)
    with pytest.raises(ts.TimeSeriesInputError, match="as given"):
        _robust(y[1:], np.column_stack([np.ones(119), 1e8 + y[:-1]]), max_breaks=2)


def test_robust_bai_perron_refuses_unstated_options_and_undefined_variances() -> None:
    y = np.random.default_rng(29).normal(size=100)
    ones = np.ones((100, 1))
    base = {"max_breaks": 2, "trim": 0.15, "alpha": 0.05, **_QS_AR1}
    with pytest.raises(ts.TimeSeriesInputError, match="prewhiten must be stated"):
        ts.bai_perron_robust(y, ones, prewhiten=None, regime_variances=True, **base)  # type: ignore[arg-type]
    with pytest.raises(ts.TimeSeriesInputError, match="regime_variances must be stated"):
        ts.bai_perron_robust(y, ones, prewhiten=True, regime_variances=1, **base)  # type: ignore[arg-type]
    with pytest.raises(ts.TimeSeriesInputError, match="kernel 'bartlett' is not built"):
        ts.bai_perron_robust(
            y,
            ones,
            max_breaks=2,
            trim=0.15,
            alpha=0.05,
            prewhiten=True,
            regime_variances=True,
            kernel="bartlett",
            bandwidth="andrews-ar1",  # type: ignore[arg-type]
        )
    with pytest.raises(ts.TimeSeriesInputError, match="bandwidth rule 'nw1994' is not built"):
        ts.bai_perron_robust(
            y,
            ones,
            max_breaks=2,
            trim=0.15,
            alpha=0.05,
            prewhiten=True,
            regime_variances=True,
            kernel="quadratic-spectral",
            bandwidth="nw1994",  # type: ignore[arg-type]
        )
    bad = y.copy()
    bad[10] = np.nan
    with pytest.raises(ts.TimeSeriesInputError, match="NaN"):
        _robust(bad, ones, max_breaks=2)
    with pytest.raises(ts.TimeSeriesInputError, match="trim"):
        _robust(y, ones, max_breaks=2, trim=0.12)
    # A result says what it is (ADR 0011, decision 4) and cannot be changed.
    r = _robust(y, ones, max_breaks=2, prewhiten=False, regime_variances=False)
    assert r.distribution and r.n_obs == 100 and r.sup_f[0].critical_value == 8.58
    assert (r.robust, r.prewhiten, r.regime_variances) == (True, False, False)
    assert all(len(t.bandwidths) == 1 for t in r.sup_f)
    with pytest.raises(AttributeError):
        r.robust = False  # type: ignore[misc]
    plain = ts.bai_perron(y, ones, max_breaks=2, trim=0.15, alpha=0.05)
    assert (plain.robust, plain.prewhiten, plain.kernel, plain.bandwidth_rule) == (
        False,
        None,
        None,
        None,
    )
    assert plain.regime_variances is False and plain.sup_f[0].bandwidths == ()
    with pytest.raises(ts.TimeSeriesInputError, match="by two to prewhiten"):
        _robust(y[:20], np.ones((20, 1)), max_breaks=1, trim=0.10)
    # A regime fitted exactly (a series flat for a stretch the dates isolate) has no
    # long-run variance; the non-robust tests are defined there and still run.
    flat = np.r_[np.zeros(30), np.random.default_rng(30).normal(3.0, 1.0, size=70)]
    assert ts.bai_perron(flat, ones, max_breaks=1, trim=0.15, alpha=0.05).partitions == ((30,),)
    with pytest.raises(ts.TimeSeriesInputError, match="observations 0..29 is fitted exactly"):
        _robust(flat, ones, max_breaks=1)
    # A unit root in the scores' AR(1) or prewhitening VAR(1) leaves the bandwidth or
    # the recolouring undefined.
    with pytest.raises(ts.TimeSeriesInputError, match="unit root"):
        ts._andrews_ar1_bandwidth(np.ones((30, 1)))
    with pytest.raises(ts.TimeSeriesInputError, match="unit root"):
        ts._hac(np.ones((30, 1)), True)


# --------------------------------------------------------------------------------------
# CUSUM

# gretl's standardized CUSUM of recursive residuals for g_realinv on a constant,
# g_realgdp and L.realint (statsmodels' macro data), three decimals; as recorded in
# statsmodels' test_diagnostic.py (TestDiagnosticG.test_recursive_residuals).
_GRETL_CUSUM = """
-2.151 -3.748 -3.114 -3.096 -1.865 -2.230 -1.194 -3.500 -3.638 -4.447 -4.602 -4.631
-3.999 -4.830 -5.429 -5.435 -6.554 -8.093 -8.567 -7.532 -7.079 -8.468 -9.320 -12.256
-11.932 -11.454 -11.690 -11.318 -12.665 -12.842 -11.693 -10.803 -12.113 -12.109
-13.002 -11.897 -10.787 -10.159 -9.038 -9.007 -8.634 -7.552 -7.153 -6.447 -5.183
-3.794 -3.511 -3.979 -3.236 -3.793 -3.699 -5.056 -5.724 -4.888 -4.309 -3.688 -3.918
-3.735 -3.452 -2.086 -6.520 -7.959 -6.760 -6.855 -6.032 -4.405 -4.123 -4.075 -3.235
-3.115 -3.131 -2.986 -1.813 -4.824 -4.424 -4.796 -4.000 -3.390 -4.485 -4.669 -4.560
-3.834 -5.507 -3.792 -2.427 -1.756 -0.354 1.150 0.586 0.643 1.773 -0.830 -0.388 0.517
0.819 2.240 3.791 3.187 3.409 2.431 0.668 0.957 -0.928 0.327 -0.285 -0.625 -2.316
-1.986 -0.744 -1.396 -1.728 -0.646 -2.602 -2.741 -2.289 -2.897 -1.934 -2.532 -3.175
-2.806 -3.099 -2.658 -2.487 -2.515 -2.224 -2.416 -1.141 0.650 -0.947 0.725 0.439 0.885
2.419 2.642 2.745 3.506 4.491 5.377 4.624 5.523 6.488 6.097 5.390 6.299 6.656 6.735
8.151 7.260 7.846 8.771 8.400 8.717 9.916 9.008 8.910 8.294 8.982 8.540 8.395 7.782
7.794 8.142 8.362 8.400 7.850 7.643 8.228 6.408 7.218 7.699 7.895 8.725 8.938 8.781
8.350 9.136 9.056 10.365 10.495 10.704 10.784 10.275 10.389 11.586 11.033 11.335
11.661 10.522 10.392 10.521 10.126 9.428 9.734 8.954 9.949 10.595 8.016 6.636 6.975
"""


def _macro_regression(macro: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    g_inv = 400 * np.diff(np.log(macro["realinv"]))
    g_gdp = 400 * np.diff(np.log(macro["realgdp"]))
    lint = macro["realint"][:-1]
    return g_inv, np.column_stack([np.ones(len(g_inv)), g_gdp, lint])


def test_cusum_matches_gretl(macro: dict[str, np.ndarray]) -> None:
    y, x = _macro_regression(macro)
    r = ts.cusum(y, x, alpha=0.05)
    gretl = np.array([float(v) for v in _GRETL_CUSUM.split()])
    assert len(gretl) == len(r.path) == len(y) - 3
    assert np.max(np.abs(r.path - gretl)) <= 0.0005 + 1e-12  # gretl prints 3 decimals
    assert r.recursive_residuals.std(ddof=1) == pytest.approx(10.7242, abs=5e-5)


def test_cusum_matches_statsmodels(macro: dict[str, np.ndarray]) -> None:
    y, x = _macro_regression(macro)
    r = ts.cusum(y, x, alpha=0.05)
    rr = recursive_olsresiduals(sm.OLS(y, x).fit(), skip=3, alpha=0.95)
    # statsmodels' path starts with the exactly fitted observation k - 1 (a zero), and
    # its boundary array is one shorter than its path
    np.testing.assert_allclose(r.path, rr[5][1:], atol=1e-11)
    np.testing.assert_allclose(r.recursive_residuals, rr[4][3:], rtol=1e-10)
    np.testing.assert_allclose(r.boundary[:-1], rr[6][1][1:], rtol=1e-13)


def test_cusum_boundary_probabilities_are_brown_durbin_evans_levels() -> None:
    """At a = 0.850, 0.948 and 1.143 the crossing probability is 10%, 5% and 1%
    (Brown, Durbin and Evans 1975, eq. (15) and the values below it)."""
    for a, level in ((0.850, 0.10), (0.948, 0.05), (1.143, 0.01)):
        p = 2 * (1 - stats.norm.cdf(3 * a) + math.exp(-4 * a * a) * stats.norm.cdf(a))
        assert p == pytest.approx(level, abs=2e-4)


def test_cusum_detects_a_planted_break_and_holds_its_level_without_one() -> None:
    rng = np.random.default_rng(1975)
    reps, n = 300, 120
    ones = np.ones((n, 1))
    crossed_null = sum(ts.cusum(rng.normal(size=n), ones, alpha=0.05).crossed for _ in range(reps))
    assert crossed_null <= _binomial_upper(reps, 0.05)
    found = 0
    for _ in range(40):
        y = rng.normal(size=n)
        y[60:] += 1.5
        r = ts.cusum(y, ones, alpha=0.05)
        found += r.crossed
        assert r.crossed == (r.statistic > r.critical_value)
    assert found >= 36


# --------------------------------------------------------------------------------------
# Refusals: nothing returns a number on broken assumptions


def test_every_procedure_refuses_nans() -> None:
    y = np.random.default_rng(19).normal(size=60)
    bad = y.copy()
    bad[10] = np.nan
    ones = np.ones((60, 1))
    calls = [
        lambda: ts.ols_newey_west(bad, y, lags=2),
        lambda: ts.ols_newey_west(y, bad, lags=2),
        lambda: ts.ols_hodrick(bad, y, horizon=3),
        lambda: ts.adf(bad, trend="c", lags=1),
        lambda: ts.kpss(bad, trend="c", lags=2),
        lambda: ts.ar1(bad),
        lambda: ts.stambaugh(bad, y),
        lambda: ts.granger(y, bad, lags=1),
        lambda: ts.campbell_thompson(bad, y, first=5, lags=0),
        lambda: ts.clark_west(y, bad, y, lags=0),
        lambda: ts.diebold_mariano(y, bad, y, horizon=1, loss="squared"),
        lambda: ts.benjamini_hochberg(np.array([0.1, np.nan]), q=0.1),
        lambda: ts.bai_perron(bad, ones, max_breaks=2, trim=0.15, alpha=0.05),
        lambda: ts.cusum(bad, ones, alpha=0.05),
    ]
    for call in calls:
        with pytest.raises(ts.TimeSeriesInputError, match="NaN"):
            call()


def test_constant_and_collinear_regressors_are_refused() -> None:
    rng = np.random.default_rng(20)
    y = rng.normal(size=50)
    x = rng.normal(size=50)
    with pytest.raises(ts.TimeSeriesInputError, match="constant"):
        ts.ols_newey_west(y, np.column_stack([x, np.full(50, 2.0)]), lags=1)
    with pytest.raises(ts.TimeSeriesInputError, match="rank deficient"):
        ts.ols_newey_west(y, np.column_stack([x, 2 * x + 1]), lags=1)
    with pytest.raises(ts.TimeSeriesInputError, match="fitted exactly"):
        ts.ols_newey_west(1.0 + 0.5 * x, x, lags=1)
    with pytest.raises(ts.TimeSeriesInputError, match="returns are constant"):
        ts.ols_hodrick(np.full(50, 0.01), x, horizon=3)
    with pytest.raises(ts.TimeSeriesInputError, match="constant"):
        ts.ols_hodrick(y, np.full(50, 1.0), horizon=2)
    with pytest.raises(ts.TimeSeriesInputError, match="constant"):
        ts.ar1(np.full(20, 3.0))
    with pytest.raises(ts.TimeSeriesInputError, match="constant"):
        ts.granger(y, np.full(50, 1.0), lags=2)
    with pytest.raises(ts.TimeSeriesInputError, match="rank deficient"):
        ts.bai_perron(
            y, np.column_stack([np.ones(50), np.ones(50)]), max_breaks=1, trim=0.15, alpha=0.05
        )
    dummy = np.zeros(50)
    dummy[:10] = 1.0  # constant within every segment after observation 9
    with pytest.raises(ts.TimeSeriesInputError, match="rank deficient"):
        ts.bai_perron(y, np.column_stack([np.ones(50), dummy]), max_breaks=1, trim=0.15, alpha=0.05)
    with pytest.raises(ts.TimeSeriesInputError, match="rank"):
        ts.cusum(y, np.column_stack([np.ones(50), np.r_[np.zeros(5), x[5:]]]), alpha=0.05)
    with pytest.raises(ts.TimeSeriesInputError, match="never changes"):
        ts.concordance(np.ones(20), (rng.normal(size=20) > 0).astype(float), lags=1)


def test_samples_too_short_for_their_lags_are_refused() -> None:
    y = np.random.default_rng(21).normal(size=12)
    with pytest.raises(ts.TimeSeriesInputError, match="too few"):
        ts.ols_newey_west(y, np.random.default_rng(1).normal(size=(12, 2)), lags=9)
    with pytest.raises(ts.TimeSeriesInputError, match="exceed"):
        ts.adf(y, trend="ct", lags=5)
    with pytest.raises(ts.TimeSeriesInputError, match="exceeds"):
        ts.adf(y, trend="c", lags="aic", max_lags=6)
    with pytest.raises(ts.TimeSeriesInputError, match="too few"):
        ts.kpss(y, trend="ct", lags=11)
    with pytest.raises(ts.TimeSeriesInputError, match="too few"):
        ts.granger(y, y[::-1].copy(), lags=4)
    with pytest.raises(ts.TimeSeriesInputError, match="too few"):
        ts.ols_hodrick(y, y[::-1].copy(), horizon=11)
    with pytest.raises(ts.TimeSeriesInputError, match="must exceed"):
        ts.bai_perron(y, np.ones((12, 1)), max_breaks=2, trim=0.05, alpha=0.05)
    with pytest.raises(ts.TimeSeriesInputError, match="at most 3 breaks"):
        ts.bai_perron(y, np.ones((12, 1)), max_breaks=4, trim=0.20, alpha=0.05)
    with pytest.raises(ts.TimeSeriesInputError, match="at least 5"):
        ts.ar1(y[:4])


def test_unstated_or_untabulated_choices_are_refused() -> None:
    y = np.random.default_rng(22).normal(size=100)
    with pytest.raises(ts.TimeSeriesInputError, match="max_lags"):
        ts.adf(y, trend="c", lags="aic")
    with pytest.raises(ts.TimeSeriesInputError, match="trend"):
        ts.adf(y, trend="ctt", lags=1)  # type: ignore[arg-type]
    with pytest.raises(ts.TimeSeriesInputError, match="trim"):
        ts.bai_perron(y, np.ones((100, 1)), max_breaks=2, trim=0.12, alpha=0.05)
    with pytest.raises(ts.TimeSeriesInputError, match="alpha"):
        ts.bai_perron(y, np.ones((100, 1)), max_breaks=2, trim=0.15, alpha=0.03)
    with pytest.raises(ts.TimeSeriesInputError, match="alpha"):
        ts.cusum(y, np.ones((100, 1)), alpha=0.025)
    with pytest.raises(ts.TimeSeriesInputError, match="seed"):
        ts.stationary_bootstrap_indices(50, block_length=3.0, n_boot=10, seed=None)  # type: ignore[arg-type]
    with pytest.raises(ts.TimeSeriesInputError, match="0 and 1"):
        ts.concordance(np.array([0, 1, 2.0]), np.array([0, 1, 1.0]), lags=0)


def test_results_say_what_they_are() -> None:
    """ADR 0011 decision 4: statistic, p-value or critical value, the distribution, the
    sample size and the lags, on every test result."""
    rng = np.random.default_rng(23)
    y = rng.normal(size=120)
    x = rng.normal(size=120)
    results = [
        ts.ols_newey_west(y, x, lags=3),
        ts.ols_hodrick(y, x, horizon=4),
        ts.adf(y, trend="c", lags=2),
        ts.kpss(y, trend="c", lags=4),
        ts.granger(y, x, lags=2),
        ts.clark_west(y, 0 * y, 0.1 * x, lags=0),
        ts.diebold_mariano(y, x, 0 * y, horizon=1, loss="squared"),
        ts.concordance((x > 0).astype(float), (y > 0).astype(float), lags=2),
        ts.cusum(y, np.ones((120, 1)), alpha=0.05),
        ts.bai_perron(y, np.ones((120, 1)), max_breaks=2, trim=0.15, alpha=0.05),
    ]
    for r in results:
        assert r.distribution
        assert r.n_obs > 0
        names = set(vars(r))
        assert names & {"p_value", "p_values", "critical_value", "critical_values", "sup_f"}
        assert names & {"lags", "n_regressors", "max_breaks"}
        with pytest.raises(AttributeError):
            r.n_obs = 1  # type: ignore[misc]
