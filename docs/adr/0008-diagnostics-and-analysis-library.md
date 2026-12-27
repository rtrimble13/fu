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

## Amendment 2026-12-03: what building the diagnostics and the analysis library fixed

Milestone M8. Each item below is a decision the original text left open, or a departure
from it.

1. **Diagnostics are computed in the run, and `fu diagnose` reads them.** A run feeds
   `fu.diagnostics.factor.RunDiagnostics` as it goes (it already holds each day's
   design, residuals and forecasts) and writes the rows into `diagnostic.parquet`.
   `fu diagnose <artifact>` reads them back, lists breaches, writes a Markdown report
   with `--report`, and exits 5 on any breach. Recomputing from the files instead would
   need the regression's internals, which the artifact does not keep.
2. **Rows are summaries, in fafnir's `factor.diagnostic` shape.** `date` (null for a
   whole-run statistic), `scope`, `name`, `factor_code` (null for a model-wide
   statistic), `value` (null where it does not exist, never NaN), `threshold` and
   `breached` (never null). Per date: about ten model-wide rows, one row per style, and
   the existing absence and re-standardization rows; per run: a fixed set per style and
   per factor. Nothing is per security. The catalogue, with names, is the docstring of
   `fu.diagnostics.factor`; the default thresholds are in the table below.
3. **Thresholds are a separate, versioned diagnostics configuration**
   (`DiagnosticsConfig`, version 1). They are not in the model's hash: a threshold decides
   what is flagged, not what is computed, so changing one is not a new model version
   (ADR 0009 keys versions to outputs). They are in the run's identity: the artifact
   records the thresholds and breaches it was written with, so the configuration's hash
   is part of the run id, and the configuration itself is recorded in the manifest as a
   `fu_diagnostics` input (the contract's lineage block, with the configuration in its
   source entry). `fu run reproduce` re-uses the recorded configuration.
   `fu diagnose --diagnostics FILE` re-judges the stored values under another
   configuration without changing the artifact.
4. **The tests chosen.** Heteroskedasticity: Koenker's studentized Breusch-Pagan, on the
   transformed (weighted) model, chi-squared; daily returns are not normal, which
   Koenker's form does not assume. Autocorrelation of a factor's returns over the run:
   Ljung-Box at 5 lags. Influence: leverage and Cook's distance on the weighted model,
   flagged above `4 / n`. Collinearity: variance inflation of the styles on the ESTU,
   weights the square root of cap, and the condition number already in
   `regression_stat`.
5. **The pure-factor check is on the constrained factors.** The market column is the
   sum of the industry columns, so `Omega X = I` cannot hold; what holds is
   `Omega X R = R` (each pure-factor portfolio has exposure 1 to its own factor and 0 to
   the others among factor-return vectors that satisfy the constraint).
   `pure_factor_max_error` is the largest entry of `Omega X R - R`.
6. **Bias statistics are over the run, judged from 60 observations.** ADR 0007 said a
   rolling window. A run computes each factor's statistic over its own sessions (and two
   test portfolios', the cap-weighted and the equal-weighted ESTU held at the previous
   close and forecast with the factor covariance and specific risk), and judges it only
   when it has at least 60 observations, against `1 +/- 2 sqrt(2 / T)`; the `threshold`
   column holds the half-width. A daily run therefore reports but never judges them; a
   yearly backfill chunk judges a year. A rolling window over stored history belongs to
   the model-health review (M11), which reads fafnir's stored factor returns and
   covariances.
7. **Attribution's linking method is Carino's**, exact by construction; why, and the
   formulas, are in `fu.analysis`. Attribution has three parts each day: attributed
   (factors plus specific), unattributed (a return with no specific return: a halt, a
   name outside coverage) and missing (no return), so it adds up whatever the holdings
   are. Its daily reconciliation tolerance is 1e-8: exposures are stored as float32,
   so a fitted return recomputed from the file differs from the regression's own by
   about 1e-7 of a factor return. Linking itself is exact (tested below 1e-14); the
   linked rounding is reported separately.
