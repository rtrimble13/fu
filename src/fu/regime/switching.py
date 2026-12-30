"""The two-state Markov-switching estimator (ADR 0012, decisions 5 to 10).

Arrays in, estimates out. Like the generic diagnostics layers, this module imports
nothing else from fu, so it can be lifted out as its own package; a test holds it to
that. It is written on numpy and scipy only (statsmodels is a test-only reference).

The model
---------
A series ``y[t]`` is drawn, in each period, from one of two states: state 0,
*contraction*, and state 1, *expansion*. Within state ``j`` it is normal with mean
``mu_j`` and standard deviation ``sigma_j``. The state follows a first-order Markov
chain with staying probabilities ``p_cc`` (contraction to contraction) and ``p_ee``
(expansion to expansion). The first period's state is drawn from the chain's ergodic
distribution. There is no autoregressive term.

Identification (decision 6): the contraction state is the one with the lower mean,
imposed by the parameterization ``mu_c = mu_e - exp(d)``, so the labels cannot switch
between estimates.

Estimation (decision 7): maximum likelihood through the Hamilton filter, over the
unconstrained vector ``theta = (mu_e, d, u_c, u_e, a_c, a_e)`` where
``sigma_j = floor + exp(u_j)`` and ``p_jj = 1 / (1 + exp(-a_j))``. The gradient is
exact: the Fisher identity gives the score of the observed likelihood as the expected
complete-data score under the smoothed state probabilities. scipy's BFGS minimizes the
negative log-likelihood from every starting value, on the series standardized by its
sample mean and standard deviation (the model is affine-equivariant, so the estimate
is scaled back exactly; the tolerances then do not depend on the series' units).

Starting values (decision 9) come from the data and a seed, never from anything else:
for each stated quantile ``q``, the sample is split into the months at or below its
``q``-quantile (contraction) and the rest, and each state's mean, standard deviation
and staying probability are read from that split; then a stated number of draws from
``numpy.random.default_rng(seed)``, scaled by the sample's own moments.

Refusal (decision 10): :func:`fit_markov_switching` raises :class:`SwitchingRefused`,
carrying the record of every start, when a standard deviation is at its floor at the
best log-likelihood (the degenerate solution in which one state fits a handful of
months), no start that reached the best log-likelihood reports convergence, the
gradient's largest absolute element at the chosen optimum is above its tolerance, or
fewer converged starts than stated reach the best log-likelihood. The chosen start is
the earliest converged one within ``loglik_tolerance`` of the best.

What is never produced
----------------------
Nothing here projects a state probability past the last observation: no predicted
next-period probability and no transition matrix applied forward (EI-R15). The Hamilton
filter's one-step predictions are internal to the recursion and are not returned. The
Kim smoother (:func:`kim_smoother`) uses observations after each period; it exists for
evaluation only and its result says so.

What every function promises (as ``fu.diagnostics.timeseries``)
---------------------------------------------------------------
It refuses rather than guesses (:class:`SwitchingInputError`, a ``ValueError``, for an
input that breaks an assumption); nothing that changes a number is defaulted (every
option of :class:`SwitchingOptions` is stated by the caller); and it is deterministic:
no global random state, the same arrays and options give the same result bit for bit
on the same library versions.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field

import numpy as np
from scipy import optimize

FloatArray = np.ndarray

#: The states, in the order every array here uses.
STATES = ("contraction", "expansion")

#: The natural parameters, in the order every vector of them uses.
PARAMETERS = (
    "mu_contraction",
    "mu_expansion",
    "sigma_contraction",
    "sigma_expansion",
    "p_contraction_stay",
    "p_expansion_stay",
)

_LOG_SQRT_2PI = 0.5 * math.log(2.0 * math.pi)


class SwitchingInputError(ValueError):
    """The input visibly breaks an assumption of the estimator."""


class SwitchingRefused(Exception):
    """The estimate exists but fails a refusal rule; nothing may use it.

    ``reason`` is a stable code (``optimizer_failed``, ``gradient_above_tolerance``,
    ``sigma_at_floor``, ``too_few_agreeing_starts``); ``detail`` says what was found;
    ``starts`` is the convergence record of every start.
    """

    def __init__(self, reason: str, detail: str, starts: tuple[StartRecord, ...]) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail
        self.starts = starts


# --------------------------------------------------------------------------------------
# Parameters


@dataclass(frozen=True)
class SwitchingParams:
    """The natural parameters of the two-state model."""

    mu_contraction: float
    mu_expansion: float
    sigma_contraction: float
    sigma_expansion: float
    p_contraction_stay: float
    p_expansion_stay: float

    def __post_init__(self) -> None:
        values = self.as_tuple()
        if not all(math.isfinite(v) for v in values):
            raise SwitchingInputError("every parameter must be finite")
        if self.sigma_contraction <= 0 or self.sigma_expansion <= 0:
            raise SwitchingInputError("the standard deviations must be positive")
        for p in (self.p_contraction_stay, self.p_expansion_stay):
            if not 0.0 < p < 1.0:
                raise SwitchingInputError(
                    "a staying probability must lie strictly between 0 and 1, so that "
                    "the chain has an ergodic distribution"
                )

    def as_tuple(self) -> tuple[float, ...]:
        return tuple(float(getattr(self, name)) for name in PARAMETERS)

    def ergodic(self) -> tuple[float, float]:
        """The chain's ergodic distribution, ``(pi_contraction, pi_expansion)``."""
        q_c = 1.0 - self.p_contraction_stay
        q_e = 1.0 - self.p_expansion_stay
        return q_e / (q_c + q_e), q_c / (q_c + q_e)


