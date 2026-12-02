# ADR 0008: Diagnostics in two layers, and one analysis library

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0002](0002-the-model.md), [ADR 0007](0007-simple-risk-model.md),
  [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md),
  [ADR 0010](0010-agent-operability.md), [test strategy](../test-strategy.md)
- R-IDs: R8, R9, R15

## Context

Two kinds of code sit on top of the model.

**Diagnostics** (R8) judge the model itself: are the exposures well built, and are the
factor returns well estimated? A review of the neighbouring repositories found no
regression diagnostics worth reusing. Most of the valuable checks are specific to factor
models and need fu's model objects. A smaller part is general to any linear regression.

**Analysis** uses the model: attributing a portfolio's return to factors, decomposing its
risk, evaluating a candidate factor. This math will be called from several places: the
analysis skills in alpha-tango, later reports in portable, and analyses run by hand. If
each caller implemented attribution itself, they would disagree.

## Decision

### Diagnostics

1. **Diagnostics live in fu, in two layers.**
   - `fu.diagnostics.regression` is generic. It takes arrays and returns statistics, and
     imports nothing else from fu. It covers variance inflation factors, the condition
     number, tests for heteroskedasticity and autocorrelation of residuals, and influence
     measures (leverage, Cook's distance).
   - `fu.diagnostics.factor` is factor-specific and uses fu's model objects.
2. **The generic layer is extracted into its own package when a second consumer
   appears**, and not before.
3. **The factor-specific catalogue:**

   | Area | Diagnostics |
   |---|---|
   | Exposures | Coverage and imputation rates; winsorization hit rates; ESTU moments (cap-weighted mean near 0, standard deviation near 1, skew, kurtosis); exposure autocorrelation and turnover; correlation between factors; variance inflation and condition number of `X'WX`; industry membership counts with thin industries flagged; share of ESTU cap on carried-back industry codes and on estimated knowledge dates |
   | Returns | R-squared and adjusted R-squared over time; factor t-statistics and the share of days with `abs(t) > 2`; factor volatility and autocorrelation; cumulative returns by sub-period; residual heteroskedasticity and outlier influence; constraint satisfaction; pure-factor portfolio checks (exposure 1 to its own factor, 0 to others); index levels consistent with factor returns |
   | Risk | Bias statistics for factors and test portfolios ([ADR 0007](0007-simple-risk-model.md)) |
   | Research factors | Information coefficient (IC) and rank IC, with mean, t-statistic and decay by horizon; quantile spread returns; return net of the model's factors |

4. **Outputs.** `fu diagnose` writes summary diagnostics by run and date into the run
   artifact (fafnir loads them), and can render a report for people. Thresholds are
   configuration; a breach in a daily run makes the command exit non-zero with the
   breaches listed in its JSON output, which is what raises the alert.

### Analysis library

5. **`fu.analysis` is the one implementation** of:
   - **performance attribution**: a portfolio's or active return over a period split into
     factor contributions and specific return, with a recorded method for linking daily
     contributions across the period;
   - **risk decomposition**: total and active risk split into factor and specific parts,
     with marginal contributions;
   - **candidate-factor evaluation**: compute the candidate's exposures, residualize them
     against the production model's factors, and report IC and rank IC with decay,
     quantile spreads, return net of the model, incremental R-squared, variance inflation
     and turnover. This is the research path that gates promotion of a factor
     ([ADR 0009](0009-model-versioning-factor-lifecycle-retention.md)); it does not
     change the production model.
6. **Functions take data, not connections.** The caller supplies holdings and the factor
   data (read through duk's factor API); the function computes. It does not fetch.
7. **Every result names the model version, as-of date and run ids it used**, and says
   what it could not do: missing coverage, imputed exposures, a factor whose first fully
   observed date is after the start of the requested period.
8. **Reconciliation is an invariant.** Factor and specific contributions sum to the total
   return, and factor and specific variance sum to total variance, within a stated
   tolerance. Both are tested.
9. **Skills do not reimplement this math.** A skill, a portable report and a manual
   analysis give the same numbers because they call the same functions.

## Consequences

- fu is both a pipeline and a library. Consumers install it to call `fu.analysis`.
- Analysis results are floating point. A consumer that works in exact decimals converts
  at its own boundary.
- Alerting needs no separate monitor: it follows from `fu diagnose`'s exit code.

## Alternatives considered

- **One diagnostics module.** Slightly less code now, harder to extract later.
- **A standalone regression-diagnostics tool from the start.** Another repository to
  scaffold and release before it has a second user.
- **Analysis math in portable.** Its services forbid floating point, and the skills would
  then depend on portable.
- **Analysis math in each skill.** Guarantees disagreement.
