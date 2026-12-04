"""The cross-sectional steps on synthetic cross-sections (ADR 0005, steps 1 to 7)."""

from __future__ import annotations

import numpy as np
import pytest

from fu.exposures import combine, impute, orthogonalize, standardize, winsorize
from fu.model import EstuRule
from fu.universe import _size_rule


@pytest.fixture
def cs() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(7)
    n = 400
    return {
        "x": rng.standard_t(3, n) * 2 + 5,
        "cap": np.exp(rng.normal(20, 1.5, n)),
        "estu": rng.random(n) < 0.8,
        "industry": rng.integers(0, 6, n),
    }


def test_winsorize_clips_at_five_mads_of_the_estu(cs: dict[str, np.ndarray]) -> None:
    x, estu = cs["x"].copy(), cs["estu"]
    x[0] = 1e6
    clipped, hits = winsorize(x, estu, 5.0)
    ref = x[estu]
    med = np.median(ref)
    mad = np.median(np.abs(ref - med)) * 1.4826
    assert clipped.max() <= med + 5 * mad + 1e-12
    assert clipped[0] == pytest.approx(med + 5 * mad)
    assert hits == int(np.sum((x < med - 5 * mad) | (x > med + 5 * mad)))


def test_standardize_holds_the_estu_moments_exactly(cs: dict[str, np.ndarray]) -> None:
    x, cap, estu = cs["x"].copy(), cs["cap"], cs["estu"]
    x[3] = np.nan
    z = standardize(x, cap, estu)
    ref = estu & np.isfinite(z)
    assert np.dot(cap[ref], z[ref]) / cap[ref].sum() == pytest.approx(0.0, abs=1e-12)
    assert np.std(z[ref]) == pytest.approx(1.0, abs=1e-12)
    # Securities outside the ESTU are scored with the ESTU's statistics.
    out = ~estu & np.isfinite(x)
    scale = (z[ref][1] - z[ref][0]) / (x[ref][1] - x[ref][0])
    assert z[out][0] == pytest.approx(z[ref][0] + scale * (x[out][0] - x[ref][0]))


def test_combine_rescales_the_weights_of_descriptors_present() -> None:
    a = np.array([1.0, 1.0, np.nan])
    b = np.array([3.0, np.nan, np.nan])
    out = combine([(a, 0.75), (b, 0.25)])
    assert out[0] == pytest.approx(1.5)
    assert out[1] == pytest.approx(1.0)
    assert np.isnan(out[2])


def test_orthogonalize_leaves_no_cap_weighted_covariance(cs: dict[str, np.ndarray]) -> None:
    rng = np.random.default_rng(3)
    cap, estu = cs["cap"], cs["estu"]
    size = standardize(np.log(cap), cap, estu)
    beta = standardize(rng.normal(size=len(cap)), cap, estu)
    y = 0.6 * size - 0.3 * beta + rng.normal(size=len(cap))
    r = standardize(orthogonalize(y, [size, beta], cap, estu), cap, estu)
    w = cap[estu] / cap[estu].sum()
    for other in (size, beta):
        cov = np.dot(w, (r[estu] - np.dot(w, r[estu])) * (other[estu] - np.dot(w, other[estu])))
        assert cov == pytest.approx(0.0, abs=1e-10)


def test_impute_fills_only_missing_coverage_rows_and_flags_them(
    cs: dict[str, np.ndarray],
) -> None:
    rng = np.random.default_rng(11)
    cap, estu, industry = cs["cap"], cs["estu"], cs["industry"]
    size = standardize(np.log(cap), cap, estu)
    effect = np.array([0.5, -0.2, 0.1, 0.0, 0.3, -0.4])
    y = 0.4 * size + effect[industry] + rng.normal(0, 0.01, len(cap))
    coverage = np.ones(len(cap), bool)
    coverage[-1] = False
    missing = np.zeros(len(cap), bool)
    missing[[5, 9, len(cap) - 1]] = True
    observed = np.where(missing, np.nan, y)
    result = impute(observed, size, industry, cap, estu, coverage, 10)
    assert result is not None  # well above ten observations per parameter
    filled, flags = result
    assert flags.tolist() == (missing & coverage).tolist()
    assert np.isnan(filled[-1])  # not in coverage: never imputed
    np.testing.assert_allclose(filled[[5, 9]], y[[5, 9]], atol=0.05)
    assert np.array_equal(filled[~missing], y[~missing])


def test_size_rule_hysteresis() -> None:
    rule = EstuRule()
    cap = np.array([50.0, 30.0, 15.0, 3.0, 1.5, 0.5])  # total 100
    eligible = np.ones(6, bool)
    fresh = _size_rule(cap, eligible, np.zeros(6, bool), rule)
    # Entry: names whose cap before them is under 98% of the total.
    assert fresh.tolist() == [True, True, True, True, False, False]
    # A member at 98.0-98.5% before it stays (inside 99%); a non-member there does not enter.
    stay = _size_rule(cap, eligible, np.array([0, 0, 0, 0, 1, 0], bool), rule)
    assert stay[4]
    assert not stay[5]
