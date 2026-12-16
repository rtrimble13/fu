"""The cross-sectional regression: constrained WLS, factor and specific returns (ADR 0002).

One day's estimation, :func:`estimate_day`, takes the cross-section known at the close
of ``t-1`` (exposures, industry, ESTU membership, market cap) and the total returns over
``t``, and returns the day's factor returns with their standard errors, the regression
statistics, the pure-factor portfolio weights and every covered security's specific
return.

The model's factor list is fixed by :func:`model_factors`: the market, one factor per
model industry, then the styles, in that order (the ``position`` the registry records).
A factor the day cannot estimate is *absent* that day (NaN, and listed); it is never
reported as zero:

- a style with no exposures that day (fewer observed ESTU values than the model's
  minimum, :mod:`fu.exposures`);
- an industry with no member among the day's regression rows.

The estimator
-------------
Write ``X`` for the regression rows' exposures to the day's present factors (market,
present industries, present styles), ``W`` for the diagonal of the square root of
market cap at ``t-1``, and ``c`` for each present industry's share of the regression
rows' market cap. The market column equals the sum of the industry columns, so the
problem is made unique by the constraint ``sum_i c_i f_i = 0``. ``R`` expresses the
constrained factor returns in terms of an unconstrained set ``g`` by eliminating the
present industry with the largest cap share: ``f = R g``. Then::

    M     = R' X' W X R
    g     = M^-1 R' X' W r
    Omega = R M^-1 R' X' W        (the pure-factor portfolio weights; f = Omega r)

Standard errors are the classical WLS ones, ``sigma^2 R M^-1 R'`` with ``sigma^2`` the
weighted residual sum of squares over ``n - p`` (``p`` the columns of ``X R``). They
assume the weights capture the specific variance's dependence on size; they are not
heteroskedasticity-robust, and the diagnostics (M8) report how well that holds.

The condition number reported is that of ``M``, the restricted normal matrix (the
unrestricted ``X' W X`` is singular by construction: the market column is the sum of the
industry columns), after scaling ``M`` to a unit diagonal, so it measures collinearity
and not units or the choice of eliminated industry (:func:`scaled_condition`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from fu.errors import InputError
from fu.model import ModelConfig

FloatArray = np.ndarray


@dataclass(frozen=True)
class FactorSpec:
    """One factor of the model's list, in position order."""

    code: str
    role: str  # market | industry | style
    name: str


def industry_code(name: str) -> str:
    """The factor code of a model industry: ``ind_`` and the name, lower-case."""
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not slug or not slug[0].isalpha():
        slug = f"x_{slug}"
    return f"ind_{slug}"[:63]


def model_factors(config: ModelConfig, industries: tuple[str, ...]) -> tuple[FactorSpec, ...]:
    """The market, the model industries (in the map's order), then the styles."""
    specs = [FactorSpec("market", "market", "Market")]
    seen: set[str] = {"market"}
    for name in industries:
        code = industry_code(name)
        if code in seen:
            raise InputError(f"model industries {name!r} and another share the code {code}")
        seen.add(code)
        specs.append(FactorSpec(code, "industry", name))
    for style in config.styles:
        if style.code in seen:
            raise InputError(f"style {style.code} repeats a factor code")
        seen.add(style.code)
        specs.append(FactorSpec(style.code, "style", style.code.replace("_", " ").title()))
    return tuple(specs)


@dataclass
class CrossSection:
    """What is known at the close of ``t-1`` about every covered security."""

    ids: np.ndarray  # int64, ascending
    exposures: FloatArray  # (n, n_styles), the final exposures, style order of the config
    industry: np.ndarray  # int: index into the model's industries; -1 unclassified
    in_estu: np.ndarray  # bool
    cap: FloatArray  # market cap at t-1


@dataclass
class DayResult:
    """One day's estimation.

    ``factor_return``, ``std_error`` and ``t_stat`` are over the model's full factor
    list; an absent factor is NaN and named in ``absent``. ``specific_return`` and
    ``regression_weight`` are over the cross-section's ``ids``.
    """

    factor_return: FloatArray
    std_error: FloatArray
    t_stat: FloatArray
    n_obs: int
    n_estu: int
    r2: float
    adj_r2: float
    condition_number: float
    specific_return: FloatArray
    regression_weight: FloatArray  # normalized to sum 1 over the regression rows; NaN off them
    screened: np.ndarray  # bool: ESTU returns left out by the data-error screen
    absent: list[str] = field(default_factory=list)
    omega: FloatArray | None = None  # (n_factors, n) pure-factor weights; zero off the rows
    estimated: bool = True  # False: the day's regression did not run (reason in ``note``)
    note: str = ""
    design: Design | None = None  # the regression's internals, for the diagnostics (M8)


