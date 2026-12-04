# ADR 0002: The model is a daily Barra-style cross-sectional regression

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0003](0003-universe-and-point-in-time-rules.md) (who is in the
  regression), [ADR 0004](0004-industries-from-point-in-time-sic.md),
  [ADR 0005](0005-v1-factor-set-and-history-start.md),
  [ADR 0007](0007-simple-risk-model.md), [methodology](../methodology.md)
- R-IDs: R1, R3, R4, R9

## Context

There are two broad families of equity factor model.

- In a **cross-sectional** (Barra-style) model, each security's *exposure* to each
  factor is computed from its own characteristics and treated as known. Each period, one
  regression of that period's security returns on those exposures estimates the *factor
  returns*.
- In a **time-series** (Fama-French-style) model, factor returns are built first as
  returns of sorted portfolios, and each security's exposure is then estimated by
  regressing its return history on them.

The platform's requirement (R1) is the first family. The name "statistical factor" in
the project title is a general name for the factor database; it does not mean latent
factors extracted by principal components, which is a third family and is not built.

Performance attribution and risk analysis need factor returns at every horizon, and the
warehouse holds daily prices and daily point-in-time market caps. So the period is one
trading day.

## Decision

### The equation

For each trading day `t` and each security `n` in the estimation universe:

```text
r_n(t) = f_mkt(t)
       + sum over industries i of  X_n,i(t-1) * f_i(t)
       + sum over styles s of      X_n,s(t-1) * f_s(t)
       + u_n(t)
```

- `r_n(t)` is the security's total return over day `t` (price change plus distributions).
- `X(t-1)` are exposures computed from information known at the close of day `t-1`.
- `f(t)` are the factor returns estimated for day `t`: one for the market, one per
  industry, one per style.
- `u_n(t)` is the specific return: what the factors do not explain.

### Conventions

- **Timing.** Exposures as of the close of `t-1` explain returns over `t`. Nothing known
  only on or after day `t` enters `X(t-1)`. This is the model's no-look-ahead rule; the
  data rules that enforce it are in [ADR 0003](0003-universe-and-point-in-time-rules.md).
- **Stamps.** A stored exposure row carries the date it was known (`t-1`). A factor
  return, specific return or index level carries the return date `t`.
- **Units.** Returns are decimals (0.01 is one percent), not percentages and not logs.
- **Calendar.** fafnir's NYSE trading calendar. A day the exchange is closed has no row.
- **Excess returns.** The regression uses total returns. The risk-free rate is subtracted
  only where a descriptor needs excess returns (Beta, Residual Volatility, Momentum).

### Estimation

- **Weighted least squares** on the estimation universe (the ESTU), with weights
  proportional to the square root of market capitalization.
- **The constraint.** Every security has exposure 1 to the market and exposure 1 to
  exactly one industry, so the market column equals the sum of the industry columns and
  the regression has no unique solution. It is made unique by requiring the
  capitalization-weighted industry factor returns to sum to zero:
  `sum over i of w_i(t-1) * f_i(t) = 0`, where `w_i` is industry `i`'s share of ESTU
  market cap. The market factor return is then the return of the cap-weighted ESTU, net of
  style effects, and each industry return is relative to it.
- **Return trimming.** None in v1, beyond a data-error screen that excludes a return from
  the regression (and flags it) when it is implausible on its face. The screen's rule is
  part of the model configuration. Trimming is revisited when the one-year pilot is
  reviewed.
- **Securities outside the ESTU** take no part in the regression. They still receive
  exposures, and their specific return is their return minus the fitted factor part.

### Pure-factor portfolios and indices

Write `X` for the ESTU exposure matrix, `W` for the diagonal weight matrix and `R` for
the matrix that imposes the constraint (it expresses the full set of factor returns in
terms of an unconstrained set). The factor returns are

```text
f(t) = Omega(t-1) * r(t),   Omega = R (R' X' W X R)^-1 R' X' W
```

Each row of `Omega` is a set of portfolio weights over the ESTU: the **pure-factor
portfolio** (also called the factor-mimicking portfolio) for that factor. It has
exposure exactly 1 to its own style factor and 0 to every other style.

Each factor has an index built from its returns:

```text
I_k(t) = I_k(t-1) * (1 + f_k(t)),   base level 100 on the model's first date
```

Other constructions on the same factor (a quintile long-short portfolio, an investable
constrained portfolio) are separate index definitions with their own method name. Only
the pure-factor index is built in v1.

### Outputs per day

Factor returns with standard errors and t-statistics; specific returns; the regression's
number of observations, R-squared, adjusted R-squared and condition number; pure-factor
weights on request (they are recomputable and are not stored for every day).

### Model family

