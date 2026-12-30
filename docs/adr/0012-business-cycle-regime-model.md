# ADR 0012: The business-cycle regime model

- Status: Accepted (2026-12-06, at Gate B of Operation Fafnir: Economic Indicators;
  the owner's decisions there are recorded in decisions 4, 13 and 16 and at the end)
- Date: 2026-12-06
- Related: [ADR 0006](0006-data-through-duk-results-as-run-artifacts.md),
  [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md),
  [ADR 0010](0010-agent-operability.md),
  [ADR 0011](0011-indicator-diagnostics-in-two-layers.md); in
  rtrimble13/fafnir, `doc/plans/indicators-decision-brief.md` (Gate A, Q12 regime and
  Q9) and fafnir ADRs 0032 (vintages and availability), 0033 (panels and
  composites) and 0036 (regime probabilities from fu's run artifacts), all accepted at
  Gate B
- R-IDs: EI-R3, EI-R4, EI-R6, EI-R9, EI-R10, EI-R15

## Context

At Gate A (Q12 regime) the owner chose **a statistical regime model**: Markov switching
on fafnir's composite indexes, **estimated in fu and stored in fafnir nightly** as a
versioned derived series, served by `duk macro` and MCP. Its constraints were fixed
with it: filtered probabilities only, from as-of panels; parameters re-estimated on an
expanding window ending at `T`; smoothed probabilities only in evaluation, labelled;
NBER dates only as labels; it classifies the present and does not forecast (EI-R15).
The alpha-tango skill `business-cycle-regime` reads the stored series.

What it is built on:

- **The composites are fafnir's** (Gate A Q9, milestone EI-13): leading, coincident
  and lagging, Conference Board style (each component's monthly change standardized by
  its own expanding-window volatility to `T`, equal weights, cumulated), computed per
  as-of date, so each composite has vintages.
- **Vintages are real only from ALFRED's coverage.** For the eight core coincident
  series it starts between 1927 (`INDPRO`) and 2013 (`CMRMTSPL`), with `W875RX1`,
  `USPHCI` and `CFNAIMA3` from 2010 or 2011 (measured, decision brief Q2). Before a
  series' coverage, its availability comes from a lag rule, flagged `lag_rule`: right
  in time, revised in value until its real first vintage (`realtime_start`). Whichever
  of them the coincident composite uses, a composite as known at a date before its last
  component's coverage rests partly on revised values.
- **fu already versions models** (ADR 0009): a model is identified by the hash of its
  document, a published version is immutable, the owner publishes, runs are artifacts
  with manifests and lineage, and `fu run reproduce` checks them. fu never writes a
  database (invariant 3). Its manifest and registry contracts are fafnir's, vendored
  byte for byte (invariant 10).
- **fafnir's factor contract does not fit.** Its `model_family` is `barra_xs` or
  `statistical_pca`, and Gate A left it untouched; the factor manifest describes
  exposures, factor returns and covariances, none of which a regime model has.

## Decision

### What the model is, and why it is fu's

1. **A regime model is a new model kind in fu, beside the factor models and separate
   from them.** It has no exposures, no factor returns and no `model_family`; it does
   not change the factor model's ADR 0002 or Gate A's "no time-series model family",
   which is about models of security returns. It classifies the state of the business
   cycle.
2. **Estimation lives where models are versioned.** A model with fitted parameters
   needs a configuration hash, immutable published versions, an owner's publish step,
   lineage per run and reproduction from a manifest; fu has all of these and fafnir has
   none for estimated models. The line is: **a formula with no fitted parameters may be
   a derived series in fafnir** (the composites); **a model with estimated parameters is
   fu's**, and reaches fafnir only as a run artifact.
3. **Inputs are fafnir's composites as of `T`, read through `duk` in `fu.data`**
   (invariant 2; [ADR 0011](0011-indicator-diagnostics-in-two-layers.md), decisions 8
   to 12). fu never builds a composite; a different composite is fafnir's change.

### The specification proposed for the first version

These are proposals for the owner's review of the first version; every one is part of
the configuration and its hash.

4. **Input**: the coincident composite's monthly log change, as known at `T`,
   computed within that vintage by fafnir, **and nothing else in the first version**
   (decided at Gate B, 2026-12-06, as recommended). The leading composite does not
   enter as a second series with a common state: classifying the present is what the
   coincident composite measures, and a leading input pulls the state estimate toward
   an anticipation of the next one. Adding it later would be a new model version.
5. **Two states**, contraction and expansion, each with its own mean and variance, and
   a first-order Markov chain between them; no autoregressive term in the first
   version (the order is a configuration parameter). The initial state distribution is
   the chain's ergodic distribution.
6. **Identification**: the contraction state is the one with the lower mean, imposed by
   the parameterization (`mu_contraction = mu_expansion - exp(d)`), so labels cannot
   switch between runs.

### Estimation

7. **Maximum likelihood through the Hamilton filter**, optimized over unconstrained
   transforms of the parameters (logits of the staying probabilities, logs of the
   standard deviations) with scipy. The estimator is generic code (arrays in,
   estimates out) and imports nothing else from fu, under the same isolation test as
   the generic diagnostics.
8. **An expanding window ending at `T`.** It starts at a fixed month in the
   configuration and ends at the last month the composite has as known at `T`.
   Parameters are re-estimated on every run, so nothing a run reports at `T` depends on
   data that was not usable at `T`. A run with fewer months than the configuration's
   minimum is refused.
9. **Starting values are fixed and come from the data, never from NBER dates**: a
   stated set derived from the input itself (for example, the sample split at stated
   quantiles of its growth) plus a stated number of draws from a seeded generator, the
   seed in the configuration. The best log-likelihood wins; ties go to the earlier
   start. Starting values taken from NBER dates would put the labels into the
   estimate.
10. **Convergence is recorded and checked.** Every run records, for every start, the
    optimizer's status, iterations, final log-likelihood and gradient norm, and how many
    starts reached the best value within tolerance. **A run is refused** (exit 4, no
    artifact) when the optimizer reports failure, the gradient norm at the optimum is
    above tolerance, a standard deviation reaches its configured floor (the degenerate
    solution where one state fits a single month), or fewer starts than the configured
    minimum reach the best optimum. fu never carries an earlier value forward in place
    of a refused one; what fafnir serves on such a night is fafnir's (staleness is its
    DQ).

### What it outputs

11. **Filtered probabilities only, and only for the present.** A run at `T` reports
    `P(contraction in month m | composite as known at T)` for `m`, the reference month:
    the last month the composite has as known at `T`. The row carries `T`, `m`, the
    probability of each state, the age of `m` at `T`, the estimated parameters with
    their standard errors where the Hessian allows, the convergence record, and the
    input's share of `lag_rule` values. The sequence of these rows over `T` is the
    real-time series.
12. **Why filtered only.** A smoothed probability for month `m` uses months after `m`;
    the filtered probabilities of earlier months as of `T` use parameters estimated on
    data after them. Both change as data arrives, and any backtest on them is
    look-ahead. The only quantity that was knowable at `T` is the filtered probability of
    the reference month with parameters estimated to `T`, so **the run artifact holds
    nothing else**: no smoothed probability and no in-sample path that a consumer could
    mistake for real time.
13. **Why it is not a forecast.** It reports nothing dated after its reference month: no
    probability of next month's state, no projection through the transition matrix, no
    expected duration turned into a date. **No forward-projected (predicted
    next-period) probability is ever produced**, by any command, in a run artifact,
    in `fu regime evaluate`'s report or in any other output (EI-R15, applied at Gate
    B, 2026-12-06); a test holds every output to it (decision 22). The transition
    probabilities are reported as estimated parameters. Because indicators are
    published with a lag, the reference month is usually one or two months before `T`;
    the row says so, and "the present" means the latest month the data describes.

