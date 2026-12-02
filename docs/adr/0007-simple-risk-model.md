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
