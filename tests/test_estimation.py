"""The constrained WLS on simulated markets where the truth is known (test strategy, 1-2).

The simulation draws exposures, industries and caps, chooses factor returns that obey
the constraint, and builds returns from the model equation with specific noise whose
variance falls with size as ``1 / sqrt(cap)``, the assumption behind the weights. The
estimator must then recover the chosen factor returns:

- within its own standard errors: over many days, the standardized errors
  ``(f_hat - f) / se`` have variance 1 (0.9 to 1.1 on 3,300 draws, about four
  standard deviations of that statistic either side) and none exceeds 5;
- to ``1e-9`` when the noise is ``1e-12``: the solver and the constraint are exact.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from fu.estimation import CrossSection, FactorSpec, estimate_day, industry_code, model_factors
from fu.model import US_EQUITY_V1, ModelConfig, Style

STYLES = ("size", "beta", "momentum", "value")
INDUSTRIES = ("Banks", "Software", "Energy", "Retail", "Utilities", "Mining")
CONFIG: ModelConfig = replace(US_EQUITY_V1, styles=tuple(Style(s, ((s, 1.0),)) for s in STYLES))
FACTORS = model_factors(CONFIG, INDUSTRIES)
K = len(FACTORS)
IND_SLOTS = [i for i, f in enumerate(FACTORS) if f.role == "industry"]
STYLE_SLOTS = [i for i, f in enumerate(FACTORS) if f.role == "style"]


def _market(rng: np.random.Generator, n: int = 2000, thin: int | None = None):
    cap = np.exp(rng.normal(21.0, 1.5, n))
    industry = rng.integers(0, len(INDUSTRIES), n)
    if thin is not None:
        industry[industry == thin] = (thin + 1) % len(INDUSTRIES)
    x = rng.normal(size=(n, len(STYLES)))
    return CrossSection(np.arange(1, n + 1), x, industry, np.ones(n, bool), cap)


def _truth(
    rng: np.random.Generator, xs: CrossSection, rows: np.ndarray | None = None
) -> np.ndarray:
    """Factor returns obeying the constraint over ``rows`` (the regression's rows)."""
    rows = np.ones(len(xs.ids), bool) if rows is None else rows
    ind_r, cap_r = xs.industry[rows], xs.cap[rows]
    f = np.zeros(K)
    f[0] = rng.normal(0.0005, 0.01)
    present = np.unique(ind_r)
    shares = np.array([cap_r[ind_r == i].sum() for i in present]) / cap_r.sum()
    ind = rng.normal(0, 0.005, len(present))
    ind -= shares @ ind / shares.sum()  # cap-weighted industry returns sum to zero
    f[[IND_SLOTS[i] for i in present]] = ind
    f[STYLE_SLOTS] = rng.normal(0, 0.003, len(STYLES))
    return f


def _returns(rng: np.random.Generator, xs: CrossSection, f: np.ndarray, noise: float):
    fitted = f[0] + f[[IND_SLOTS[i] for i in xs.industry]] + xs.exposures @ f[STYLE_SLOTS]
    sd = noise * (xs.cap / np.median(xs.cap)) ** -0.25
    return fitted + rng.normal(size=len(xs.ids)) * sd


def _ones(n: int) -> np.ndarray:
    return np.ones(n, bool)


def test_recovers_known_factor_returns_within_their_standard_errors() -> None:
    rng = np.random.default_rng(20261203)
    z: list[np.ndarray] = []
    for _ in range(300):
        xs = _market(rng)
        f = _truth(rng, xs)
        res = estimate_day(xs, _returns(rng, xs, f, 0.02), _ones(len(xs.ids)), FACTORS, CONFIG)
        assert res.estimated and not res.absent
        z.append((res.factor_return - f) / res.std_error)
    zz = np.concatenate(z)
    assert np.all(np.abs(zz) < 5.0)
    assert 0.9 < float(np.mean(zz**2)) < 1.1


def test_recovers_exactly_without_noise_and_holds_the_constraint() -> None:
    rng = np.random.default_rng(7)
    xs = _market(rng)
    f = _truth(rng, xs)
    res = estimate_day(xs, _returns(rng, xs, f, 1e-12), _ones(len(xs.ids)), FACTORS, CONFIG)
    np.testing.assert_allclose(res.factor_return, f, rtol=0, atol=1e-9)
    shares = np.array([xs.cap[xs.industry == i].sum() for i in range(len(INDUSTRIES))])
    assert shares / shares.sum() @ res.factor_return[IND_SLOTS] == pytest.approx(0.0, abs=1e-15)


def test_an_industry_with_no_member_is_absent_and_the_rest_are_recovered() -> None:
    rng = np.random.default_rng(11)
    xs = _market(rng, thin=2)
    f = _truth(rng, xs)
    res = estimate_day(xs, _returns(rng, xs, f, 1e-12), _ones(len(xs.ids)), FACTORS, CONFIG)
    missing = IND_SLOTS[2]
    assert res.absent == [FACTORS[missing].code]
    assert np.isnan(res.factor_return[missing])
    keep = [i for i in range(K) if i != missing]
    np.testing.assert_allclose(res.factor_return[keep], f[keep], atol=1e-9)


def test_rows_missing_an_exposure_are_left_out_not_zero_filled() -> None:
    rng = np.random.default_rng(13)
    xs = _market(rng)
    used = np.arange(len(xs.ids)) >= 50
    f = _truth(rng, xs, used)
    r = _returns(rng, xs, f, 1e-12)
    xs.exposures[:50, 1] = np.nan
    r[:50] += 0.5  # were those rows used with a zero exposure, this would bias the fit
    res = estimate_day(xs, r, _ones(len(xs.ids)), FACTORS, CONFIG)
    assert res.n_obs == len(xs.ids) - 50
    np.testing.assert_allclose(res.factor_return, f, atol=1e-9)
    assert np.all(np.isnan(res.specific_return[:50]))


def test_a_one_day_misalignment_is_detected() -> None:
    """Returns built on yesterday's exposures do not fit today's: the fit falls apart."""
    rng = np.random.default_rng(17)
    xs = _market(rng)
    f = _truth(rng, xs)
    r = _returns(rng, xs, f, 0.001)
    aligned = estimate_day(xs, r, _ones(len(xs.ids)), FACTORS, CONFIG)
    shifted = CrossSection(
        xs.ids,
        0.8 * xs.exposures + 0.6 * rng.normal(size=xs.exposures.shape),
        xs.industry,
        xs.in_estu,
        xs.cap,
    )
    misaligned = estimate_day(shifted, r, _ones(len(xs.ids)), FACTORS, CONFIG)
    z_ok = np.abs((aligned.factor_return - f) / aligned.std_error)[STYLE_SLOTS]
    z_bad = np.abs((misaligned.factor_return - f) / misaligned.std_error)[STYLE_SLOTS]
    assert z_ok.max() < 5
    assert z_bad.max() > 10


def test_pure_factor_portfolios_have_unit_own_and_zero_other_style_exposure() -> None:
    rng = np.random.default_rng(19)
    xs = _market(rng)
    f = _truth(rng, xs)
    r = _returns(rng, xs, f, 0.02)
    res = estimate_day(xs, r, _ones(len(xs.ids)), FACTORS, CONFIG, keep_omega=True)
    assert res.omega is not None
    x_full = np.zeros((len(xs.ids), K))
    x_full[:, 0] = 1.0
    x_full[np.arange(len(xs.ids)), [IND_SLOTS[i] for i in xs.industry]] = 1.0
    x_full[:, STYLE_SLOTS] = xs.exposures
    exposure = res.omega @ x_full  # row k: portfolio k's exposure to every factor
    np.testing.assert_allclose(exposure[:, STYLE_SLOTS], np.eye(K)[:, STYLE_SLOTS], atol=1e-10)
    # The estimator is linear in returns: each portfolio's return is its factor's return.
    np.testing.assert_allclose(res.omega @ r, res.factor_return, atol=1e-14)


def test_return_identity_and_the_data_error_screen() -> None:
    rng = np.random.default_rng(23)
    xs = _market(rng)
    f = _truth(rng, xs)
    r = _returns(rng, xs, f, 0.02)
    r[0], r[1] = 7.0, -1.0  # +700% in a day; a total loss is not a plausible daily return
    one = _ones(len(xs.ids))
    one[2] = False  # a return spanning a halt
    res = estimate_day(xs, r, one, FACTORS, CONFIG)
    assert res.screened[:2].all() and not res.screened[2:].any()
    assert np.isnan(res.specific_return[:3]).all()
    fitted = (
        res.factor_return[0]
        + res.factor_return[[IND_SLOTS[i] for i in xs.industry]]
        + xs.exposures @ res.factor_return[STYLE_SLOTS]
    )
    np.testing.assert_allclose((fitted + res.specific_return)[3:], r[3:], atol=1e-14)
    assert res.n_obs == len(xs.ids) - 3
    assert np.nansum(res.regression_weight) == pytest.approx(1.0)


def test_too_few_observations_means_no_regression_not_zeros() -> None:
    rng = np.random.default_rng(29)
    xs = _market(rng, n=12)
    res = estimate_day(xs, rng.normal(0, 0.01, 12), _ones(12), FACTORS, CONFIG)
    assert not res.estimated
    assert np.isnan(res.factor_return).all()
    assert sorted(res.absent) == sorted(f.code for f in FACTORS)


def test_industry_codes_are_valid_factor_codes() -> None:
    assert industry_code("Banks - Regional") == "ind_banks_regional"
    assert industry_code("3D Printing") == "ind_x_3d_printing"
    assert isinstance(FACTORS[0], FactorSpec) and FACTORS[0].code == "market"
