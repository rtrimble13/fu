# ADR NNNN: Add the CODE factor

- Status: Proposed
- Date: YYYY-MM-DD
- Related: [ADR 0005](0005-v1-factor-set-and-history-start.md),
  [ADR 0008](0008-diagnostics-and-analysis-library.md),
  [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md)
- R-IDs: R9

## Context

What the factor measures and why it might matter for risk or attribution. What the
production model (name and version) already spans.

## Decision

1. The definition: formula, descriptors and weights, inputs, lookback, timing, family.
   Orthogonalized against: (styles, or none).
2. Evaluation against `MODEL` version `V` over `D1` to `D2` (report attached): the IC and
   rank IC by horizon, quantile spread, return net of the model, incremental R²,
   variance inflation, correlation with each style, turnover, limitations, as printed.
3. The outcome: stays `research` / becomes a `candidate` in draft version `V+1` (`fu
   model new`, config hash `...`) / is promoted (the owner's decision, dated).

## Consequences

- Storage: one descriptor column across the history (fafnir's sizing: about 4 GB per
  50 descriptors) and, if promoted, a new model version's security-level data.
- The new version re-estimates every factor's history; returns of existing factors
  change in it, never in the published version.
- First fully observed date: (measured over the full history, once backfilled).

## Alternatives considered

Other definitions, weights or windows tried, and every evaluation run, with its result.
