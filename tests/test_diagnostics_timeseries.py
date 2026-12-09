"""The generic time-series layer against published and independent reference values.

ADR 0011, decisions 1 to 4. Every procedure is checked against a value computed
elsewhere: a published table or example, another program's output recorded with its
source (Stata, R, gretl), or statsmodels, which is a test-only dependency (Gate B,
2026-12-06) and the independent reference for HAC, ADF, KPSS, Granger
and Benjamini-Hochberg. Procedures statsmodels does not cover are checked
against a published value where one can be reproduced, against an independent
implementation written here from the paper's formula, and by seeded simulations with
a known truth. Its import isolation is tested in ``test_stubs.py``.

Simulations are seeded and small enough to keep the file to a few seconds; each
rejection-rate check is held to a binomial bound, not to a loosened point value.
"""

from __future__ import annotations

import math
import warnings

import numpy as np
import pytest
from scipy import stats

from fu.diagnostics import timeseries as ts

sm = pytest.importorskip("statsmodels.api")
from statsmodels.datasets import macrodata  # noqa: E402
from statsmodels.stats.multitest import multipletests  # noqa: E402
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


# --------------------------------------------------------------------------------------
# Refusals: nothing returns a number on broken assumptions


def test_every_procedure_refuses_nans() -> None:
    y = np.random.default_rng(19).normal(size=60)
    bad = y.copy()
    bad[10] = np.nan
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
    with pytest.raises(ts.TimeSeriesInputError, match="at least 5"):
        ts.ar1(y[:4])


def test_unstated_or_untabulated_choices_are_refused() -> None:
    y = np.random.default_rng(22).normal(size=100)
    with pytest.raises(ts.TimeSeriesInputError, match="max_lags"):
        ts.adf(y, trend="c", lags="aic")
    with pytest.raises(ts.TimeSeriesInputError, match="trend"):
        ts.adf(y, trend="ctt", lags=1)  # type: ignore[arg-type]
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
    ]
    for r in results:
        assert r.distribution
        assert r.n_obs > 0
        names = set(vars(r))
        assert names & {"p_value", "p_values", "critical_value", "critical_values", "sup_f"}
        assert names & {"lags", "n_regressors", "max_breaks"}
        with pytest.raises(AttributeError):
            r.n_obs = 1  # type: ignore[misc]
