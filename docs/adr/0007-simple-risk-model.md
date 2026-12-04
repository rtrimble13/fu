# ADR 0007: A simple risk model in v1

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0002](0002-the-model.md), [ADR 0008](0008-diagnostics-and-analysis-library.md),
  [methodology](../methodology.md)
- R-IDs: R1, R2, R8

## Context

The original requirements listed exposures, factor returns and index levels. They did not
list three things the stated uses depend on:

- **Specific returns**, without which performance attribution cannot report the part of a
  return the factors do not explain.
- A **factor covariance matrix** and a **specific risk** forecast per security, without
  which risk cannot be decomposed at all.

The downstream tools planned in `rtrimble13/portable` (an optimizer and a risk tool) both
need a security covariance matrix, which a factor model supplies as
`X F X' + D`: exposures `X`, factor covariance `F`, and a diagonal `D` of specific
variances.

Specific returns fall out of the daily regression at no cost. A covariance matrix for
about 45 factors is about a thousand numbers per day. Commercial risk models add several
layers of refinement on top of the basic estimates.

## Decision

1. **v1 includes a risk model, in its simple form.**
2. **Specific returns** are stored for every security in the coverage universe, every day.
3. **Factor covariance.** An exponentially weighted moving average (EWMA) of daily factor
   returns with a half-life of 126 sessions, giving recent days more weight. A matrix is
   produced once 252 sessions of factor returns exist, so the first one is dated about a
   year after the model starts. It is stored at daily horizon; reports annualize it and
   say how.
4. **Specific risk.** An EWMA of each security's squared specific returns with a half-life
   of 84 sessions. For a security with too short a history, a *structural* fallback: the
   forecast from a cross-sectional regression of log specific volatility on the
   security's exposures, fitted on names with full history. The row is flagged as
   structural.
5. **Parameters are configuration.** The half-lives, the minimum history and the fallback
   rule are part of the model configuration and its hash.
6. **Bias statistics check the forecasts.** For each factor and for a set of test
   portfolios, the bias statistic is the standard deviation of realized return divided by
   forecast volatility over a rolling window. A value near 1 means the forecast was the
   right size. These are part of the diagnostics
   ([ADR 0008](0008-diagnostics-and-analysis-library.md)).
7. **Deferred to the roadmap**, each as its own later ADR and model version: Newey-West
   adjustment for serial correlation, a volatility-regime adjustment, eigenfactor
   adjustment of the covariance matrix, and Bayesian shrinkage of specific risk.

## Consequences

- Risk decomposition and performance attribution with a specific-return term are both
  possible from v1.
- A plain EWMA covariance is known to understate the risk of optimized portfolios and to
  lag sudden changes in volatility. v1 forecasts are fit for decomposition and
  comparison, and should be used for optimization with that caveat. The bias statistics
  will show how large the problem is, and that evidence orders the deferred adjustments.
- There is no risk forecast for the model's first year.

## Alternatives considered

- **Specific returns only; risk later.** Smaller v1, but the risk decomposition skill and
  both portable consumers would wait.
- **No risk outputs.** Attribution could not report a specific term from stored data.
- **The full set of adjustments in v1.** Each is a research task with its own validation.
  Building them before the simple model's bias statistics exist would be guessing.
- **Separate half-lives for volatilities and correlations.** A common refinement; deferred
  with the others so that v1 has one parameter to reason about.

## Amendment 2026-12-03: what building the risk model fixed

Recorded when M5 was built.

1. **Complete sessions.** The factor covariance adds a session's outer product only
   when every factor of the model has a return that session; every session still
   decays the sums. Every pair therefore shares one weight, and the matrix is positive
   semi-definite by construction. Pairwise sums (each pair over the sessions both were
   present) were built first and dropped: when a factor misses a stretch of days they
   drift from positive semi-definite, and the fix would have been to alter the matrix.
   The cost is that the 252-session minimum counts complete sessions, so where a style
   is absent early in history (fewer than 30 observed ESTU values) the first covariance
   comes later than a year after the model's start. A session with an absent factor is
   recorded in that day's diagnostics.
2. **Mean zero.** Both EWMAs are of raw products, not of deviations from a mean.
3. **Specific risk's minimum history** is `specific_min_obs = 63` specific returns.
4. **The structural fallback** is a weighted regression (weights the square root of
   cap) of log own-history volatility on the style exposures present that day and
   industry dummies, fitted on the day's ESTU securities with own history, scaled by
   Duan's smearing factor (the mean of the exponentiated residuals). A security it
   cannot score (no exposures, an industry with no fitted name, too few names to fit)
   has no forecast that day, which is recorded.
5. **Bias statistics** are diagnostics and are built in M8 with the rest of them.
6. **Storage.** The covariance is stored per date at daily horizon, packed upper
   triangle in the model's factor order; specific risk is a daily volatility in each
   exposure row.

## Amendment 2026-12-03: the bias statistics as built (M8)

Decision 6 said the bias statistic is computed over a rolling window. As built
([ADR 0008, amendment](0008-diagnostics-and-analysis-library.md#amendment-2026-12-03-what-building-the-diagnostics-and-the-analysis-library-fixed),
item 6):

- **Factors:** for each factor, the standard deviation over the run of
  `f_k(t) / sigma_k(t-1)`, `sigma_k` the volatility the covariance forecast at the
  previous close; a session counts once a covariance exists.
- **Test portfolios:** the cap-weighted and the equal-weighted ESTU, held at the
  previous close (names with exposures, an industry, a specific-risk forecast and a
  usable one-session return), forecast as `x' F x + sum h_i^2 s_i^2`.
- **Judged** only from 60 observations, against `1 +/- 2 sqrt(2 / T)`. A daily run
  reports but does not judge; a backfill chunk of a year does. A rolling window over
  stored history is the model-health review's (M11), from fafnir's stored factor
  returns and covariances.

## Amendment 2026-12-04: the audit before the backfill (the owner's decisions)

From an independent audit of fu 0.5.0's estimation code before the backfill (ROADMAP, the M9 gate); both items were decided by the owner on 2026-12-04.

1. **Own-history specific risk needs recent observations.** A security's own EWMA is used
   when the decayed weight of its specific returns reaches that of 63 consecutive
   sessions ending today: `sum of lambda^age >= (1 - lambda^63) / (1 - lambda)`, with
   `lambda = 0.5^(1/84)` (about 45.7 sessions' worth). Otherwise the structural fallback
   scores it, flagged. Counting lifetime observations, as before, treated 63 returns
   years ago as an own history after a long gap; now such a security uses the fallback
   until recent returns rebuild the weight. Old returns still count, decayed: 100 returns
   500 sessions ago weigh about one observation.
2. **The bias test portfolios are chosen at the previous close only.** Members are the
   ESTU names at the previous close with a cap, an industry, exposures and a specific-risk
   forecast, weighted by the previous close's cap (or equally); never by whether they
   have a return at `t`. An imputed delisting return counts, so failures are in the
   realized return (leaving them out flattered the statistic most in a crisis). A member
   with no usable return (a return spanning a halt, or one screened as a data error)
   keeps its weight and adds nothing to the realized return that day; the largest such
   weight is reported (`bias_missing_weight_max_<portfolio>`), and a session where it
   exceeds `bias_max_missing_weight` (5%) is left out of the statistic and counted
   (`bias_sessions_skipped_<portfolio>`). A delisted name carried to its delisting
   return (ADR 0003, amendment 2026-12-04) is held at its last covered row. Each
   session's standardized return is stored (`bias_z_<portfolio>`).