def _expit(a: float) -> float:
    if a >= 0:
        return 1.0 / (1.0 + math.exp(-a))
    e = math.exp(a)
    return e / (1.0 + e)


def _unpack(theta: FloatArray, floor: float) -> tuple[float, ...]:
    """``theta`` to ``(mu_c, mu_e, s_c, s_e, p_cc, q_cc, p_ee, q_ee)``.

    The complements ``q = 1 - p`` are computed from the logit directly, so a staying
    probability near one keeps its precision.
    """
    m_e, d, u_c, u_e, a_c, a_e = (float(v) for v in theta)
    mu_c = m_e - math.exp(d)
    s_c = floor + math.exp(u_c)
    s_e = floor + math.exp(u_e)
    return mu_c, m_e, s_c, s_e, _expit(a_c), _expit(-a_c), _expit(a_e), _expit(-a_e)


def params_from_theta(theta: FloatArray, *, sigma_floor: float) -> SwitchingParams:
    """The natural parameters of an unconstrained vector."""
    mu_c, mu_e, s_c, s_e, p_cc, _, p_ee, _ = _unpack(np.asarray(theta, float), sigma_floor)
    return SwitchingParams(mu_c, mu_e, s_c, s_e, p_cc, p_ee)


def theta_from_params(params: SwitchingParams, *, sigma_floor: float) -> FloatArray:
    """The unconstrained vector of natural parameters (the inverse of the above)."""
    gap = params.mu_expansion - params.mu_contraction
    if gap <= 0:
        raise SwitchingInputError("the contraction mean must be below the expansion mean")
    for s in (params.sigma_contraction, params.sigma_expansion):
        if s <= sigma_floor:
            raise SwitchingInputError("a standard deviation must be above the floor")
    return np.array(
        [
            params.mu_expansion,
            math.log(gap),
            math.log(params.sigma_contraction - sigma_floor),
            math.log(params.sigma_expansion - sigma_floor),
            math.log(params.p_contraction_stay / (1.0 - params.p_contraction_stay)),
            math.log(params.p_expansion_stay / (1.0 - params.p_expansion_stay)),
        ]
    )


# --------------------------------------------------------------------------------------
# The Hamilton filter and the Kim smoother


