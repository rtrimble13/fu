"""The EWMA risk model against sums written out by hand (test strategy, section 2)."""

from __future__ import annotations

import numpy as np
import pytest

from fu.errors import OutputInvariantError
from fu.indices import IndexState
from fu.risk import (
    FactorRiskState,
    SpecificRiskState,
    decay,
    pack_upper,
    specific_risk,
    unpack_upper,
)


def _hand_cov(rows: list[np.ndarray], half_life: float) -> np.ndarray:
    """Complete sessions only, each weighted by its age in sessions."""
    lam = 0.5 ** (1 / half_life)
    k = len(rows[0])
    num, den = np.zeros((k, k)), 0.0
    for age, f in enumerate(reversed(rows)):
        if np.all(np.isfinite(f)):
            num += lam**age * np.outer(f, f)
            den += lam**age
    return num / den


def test_factor_covariance_is_the_complete_session_ewma() -> None:
    rng = np.random.default_rng(3)
    rows = [rng.normal(0, [0.01, 0.02, 0.005]) for _ in range(40)]
    rows[5][1] = np.nan  # a session factor b was absent: it decays the sums, adds nothing
    state = FactorRiskState.empty(("a", "b", "c"))
    added = [state.update(f, decay(10)) for f in rows]
    assert added.count(False) == 1 and not added[5]
    assert state.count == 39
    assert state.covariance(40) is None  # 39 complete sessions
    cov = state.covariance(30)
    assert cov is not None
    np.testing.assert_allclose(cov, _hand_cov(rows, 10), rtol=1e-12)
    assert np.all(np.linalg.eigvalsh(cov) >= -1e-18)


def test_a_covariance_that_is_not_positive_semi_definite_is_refused() -> None:
    state = FactorRiskState.empty(("a", "b"))
    state.sums = np.array([[1.0, 2.0], [2.0, 1.0]])  # impossible from outer products
    state.weight, state.count = 1.0, 500
    with pytest.raises(OutputInvariantError, match="positive semi-definite"):
        state.covariance(252)


def test_packing_round_trips_in_row_major_upper_order() -> None:
    m = np.array([[1.0, 2.0, 3.0], [2.0, 4.0, 5.0], [3.0, 5.0, 6.0]])
    assert pack_upper(m) == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    np.testing.assert_array_equal(unpack_upper(pack_upper(m), 3), m)


def test_specific_variance_decays_on_missing_days_and_needs_its_minimum() -> None:
    lam = decay(4)
    state = SpecificRiskState.empty()
    ids = np.array([10, 20])
    history = [np.array([0.01, np.nan]), np.array([-0.02, 0.03]), np.array([np.nan, -0.01])]
    for u in history:
        state.update(ids, u, lam)
    var, count = state.lookup(np.array([10, 20, 30]))
    # security 10: 0.01 two days ago, -0.02 one day ago, nothing today
    want = (lam**2 * 0.01**2 + lam * 0.02**2) / (lam**2 + lam)
    assert var[0] == pytest.approx(want, rel=1e-14)
    assert count.tolist() == [2, 2, 0] and np.isnan(var[2])


def test_the_structural_fallback_scores_short_histories_and_flags_them() -> None:
    rng = np.random.default_rng(5)
    n = 400
    ids = np.arange(n, dtype=np.int64)
    x = rng.normal(size=(n, 2))
    industry = rng.integers(0, 3, n)
    true_vol = np.exp(-4.0 + 0.3 * x[:, 0] + 0.1 * industry)
    state = SpecificRiskState.empty()
    young = np.arange(n) >= 350  # the last 50 have only a few returns
    for day in range(120):
        u = rng.normal(size=n) * true_vol
        u[young & (day < 115)] = np.nan
        state.update(ids, u, decay(84))
    vol, structural = specific_risk(
        state, ids, x, industry, np.ones(n, bool), np.full(n, 1e9), min_obs=63, lam=decay(84)
    )
    assert structural.tolist() == young.tolist()
    assert np.isfinite(vol).all()
    ratio = vol[young] / true_vol[young]
    assert 0.8 < float(np.median(ratio)) < 1.25  # the fallback is of the right size
    # Own-history forecasts are the EWMA itself.
    var, _ = state.lookup(ids[~young])
    np.testing.assert_allclose(vol[~young], np.sqrt(var), rtol=1e-14)


def test_index_levels_compound_and_carry_through_an_absent_day() -> None:
    idx = IndexState.base(("a", "b"), 100.0)
    r1 = idx.chain(np.array([0.01, -0.02]))
    r2 = idx.chain(np.array([np.nan, 0.03]))
    assert r1.tolist() == [0.01, -0.02]
    assert np.isnan(r2[0])
    np.testing.assert_allclose(idx.levels, [100 * 1.01, 100 * 0.98 * 1.03], rtol=1e-15)


def test_own_history_needs_recent_observations_not_old_ones() -> None:
    # The audit's minor finding 3 (the owner's decision, 2026-12-04): 100 returns long
    # ago, then a long gap, are not an own history; it is rebuilt by recent returns.
    rng = np.random.default_rng(9)
    lam = decay(84)
    n = 300
    ids = np.arange(n, dtype=np.int64)
    x = rng.normal(size=(n, 2))
    industry = rng.integers(0, 3, n)
    state = SpecificRiskState.empty()
    gap = ids < 20  # these stop reporting after 100 sessions
    for day in range(600):
        u = rng.normal(size=n) * 0.02
        if day >= 100:
            u[gap] = np.nan
        state.update(ids, u, lam)
    _, count = state.lookup(ids)
    assert (count[gap] >= 63).all()  # the old rule would call this an own history
    args = (x, industry, np.ones(n, bool), np.full(n, 1e9))
    _, structural = specific_risk(state, ids, *args, min_obs=63, lam=lam)
    assert structural[gap].all() and not structural[~gap].any()
    # 63 consecutive returns rebuild it. The old returns still weigh about one
    # observation (lam**500 of 100), so it may be rebuilt a session early, never sooner.
    for day in range(63):
        u = rng.normal(size=n) * 0.02
        state.update(ids, u, lam)
        _, structural = specific_risk(state, ids, *args, min_obs=63, lam=lam)
        if day < 60:
            assert structural[gap].all(), day
    assert not structural[gap].any()