8. **Risk decomposition** is at one close, annualized by 252, by factor and by
   security, both summing to the total variance; a name with no exposures or no
   specific risk that day is left out and listed.
9. **Candidate evaluation** residualizes the candidate against the model's industries
   and styles with the next session's regression weights (the square root of cap at the
   evaluation date; they exist only for names with a usable return, a selection the
   result states), so every statistic is net of what the model already spans. IC for
   horizons above one session uses non-overlapping dates. No promotion decision is made
   in fu: the skill or the person applies the bar.

Default thresholds (diagnostics configuration version 1; version 2 judges the winsor
hit rate per style, amendment 2026-12-20):

| Scope | Name | Breached when |
|---|---|---|
| exposure | `estu_count_change` | absolute value above 0.10 |
| exposure | `max_abs_estu_cap_mean` | above 1e-6 |
| exposure | `max_abs_estu_std_dev` | above 1e-6 |
| exposure | `max_vif` | above 10 |
| exposure | `max_winsor_hit_rate` | above 0.10 |
| exposure | `estu_cap_share_carried_back` | above 0.05 |
| exposure | `imputed_share` (per style) | above 0.50 |
| return | `share_high_cooks` | above 0.10 |
| return | `constraint_residual` | absolute value above 1e-10 |
| return | `pure_factor_max_error` | above 1e-8 |
| return | `condition_number_max` | above 1e6 |
| return | `index_consistency_max_error` | above 1e-9 |
| risk | `bias_statistic*` | `abs(value - 1)` above `2 sqrt(2 / T)`, from `T >= 60` |

These are first settings, to be reviewed on the M9 pilot's full-universe year. On the
50-name golden fixture `max_vif`, `max_winsor_hit_rate` and `share_high_cooks` breach,
as they should on a cross-section that small; no invariant does.

## Amendment 2026-12-04: the audit before the backfill

From an independent audit of fu 0.5.0's estimation code before the backfill (ROADMAP, the M9 gate).

1. **`pure_factor_max_error` is a consistency check, not a guard.** `Omega X R - R` is
   zero by the estimator's own algebra whatever the weights or shares, so it cannot catch
   a wrong weighting. The guard is the independent KKT test (ADR 0002, amendment
   2026-12-04). `constraint_residual` is now computed with industry shares derived from
   the regression weights, so it would catch weights that are not the square root of
   cap.
2. **Attribution's reconciliation is enforced.** `ATTRIBUTION_TOLERANCE` was reported and
   never checked. A fixed daily tolerance cannot be enforced against float32 exposures: on
   a crisis-sized synthetic day the stored exposures' rounding left 1.1e-8 unexplained
   with nothing wrong. Each day is now held to the bound that rounding implies,
   `2^-23 * sum_i |a_i| sum_j |x_ij f_j|` plus float64 summation noise, and the linked
   contributions must equal the period's return within `ATTRIBUTION_TOLERANCE` once that
   rounding is set aside. A break beyond either raises `ReconciliationError`: inputs that
   do not belong together are refused, not reported.
3. **Known limitation: candidate evaluation selects on a return at `t`.** It takes
   weights from `regression_weight` at `t`, which exists only for names with a usable
   return that session (halts and screened returns are out). The owner left this as it
   is on 2026-12-04; it is recorded here as a limitation of the research path. The bias
   test portfolios no longer do this (ADR 0007, amendment 2026-12-04).

## Amendment 2026-12-20: the winsor hit rate judged per style (M9 pilot review)

Decided by the owner on the review of the 1999 pilot of `us_equity_v1` (ROADMAP, M9
step 2).