def _series(y: object) -> FloatArray:
    a = np.asarray(y, dtype=float)
    if a.ndim != 1:
        raise SwitchingInputError(f"the series must be one-dimensional, not of shape {a.shape}")
    if a.size < 2:
        raise SwitchingInputError("the series needs at least two observations")
    if not np.all(np.isfinite(a)):
        raise SwitchingInputError(
            "the series holds NaN or infinite values; nothing here drops or fills an observation"
        )
    return a


def limit_outliers(y: object, max_robust_sd: float) -> FloatArray:
    """``y`` with every value limited to its median plus or minus ``max_robust_sd``
    robust standard deviations (1.4826 times the median absolute deviation).

    The median and the deviation are of ``y`` itself, so on a window ending at ``T``
    nothing later is used. A value is limited, never dropped."""
    series = _series(y)
    if not (max_robust_sd > 0 and math.isfinite(max_robust_sd)):
        raise SwitchingInputError("max_robust_sd must be positive and finite")
    centre = float(np.median(series))
    spread = 1.4826 * float(np.median(np.abs(series - centre)))
    if spread == 0:
        raise SwitchingInputError(
            "the median absolute deviation is zero: the series has no spread to limit by"
        )
    limited: FloatArray = np.clip(
        series, centre - max_robust_sd * spread, centre + max_robust_sd * spread
    )
    return limited


@dataclass(frozen=True)
class _Pass:
    """One filter pass: everything the smoother and the score need."""

    loglik: float
    filtered: list[tuple[float, float]]  # P(S_t | y_1..y_t)
    predicted: list[tuple[float, float]]  # P(S_t | y_1..y_{t-1}); internal only


def _filter_pass(
    y: FloatArray,
    mu_c: float,
    mu_e: float,
    s_c: float,
    s_e: float,
    p_cc: float,
    q_cc: float,
    p_ee: float,
    q_ee: float,
) -> _Pass:
    # Log densities, vectorized; the recursion runs on Python floats, which is faster
    # than numpy on two-element arrays and gives the same IEEE arithmetic every run.
    lc = (-0.5 * ((y - mu_c) / s_c) ** 2 - math.log(s_c) - _LOG_SQRT_2PI).tolist()
    le = (-0.5 * ((y - mu_e) / s_e) ** 2 - math.log(s_e) - _LOG_SQRT_2PI).tolist()
    pred_c = q_ee / (q_cc + q_ee)
    pred_e = q_cc / (q_cc + q_ee)
    loglik = 0.0
    filtered: list[tuple[float, float]] = []
    predicted: list[tuple[float, float]] = []
    for t in range(len(lc)):
        if t > 0:
            f_c, f_e = filtered[-1]
            pred_c = f_c * p_cc + f_e * q_ee
            pred_e = f_c * q_cc + f_e * p_ee
        predicted.append((pred_c, pred_e))
        top = lc[t] if lc[t] > le[t] else le[t]
        w_c = pred_c * math.exp(lc[t] - top)
        w_e = pred_e * math.exp(le[t] - top)
        total = w_c + w_e
        loglik += math.log(total) + top
        filtered.append((w_c / total, w_e / total))
    return _Pass(loglik, filtered, predicted)


def _smooth(run: _Pass, p_cc: float, q_cc: float, p_ee: float, q_ee: float) -> list[list[float]]:
    n = len(run.filtered)
    smoothed = [[0.0, 0.0] for _ in range(n)]
    smoothed[-1] = list(run.filtered[-1])
    for t in range(n - 2, -1, -1):
        f_c, f_e = run.filtered[t]
        n_c, n_e = run.predicted[t + 1]
        r_c = smoothed[t + 1][0] / n_c if n_c > 0 else 0.0
        r_e = smoothed[t + 1][1] / n_e if n_e > 0 else 0.0
        s_c = f_c * (p_cc * r_c + q_cc * r_e)
        s_e = f_e * (q_ee * r_c + p_ee * r_e)
        total = s_c + s_e
        smoothed[t] = [s_c / total, s_e / total]
    return smoothed


