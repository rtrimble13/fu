"""The Markov-switching estimator (ADR 0012, decisions 5 to 10; EI-14.1).

Each test is written to fail on the defect it names: a filter that is wrong in a
three-month case worked by hand, a likelihood or a smoother that disagrees with an
independent implementation (statsmodels, test-only: settled here, as a cross-check of
the likelihood and the smoother at stated parameters, never imported under ``src/``),
a score that is not the likelihood's gradient, an estimator that does not recover
known parameters, a result that changes between two runs, and a degenerate or
non-converging estimate that is not refused. The module's import isolation is tested
in ``test_stubs.py``.
"""

from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest

from fu.regime.switching import (
    STATES,
    SwitchingFit,
    SwitchingInputError,
    SwitchingOptions,
    SwitchingParams,
    SwitchingRefused,
    fit_markov_switching,
    hamilton_filter,
    kim_smoother,
    limit_outliers,
    loglik_and_score,
    starting_values,
    theta_from_params,
)

sm = pytest.importorskip("statsmodels.api")

TRUE = SwitchingParams(
    mu_contraction=-1.0,
    mu_expansion=0.5,
    sigma_contraction=1.0,
    sigma_expansion=0.6,
    p_contraction_stay=0.85,
    p_expansion_stay=0.95,
)

OPTIONS = SwitchingOptions(
    min_obs=60,
    sigma_floor=1e-3,
    floor_margin=1e-2,
    split_quantiles=(0.1, 0.2, 0.3),
    n_random_starts=7,
    seed=20261206,
    max_iter=500,
    gtol=1e-5,
    grad_tolerance=1e-3,
    loglik_tolerance=1e-6,
    min_agreeing_starts=2,
)