### NBER dates, and evaluation

14. **NBER dates (`USREC`, read from fafnir) are evaluation labels only**: never an
    input, a starting value, an identification rule or a parameter. A test holds the
    artifact unchanged when they are perturbed.
15. **`fu regime evaluate` is the only place smoothed probabilities appear**, labelled
    "smoothed (uses data after each month; evaluation only)", beside the real-time
    series. It reports: concordance with NBER states (Harding-Pagan, ADR 0011); the
    quadratic probability and log scores; at each NBER peak and trough, the months until
    the real-time probability crossed a stated level, counted from the turning point
    and from NBER's announcement; false signals; and the parameters' path across the
    expanding window. Every result is split into **genuine real time** (inputs with real
    vintages) and **pseudo real time** (inputs resting on `lag_rule` values), and
    labelled so. On genuine vintages for every coincident component, from 2013, the
    only NBER recession is 2020's; the earlier ones are evaluated in pseudo real time.
    The Philadelphia Fed's Real-Time Data Set (EI-L2) would lengthen the genuine record.

### `lag_rule` inputs

16. **A run whose input rests on `lag_rule` values that were not yet published at `T`
    is refused by default.** A research or evaluation run may include them with an
    explicit option, which marks every row. A value dated by the lag rule is
    look-ahead only when read as of a date before its vintage was actually published,
    and a nightly run today must keep the back history that is genuinely known today.
    **fafnir answered this at Gate B, in its ADR 0032 (accepted):** a `lag_rule` row is
    excluded under strict reads (`real_time=strict`, the default for as-of reads) only
    for as-of dates before its `realtime_start`, the real first vintage; from that date
    on it is an ordinary vintage. A read that includes the earlier window
    (`real_time=dated`) carries a per-value flag, `dated_by_rule`, true when a value is
    served before its `realtime_start`. fu reads strict by default, takes the option
    only on request, and refuses or marks on `dated_by_rule`, not on `vintage_source`.