@dataclass(frozen=True)
class FilterResult:
    """The Hamilton filter on a series at given parameters.

    ``filtered[t, j]`` is ``P(S_t = j | y_1, ..., y_t)``, columns in :data:`STATES`
    order. ``loglik`` is the exact log-likelihood with the ergodic initial
    distribution.
    """

    filtered: FloatArray
    loglik: float
    n_obs: int


def hamilton_filter(y: object, params: SwitchingParams) -> FilterResult:
    """Filtered state probabilities and the log-likelihood (Hamilton 1989)."""
    series = _series(y)
    p = params
    run = _filter_pass(
        series,
        p.mu_contraction,
        p.mu_expansion,
        p.sigma_contraction,
        p.sigma_expansion,
        p.p_contraction_stay,
        1.0 - p.p_contraction_stay,
        p.p_expansion_stay,
        1.0 - p.p_expansion_stay,
    )
    filtered = np.array(run.filtered)
    filtered.setflags(write=False)
    return FilterResult(filtered=filtered, loglik=run.loglik, n_obs=int(series.size))


@dataclass(frozen=True)
class SmootherResult:
    """The Kim smoother. Evaluation only: ``smoothed[t]`` uses every observation,
    including those after ``t``, so it was not knowable at ``t``."""

    smoothed: FloatArray
    label: str = "smoothed (uses data after each month; evaluation only)"


def kim_smoother(y: object, params: SwitchingParams) -> SmootherResult:
    """Smoothed state probabilities ``P(S_t = j | y_1, ..., y_n)`` (Kim 1994).

    **Evaluation only** (ADR 0012, decisions 12 and 15): never an input to a run, and
    never in a run artifact.
    """
    series = _series(y)
    p = params
    q_cc, q_ee = 1.0 - p.p_contraction_stay, 1.0 - p.p_expansion_stay
    run = _filter_pass(
        series,
        p.mu_contraction,
        p.mu_expansion,
        p.sigma_contraction,
        p.sigma_expansion,
        p.p_contraction_stay,
        q_cc,
        p.p_expansion_stay,
        q_ee,
    )
    smoothed = np.array(_smooth(run, p.p_contraction_stay, q_cc, p.p_expansion_stay, q_ee))
    smoothed.setflags(write=False)
    return SmootherResult(smoothed=smoothed)


# --------------------------------------------------------------------------------------
# The likelihood and its exact gradient in theta


def _loglik_and_score(y: FloatArray, theta: FloatArray, floor: float) -> tuple[float, FloatArray]:
    mu_c, mu_e, s_c, s_e, p_cc, q_cc, p_ee, q_ee = _unpack(theta, floor)
    run = _filter_pass(y, mu_c, mu_e, s_c, s_e, p_cc, q_cc, p_ee, q_ee)
    sm = _smooth(run, p_cc, q_cc, p_ee, q_ee)
    w = np.array(sm)
    w_c, w_e = w[:, 0], w[:, 1]

    # Fisher identity: the score is the expected complete-data score given y.
    z_c = (y - mu_c) / s_c
    z_e = (y - mu_e) / s_e
    g_mu_c = float(np.dot(w_c, z_c)) / s_c
    g_mu_e = float(np.dot(w_e, z_e)) / s_e
    g_s_c = float(np.dot(w_c, z_c**2 - 1.0)) / s_c
    g_s_e = float(np.dot(w_e, z_e**2 - 1.0)) / s_e

    # Expected transition counts, from the joint smoothed probabilities of
    # (S_{t-1}, S_t) = f_{t-1}(i) p_ij s_t(j) / pred_t(j).
    n_cc = n_ce = n_ec = n_ee = 0.0
    for t in range(1, len(sm)):
        f_c, f_e = run.filtered[t - 1]
        pr_c, pr_e = run.predicted[t]
        r_c = sm[t][0] / pr_c if pr_c > 0 else 0.0
        r_e = sm[t][1] / pr_e if pr_e > 0 else 0.0
        n_cc += f_c * p_cc * r_c
        n_ce += f_c * q_cc * r_e
        n_ec += f_e * q_ee * r_c
        n_ee += f_e * p_ee * r_e
    # d log p_cc / d a_c = q_cc, d log q_cc / d a_c = -p_cc (likewise for a_e).
    g_a_c = n_cc * q_cc - n_ce * p_cc
    g_a_e = n_ee * q_ee - n_ec * p_ee
    # The ergodic start: pi_c = q_ee / (q_cc + q_ee), pi_e = q_cc / (q_cc + q_ee).
    tot = q_cc + q_ee
    w1_c, w1_e = sm[0]
    g_a_c += w1_c * (p_cc * q_cc / tot) + w1_e * (-p_cc + p_cc * q_cc / tot)
    g_a_e += w1_e * (p_ee * q_ee / tot) + w1_c * (-p_ee + p_ee * q_ee / tot)

    m_e, d, u_c, u_e = (float(v) for v in theta[:4])
    grad = np.array(
        [
            g_mu_e + g_mu_c,
            -math.exp(d) * g_mu_c,
            g_s_c * math.exp(u_c),
            g_s_e * math.exp(u_e),
            g_a_c,
            g_a_e,
        ]
    )
    return run.loglik, grad