@dataclass
class Design:
    """What the day's regression used, kept only when the diagnostics ask for it.

    ``x`` is the design over the day's present factors (market, present industries,
    present styles); ``restrict`` maps the unconstrained parameters to them
    (``f = restrict g``), so ``x @ restrict`` has full column rank. ``weight`` is the
    regression weight (the square root of cap, scaled to mean one), ``resid`` the
    regression rows' residuals, ``shares`` each present industry's share of the rows'
    cap (the constraint is ``shares . f_industries = 0``), ``factor_return`` the present
    factors' returns, and ``omega`` the pure-factor weights over the rows.
    """

    rows: np.ndarray  # indices into the cross-section
    x: FloatArray
    restrict: FloatArray
    weight: FloatArray
    resid: FloatArray
    shares: FloatArray
    factor_return: FloatArray
    omega: FloatArray
    n_industries: int
    present_styles: np.ndarray


def scaled_condition(normal: FloatArray) -> float:
    """The condition number of ``normal`` scaled to a unit diagonal.

    ``D^-1/2 M D^-1/2`` with ``D`` the diagonal of ``M``: the condition number no longer
    depends on the columns' units or on which industry the constraint eliminated, only
    on how close the regressors are to collinear (the audit before M9, finding M1).
    """
    d = np.sqrt(np.diag(normal))
    if not np.all(d > 0):
        return float("inf")
    return float(np.linalg.cond(normal / np.outer(d, d)))


def _absent_result(n: int, k: int, codes: list[str], note: str, n_estu: int) -> DayResult:
    nan = np.full(k, np.nan)
    return DayResult(
        factor_return=nan,
        std_error=nan.copy(),
        t_stat=nan.copy(),
        n_obs=0,
        n_estu=n_estu,
        r2=float("nan"),
        adj_r2=float("nan"),
        condition_number=float("nan"),
        specific_return=np.full(n, np.nan),
        regression_weight=np.full(n, np.nan),
        screened=np.zeros(n, bool),
        absent=codes,
        estimated=False,
        note=note,
    )