### Versions

17. **A regime model is versioned and immutable like fu's models** (ADR 0009, decisions
    2 and 3). Its document (kind, name, version, start month, inputs and their
    transform, the specification, the window rule, the optimizer and its tolerances,
    the starts and the seed, and the refusal rules) is hashed by the same canonical
    serialization `fu.artifacts.registry` uses for the factor models, in that module, so
    the hash is still computed in one place (invariant 11). The document's fields are
    fixed by fafnir's contract (decision 19). Any change that alters outputs is a new
    version.
18. **The owner reviews and publishes the first version.** `fu regime new` writes a
    draft model file; drafts run only as `research`; `fu regime evaluate` produces the
    review report; `fu regime publish FILE --yes` publishes, and only the owner decides
    to run it. A published file is never rewritten.

### The run artifact and its contract

19. **Each run writes a run artifact**, never a database (invariant 3): a small
    Parquet file of the run's row and its parameters, and a manifest with the run id
    (derived from everything that determines the output, ADR 0006 amendment, item 2),
    the run type, `T`, the model's name, version and hash, the fu version and commit,
    and the lineage block of every read (invariant 4). **The contract is fafnir's**
    (invariant 10): a new artifact kind, with its own manifest schema and contract
    version, designed in fafnir first (fafnir ADR 0036, accepted at Gate B), then
    vendored here byte for byte under `src/fu/artifacts/schema/` with its checksum in
    the tests. fu writes no regime artifact until that schema exists. fafnir loads it
    nightly through a loader and table separate from the factor artifacts.

### Operation