def loglik_and_score(
    y: object, theta: FloatArray, *, sigma_floor: float
) -> tuple[float, FloatArray]:
    """The log-likelihood at ``theta`` and its exact gradient in ``theta``."""
    return _loglik_and_score(_series(y), np.asarray(theta, dtype=float), sigma_floor)


# --------------------------------------------------------------------------------------
# Starting values


@dataclass(frozen=True)
class SwitchingOptions:
    """Every option of the estimator. Each one changes a number, so none is defaulted.

    - ``min_obs``: fewer observations than this are refused as input.
    - ``sigma_floor``: the floor under both standard deviations, in the series' units.
    - ``floor_margin``: a standard deviation within ``sigma_floor * floor_margin`` of
      the floor is *at* the floor, and the estimate is refused as degenerate.
    - ``split_quantiles``: the data-derived starts, one per quantile, in this order.
    - ``n_random_starts`` and ``seed``: the seeded starts, drawn after them.
    - ``max_iter`` and ``gtol``: BFGS's iteration cap and gradient tolerance.
    - ``grad_tolerance``: the largest absolute element of the gradient (in ``theta``
      of the standardized series) at the chosen optimum above which the estimate is
      refused. ``gtol`` is in the same space.
    - ``loglik_tolerance``: two starts within this of each other reached the same
      optimum; the earlier of them is chosen.
    - ``min_agreeing_starts``: fewer converged starts than this within
      ``loglik_tolerance`` of the best are refused.
    """

    min_obs: int
    sigma_floor: float
    floor_margin: float
    split_quantiles: tuple[float, ...]
    n_random_starts: int
    seed: int
    max_iter: int
    gtol: float
    grad_tolerance: float
    loglik_tolerance: float
    min_agreeing_starts: int

    def __post_init__(self) -> None:
        if self.min_obs < 3:
            raise SwitchingInputError("min_obs must be at least 3")
        if not (self.sigma_floor > 0 and math.isfinite(self.sigma_floor)):
            raise SwitchingInputError("sigma_floor must be positive and finite")
        if not self.floor_margin > 0:
            raise SwitchingInputError("floor_margin must be positive")
        for q in self.split_quantiles:
            if not 0.0 < q < 1.0:
                raise SwitchingInputError("a split quantile must lie strictly in (0, 1)")
        if len(set(self.split_quantiles)) != len(self.split_quantiles):
            raise SwitchingInputError("the split quantiles must be distinct")
        if self.n_random_starts < 0:
            raise SwitchingInputError("n_random_starts cannot be negative")
        if not self.split_quantiles and self.n_random_starts == 0:
            raise SwitchingInputError("there must be at least one start")
        if self.max_iter < 1:
            raise SwitchingInputError("max_iter must be at least 1")
        if not (self.gtol > 0 and self.grad_tolerance > 0 and self.loglik_tolerance >= 0):
            raise SwitchingInputError("the tolerances must be positive")
        n_starts = len(self.split_quantiles) + self.n_random_starts
        if not 1 <= self.min_agreeing_starts <= n_starts:
            raise SwitchingInputError(
                f"min_agreeing_starts must lie between 1 and the number of starts ({n_starts})"
            )