**Context.** `max_winsor_hit_rate` breached on all 252 pilot days (20% to 33%). It
judges the model's highest hit rate against one threshold, and three styles clip more
than the others because of their shape. The pilot's mean daily hit rates were:
- `nonlinear_size` 23.4%. It is the cube of the Size exposure, so its middle is
  squeezed toward zero, the MAD is small, and 5 MADs is a narrow band.
- `dividend_yield` 18.6%. Many non-payers sit at zero.
- `earnings_yield` 12.1%. Loss-makers sit in the tail.

Every other style was at 8.3% or below. An alert that fires every day flags nothing,
and the nightly step would report a breach every night.

**Decision.**

1. **The model's winsorization is unchanged:** 5 MADs for every descriptor
   (`winsor_mads`). The owner declined a different width and a different treatment of
   dividend yield (among payers only) or of the size cube. Either would be a new model
   version, and the pilot showed no effect on the estimates that called for one.
2. **A per-date, per-style row, `winsor_hit_rate`:** the highest share of covered
   values clipped among the style's descriptors. Its rule is 0.10 in general, with its
   own threshold for three styles: `nonlinear_size` 0.40, `dividend_yield` 0.30,
   `earnings_yield` 0.20. These are first settings, about 1.6 times the pilot's mean,
   to be reviewed on the full history. `max_winsor_hit_rate` is still written, and is
   no longer judged.
3. **A rule may name one factor** (`Rule.factor_code`), which takes precedence over
   the rule of the same scope and name for that factor's rows. A rule with no
   `factor_code` is written to the recorded configuration exactly as before, so a
   configuration recorded by an earlier fu reads back to the same document and hash.
4. **Diagnostics configuration version 2.** The per-style rows are written only under
   a configuration with a `winsor_hit_rate` rule. An artifact written before them (the
   1999 pilot) reproduces under its recorded configuration with the rows it had
   (`fu run reproduce`). Thresholds are not in the model's hash, so no model version
   changes.

**The pilot review's other decisions (2026-12-20)**, recorded here with the
diagnostics they answer:
- **No return trimming.** Returns enter the regression as they are, weighted by the
  square root of cap. In 1999 the share of influential observations (`share_high_cooks`)
  stayed under 10% every day, with one large Cook's distance (1.11, 1999-05-28). A bad
  price is a data fault for fafnir's checks. After the full history, `share_high_cooks`
  is reviewed year by year (2000–02 and 2008 included), and a trim, if one is needed,
  is a new model version.
- **The descriptor weights stand as published** (ADR 0005). Nothing in the pilot
  argued for a change: the highest VIF was 2.8, and Growth's imputation reflects
  1999's data, not its weights.
- **Value stays book-to-price alone** (ADR 0005). Earnings and cash-flow yield are
  their own style. The pilot's low correlation with French's HML (0.21 daily) is
  explained by HML's beta and momentum loading in 1999 (fu's factors span 90% of it);
  a calmer year in the full history is to confirm it.

## Amendment 2026-12-21: Dividend Yield winsorized among the payers; three thresholds

**Context.** The review of version 3's 1999 pilot (run `f0bf0dd1…`) read the per-style
`winsor_hit_rate` rows, which the version 1 pilot did not have.

- **Dividend Yield's hit rate is exactly 0 on every day from 1999-07-01** (and on
  06-08 and 06-09), after 11–34% on the days before it. `fu.exposures.winsorize` clips
  nothing when the MAD is 0, which it is when half the ESTU hold one value: from July
  half the ESTU paid no dividend and sat at zero. The style's treatment switches from
  clipped to unclipped as the payer share crosses one half. It fell through the 1990s
  and will cross again in the full history. This is also why MGI Properties' 380%
  yield reached version 2's regression unclipped on 1999-11-26; version 3's cap
  bounds the yield at 25%, but in the second half the style's tail was whatever the
  cap left.