20. **Commands** (non-interactive, `--format json`, fu's exit codes; ADR 0010):
    `fu regime new`, `fu regime publish`, `fu regime compute --as-of T`, `fu regime
    backfill --from D --to D` (resumable, one run per as-of date at which an input's
    usable vintage changed), and `fu regime evaluate`; `fu run reproduce` reads the
    manifest's kind and reproduces a regime run too (exit 6 on a mismatch).
21. **Nightly on the host**, chained after fafnir's composites are updated; the unit,
    its schedule and the load are fafnir's. The same inputs give the same run id, so a
    night with no new vintage writes nothing new for fafnir to load. A refusal exits
    non-zero and fafnir's nightly report raises it.

### Tests

22. In the same change as the code, each written to fail on the defect it names:
    - **Leakage**: every vintage usable after `T` is perturbed (new months, a revision
      of an earlier month, a value published on `T` itself, `lag_rule` values in their
      window before `realtime_start`); the row
      for `T` is unchanged bit for bit, and the perturbation is shown to move later
      rows. A second form holds that the run at `T` equals a run on inputs truncated at
      `T`.
    - **Recovery**: on a synthetic two-state series simulated with known means,
      variances and transition probabilities, the estimates fall within tolerances
      derived from the sample size, and the filtered probabilities classify the
      simulated states at a stated accuracy. A three-month example checks the filter
      against values worked by hand.
    - **Determinism**: a run twice gives byte-identical files and the same run id;
      `fu run reproduce` matches.
    - **Refusal**: a planted degenerate series and a planted non-convergence each exit
      4 with no artifact.
    - **Labels and output**: perturbing `USREC` changes no artifact byte; no artifact
      holds a smoothed probability, a forward-projected probability or a row dated
      after its reference month.
    - **Contract**: the artifact validates against fafnir's vendored schema and
      example.

## Consequences

- The regime series is reproducible, versioned and honest about time, and alpha-tango's
  skill reads a stored series instead of estimating its own.
- fu gains a second model kind, a second artifact kind and a `regime` command group;
  CLAUDE.md's invariant 11 and "Where things go" change when it is built.
- The real-time record is short where it is genuine: one NBER recession on full
  vintages. The owner's review weighs the pseudo-real-time evaluation knowing that.
- Re-estimating on every as-of date costs little: a few thousand likelihood
  evaluations on about 800 monthly observations per run, an estimate of seconds, to be
  measured at the exit check.
- The first published version waits for fafnir's composites (EI-13), its regime
  contract (fafnir ADR 0036) and the owner's review.

## Alternatives considered

- **Estimate in fafnir.** It would need fu's versioning machinery rebuilt in the
  warehouse, and it would break the line that fafnir's derived series are formulas.
- **Serve smoothed probabilities.** They change as data arrives and look ahead.
  Evaluation only.
- **Estimate the parameters once, on the full history.** The parameters would then use
  data after every earlier `T`. Rejected by Gate A.
- **A rolling window.** Adapts to change, but each window holds few recessions and the
  estimates become unstable. A possible later version, on evidence.
- **A probit on NBER dates.** Supervised on labels that are announced months to a year
  late, so its real-time history looks ahead unless dated by announcement; and a
  term-spread probit gives the probability of a recession within the coming months,
  which is a forecast (EI-R15). The owner dropped the probit at Gate B (2026-12-06): no
  probit is built, in fu or anywhere else in the operation.
- **A dynamic-factor Markov-switching model on the components.** It would rebuild the
  composite inside fu; Gate A gave the composites to fafnir.
- **A rule (a threshold on the composite's change).** Simpler, but Gate A chose a
  statistical model; a stated rule remains available to the premia diagnostic.
- **statsmodels' Markov-switching estimator.** Not a runtime dependency; its
  starting-value search and defaults are its own and may change between versions,
  which a determinism contract cannot pin. Gate B allowed statsmodels as a test-only
  dependency (ADR 0011, decision 2); whether a test uses its estimator as a
  cross-check of the likelihood is settled in EI-14.1, never in `src/`.
- **Adding the regime model to fafnir's factor contract.** It would touch
  `model_family`, which Gate A left alone, and fill a factor manifest with fields that
  do not apply.

## Gate B, 2026-12-06

The owner approved this record at Gate B ("Drop the probit; approve the rest of Gate
B"). What that settled for it:

- **The first input** is the coincident composite alone (decision 4).
- **No forward-projected probability**, ever (decision 13, EI-R15).
- **`lag_rule` inputs**: answered by fafnir ADR 0032, accepted; excluded under strict
  reads only before their `realtime_start`, and flagged `dated_by_rule` per value
  (decision 16).
- **No recession probit** is built, in fu or anywhere in the operation. The regime
  model is the only estimated business-cycle model, and it classifies the present.
- The budgets in `ROADMAP.md`, as proposed; they stay estimates until measured.

## Amendment, 2026-12-14: as built in EI-14.1 and 14.2

- **The estimator** (`fu.regime.switching`, 0.16.0) is as decisions 5 to 10, with two
  choices stated here. The standard deviations are parameterized as
  `floor + exp(u)`, the log of each above its configured floor, so the floor is a
  bound the search cannot cross and a solution at it is recognised (decision 10's
  degenerate case). The search runs on the series standardized by its sample mean and
  standard deviation, and the estimate is scaled back exactly (the model is
  affine-equivariant), so the optimizer's tolerances and the gradient check mean the
  same in any units. Starts within the log-likelihood tolerance of the best are a tie,
  and the earliest of them that converged is chosen. statsmodels is the test-only
  cross-check of the likelihood, the filter and the smoother at stated parameters.
- **The document's fields** are fafnir's regime contract (rtrimble13/fafnir#348,
  `$defs/model_document` of `regime-manifest.schema.json`, vendored here): `kind`,
  `name`, `input` (code, the composite's derivation version, transform),
  `specification`, `window` (the start month and the minimum months), `estimation`
  (method, optimizer, iteration cap, gradient tolerance, the standard deviations' floor
  and its margin), `starts` (split quantiles, random draws, seed) and `refusal`
  (gradient tolerance, log-likelihood tolerance, agreeing starts). Decision 17 listed
  the version among the document's fields; fafnir's contract leaves the version label
  out, as the factor and forecast rules do, so a version that changes nothing hashes as
  its predecessor and is refused (`fu regime new` refuses it here too). **The owner
  decided this on 2026-12-14** (the hash says what the model is, not what it is
  called): decision 17 is amended to hash the document without the version. A rename
  or relabel of an identical model keeps its hash, so lineage and `fu run reproduce`
  keep matching, and regime and factor models follow one rule. The hash does not
  protect the label; the registry does. The manifest names a model by name, version
  and hash, `fu regime publish` treats `name@version` as the key, and fafnir's
  `core.regime_model` holds `(name, version)` unique and a hash to one label, so a
  label can never be pointed at a different document.
- **The hash** is `fu.artifacts.registry.regime_config_hash`: the sha256 of the
  canonical JSON of the whole document, fafnir's rule; a test pins fafnir's example.
- **Model files** (`fu.regime.model`, 0.17.0): `fu regime new` writes a draft, the first
  version's proposal (`FIRST_DRAFT`) or a version made from another with `--set` (its
  predecessor recorded); it never writes over an existing file. `fu regime publish FILE
  --yes` publishes, once; without `--yes` or `--dry-run` it exits 2. A file whose
  document no longer hashes to its recorded hash is refused as edited.

## Amendment, 2026-12-14: runs as built in EI-14.3

- **The read** is fafnir's as-of read of the composite (`panel_indicators`, native
  grid, the model's transform, from its start month), strict unless a research run
  passes `--include-lag-rule`. The window runs from the first month with a value to
  the last; a month inside it with no value, or any strict gap (a month that rests on
  a `lag_rule` value not yet published at `T`), is refused (exit 3): nothing is
  filled. A research run that includes such values records the dated read and the
  rows it reached in its manifest (`input.real_time`, `input.dated_by_rule`), which
  marks every row the run wrote; the contract's files have no per-row flag.
- **The manifest's input record** is the read's arguments and what it returned: the
  months, the latest `realtime_start`, and the digest of `[obs_date, value_exact]` over
  every row read (fafnir's rule), which fafnir's loader repeats.
- **The run id** is derived from the model's hash, `T`, the run type, that input record
  and fu's version and commit, not from the lineage blocks' table state, which changes
  whenever any series loads. The same composite as of the same `T` is the same run,
  and a run whose artifact exists writes nothing new.
- **The backfill's dates** are the day after each `available_on` of the composite's
  vintages (fafnir's `panel_indicator_vintages`, read through `fu.data`). A date whose
  window is shorter than the model's minimum is recorded as skipped; a refused estimate
  is recorded and the backfill goes on, then exits 4.
- **Refusal leaves no artifact** (decision 10): fafnir's contract allows a manifest
  with status `refused` and no files so its loader can be tested on one, but fu never
  writes one.

## Amendment, 2026-12-30: the first review, a reading rule and an outlier limit

Version 1's review found three things. The figures are from 683 real-time months, 1969-12
to 2026-11, against NBER's eight recessions.

- **False signals.** At level 0.5 version 1 saw all eight and gave 14 false signals. The
  owner agreed to read a model at **0.8 for two months in a row**
  (`fu regime evaluate --level 0.8 --confirm-months 2`) and to hold every version to the
  same marks: at least 7 of 8 recessions, each start seen within 6 months, and at most 5
  false signals. Version 1 then has 5. The rule was chosen on the history it is measured
  on, so that result is not evidence for it. The rule reads the model's output and is not
  in its document or hash.
- **2020 broke version 1's current parameters.** The contraction state's standard
  deviation went from 0.86% a month to 1.97%. Run over today's data, the latest
  parameters recognise 5 of the 8 recessions under the rule (not 1981-82, 1990-91 or
  2001). The real-time path cannot show this, because no recession has followed 2020.
- **A version may therefore limit outliers** (decision 7; fafnir's contract version 2):
  `outliers` in the model document, as docs/methodology.md states it.

What was tried, each design written down before its result:

| Version | Seen | Starts, months | False | Months wrongly in contraction | Last parameters recognise |
|---|---|---|---|---|---|
| Version 1 | 8 | 3 to 6 | 5 | 35 | 5 of 8 |
| Limit at 4 robust standard deviations | 8 | 3 to 6 | 5 | 40 | 7 of 8 |
| Limit at 5 | 8 | 3 to 6 | 5 | 35 | 7 of 8 |
| Limit at 3 | 7 | 3 to 10 | 6 | 40 | 7 of 8 |
| Three states, no limit | 8 | 2 to 9 | 2 | 27 | not measured |

- **The owner accepted the limit at 4.** The mark set beforehand was 8 of 8 on the last
  column, and it was missed: in 2001 two months in a row above 0.8 did not occur (0.92,
  then 0.76). Version 1's parameters of February 2020, before the damage, also recognise
  7 of 8 and miss 2001 the same way. The owner then changed the mark to "at least as
  good as those". The change was made after the result was known.
- **It is a repair, not a better detector**: the false signals are the same. It describes
  weakness in activity, not a recession call.
- **Three states were rejected** (decision 5 stands): three starts were seen after more
  than 6 months, and the lowest state's meaning moved as the window grew, from deep
  recession in 1977 to nearly flat growth in 2003.
- The prototypes were scripts outside this repository, estimated by EM. The two-state one
  reproduced version 1's probabilities (median difference 0.0006, largest 0.032, on a
  sample of 87 months). fu's own estimator with the limit at 4, run on the same 683
  months, gives the table's result with 41 wrong months for 40. It refused 3 months of
  2005 (`too_few_agreeing_starts`), which count as no signal, and none at the floor. A
  limit tight enough to put many months on one value can be refused as degenerate
  (`sigma_at_floor`), a second reason not to go below 4. The version's own review,
  on its runs, is what the owner publishes on (decision 18).