Every model definition carries a `model_family`. This model's is `barra_xs`, and its name
is `us_equity_v1`. The value `statistical_pca` is reserved so that a latent-factor model
can be added later without changing any schema. It is not implemented.

## Consequences

- Adding or removing any factor changes every other factor's estimated return, because
  the regression is multivariate. A change to the factor set is therefore a new model
  version ([ADR 0009](0009-model-versioning-factor-lifecycle-retention.md)).
- Daily estimation gives daily attribution and daily risk inputs. It also gives about
  7,000 regressions over the history, which the timing spike shows is cheap.
- The market factor and industry factors are only interpretable together with the
  constraint; the methodology guide states it wherever they are reported.

## Alternatives considered

- **Time-series portfolio sorts.** Excluded by R1.
- **Monthly estimation.** Twenty times less data, but no daily attribution or risk.
- **Daily returns with exposures refreshed less often.** Rejected: the regression for day
  `t` needs that day's exposures anyway, and stale exposures blur attribution.
- **Dropping one industry instead of a constraint.** Rejected: the market factor would
  then mean "the omitted industry", and results would depend on which one was dropped.
- **Latent (PCA) factors in v1.** Not requested; the family field keeps the door open.

## Amendment 2026-12-03: what building the estimation fixed

Recorded when M5 was built. None of these changes the model's equation; each fixes a
point this ADR left open, and each parameter is in the model configuration and its
hash.

1. **The data-error screen.** A one-session total return at or below -100% or above
   +500% (`return_screen_max = 5.0`) is implausible on its face. It is left out of the
   regression, flagged in the day's diagnostics, and given no specific return.
2. **Daily returns only.** A return spanning several sessions (after a halt) is not a
   daily return: it is left out of the regression and given no specific return. The
   exception is an imputed delisting return (ADR 0003), which enters the regression on
   the session the rule places it, whatever span it covers: it is the security's exit,
   and leaving it out would undo the imputation.
3. **Absent factors.** A factor the day cannot estimate is absent that day: no row in
   `factor_return`, listed in the day's diagnostics, its index level carried with a
   null return. That is a style with no exposures that day, or an industry with no
   member among the regression rows (the constraint is then over the industries
   present). A day with fewer than `min_regression_dof = 5` observations beyond its
   parameters is not estimated at all, and says so.
4. **The constraint's shares** are each present industry's share of the regression
   rows' market cap at `t-1`.
5. **Standard errors** are the classical WLS ones; they are not heteroskedasticity-
   robust. **The condition number** is that of the restricted normal matrix
   `R' X' W X R`; the unrestricted `X' W X` is singular by construction.
6. **Specific returns** go to every covered security with a plausible one-session
   return. An unclassified security takes no industry term (the constraint makes zero
   the cap-weighted average industry); a security whose industry is absent that day has
   no specific return.
7. **What a stored row holds.** Everything in the exposure row dated `d` is known at
   the close of `d`: the exposures computed then, the total return over `d`, the
   specific return and regression weight from the regression for `d` (which used the
   exposures of `d-1`), and the specific risk forecast at that close. A security that
   leaves the coverage universe on a day it had a return gets an *exit row* that day
   (`covered` false): its return, weight and specific return, with null exposures, so
   attribution of a portfolio holding it still adds up.

## Amendment 2026-12-04: the audit before the backfill

From an independent audit of fu 0.5.0's estimation code before the backfill (ROADMAP, the M9 gate). The estimator agreed with an independent KKT solve to 6e-18; two things around
it changed.

1. **The industry the constraint eliminates is the largest by cap share** that day (the
   first such in the map's order on a tie), not the last present one. Eliminating a small
   industry divides by its share: on identical data the condition number was 2.36e9 with
   a three-name industry last and 9.3e4 relabelled, and factor returns differed by
   1.8e-9. The solution does not depend on the choice; its precision and the reported
   condition number did. A test relabels industries and requires the same factor returns
   (to 1e-12) and condition number.
2. **The condition number reported is that of the restricted normal matrix scaled to a
   unit diagonal** (`D^-1/2 M D^-1/2`), so it measures how close the regressors are to
   collinear, not the columns' units or the eliminated industry. The diagnostic
   threshold `condition_number_max` (1e6) is unchanged and now applies to that measure.
3. **An independent constrained solve guards the estimator.** A test solves the day's
   regression as a KKT system written from this ADR's definition (square-root-of-cap
   weights, cap-share constraint) and compares factor returns, standard errors,
   t-statistics and R-squared on a case with an absent industry, a halted return and a
   missing exposure. The run's `constraint_residual` diagnostic now derives the
   industries' shares from the regression weights rather than reusing the estimator's.