@dataclass(frozen=True)
class Start:
    """A starting value and where it came from (``quantile 0.2`` or ``random 3``)."""

    origin: str
    theta: FloatArray


def starting_values(y: object, options: SwitchingOptions) -> tuple[Start, ...]:
    """The starts, in order: one per split quantile, then the seeded draws.

    Derived from the series alone (and the seed), never from any label of the states.
    """
    series = _series(y)
    floor = options.sigma_floor
    starts: list[Start] = []
    for q in options.split_quantiles:
        cut = float(np.quantile(series, q, method="linear"))
        low = series <= cut
        if low.all() or not low.any():
            raise SwitchingInputError(
                f"the split at quantile {q} leaves a state empty; the series has too few "
                "distinct values for it"
            )
        mu_c = float(series[low].mean())
        mu_e = float(series[~low].mean())
        sd_c = float(series[low].std())
        sd_e = float(series[~low].std())
        prev, nxt = low[:-1], low[1:]
        # Staying probabilities counted from the split, with one added to each count
        # (so a state seen once still has a probability strictly inside (0, 1)).
        p_cc = (float(np.sum(prev & nxt)) + 1.0) / (float(np.sum(prev)) + 2.0)
        p_ee = (float(np.sum(~prev & ~nxt)) + 1.0) / (float(np.sum(~prev)) + 2.0)
        theta = np.array(
            [
                mu_e,
                math.log(mu_e - mu_c),
                math.log(max(sd_c - floor, floor)),
                math.log(max(sd_e - floor, floor)),
                math.log(p_cc / (1.0 - p_cc)),
                math.log(p_ee / (1.0 - p_ee)),
            ]
        )
        starts.append(Start(f"quantile {q:g}", theta))

    rng = np.random.default_rng(options.seed)
    sd = float(series.std())
    lo, hi = (float(v) for v in np.quantile(series, [0.5, 0.9], method="linear"))
    for k in range(options.n_random_starts):
        u = rng.uniform(size=6)
        mu_e = lo + (hi - lo) * u[0]
        gap = sd * (0.25 + 2.75 * u[1])
        s_c = sd * (0.25 + 1.75 * u[2])
        s_e = sd * (0.25 + 1.75 * u[3])
        p_cc = 0.5 + 0.49 * u[4]
        p_ee = 0.5 + 0.49 * u[5]
        theta = np.array(
            [
                mu_e,
                math.log(gap),
                math.log(max(s_c - floor, floor)),
                math.log(max(s_e - floor, floor)),
                math.log(p_cc / (1.0 - p_cc)),
                math.log(p_ee / (1.0 - p_ee)),
            ]
        )
        starts.append(Start(f"random {k}", theta))
    return tuple(starts)


# --------------------------------------------------------------------------------------
# Estimation


@dataclass(frozen=True)
class StartRecord:
    """What the optimizer did from one start (decision 10's convergence record)."""

    index: int
    origin: str
    success: bool
    message: str
    iterations: int
    loglik: float
    grad_norm: float  # the largest absolute element of the gradient at its end point


@dataclass(frozen=True)
class StandardErrors:
    """Standard errors of the natural parameters from the observed information (the
    numerical Hessian of the exact score, by the delta method), or the reason there are
    none."""

    values: tuple[float, ...] | None
    reason: str | None


@dataclass(frozen=True)
class SwitchingFit:
    """An accepted estimate. ``filtered`` is the filter at the estimate over the whole
    sample; ``filtered[-1]`` is the last observation's, the only one knowable at the
    sample's end with these parameters.

    ``params``, ``loglik``, the starts' log-likelihoods and the standard errors are in
    the series' units. The search ran on the standardized series ``(y - loc) / scale``
    (the sample mean and standard deviation): ``theta`` and every ``grad_norm`` are in
    that space, so the tolerances mean the same whatever the series' units.
    """

    params: SwitchingParams
    theta: FloatArray
    loc: float
    scale: float
    loglik: float
    n_obs: int
    filtered: FloatArray
    standard_errors: StandardErrors
    starts: tuple[StartRecord, ...]
    best_start: int
    n_agreeing: int
    grad_norm: float
    options: SwitchingOptions = field(repr=False)


