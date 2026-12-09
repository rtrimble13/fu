"""The macro diagnostics (``fu.diagnostics.macro``; ADR 0011, amendment for EI-7.5 and 7.6).

Everything here is planted on synthetic series, so the answer is known. Each reference
value is computed independently in the test: a closed form on the planted series (a
least-squares solve, a group mean, the Vasicek weight written out), or statsmodels where
it covers the procedure (Newey-West errors, ``use_correction=True`` as fu's convention;
Benjamini-Hochberg through ``multipletests``; weighted R-squared through WLS).
statsmodels is a test-only reference (ADR 0011, decision 2).
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm
from scipy import stats
from statsmodels.stats.multitest import multipletests

from fu.data import INDICATOR_TRANSFORMS
from fu.diagnostics import macro as mm
from fu.diagnostics import timeseries as ts
from fu.errors import InputError, UsageError

BOOT = mm.Bootstrap(seed=5, block_length=4.0, n_boot=199)


def _months(n: int, first: str = "2000-01-31") -> list[date]:
    return [d.date() for d in pd.date_range(first, periods=n, freq="ME")]


def _panel(x: np.ndarray, months: list[date], keys: list[str], dated: bool = False):
    index = pd.Index(months, name="month")
    values = pd.DataFrame(x, index=index, columns=keys)
    sources = pd.DataFrame("alfred", index=index, columns=keys, dtype=object)
    sources[values.isna()] = None
    flags = pd.DataFrame(dated, index=index, columns=keys)
    label = "real time" + (", lag_rule values included" if dated else "")
    return mm.MonthlyIndicators(values, sources, flags, "real_time", label, dated)


def _hac(y: np.ndarray, x: np.ndarray, lags: int):
    return sm.OLS(y, sm.add_constant(x)).fit(
        cov_type="HAC", cov_kwds={"maxlags": lags, "use_correction": True}, use_t=True
    )


# -- the vectorized Newey-West the bootstrap uses ---------------------------------------
@pytest.mark.parametrize("lags", [0, 1, 4])
def test_nw_slopes_is_ols_newey_west_for_every_column(lags: int) -> None:
    rng = np.random.default_rng(lags)
    x = rng.normal(size=(90, 2))
    y = x @ np.array([[0.4, -0.1, 0.0], [0.2, 0.3, 0.0]]) + rng.normal(size=(90, 3))
    b, s = mm.nw_slopes(y, x, lags)
    for c in range(3):
        fit = ts.ols_newey_west(y[:, c], x, lags=lags)
        np.testing.assert_allclose(b[:, c], fit.coefficients[1:], rtol=1e-12)
        np.testing.assert_allclose(s[:, c], fit.std_errors[1:], rtol=1e-10)
    with pytest.raises(ts.TimeSeriesInputError):
        mm.nw_slopes(y, np.ones(90), lags)


# -- shrinkage ---------------------------------------------------------------------------
def test_vasicek_moves_each_estimate_toward_the_target_by_exactly_its_weight() -> None:
    raw = np.array([0.50, 0.10, -0.30, 0.90, 0.20])
    se = np.array([0.10, 0.20, 0.30, 0.60, 0.05])
    target = 0.15
    # by hand: the dispersion about the target net of the mean sampling variance
    tau2 = np.mean((raw - target) ** 2) - np.mean(se**2)
    assert tau2 > 0
    weight = tau2 / (tau2 + se**2)
    s = mm.vasicek(raw, se, target)
    np.testing.assert_allclose(s.weights, weight, rtol=1e-14)
    np.testing.assert_allclose(s.shrunk - target, weight * (raw - target), rtol=1e-14)
    # the noisiest estimate (se 0.60) moves furthest: its weight on itself is smallest
    assert np.argmin(s.weights) == 3 and not s.floored
    # all noise: the dispersion is floored at zero and every estimate is the target
    flat = mm.vasicek(np.array([0.01, -0.01, 0.0]), np.array([1.0, 1.0, 1.0]), 0.0)
    assert flat.floored and flat.dispersion_variance == 0.0
    np.testing.assert_array_equal(flat.shrunk, np.zeros(3))
    with pytest.raises(InputError):
        mm.vasicek(np.array([0.1]), np.array([0.1]), 0.0)


# -- factor betas ------------------------------------------------------------------------
def _planted_betas(seed: int = 1, n: int = 240):
    rng = np.random.default_rng(seed)
    months = _months(n)
    x = rng.normal(size=(n, 2))
    planted = np.array([[0.010, -0.005], [0.000, 0.008], [0.0, 0.0]])
    r = 0.001 + x @ planted.T + rng.normal(0, 0.004, size=(n, 3))
    returns = pd.DataFrame(r, index=pd.Index(months, name="month"), columns=["FA", "FB", "FC"])
    return returns, _panel(x, months, ["G:level", "I:level"]), planted, x


def test_factor_betas_recover_planted_sensitivities() -> None:
    returns, panel, planted, x = _planted_betas()
    res = mm.factor_betas(returns, panel, window=60, lags=3, bootstrap=BOOT)
    full = res.full_sample.set_index(["factor_code", "indicator"])
    for c, f in enumerate(["FA", "FB", "FC"]):
        y = returns[f].to_numpy()
        # the closed form: least squares on [1, x]
        ls = np.linalg.lstsq(np.column_stack([np.ones(len(y)), x]), y, rcond=None)[0]
        ref = _hac(y, x, 3)
        for j, k in enumerate(["G:level", "I:level"]):
            row = full.loc[(f, k)]
            assert row["raw_beta"] == pytest.approx(ls[1 + j], rel=1e-10, abs=1e-15)
            assert row["std_error"] == pytest.approx(ref.bse[1 + j], rel=1e-10)
            assert row["p_value"] == pytest.approx(ref.pvalues[1 + j], rel=1e-8)
            assert abs(row["raw_beta"] - planted[c, j]) < 4 * row["std_error"]
    # the family's Benjamini-Hochberg p-values, against statsmodels
    p = res.full_sample["p_value"].to_numpy()
    bh = multipletests(p, method="fdr_bh")[1]
    np.testing.assert_allclose(res.full_sample["bh_adjusted_p"], bh, rtol=1e-12)
    assert set(res.full_sample["family_size"]) == {6}
    # the planted betas are found after the family's adjustment, the zero ones are not
    found = full["rw_adjusted_p"] <= 0.05
    assert found[("FA", "G:level")] and found[("FA", "I:level")] and found[("FB", "I:level")]
    assert not found[("FC", "G:level")] and not found[("FC", "I:level")]
    # a rolling window is the same regression on its months
    win = res.rolling[res.rolling["month"] == returns.index[99]].set_index(
        ["factor_code", "indicator"]
    )
    ys, xs = returns["FB"].to_numpy()[40:100], x[40:100]
    ls = np.linalg.lstsq(np.column_stack([np.ones(60), xs]), ys, rcond=None)[0]
    assert win.loc[("FB", "I:level"), "raw_beta"] == pytest.approx(ls[2], rel=1e-10)
    assert "p_value" not in res.rolling.columns  # estimates, not tests


def test_factor_betas_shrink_each_beta_by_exactly_its_weight() -> None:
    returns, panel, _, _ = _planted_betas(seed=2)
    res = mm.factor_betas(returns, panel, window=60, lags=2, bootstrap=BOOT)
    for frame in (res.full_sample, res.rolling.dropna(subset=["shrunk_beta"])):
        np.testing.assert_allclose(
            frame["shrunk_beta"], frame["shrink_weight"] * frame["raw_beta"], rtol=1e-12
        )
        assert (frame["target"] == 0.0).all()
    # the weight is the dispersion variance over itself plus the beta's sampling variance
    full = res.full_sample
    for _, g in full.groupby("indicator"):
        tau2 = max(0.0, np.mean(g["raw_beta"] ** 2) - np.mean(g["std_error"] ** 2))
        np.testing.assert_allclose(
            g["shrink_weight"], tau2 / (tau2 + g["std_error"] ** 2), rtol=1e-12
        )
        assert g["dispersion_variance"].iloc[0] == pytest.approx(tau2, rel=1e-12)


def test_every_betas_result_states_its_read_mode_and_shares() -> None:
    returns, panel, _, _ = _planted_betas(seed=3)
    panel.vintage_source.iloc[:30, 0] = "lag_rule"
    panel.dated_by_rule.iloc[:12, 0] = True
    panel.include_lag_rule = True
    panel.label = "real time, lag_rule values included before their realtime_start"
    res = mm.factor_betas(returns, panel, window=60, lags=2, bootstrap=BOOT)
    full = res.full_sample.iloc[0]
    n = 2 * len(returns)
    assert full["read_mode"] == panel.label and full["lag_rule_included"]
    assert full["sample"] == mm.IN_SAMPLE
    assert full["lag_rule_share"] == pytest.approx(30 / n)
    assert full["dated_by_rule_share"] == pytest.approx(12 / n)
    assert full["indicator_observations"] == n
    first = res.rolling.iloc[0]  # the first window: months 0 .. 59
    assert first["dated_by_rule_share"] == pytest.approx(12 / 120)
    assert first["lag_rule_share"] == pytest.approx(30 / 120)
    assert res.summary["read_mode"] == panel.label and res.summary["lag_rule_included"]


# -- security betas ----------------------------------------------------------------------
def test_security_betas_recover_planted_and_shrink_toward_the_cap_weighted_mean() -> None:
    rng = np.random.default_rng(4)
    n, names = 72, 40
    months = _months(n)
    x = rng.normal(size=(n, 1))
    planted = np.linspace(-0.01, 0.01, names)
    r = x @ planted[None, :] + rng.normal(0, 0.01, size=(n, names))
    window = pd.DataFrame(r, index=months, columns=range(1, names + 1))
    window.iloc[5, 3] = np.nan  # security 4 misses a month: no beta
    cap = np.linspace(1e9, 5e10, names)
    cs = pd.DataFrame(
        {
            "security_id": range(1, names + 1),
            "in_estu": [s != 7 for s in range(1, names + 1)],  # security 7 is outside
            "market_cap": cap,
            "size": (np.log(cap) - np.log(cap).mean()) / np.log(cap).std(),
            "value": rng.normal(size=names),
        }
    )
    rows, cov = mm.security_betas_at(months[-1], window, x, ["G:level"], cs, ["size", "value"], 2)
    have = [s for s in range(1, names + 1) if s not in (4, 7)]
    assert list(rows["security_id"]) == have
    for s in (1, 20, 40):
        y = window[s].to_numpy()
        ls = np.linalg.lstsq(np.column_stack([np.ones(n), x]), y, rcond=None)[0]
        got = rows.set_index("security_id").loc[s]
        assert got["raw_beta"] == pytest.approx(ls[1], rel=1e-10)
        assert abs(got["raw_beta"] - planted[s - 1]) < 4 * got["std_error"]
    w = cap[[s - 1 for s in have]]
    target = float(np.dot(w, rows["raw_beta"]) / w.sum())
    np.testing.assert_allclose(rows["target"], target, rtol=1e-12)
    np.testing.assert_allclose(
        rows["shrunk_beta"] - target,
        rows["shrink_weight"] * (rows["raw_beta"] - target),
        rtol=1e-10,
        atol=1e-16,
    )
    c = cov[0]
    estu = [s for s in range(1, names + 1) if s != 7]
    assert c["n_estu"] == len(estu) and c["n_beta"] == len(have)
    assert c["share_names"] == pytest.approx(len(have) / len(estu))
    assert c["share_cap"] == pytest.approx(w.sum() / cap[[s - 1 for s in estu]].sum())
    # dispersion against sampling error, by hand
    raw_disp = np.mean((rows["raw_beta"] - target) ** 2)
    msv = np.mean(rows["std_error"] ** 2)
    assert c["dispersion_sd"] == pytest.approx(np.sqrt(raw_disp), rel=1e-12)
    assert c["mean_sampling_se"] == pytest.approx(np.sqrt(msv), rel=1e-12)
    assert c["signal_share"] == pytest.approx((raw_disp - msv) / raw_disp, rel=1e-10)
    # the candidate's variance inflation against the styles, weighted by sqrt(cap),
    # against statsmodels' weighted least squares
    styles = cs.set_index("security_id").loc[have, ["size", "value"]].to_numpy()
    wls = sm.WLS(rows["shrunk_beta"].to_numpy(), sm.add_constant(styles), weights=np.sqrt(w))
    assert c["vif_against_styles"] == pytest.approx(1 / (1 - wls.fit().rsquared), rel=1e-8)


# -- predictive regressions --------------------------------------------------------------
def _predictive(seed: int, slope: float, n: int = 180, k: int = 3, j: int = 2):
    rng = np.random.default_rng(seed)
    months = _months(n)
    x = rng.normal(size=(n, j))
    logr = rng.normal(0.0, 0.02, size=(n, k))
    logr[1:, 0] += slope * x[:-1, 0]  # factor 0's return over m+1 on indicator 0 at m
    returns = pd.DataFrame(
        np.expm1(logr), index=pd.Index(months, name="month"), columns=[f"F{c}" for c in range(k)]
    )
    keys = [f"X{i}:level" for i in range(j)]
    return returns, _panel(x, months, keys)


def test_a_planted_predictive_relation_is_found() -> None:
    returns, panel = _predictive(seed=11, slope=0.008)
    res = mm.predictive_regressions(
        returns,
        panel,
        horizons=[1],
        se_method="newey-west",
        lags=2,
        min_window=60,
        bootstrap=BOOT,
    )
    ins = res.in_sample.set_index(["factor_code", "indicator"])
    planted = ins.loc[("F0", "X0:level")]
    assert planted["slope"] == pytest.approx(0.008, abs=4 * planted["std_error"])
    assert planted["bh_adjusted_p"] <= 0.05 and planted["rw_adjusted_p"] <= 0.05
    oos = res.out_of_sample.set_index(["factor_code", "indicator"]).loc[("F0", "X0:level")]
    assert oos["r2_oos"] > 0 and oos["clark_west_p_value"] <= 0.05
    # in-sample slope and errors against an independent fit: log return over m+1 on x at m
    y = np.log1p(returns["F0"].to_numpy())[1 : 1 + 179]
    ref = _hac(y, panel.values["X0:level"].to_numpy()[:179], 2)
    assert planted["slope"] == pytest.approx(ref.params[1], rel=1e-10)
    assert planted["std_error"] == pytest.approx(ref.bse[1], rel=1e-10)


def test_nulls_are_not_found_beyond_the_controlled_rate() -> None:
    """Seeded families with nothing planted: the share with any rejection at 5% after
    either adjustment stays within a binomial tolerance of 5% (the 99.9% quantile)."""
    m = 40
    any_bh = any_rw = 0
    for seed in range(m):
        returns, panel = _predictive(seed=1000 + seed, slope=0.0)
        res = mm.predictive_regressions(
            returns,
            panel,
            horizons=[1],
            se_method="newey-west",
            lags=2,
            min_window=60,
            bootstrap=mm.Bootstrap(seed=seed, block_length=4.0, n_boot=99),
        )
        any_bh += bool((res.in_sample["bh_adjusted_p"] <= 0.05).any())
        any_rw += bool((res.in_sample["rw_adjusted_p"] <= 0.05).any())
        assert set(res.in_sample["family_size"]) == {6}
    bound = stats.binom.ppf(0.999, m, 0.05)
    assert any_bh <= bound and any_rw <= bound, (any_bh, any_rw, bound)


def test_every_predictive_grid_reports_family_size_and_both_adjustments() -> None:
    returns, panel = _predictive(seed=12, slope=0.004)
    for se in ("newey-west", "hodrick"):
        res = mm.predictive_regressions(
            returns,
            panel,
            horizons=[1, 3, 6],
            se_method=se,
            lags="nw1994",
            min_window=48,
            bootstrap=BOOT,
        )
        ins = res.in_sample
        assert len(ins) == 3 * 2 * 3 and set(ins["family_size"]) == {18}
        assert ins["bh_adjusted_p"].between(0, 1).all() and ins["rw_adjusted_p"].between(0, 1).all()
        np.testing.assert_allclose(
            ins["bh_adjusted_p"], multipletests(ins["p_value"], method="fdr_bh")[1], rtol=1e-12
        )
        assert res.summary["family_size"] == 18
        # every horizon on the same forecast months
        assert ins.groupby("horizon")["n_obs"].nunique().eq(1).all()
        assert ins["n_obs"].nunique() == 1


def test_out_of_sample_forecasts_use_only_what_is_known_at_each_date() -> None:
    """A leakage-style test: change every pair realized after t and the indicator after
    t; every forecast made at or before t is unchanged. The same check catches a
    forecaster that uses the pair realized at t (a mutation)."""
    rng = np.random.default_rng(21)
    n, t = 120, 80
    x = rng.normal(size=n)
    y = 0.3 * x + rng.normal(size=n)
    for h in (1, 3):
        _, f, b = mm.oos_forecasts(y, x, h, 30)
        y2, x2 = y.copy(), x.copy()
        y2[t - h + 1 :] += 5.0  # pairs realized after t (y[s] is realized at s + h)
        x2[t + 1 :] -= 3.0
        _, f2, b2 = mm.oos_forecasts(y2, x2, h, 30)
        np.testing.assert_array_equal(f[: t + 1], f2[: t + 1])
        np.testing.assert_array_equal(b[: t + 1], b2[: t + 1])
        assert not np.allclose(f[t + 1 :], f2[t + 1 :])  # it tested something

        def leaky(yv: np.ndarray, xv: np.ndarray, h: int = h) -> np.ndarray:
            out = np.full(n, np.nan)
            for s in range(30 + h - 1, n):
                c = np.polyfit(xv[: s - h + 2], yv[: s - h + 2], 1)  # one pair too many
                out[s] = c[0] * xv[s] + c[1]
            return out

        assert not np.array_equal(leaky(y, x)[: t + 1], leaky(y2, x2)[: t + 1])
    # each forecast against a closed form on its window, and the h = 1 R-squared
    _, f, b = mm.oos_forecasts(y, x, 1, 30)
    for s in (30, 77, 119):
        c = np.polyfit(x[:s], y[:s], 1)
        assert f[s] == pytest.approx(c[0] * x[s] + c[1], rel=1e-10)
        assert b[s] == pytest.approx(np.mean(y[:s]), rel=1e-12)
    r2 = 1 - np.sum((y[30:] - f[30:]) ** 2) / np.sum((y[30:] - b[30:]) ** 2)
    ct = ts.campbell_thompson(y, f, first=30, lags=0)
    assert ct.r2_oos == pytest.approx(r2, rel=1e-12)


def test_a_planted_revision_look_ahead_shows_in_the_comparison() -> None:
    """Only the revised value predicts: the real-time grid has the first print, an
    independent draw. Rerun on the revised values, the comparison reports the slope and
    t-statistic the revision brings."""
    rng = np.random.default_rng(31)
    n = 180
    months = _months(n)
    truth, first = rng.normal(size=n), rng.normal(size=n)
    logr = rng.normal(0, 0.01, size=(n, 2))
    logr[1:, 0] += 0.006 * truth[:-1]
    returns = pd.DataFrame(
        np.expm1(logr), index=pd.Index(months, name="month"), columns=["FREV", "FNULL"]
    )
    kw = dict(horizons=[1], se_method="newey-west", lags=2, min_window=60, bootstrap=BOOT)
    rt = mm.predictive_regressions(returns, _panel(first[:, None], months, ["R:level"]), **kw)
    lt = mm.predictive_regressions(returns, _panel(truth[:, None], months, ["R:level"]), **kw)
    cmp = mm.compare_revised(rt, lt).set_index("factor_code")
    rev = cmp.loc["FREV"]
    assert rev["slope_difference"] == pytest.approx(
        lt.in_sample.set_index("factor_code").loc["FREV", "slope"]
        - rt.in_sample.set_index("factor_code").loc["FREV", "slope"],
        rel=1e-12,
    )
    assert rev["slope_difference"] > 0.004 and rev["t_stat_difference"] > 4
    assert rev["r2_oos_difference"] > 0
    assert abs(cmp.loc["FNULL", "t_stat_difference"]) < 4


# -- premia ------------------------------------------------------------------------------
def test_premia_are_the_means_by_state_with_a_hac_difference_test() -> None:
    rng = np.random.default_rng(41)
    n = 200
    months = _months(n)
    state = (rng.uniform(size=n) < 0.2).astype(float)
    r = rng.normal(0.005, 0.02, size=(n, 2))
    r[:, 0] -= 0.02 * state
    returns = pd.DataFrame(r, index=pd.Index(months, name="month"), columns=["FREC", "FNULL"])
    shares = {
        "indicator_observations": n,
        "vintage_source_share": {"alfred": 1.0},
        "lag_rule_share": 0.0,
        "dated_by_rule_share": 0.0,
    }
    res = mm.premia(
        returns,
        pd.Series(state, index=months),
        label_kind="a test label",
        lags=3,
        bootstrap=BOOT,
        shares=shares,
        read_mode="real time",
        lag_rule_included=False,
    )
    t = res.table.set_index("factor_code")
    for f in ("FREC", "FNULL"):
        means = returns[f].groupby(state).mean()
        assert t.loc[f, "mean_state_0"] == pytest.approx(means[0.0], rel=1e-10)
        assert t.loc[f, "mean_state_1"] == pytest.approx(means[1.0], rel=1e-10)
        ref = _hac(returns[f].to_numpy(), state, 3)
        assert t.loc[f, "t_stat"] == pytest.approx(ref.tvalues[1], rel=1e-10)
    assert t.loc["FREC", "rw_adjusted_p"] <= 0.05 and t.loc["FNULL", "bh_adjusted_p"] > 0.05
    assert set(t["family_size"]) == {2}
    with pytest.raises(InputError, match="at least two months"):
        mm.premia(
            returns,
            pd.Series(np.r_[1.0, np.zeros(n - 1)], index=months),
            label_kind="x",
            lags=3,
            bootstrap=BOOT,
            shares=shares,
            read_mode="real time",
            lag_rule_included=False,
        )


# -- labels, months, refusals ------------------------------------------------------------
@pytest.mark.parametrize("text", ["USREC:level", "SYN_GROWTH:level,USRECM:diff"])
def test_recession_labels_are_never_regressors(text: str) -> None:
    with pytest.raises(UsageError, match="never as regressors"):
        mm.parse_indicators(text, INDICATOR_TRANSFORMS)


@pytest.mark.parametrize("text", ["SYN_GROWTH", "SYN_GROWTH:smooth", "A:level,A:level"])
def test_an_indicator_states_its_transform_once(text: str) -> None:
    with pytest.raises(UsageError):
        mm.parse_indicators(text, INDICATOR_TRANSFORMS)


def test_monthly_returns_compound_complete_months_only() -> None:
    sessions = [date(2020, 1, d) for d in (2, 3, 6, 31)] + [date(2020, 2, d) for d in (3, 28)]
    daily = pd.DataFrame(
        {
            "date": sessions + sessions[:5],
            "factor_code": ["A"] * 6 + ["B"] * 5,
            "factor_return": [0.01, -0.02, 0.03, 0.005, 0.1, -0.1, 0.01, 0.01, 0.01, 0.01, 0.2],
        }
    )
    months = [date(2020, 1, 31), date(2020, 2, 29)]
    out, report = mm.monthly_factor_returns(daily, sessions, months)
    assert out.loc[date(2020, 1, 31), "A"] == pytest.approx(1.01 * 0.98 * 1.03 * 1.005 - 1)
    assert out.loc[date(2020, 2, 29), "A"] == pytest.approx(1.1 * 0.9 - 1)
    assert np.isnan(out.loc[date(2020, 2, 29), "B"])  # a session missing: not compounded
    assert report.set_index("factor_code").loc["B", "months_missing"] == 1
    with pytest.raises(InputError, match="not a session"):
        mm.monthly_factor_returns(
            pd.concat(
                [
                    daily,
                    pd.DataFrame(
                        {"date": [date(2020, 1, 4)], "factor_code": ["A"], "factor_return": [0.0]}
                    ),
                ]
            ),
            sessions,
            months,
        )


def test_a_gap_inside_the_sample_is_refused_not_skipped() -> None:
    observed = pd.Series([False, True, True, False, True, False], index=_months(6))
    with pytest.raises(InputError, match="inside the sample lack a value"):
        mm.contiguous_sample(observed, "a test")
    ok = pd.Series([False, True, True, True, False], index=_months(5))
    assert mm.contiguous_sample(ok, "a test") == _months(5)[1:4]


def test_a_strict_gap_is_refused_naming_the_option() -> None:
    with pytest.raises(InputError, match="--include-lag-rule"):
        mm.refuse_strict_gaps({"SYN_LATE:level": [date(2019, 1, 31), date(2019, 2, 28)]})
    mm.refuse_strict_gaps({})


def test_break_dates_do_not_depend_on_the_series_units() -> None:
    """Bai-Perron's dates and F statistics, robust or not, are invariant to an affine
    change of the series, and ``series_breaks`` no longer standardizes it: a level far
    from zero in its own units (1e8 moving by 40) is tested as it is (ADR 0011,
    amendment for #25)."""
    rng = np.random.default_rng(51)
    y = np.r_[rng.normal(0.0, 1.0, 60), rng.normal(3.0, 1.0, 60)]
    dates = _months(120)
    a = mm.series_breaks("y", y, dates)
    for other in (2.5e5 + 40.0 * y, 1e8 + 40.0 * y):
        b = mm.series_breaks("y", other, dates)
        assert a["n_breaks"] >= 1 and a["break_dates"] == b["break_dates"]
        assert b["sup_f_1"] == pytest.approx(a["sup_f_1"], rel=1e-8)
        assert b["secondary"]["break_dates"] == a["secondary"]["break_dates"]
        assert b["secondary"]["sup_f_1"] == pytest.approx(a["secondary"]["sup_f_1"], rel=1e-6)
    assert a["robust"] is True and a["label"] == mm.BREAKS_ROBUST
    assert a["options"] == mm.BREAKS_OPTIONS
    assert a["secondary"]["robust"] is False and a["secondary"]["label"] == mm.BREAKS_SECONDARY


def test_series_breaks_report_the_robust_mean_shift_with_perrons_options() -> None:
    """The reported breaks are the generic layer's robust Bai-Perron of a mean shift,
    with Perron's defaults for the robust tests (prewhitened, regime-specific
    variances); the secondary result is the non-robust one on a constant and the own
    lag, its dates one month later in the sample (the lag uses the first month)."""
    rng = np.random.default_rng(52)
    y = np.r_[rng.normal(0.0, 1.0, 50), rng.normal(2.5, 1.0, 70)]
    dates = _months(120)
    got = mm.series_breaks("y", y, dates)
    assert mm.BREAKS_OPTIONS == {
        "robust": True,
        "prewhiten": True,
        "regime_variances": True,
        "kernel": "quadratic-spectral",
        "bandwidth": "andrews-ar1",
    }
    ref = ts.bai_perron_robust(
        y,
        np.ones((120, 1)),
        max_breaks=5,
        trim=0.15,
        alpha=0.05,
        prewhiten=True,
        regime_variances=True,
        kernel="quadratic-spectral",
        bandwidth="andrews-ar1",
    )
    assert got["sup_f_1"] == ref.sup_f[0].statistic
    assert got["sequential_f"] == [t.statistic for t in ref.sequential]
    assert got["break_dates"] == [dates[i] for i in ref.break_indices]
    assert "serially correlated" in got["assumptions"]
    plain = ts.bai_perron(
        y[1:], np.column_stack([np.ones(119), y[:-1]]), max_breaks=5, trim=0.15, alpha=0.05
    )
    assert got["secondary"]["break_dates"] == [dates[1:][i] for i in plain.break_indices]
    assert got["secondary"]["sup_f_1"] == plain.sup_f[0].statistic