def simulate(n: int, params: SwitchingParams, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """A two-state series and its states (0 contraction, 1 expansion)."""
    rng = np.random.default_rng(seed)
    states = np.empty(n, dtype=int)
    states[0] = 0 if rng.uniform() < params.ergodic()[0] else 1
    for t in range(1, n):
        stay = params.p_contraction_stay if states[t - 1] == 0 else params.p_expansion_stay
        states[t] = states[t - 1] if rng.uniform() < stay else 1 - states[t - 1]
    mu = np.where(states == 0, params.mu_contraction, params.mu_expansion)
    sd = np.where(states == 0, params.sigma_contraction, params.sigma_expansion)
    return mu + sd * rng.standard_normal(n), states


@pytest.fixture(scope="module")
def sample() -> tuple[np.ndarray, np.ndarray]:
    return simulate(800, TRUE, seed=1)


@pytest.fixture(scope="module")
def fit(sample: tuple[np.ndarray, np.ndarray]) -> SwitchingFit:
    return fit_markov_switching(sample[0], OPTIONS)


# --------------------------------------------------------------------------------------
# The filter, by hand and against statsmodels


def test_three_month_filter_matches_values_worked_by_hand() -> None:
    """mu = (-1, 1), sigma = (1, 1), p_cc = 0.8, p_ee = 0.9; y = (-1, 0, 1).

    The ergodic start is pi_c = (1 - 0.9) / ((1 - 0.8) + (1 - 0.9)) = 1/3. With equal
    standard deviations the density ratio is phi(y - 1) / phi(y + 1) = exp(2y), so
    the filtered contraction probability is pred / (pred + (1 - pred) exp(2y)), and the
    next prediction is 0.8 f + 0.1 (1 - f) = 0.1 + 0.7 f:

    - month 1, y = -1: pred 1/3; f = 1 / (1 + 2 exp(-2)) = 0.7869860422.
      Likelihood 1/3 phi(0) + 2/3 phi(2) = 0.1689747378.
    - month 2, y = 0: pred 0.1 + 0.7 x 0.7869860422 = 0.6508902295; exp(0) = 1, so
      f = pred = 0.6508902295. Likelihood phi(1) = 0.2419707245.
    - month 3, y = 1: pred 0.1 + 0.7 x 0.6508902295 = 0.5556231607;
      f = 0.5556231607 / (0.5556231607 + 0.4443768393 exp(2)) = 0.1447256215.
      Likelihood 0.5556231607 phi(2) + 0.4443768393 phi(0) = 0.2072793411.

    The log-likelihood is the sum of the logs: -4.7706325104.
    """
    params = SwitchingParams(-1.0, 1.0, 1.0, 1.0, 0.8, 0.9)
    result = hamilton_filter([-1.0, 0.0, 1.0], params)
    expected = [0.7869860422, 0.6508902295, 0.1447256215]
    np.testing.assert_allclose(result.filtered[:, 0], expected, atol=1e-10)
    np.testing.assert_allclose(result.filtered.sum(axis=1), 1.0, atol=1e-15)
    expected_ll = math.log(0.1689747378) + math.log(0.2419707245) + math.log(0.2072793411)
    assert result.loglik == pytest.approx(-4.7706325104, abs=1e-9)
    assert result.loglik == pytest.approx(expected_ll, abs=1e-9)
    assert STATES == ("contraction", "expansion")


def _statsmodels_params(p: SwitchingParams) -> np.ndarray:
    # statsmodels' MarkovRegression order: p[0->0], p[1->0], const[0], const[1],
    # sigma2[0], sigma2[1]; its default initial distribution is the ergodic one.
    return np.array(
        [
            p.p_contraction_stay,
            1.0 - p.p_expansion_stay,
            p.mu_contraction,
            p.mu_expansion,
            p.sigma_contraction**2,
            p.sigma_expansion**2,
        ]
    )


def test_likelihood_and_smoother_match_statsmodels(sample: tuple[np.ndarray, np.ndarray]) -> None:
    """The log-likelihood, the filtered and the smoothed probabilities at stated
    parameters, against statsmodels' Markov-switching regression (test-only)."""
    y = sample[0]
    model = sm.tsa.MarkovRegression(y, k_regimes=2, switching_variance=True)
    for params in (TRUE, SwitchingParams(-0.4, 0.9, 0.7, 1.3, 0.6, 0.97)):
        ref = model.smooth(_statsmodels_params(params))
        assert hamilton_filter(y, params).loglik == pytest.approx(ref.llf, rel=1e-12)
        np.testing.assert_allclose(
            hamilton_filter(y, params).filtered[:, 0],
            ref.filtered_marginal_probabilities[:, 0],
            atol=1e-10,
        )
        np.testing.assert_allclose(
            kim_smoother(y, params).smoothed[:, 0],
            ref.smoothed_marginal_probabilities[:, 0],
            atol=1e-10,
        )


def test_the_estimate_is_at_least_as_good_as_statsmodels_fit(
    sample: tuple[np.ndarray, np.ndarray], fit: SwitchingFit
) -> None:
    """statsmodels' own search (EM, then BFGS) finds no higher likelihood."""
    model = sm.tsa.MarkovRegression(sample[0], k_regimes=2, switching_variance=True)
    ref = model.fit(disp=False)
    assert fit.loglik >= ref.llf - 1e-6


def test_the_smoother_is_labelled_and_ends_at_the_filter(
    sample: tuple[np.ndarray, np.ndarray],
) -> None:
    y = sample[0]
    smoothed = kim_smoother(y, TRUE)
    assert "evaluation only" in smoothed.label
    np.testing.assert_allclose(smoothed.smoothed[-1], hamilton_filter(y, TRUE).filtered[-1])
    np.testing.assert_allclose(smoothed.smoothed.sum(axis=1), 1.0, atol=1e-12)


def test_the_score_is_the_gradient_of_the_likelihood(
    sample: tuple[np.ndarray, np.ndarray],
) -> None:
    """The Fisher-identity score against central differences of the log-likelihood."""
    y = sample[0][:200]
    floor = OPTIONS.sigma_floor
    for params in (TRUE, SwitchingParams(-0.4, 0.9, 0.7, 1.3, 0.6, 0.97)):
        theta = theta_from_params(params, sigma_floor=floor)
        _, score = loglik_and_score(y, theta, sigma_floor=floor)
        h = 1e-6
        numeric = np.array(
            [
                (
                    loglik_and_score(y, theta + h * e, sigma_floor=floor)[0]
                    - loglik_and_score(y, theta - h * e, sigma_floor=floor)[0]
                )
                / (2 * h)
                for e in np.eye(theta.size)
            ]
        )
        np.testing.assert_allclose(score, numeric, rtol=1e-5, atol=1e-5)


# --------------------------------------------------------------------------------------
# Recovery


def test_recovers_known_parameters_within_sample_size_tolerances(
    sample: tuple[np.ndarray, np.ndarray], fit: SwitchingFit
) -> None:
    """Each estimate lies within four of its large-sample standard deviations of the
    truth, computed from the sample size as if the states were observed: a mean's is
    sigma / sqrt(n pi), a standard deviation's sigma / sqrt(2 n pi), a staying
    probability's sqrt(p (1 - p) / (n pi)). Observing the states only through the data
    widens the true spread a little; four of these leaves room for that and still
    fails on a mislabelled state or a misplaced parameter."""
    y, states = sample
    n = y.size
    pi_c, pi_e = TRUE.ergodic()
    est = fit.params
    tol = {
        "mu_contraction": TRUE.sigma_contraction / math.sqrt(n * pi_c),
        "mu_expansion": TRUE.sigma_expansion / math.sqrt(n * pi_e),
        "sigma_contraction": TRUE.sigma_contraction / math.sqrt(2 * n * pi_c),
        "sigma_expansion": TRUE.sigma_expansion / math.sqrt(2 * n * pi_e),
        "p_contraction_stay": math.sqrt(
            TRUE.p_contraction_stay * (1 - TRUE.p_contraction_stay) / (n * pi_c)
        ),
        "p_expansion_stay": math.sqrt(
            TRUE.p_expansion_stay * (1 - TRUE.p_expansion_stay) / (n * pi_e)
        ),
    }
    for name, sd in tol.items():
        assert abs(getattr(est, name) - getattr(TRUE, name)) <= 4 * sd, name
    # The filtered probabilities classify the simulated states.
    accuracy = float(np.mean((fit.filtered[:, 0] > 0.5) == (states == 0)))
    assert accuracy >= 0.88
    # And the estimate is the optimum: the score vanishes there.
    assert fit.grad_norm <= OPTIONS.grad_tolerance
    assert fit.standard_errors.values is not None
    assert all(v > 0 for v in fit.standard_errors.values)


def test_labels_follow_the_means_not_the_start(sample: tuple[np.ndarray, np.ndarray]) -> None:
    """The contraction state is the lower-mean state, whichever start won."""
    fit = fit_markov_switching(sample[0], OPTIONS)
    assert fit.params.mu_contraction < fit.params.mu_expansion
    flipped = fit_markov_switching(-sample[0], OPTIONS)
    assert flipped.params.mu_contraction == pytest.approx(-fit.params.mu_expansion, abs=1e-4)
    assert flipped.params.sigma_contraction == pytest.approx(fit.params.sigma_expansion, abs=1e-4)


# --------------------------------------------------------------------------------------
# Determinism and the starts


def test_two_runs_are_byte_identical(sample: tuple[np.ndarray, np.ndarray]) -> None:
    a = fit_markov_switching(sample[0], OPTIONS)
    b = fit_markov_switching(sample[0], OPTIONS)
    assert a.theta.tobytes() == b.theta.tobytes()
    assert a.filtered.tobytes() == b.filtered.tobytes()
    assert a.starts == b.starts
    assert a.standard_errors == b.standard_errors
    assert a.params == b.params


def test_starts_come_from_the_data_and_the_seed(sample: tuple[np.ndarray, np.ndarray]) -> None:
    y = sample[0]
    starts = starting_values(y, OPTIONS)
    assert [s.origin for s in starts] == [
        "quantile 0.1",
        "quantile 0.2",
        "quantile 0.3",
        *(f"random {k}" for k in range(7)),
    ]
    again = starting_values(y, OPTIONS)
    assert all(a.theta.tobytes() == b.theta.tobytes() for a, b in zip(starts, again, strict=True))
    reseeded = starting_values(y, dataclasses.replace(OPTIONS, seed=OPTIONS.seed + 1))
    pairs = list(zip(starts, reseeded, strict=True))
    assert all(a.theta.tobytes() == b.theta.tobytes() for a, b in pairs[:3])
    assert all(a.theta.tobytes() != b.theta.tobytes() for a, b in pairs[3:])


def test_every_start_is_recorded(fit: SwitchingFit) -> None:
    assert len(fit.starts) == 10
    best = fit.starts[fit.best_start]
    assert best.success and best.loglik == fit.loglik
    # The chosen start is the earliest converged start that tied for the best.
    for record in fit.starts[: fit.best_start]:
        assert not record.success or record.loglik < fit.loglik - OPTIONS.loglik_tolerance
    assert fit.n_agreeing >= OPTIONS.min_agreeing_starts
    assert all(r.iterations > 0 and math.isfinite(r.grad_norm) for r in fit.starts)


# --------------------------------------------------------------------------------------
# Refusal


def test_a_degenerate_series_is_refused() -> None:
    """A run of identical values lets one state's standard deviation fall to the floor
    and the likelihood grow without bound: refused, never returned."""
    y = np.random.default_rng(3).normal(0.5, 1.0, 200)
    y[100:115] = -0.2
    with pytest.raises(SwitchingRefused) as caught:
        fit_markov_switching(y, OPTIONS)
    assert caught.value.reason == "sigma_at_floor"
    assert len(caught.value.starts) == 10


def test_a_non_converging_estimate_is_refused(sample: tuple[np.ndarray, np.ndarray]) -> None:
    with pytest.raises(SwitchingRefused) as caught:
        fit_markov_switching(sample[0], dataclasses.replace(OPTIONS, max_iter=2))
    assert caught.value.reason == "optimizer_failed"


def test_a_gradient_above_tolerance_is_refused(sample: tuple[np.ndarray, np.ndarray]) -> None:
    with pytest.raises(SwitchingRefused) as caught:
        fit_markov_switching(sample[0], dataclasses.replace(OPTIONS, grad_tolerance=1e-12))
    assert caught.value.reason == "gradient_above_tolerance"


def test_too_few_agreeing_starts_is_refused() -> None:
    """On a series with one state, the starts scatter over flat optima."""
    y = np.random.default_rng(3).normal(0.0, 1.0, 200)
    with pytest.raises(SwitchingRefused) as caught:
        fit_markov_switching(y, dataclasses.replace(OPTIONS, min_agreeing_starts=10))
    assert caught.value.reason == "too_few_agreeing_starts"


@pytest.mark.parametrize(
    ("series", "match"),
    [
        (np.r_[np.zeros(30), np.nan, np.ones(30)], "NaN"),
        (np.arange(10.0), "minimum"),
        (np.ones(80), "constant"),
        (np.ones((80, 2)), "one-dimensional"),
    ],
)
def test_bad_input_is_refused(series: np.ndarray, match: str) -> None:
    with pytest.raises(SwitchingInputError, match=match):
        fit_markov_switching(series, OPTIONS)


def test_options_are_checked() -> None:
    with pytest.raises(SwitchingInputError, match="min_agreeing_starts"):
        dataclasses.replace(OPTIONS, min_agreeing_starts=11)
    with pytest.raises(SwitchingInputError, match="quantile"):
        dataclasses.replace(OPTIONS, split_quantiles=(0.0, 0.2))
    with pytest.raises(SwitchingInputError, match="staying probability"):
        SwitchingParams(-1.0, 1.0, 1.0, 1.0, 1.0, 0.5)


def test_nothing_is_projected_past_the_last_observation(fit: SwitchingFit) -> None:
    """EI-R15: the fit's probabilities end at the last observation; no field holds a
    predicted (next-period) probability."""
    assert fit.filtered.shape == (fit.n_obs, 2)
    names = {f.name for f in dataclasses.fields(fit)}
    assert not any("predict" in n or "forecast" in n or "smooth" in n for n in names)


def test_the_estimate_does_not_depend_on_the_series_units(
    sample: tuple[np.ndarray, np.ndarray], fit: SwitchingFit
) -> None:
    """A monthly log change is of order 0.005. The same series in those units, with the
    floor scaled with it, gives the same estimate scaled, the same probabilities, the
    same convergence record and a log-likelihood shifted by n log(scale)."""
    scale, shift = 0.005, 0.002
    small = fit_markov_switching(
        sample[0] * scale + shift,
        dataclasses.replace(OPTIONS, sigma_floor=OPTIONS.sigma_floor * scale),
    )
    p, q = fit.params, small.params
    assert q.mu_contraction == pytest.approx(p.mu_contraction * scale + shift, rel=1e-9)
    assert q.mu_expansion == pytest.approx(p.mu_expansion * scale + shift, rel=1e-9)
    assert q.sigma_contraction == pytest.approx(p.sigma_contraction * scale, rel=1e-9)
    assert q.p_expansion_stay == pytest.approx(p.p_expansion_stay, rel=1e-9)
    np.testing.assert_allclose(small.filtered, fit.filtered, atol=1e-9)
    assert small.n_agreeing == fit.n_agreeing
    assert small.loglik == pytest.approx(fit.loglik - fit.n_obs * math.log(scale), rel=1e-12)
    assert small.standard_errors.values is not None
    assert fit.standard_errors.values is not None
    assert small.standard_errors.values[0] == pytest.approx(
        fit.standard_errors.values[0] * scale, rel=1e-4
    )


def test_limit_outliers_limits_by_the_median_and_drops_nothing() -> None:
    y = np.array([-100.0, 1.0, 2.0, 3.0, 4.0, 5.0, 100.0])
    # Median 3; absolute deviations 103, 2, 1, 0, 1, 2, 97: median 2; spread 2.9652.
    limited = limit_outliers(y, 4.0)
    assert limited.tolist() == pytest.approx([3 - 11.8608, 1, 2, 3, 4, 5, 3 + 11.8608])
    assert limit_outliers(limited, 1000.0).tolist() == limited.tolist()
    # A larger outlier is limited to the same place: it cannot move the estimate further.
    assert limit_outliers(np.where(y == 100.0, 1e9, y), 4.0).tolist() == limited.tolist()


@pytest.mark.parametrize("bad", [0.0, -1.0, math.inf, math.nan])
def test_limit_outliers_refuses_a_bad_limit_and_a_series_with_no_spread(bad: float) -> None:
    with pytest.raises(SwitchingInputError, match="max_robust_sd"):
        limit_outliers(np.arange(5.0), bad)
    with pytest.raises(SwitchingInputError, match="deviation is zero"):
        limit_outliers(np.array([1.0, 1.0, 1.0, 5.0]), 4.0)