def _record(
    index: int, start: Start, res: optimize.OptimizeResult, grad: FloatArray, shift: float
) -> StartRecord:
    return StartRecord(
        index=index,
        origin=start.origin,
        success=bool(res.success),
        message=str(res.message),
        iterations=int(res.nit),
        loglik=float(-res.fun) + shift,
        grad_norm=float(np.max(np.abs(grad))),
    )


def _standard_errors(y: FloatArray, theta: FloatArray, floor: float) -> StandardErrors:
    k = theta.size
    hess = np.empty((k, k))
    for i in range(k):
        h = 1e-5 * max(1.0, abs(float(theta[i])))
        up, down = theta.copy(), theta.copy()
        up[i] += h
        down[i] -= h
        hess[:, i] = (_loglik_and_score(y, up, floor)[1] - _loglik_and_score(y, down, floor)[1]) / (
            2.0 * h
        )
    info = -0.5 * (hess + hess.T)
    if not np.all(np.isfinite(info)):
        return StandardErrors(None, "the Hessian at the optimum is not finite")
    try:
        chol = np.linalg.cholesky(info)
    except np.linalg.LinAlgError:
        return StandardErrors(
            None, "the observed information at the optimum is not positive definite"
        )
    inv_chol = np.linalg.solve(chol, np.eye(k))
    cov = inv_chol.T @ inv_chol
    m_e, d, u_c, u_e, a_c, a_e = (float(v) for v in theta)
    p_c, p_e = _expit(a_c), _expit(a_e)
    jac = np.zeros((6, 6))
    jac[0, 0], jac[0, 1] = 1.0, -math.exp(d)  # mu_c
    jac[1, 0] = 1.0  # mu_e
    jac[2, 2] = math.exp(u_c)  # sigma_c
    jac[3, 3] = math.exp(u_e)  # sigma_e
    jac[4, 4] = p_c * (1.0 - p_c)  # p_cc
    jac[5, 5] = p_e * (1.0 - p_e)  # p_ee
    var = np.einsum("ij,jk,ik->i", jac, cov, jac)
    if np.any(var < 0) or not np.all(np.isfinite(var)):
        return StandardErrors(None, "the delta-method variances are not finite and positive")
    return StandardErrors(tuple(float(v) for v in np.sqrt(var)), None)