def estimate_day(
    xs: CrossSection,
    total_return: FloatArray,
    one_session: np.ndarray,
    factors: tuple[FactorSpec, ...],
    config: ModelConfig,
    keep_omega: bool = False,
    keep_design: bool = False,
) -> DayResult:
    """The day's constrained WLS, given ``t-1``'s cross-section and ``t``'s returns.

    ``total_return`` and ``one_session`` are aligned with ``xs.ids``: the security's
    total return over ``t`` (NaN where it has none) and whether that return covers this
    one session only. A return spanning several sessions (after a halt) is not a daily
    return: it is left out of the regression and given no specific return.
    """
    n = len(xs.ids)
    codes = [f.code for f in factors]
    k = len(factors)
    industry_slots = [i for i, f in enumerate(factors) if f.role == "industry"]
    style_slots = [i for i, f in enumerate(factors) if f.role == "style"]
    if len(style_slots) != xs.exposures.shape[1]:
        raise InputError("the cross-section's exposures do not match the model's styles")

    r = np.asarray(total_return, dtype=float)
    finite_x = np.isfinite(xs.exposures)
    estu = xs.in_estu & np.isfinite(xs.cap) & (xs.cap > 0) & (xs.industry >= 0)
    present_styles: np.ndarray = (
        np.flatnonzero(np.any(finite_x[estu], axis=0)) if estu.any() else np.zeros(0, int)
    )
    daily = np.isfinite(r) & one_session
    plausible = (r > -1.0) & (r <= config.return_screen_max)
    screened = estu & daily & ~plausible
    rows = estu & daily & plausible & np.all(finite_x[:, present_styles], axis=1)
    n_estu = int(np.sum(xs.in_estu))

    present_ind = np.unique(xs.industry[rows]).astype(int)
    absent = [codes[style_slots[s]] for s in range(len(style_slots)) if s not in present_styles]
    absent += [codes[industry_slots[i]] for i in range(len(industry_slots)) if i not in present_ind]
    p_full = 1 + len(present_ind) + len(present_styles)
    p = p_full - 1  # one industry eliminated by the constraint
    n_obs = int(rows.sum())
    if len(present_ind) == 0 or n_obs - p < config.min_regression_dof:
        out = _absent_result(n, k, codes, f"{n_obs} observations for {p} parameters", n_estu)
        out.screened = screened
        return out

    idx = np.flatnonzero(rows)
    cap = xs.cap[idx]
    # The design over the day's present factors: market, present industries, styles.
    x_full = np.zeros((len(idx), p_full))
    x_full[:, 0] = 1.0
    ind_col = {int(i): 1 + j for j, i in enumerate(present_ind)}
    for j, i in enumerate(xs.industry[idx]):
        x_full[j, ind_col[int(i)]] = 1.0
    x_full[:, 1 + len(present_ind) :] = xs.exposures[np.ix_(idx, present_styles)]

    # The constraint, sum_i c_i f_i = 0, by eliminating the present industry with the
    # largest cap share (the first such in the map's order on a tie). Eliminating a
    # small one divides by its share and inflates the restricted normal matrix: the
    # factor returns lose precision and the condition number depends on how the
    # industries happen to be ordered (the audit before M9, finding M1).
    shares = np.array([cap[xs.industry[idx] == i].sum() for i in present_ind]) / cap.sum()
    m = len(present_ind)
    e = int(np.argmax(shares))
    kept = [j for j in range(m) if j != e]
    restrict = np.zeros((p_full, p))
    restrict[0, 0] = 1.0
    for col, j in enumerate(kept, start=1):
        restrict[1 + j, col] = 1.0
        restrict[1 + e, col] = -shares[j] / shares[e]
    for j in range(len(present_styles)):
        restrict[1 + m + j, m + j] = 1.0

    w = np.sqrt(cap)
    w = w / w.mean()
    a = x_full @ restrict
    aw = a * w[:, None]
    normal = a.T @ aw
    try:
        normal_inv = np.linalg.inv(normal)
    except np.linalg.LinAlgError:
        out = _absent_result(n, k, codes, "the restricted normal matrix is singular", n_estu)
        out.screened = screened
        return out
    condition = scaled_condition(normal)
    y = r[idx]
    g = normal_inv @ (aw.T @ y)
    f_present = restrict @ g
    resid = y - x_full @ f_present
    dof = n_obs - p
    sigma2 = float(np.dot(w, resid**2) / dof)
    cov_f = sigma2 * (restrict @ normal_inv @ restrict.T)
    se_present = np.sqrt(np.clip(np.diag(cov_f), 0.0, None))
    ybar = float(np.dot(w, y) / w.sum())
    tss = float(np.dot(w, (y - ybar) ** 2))
    rss = float(np.dot(w, resid**2))
    r2 = 1.0 - rss / tss if tss > 0 else float("nan")
    adj = 1.0 - (1.0 - r2) * (n_obs - 1) / dof if tss > 0 else float("nan")

    # Back to the model's full factor list.
    slot = [0] + [industry_slots[i] for i in present_ind] + [style_slots[s] for s in present_styles]
    f = np.full(k, np.nan)
    se = np.full(k, np.nan)
    f[slot] = f_present
    se[slot] = se_present
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(se > 0, f / se, np.nan)

    # Specific returns for every covered security with a plausible one-session return.
    fitted = np.full(n, np.nan)
    style_f = np.zeros(len(style_slots))
    style_f[present_styles] = f[[style_slots[s] for s in present_styles]]
    x_ok = np.all(finite_x[:, present_styles], axis=1)
    styles_part = np.nan_to_num(xs.exposures[:, present_styles]) @ style_f[present_styles]
    ind_f = np.full(len(industry_slots), np.nan)
    ind_f[present_ind] = f[[industry_slots[i] for i in present_ind]]
    # An unclassified security takes no industry term: the constraint makes zero the
    # cap-weighted average industry. A security whose industry is absent today has none.
    ind_part = np.where(xs.industry >= 0, ind_f[np.clip(xs.industry, 0, None)], 0.0)
    fitted = f[0] + ind_part + styles_part
    specific = np.where(daily & plausible & x_ok, r - fitted, np.nan)

    weight = np.full(n, np.nan)
    weight[idx] = w / w.sum()
    omega_full = None
    design = None
    if keep_omega or keep_design:
        omega_present = restrict @ normal_inv @ aw.T  # (p_full, n_obs)
        if keep_omega:
            omega_full = np.zeros((k, n))
            omega_full[np.ix_(np.asarray(slot, dtype=np.intp), idx)] = omega_present
        if keep_design:
            design = Design(
                rows=idx,
                x=x_full,
                restrict=restrict,
                weight=w,
                resid=resid,
                shares=shares,
                factor_return=f_present,
                omega=omega_present,
                n_industries=m,
                present_styles=np.asarray(present_styles, int),
            )
    return DayResult(
        factor_return=f,
        std_error=se,
        t_stat=t,
        n_obs=n_obs,
        n_estu=n_estu,
        r2=r2,
        adj_r2=adj,
        condition_number=condition,
        specific_return=specific,
        regression_weight=weight,
        screened=screened,
        absent=absent,
        omega=omega_full,
        design=design,
    )