- **Profitability and Investment breach the general 0.10 rule on 192 and 193 of 252
  days** (means 11.9% and 11.3%), Leverage on 67 (9.8%). The thresholds of 2026-12-20
  were set from the version 1 pilot's figures, at or below 8.3% for these styles. The
  row takes a style's *highest* descriptor, which sits above them.

The owner declined payers-only winsorization on 2026-12-20 (decision 1 above) because
the version 1 pilot showed no effect on the estimates. The rule switching itself off
for half the year is a new fact, not the MGI case again.

**Decision** (the owner, 2026-12-21):

1. **A model setting, `winsor_among_nonzero`**: the descriptors whose median and MAD
   are taken over the ESTU's nonzero values, with a zero left as it is. A zero there is
   a state (a non-payer has no yield), not a measurement to clip toward or away from.
   The setting is left out of the hashed configuration when empty, so versions 1 to 3
   keep their documents and hashes. A name the model does not use is refused (by
   `fu model new` and by the exposure engine), never ignored.
2. **`us_equity_v1` version 4** is version 3 with
   `winsor_among_nonzero = ["dividend_to_price_capped"]` (config_hash `5f1f2e35…`),
   and the model the full history is computed with, once its pilot is reviewed.
   Every other descriptor keeps the 5-MAD rule over every value.