def fit_markov_switching(y: object, options: SwitchingOptions) -> SwitchingFit:
    """Estimate the two-state model by maximum likelihood, or refuse.

    Raises :class:`SwitchingInputError` on an input that cannot be estimated (too short,
    not finite, constant) and :class:`SwitchingRefused` on an estimate that fails a
    refusal rule (see the module docstring).
    """
    series = _series(y)
    if series.size < options.min_obs:
        raise SwitchingInputError(
            f"the series has {series.size} observations; the minimum is {options.min_obs}"
        )
    if np.ptp(series) == 0:
        raise SwitchingInputError("the series is constant; no state is identified")
    # The search runs on the standardized series, so that the optimizer's tolerances
    # and the gradient check mean the same whatever the series' units (a monthly log
    # change is of order 0.005). The model is affine-equivariant: the estimate in the
    # series' units is the standardized estimate scaled back, and the log-likelihoods
    # differ by n log(scale).
    loc = float(series.mean())
    scale = float(series.std())
    z = (series - loc) / scale
    floor = options.sigma_floor / scale
    shift = -series.size * math.log(scale)
    z_options = dataclasses.replace(options, sigma_floor=floor)

    def objective(theta: FloatArray) -> tuple[float, FloatArray]:
        ll, grad = _loglik_and_score(z, theta, floor)
        if not math.isfinite(ll):
            return math.inf, np.zeros_like(theta)
        return -ll, -grad

    records: list[StartRecord] = []
    thetas: list[FloatArray] = []
    for index, start in enumerate(starting_values(z, z_options)):
        with np.errstate(over="ignore", under="ignore"):
            res = optimize.minimize(
                objective,
                start.theta,
                jac=True,
                method="BFGS",
                options={"maxiter": options.max_iter, "gtol": options.gtol},
            )
        theta = np.asarray(res.x, dtype=float)
        _, grad = _loglik_and_score(z, theta, floor)
        records.append(_record(index, start, res, grad, shift))
        thetas.append(theta)
    starts = tuple(records)

    finite = [r for r in starts if math.isfinite(r.loglik)]
    if not finite:
        raise SwitchingRefused("optimizer_failed", "no start reached a finite likelihood", starts)
    top = max(r.loglik for r in finite)
    tied = [r for r in finite if r.loglik >= top - options.loglik_tolerance]

    # A degenerate optimum is refused first, whatever the optimizer said about it: the
    # likelihood grows without bound as a standard deviation falls to the floor, so the
    # best value is often the degenerate one.
    at_floor = []
    for name, j in (("contraction", 2), ("expansion", 3)):
        excess = min(math.exp(float(thetas[r.index][j])) for r in tied)
        if excess <= floor * options.floor_margin:
            at_floor.append(name)
    if at_floor:
        raise SwitchingRefused(
            "sigma_at_floor",
            f"the {' and '.join(at_floor)} standard deviation is at its floor "
            f"({options.sigma_floor:g}) "
            "at the best log-likelihood: a degenerate solution in which one state fits a "
            "handful of observations",
            starts,
        )

    # The best log-likelihood wins; starts within the tolerance of it reached the same
    # optimum, and the earliest of them that converged is chosen (decision 9: ties go to
    # the earlier start).
    converged = [r for r in tied if r.success]
    if not converged:
        first = tied[0]
        raise SwitchingRefused(
            "optimizer_failed",
            f"no start that reached the best log-likelihood converged; the first "
            f"({first.origin}) ended with: {first.message}",
            starts,
        )
    best = converged[0]
    agreeing = len(converged)
    if best.grad_norm > options.grad_tolerance:
        raise SwitchingRefused(
            "gradient_above_tolerance",
            f"the gradient's largest element at the optimum is {best.grad_norm:.3g}, above "
            f"{options.grad_tolerance:g}",
            starts,
        )
    theta = thetas[best.index]
    std = params_from_theta(theta, sigma_floor=floor)
    params = SwitchingParams(
        mu_contraction=loc + scale * std.mu_contraction,
        mu_expansion=loc + scale * std.mu_expansion,
        sigma_contraction=scale * std.sigma_contraction,
        sigma_expansion=scale * std.sigma_expansion,
        p_contraction_stay=std.p_contraction_stay,
        p_expansion_stay=std.p_expansion_stay,
    )
    if agreeing < options.min_agreeing_starts:
        raise SwitchingRefused(
            "too_few_agreeing_starts",
            f"{agreeing} converged start(s) reached the best log-likelihood within "
            f"{options.loglik_tolerance:g}; the minimum is {options.min_agreeing_starts}",
            starts,
        )

    filtered = hamilton_filter(series, params).filtered
    errors = _standard_errors(z, theta, floor)
    if errors.values is not None:
        # The means and standard deviations scale with the series; the probabilities
        # do not.
        units = (scale, scale, scale, scale, 1.0, 1.0)
        scaled = tuple(v * u for v, u in zip(errors.values, units, strict=True))
        errors = StandardErrors(scaled, None)
    return SwitchingFit(
        params=params,
        theta=theta,
        loc=loc,
        scale=scale,
        loglik=best.loglik,
        n_obs=int(series.size),
        filtered=filtered,
        standard_errors=errors,
        starts=starts,
        best_start=best.index,
        n_agreeing=agreeing,
        grad_norm=best.grad_norm,
        options=options,
    )