3. **Diagnostics configuration version 3**: the winsor hit rate's own thresholds for
   `profitability` 0.18, `investment` 0.18 and `leverage` 0.16, on the same rule as
   before (about 1.6 times the mean, here of the row itself in version 3's pilot).
   They are reviewed with the others on the full history.

**Rejected:** a fallback scale in `winsorize` for every descriptor when the MAD is 0
(the scaled mean absolute deviation, say). It would change every descriptor's rule,
and the only descriptor that met the case in 1999 is the one with a structural zero.


## Amendment 2026-12-22: two run-level rows corrected (diagnostics configuration version 4)

Findings R2-3 and R2-4 of M9 step 3, the independent audit of 0.27.0 (fu#67), deferred
by the owner from 0.28.0 to 0.29.0. Both are reporting statistics: no model number, no
model hash and no threshold changes.

1. **`cumulative_return_year` is written only for a year the run holds whole** (R2-3).
   It was compounded over the run's own sessions in each calendar year and dated the
   year's last session in the run. Every other dated row is a per-session statistic
   that chunking leaves unchanged (decision 2 of the 2026-12-03 amendment: a statistic
   of the whole run has a null date). This one was not: monthly chunks wrote one row a
   month, each labelled as the year's (-0.0073, -0.3089 and +0.0358 where one run gives
   -0.2895 on the golden fixture), and a nightly run wrote the day's return every
   night. The row keeps its name and shape (scope `return`, per factor, dated the
   year's last session, as fafnir's `factor.diagnostic` takes it), and is now the
   factor's return compounded over the calendar year, written only when the run holds
   every session of that year in the model's life: from the year's first session (or
   the model's first) to its last, known from the exchange calendar's sessions before
   and after the run (`fu.run._whole_years`). Any run that writes it writes the same
   value, so the dated rows of a chunked history equal one run's. A nightly run, a
   monthly chunk and a run's partial first or last year write none. The full history in
   yearly chunks writes one row per factor for every year from 1999, except a final
   year still open. A null-dated whole-run row was rejected: fafnir's key (run, model,
   date, scope, name, factor) admits one undated row per name and factor, so a run of
   several years could not hold one per year without a name per year. Neither choice
   needs a change in fafnir: its loader takes any well-formed name, dated or not.
2. **`winsor_hit_rate_mean` is the run's mean of the judged row** (R2-4). The run-level
   row averaged a style's descriptors on each date, while the per-date
   `winsor_hit_rate` the thresholds judge takes the highest (decision 2 of the
   2026-12-20 amendment). For a style of several descriptors the run-level figure sat
   below the mean of the judged row, by a factor of 2 for Investment and Leverage, 3 for
   Liquidity and Residual Volatility and 1.1 for Earnings Yield on the golden fixture:
   the error the 2026-12-21 amendment corrected when it reset three thresholds. A
   review of the thresholds on the full history can now read the run-level row. It is
   the mean over the run's dates of `winsor_hit_rate`, written whether or not the
   configuration judges the per-date row; for a style of one descriptor it is
   unchanged. Nothing judges it: there is no rule for it, and fafnir reads no
   diagnostic by name (its breaches are the `breached` flags fu writes).
3. **Diagnostics configuration version 4** has version 3's rules and settings, and
   computes both rows as above. A configuration recorded under an earlier version
   (`DiagnosticsConfig.since`) computes them as before, so an artifact written before
   0.29.0 (version 4's 1999 pilot, the nightly runs) reproduces under its recorded
   configuration with the rows it had (`fu run reproduce`), as the 2026-12-20
   amendment's item 4 did for the per-style rows. Those artifacts' rows stay as loaded:
   their `cumulative_return_year` values and their run-level hit rates are the old
   computations, and are not to be read as the corrected ones.

## Amendment 2026-12-27: the limits set on the full history (diagnostics configuration version 5)

Proposed for the owner's decision; accepted when the change that carries it is merged.
The evidence is the review of handover check H1 (fafnir#512).

**Context.** The amendments of 2026-12-20 and 2026-12-21 set the limits on the 1999
pilot, "to be reviewed on the full history". Version 4's recomputed history (28 yearly
runs, 7,037 sessions, 1999-01-04 to 2026-12-23) has 14,375 rows over their limits:

- **14,055 are `winsor_hit_rate`.** The rate rose through the history in most styles, so
  limits set on its first year are too low. Growth's median day went from 2.9% in 1999 to
  14.8% in 2025. Four styles are over their limit on every session of 2026, so the
  nightly report would carry the same breaches each night.
- **Dividend Yield's limit is too high.** Winsorizing among the payers (version 4) took
  its rate from 11% to 34% down to at most 3.1%. A limit of 30% could not fire.
- **320 are bias statistics** (291 of 1,107 by factor and year, 29 of 54 for the test
  portfolios).
- **`max_cooks_distance` has no limit.** Symantec's stored market cap is 54.5 times too
  large until April 2011 (fafnir#515). The highest value in the history, 19.1 on
  2005-11-02, is a day it fell 19%. The row was written and nothing judged it.

**Decision.**

1. **Each style's `winsor_hit_rate` limit is its highest day over the full history plus
   15%, rounded up to a whole percent.** A breach then means a day unlike any in 28
   years. The general rule, 0.10, stays for a style that is not in the list.
2. **`max_cooks_distance` is judged, above 3.** That is 22 of 7,036 sessions, against a
   median of 0.15. Some are real events in a very large company, so a breach asks for a
   look at that day's largest returns and caps. It does not say the run is wrong.
3. **The bias band is unchanged.** Over the whole history the test portfolios' statistics
   are 1.00 and 1.02. Single years miss both ways: the median factor is 1.40 in 2008 and
   1.29 in 2020, and 0.74 in 2003 and 2010. The band reports a real property of the risk
   model, that it follows a change in volatility with a lag, and widening it would hide
   that. A volatility-regime adjustment is ADR 0007's to decide.
4. **No return trimming**, the question the 2026-12-20 review left for the full history.
   `share_high_cooks` peaks at 8.2% on any day against its limit of 10%, with 2000 to
   2002 and 2008 no worse than other years.
5. **Diagnostics configuration version 5** changes thresholds only. The computations are
   version 4's, and an artifact reproduces under the configuration it recorded.

**Consequences.** The limits are measured on a history that holds the Symantec fault.
A hit rate counts stocks, so one stock hardly moves it; the limits are checked again
when the repaired history is loaded. A limit at the highest day does not notice a slow
rise below it: the yearly review reads the medians by year as well.
