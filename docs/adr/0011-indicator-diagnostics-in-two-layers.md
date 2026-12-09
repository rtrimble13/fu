# ADR 0011: Indicator diagnostics in two layers, and no macro model

- Status: Accepted (2026-12-06, at Gate B of Operation Fafnir: Economic Indicators;
  the owner's decisions there are recorded in decisions 2 and 12 and at the end)
- Date: 2026-12-06
- Related: [ADR 0002](0002-the-model.md), [ADR 0006](0006-data-through-duk-results-as-run-artifacts.md),
  [ADR 0008](0008-diagnostics-and-analysis-library.md) (whose scope this amends),
  [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md),
  [ADR 0010](0010-agent-operability.md), [ADR 0012](0012-business-cycle-regime-model.md),
  [test strategy](../test-strategy.md); in rtrimble13/fafnir,
  `doc/plans/indicators-decision-brief.md` (the Gate A decisions, Q4 and Q12) and the
  fafnir ADRs 0032 (vintages and availability) and 0033 (panels, transforms and
  composites), both accepted at Gate B
- R-IDs: EI-R3, EI-R4, EI-R6, EI-R10, EI-R15 (the economic-indicators operation); R8
  (the factor platform's diagnostics)

## Context

The economic-indicators operation stores U.S. leading, coincident and lagging indicators
in fafnir with every vintage, and serves them point in time through `duk macro`
(fafnir milestones EI-4 and EI-6). The owner decided at Gate A (Q4 b, Q12 fu) that fu
uses them for **diagnostics now**: macro attribution of the existing model's factor
returns and candidate macro betas, measured; a macro style factor is an optional later
step, taken only on evidence; and **no time-series model family**.

Four facts shape how.

- **fu's generic layer has no time-series inference.** `fu.diagnostics.regression`
  covers variance inflation, the condition number, Koenker's Breusch-Pagan, Ljung-Box,
  autocorrelation and influence, all WLS-weighted. It has no HAC standard errors, no
  unit-root test, no out-of-sample evaluation, no break test and no multiple-testing
  control. Questions about macro series need all of them: indicators are persistent,
  so a predictive regression on one has biased coefficients and overlapping-horizon
  errors, and a grid of factors by indicators by horizons is a thousand tests.
- **Revisions are look-ahead in values.** A regression on today's revised data answers
  a question nobody could have asked at the time. Storing vintages is only useful if
  fu reads them as they were known.
- **fafnir dates a value by when it was published**, and a value published on day `d`
  is usable from the session after `d` (Gate A Q8; ALFRED dates a daily spread on its
  own day, so the rule is required). Before ALFRED's coverage (2009 to 2014 for many
  core series), availability comes from a conservative per-series lag rule, flagged
  `lag_rule`: correct in time, revised in value until the value's real first vintage
  (its `realtime_start`).
- **fu's dependencies are numpy, scipy, pandas, pyarrow and jsonschema**
  (`pyproject.toml`). statsmodels is not one.

## Decision

### The generic time-series layer

1. **A new module, `fu.diagnostics.timeseries`, beside `fu.diagnostics.regression`,
   under the same rule: arrays in, statistics out, nothing imported from fu.** The
   import-isolation test (`tests/test_stubs.py`) is extended to hold both modules. The
   rule forbids relative imports too, so any critical-value table the module needs is
   held inside the module itself, with its source cited beside it. Its catalogue:

   | Area | Functions | Reference |
   |---|---|---|
   | Inference | OLS with heteroskedasticity- and autocorrelation-consistent (HAC) standard errors: Newey-West with the Bartlett kernel, the lag stated or chosen by a stated rule; Hodrick's standard errors for overlapping long-horizon regressions | Newey and West (1987, 1994); Hodrick (1992), 1B |
   | Stationarity | Augmented Dickey-Fuller with MacKinnon's response-surface p-values; KPSS, level and trend | Said and Dickey (1984); MacKinnon (2010); Kwiatkowski, Phillips, Schmidt and Shin (1992) |
   | Persistence | AR(1) coefficient and half-life; Stambaugh's correction of a predictive slope for a persistent regressor | Kendall (1954); Stambaugh (1999) |
   | Forecast evaluation | Campbell-Thompson out-of-sample R-squared against the expanding historical mean; Clark-West for nested models; Diebold-Mariano for non-nested, with the Harvey-Leybourne-Newbold small-sample correction | Campbell and Thompson (2008); Clark and West (2007); Diebold and Mariano (1995); Harvey, Leybourne and Newbold (1997) |
   | Causality | Granger, by an F-test on stated lags | Granger (1969) |
   | Cycles | Harding-Pagan concordance of two binary state series, with its HAC-based test | Harding and Pagan (2002, 2006) |
   | Multiple testing | Benjamini-Hochberg false-discovery control; Romano-Wolf step-down over a stationary bootstrap | Benjamini and Hochberg (1995); Romano and Wolf (2005); Politis and Romano (1994) |
   | Breaks | Bai-Perron multiple breaks by dynamic programming, sup-F and sequential tests; CUSUM of recursive residuals | Bai and Perron (1998, 2003); Brown, Durbin and Evans (1975) |

   The existing `variance_inflation_factors` and `condition_number` are reused, not
   copied.
2. **No new runtime dependency.** The layer is written on numpy and scipy, which fu
   already has. statsmodels covers six of the fourteen procedures above (HAC, ADF,
   KPSS, Granger, Benjamini-Hochberg, CUSUM) and none of Hodrick, Stambaugh,
   Campbell-Thompson, Clark-West, Diebold-Mariano, Harding-Pagan, Romano-Wolf or
   Bai-Perron, so it would not remove most of the work, and it would add a large
   dependency to the layer meant to be lifted out (ADR 0008 decision 2).
   **Decided at Gate B (2026-12-06):** statsmodels is allowed as a **test-only**
   dependency, imported only by tests as an independent reference for the procedures
   it covers: HAC (Newey-West) standard errors, ADF, KPSS, Granger, Benjamini-Hochberg
   and CUSUM. The runtime stays numpy and scipy: no module under `src/` imports it, and
   it is not a runtime requirement in `pyproject.toml`. It is added to the development
   dependencies by the first build issue that uses it, not before. The other eight
   procedures are tested against published reference values.
3. **Determinism.** No function uses a global random state. A function that resamples
   (Romano-Wolf) takes a seed and the bootstrap's block length as arguments, and the
   caller records both. The same arrays and arguments give the same result, bit for
   bit, on the same library versions.
4. **Every test result says what it is**: the statistic, its p-value or critical value,
   the reference distribution, the sample size, the lags or bandwidth used, and, for a
   p-value read from a table, the table's source. A procedure whose assumptions the
   input visibly breaks (too few observations for its lags, a constant regressor)
   raises; it does not return a number.

### The macro layer

5. **A new module, `fu.diagnostics.macro`, knows indicators and fu's model.** It
   imports the generic layers and fu's model objects. Like `fu.analysis`, its
   functions take data, not connections (ADR 0008 decision 6): the caller reads the
   indicators through `fu.data` and the factor returns from run artifacts or fafnir's
   factor store, and passes frames. Its catalogue:

   | Diagnostic | What it answers |
   |---|---|
   | Macro betas of factor returns | How each factor's return moves with each indicator: rolling regressions on the month-end grid, HAC standard errors, and a shrunk estimate beside the raw one (toward zero, with the weight set by each beta's sampling variance against the dispersion of betas across factors, Vasicek's form). Raw and shrunk are both reported |
   | Candidate macro betas of securities | The same at security level, shrunk toward the cap-weighted ESTU mean (as the Beta descriptor is), with their **cross-sectional coverage** (share of ESTU names and cap with enough history) and **dispersion** (cross-sectional spread against the average sampling error: a spread that is mostly noise cannot carry a factor) |
   | Collinearity | Variance inflation and condition number among the indicators of one regression, and of candidate macro betas against the model's styles, by the existing generic functions |
   | Predictive regressions | A factor's compounded return over the next `h` months on an indicator as usable at the month-end: HAC or Hodrick errors, Stambaugh's correction, out-of-sample R-squared with Clark-West, each indicator's own persistence and stationarity tests beside it |
   | Regime-conditional premia | Mean factor returns by state, with HAC errors and a test of the difference, for a label series passed in: a stated rule on real-time data, the regime model's real-time probabilities once they exist ([ADR 0012](0012-business-cycle-regime-model.md)), or NBER dates, which are labelled *ex post* |
   | Real-time against revised | The same regression run on real-time data and on latest data, over the same sample, with the difference in coefficient, t-statistic and out-of-sample R-squared: the size of the revision look-ahead the revised result carries |

6. **Multiple testing is part of every grid.** A result over several factors,
   indicators or horizons reports the family's size and both Benjamini-Hochberg and
   Romano-Wolf adjusted p-values. A finding is never presented on its unadjusted
   p-value alone.
7. **In-sample and out-of-sample are labelled.** An in-sample regression over a whole
   period is reported as in-sample. Out-of-sample figures use, at each date, only
   estimates from data usable at that date (an expanding window).

### What fu reads, and how

8. **Indicators are read through `duk`, only in `fu.data`** (invariant 2). fu uses
   `duk`'s library reads (as it does for every panel, fafnir ADR 0025), not the CLI and
   never a vendor mode: `duk -S fred|bls|bea` reads live from the vendor and stores
   nothing, so it has no vintage discipline and no warehouse lineage. A new
   `fu.data` read returns the panel and its lineage block; `FixtureSource` serves the
   same table from Parquet; `MIN_FAFNIR` rises to the release that ships it. If `duk`
   lacks a capability below, it is added to `duk`, in fafnir.
9. **Three read modes, always stated, never defaulted.**
   - **Real time**: at each date, each indicator as it was usable on that date. The
     mode for predictive regressions, rolling betas and premia.
   - **As of `T`**: every value as known at one date `T`.
   - **Latest**: the current revised values, labelled "latest (revised)". Used only in
     the real-time against revised comparison, and never as a default.
10. **The availability rule is fafnir's, applied once.** fu requires each value in a
    read to carry the first NYSE session on which it may be used, computed by fafnir
    with the next-session rule (as `known_from` is for statements), or to arrive
    already on fafnir's session or month-end grid with its age. fu never re-derives
    the rule from a publication date.
11. **Transforms are computed within one vintage, by fafnir.** A change, a percent
    change or a year-on-year change as known at `T` uses both ends as known at `T`
    (fafnir's transforms on read, EI-4). fu does not difference a real-time series
    itself: the difference of two real-time values mixes two vintages and is a
    plausible, wrong number.
12. **`lag_rule` values are excluded from real-time reads by default, but only while
    they look ahead.** fafnir answered how at Gate B, in its ADR 0032 (vintages and
    availability, accepted): a `lag_rule` row is excluded under fafnir's strict reads
    (`real_time=strict`, its default for as-of reads) only for as-of dates before its
    `realtime_start`, the value's real first vintage. From that date on it is an
    ordinary vintage, read like any other, so genuinely known back history is kept.
    fu reads strict by default. Including a value in its window before
    `realtime_start` (fafnir's `real_time=dated`) is an explicit option that marks
    every result built on it; fafnir's reads carry a per-value flag, `dated_by_rule`,
    true when a value is served before its `realtime_start`, and fu keys the option
    and the marking on that flag, never on `vintage_source` alone. Every result
    reports the share of its observations by `vintage_source` and the share
    `dated_by_rule`.
13. **Labels are never regressors.** `USREC` and `USRECM` are read only as evaluation
    labels. A statistic conditioned on them is labelled *ex post (NBER dates, known
    with hindsight)*.

### The leakage test

14. **The leakage test is extended to indicator inputs in the same commit as the
    read** (invariant 1). On a synthetic indicator panel in the golden fixture, every
    vintage usable after the cut is perturbed, in four forms: new observations; a new
    vintage of an observation dated before the cut (the analogue of a restated
    statement); a value published on the cut date itself, which the next-session rule
    keeps out until the session after; and `lag_rule` values in their window before
    `realtime_start`. Every macro diagnostic
    computed as of the cut must be unchanged, bit for bit, and the perturbation must be
    shown to move results after it.

### How it runs, and what it is not

15. **On demand in v1, through a new `fu macro` command group** (non-interactive,
    `--format json`, ADR 0010): `fu macro betas`, `fu macro predict` (with
    `--compare-revised`), `fu macro premia`, and `fu macro series` (the indicators' own
    properties: stationarity, persistence, breaks, concordance with NBER dates). Not
    `fu diagnose macro`: `fu diagnose ARTIFACT` takes a positional path that the daily
    pipeline calls (invariant 9), and a subcommand would make that path ambiguous. Each
    writes its results (Parquet and a JSON summary, Markdown with `--report`) to
    `--out`, with a provenance file recording the fu version and commit, every read's
    lineage block, the read mode, the parameters and any seed. These are research
    outputs, not run artifacts: fafnir does not load them in v1.
16. **Exit codes are fu's existing ones.** `3` when an input is unavailable or invalid
    (no vintage at a required date, a value `dated_by_rule` without the option, too few
    observations, a fafnir too old); `4` when an output invariant fails. No threshold is
    judged in v1, so `5` is not used; a later threshold set would be a versioned
    diagnostics configuration (ADR 0008, amendment 2026-12-03, item 3).
17. **No macro model and no time-series model family.** fu's factor models stay
    cross-sectional (ADR 0002); `model_family` is untouched. A macro style factor, if
    the evidence supports one, enters only through ADR 0009's path: the add-factor
    workflow, a new model version, published by the owner (roadmap EI-L1). The
    business-cycle regime model is a classifier, not a factor model, and has its own
    record ([ADR 0012](0012-business-cycle-regime-model.md)).

### Out of scope

18. Not in this decision: forecasting the economy or factor returns (EI-R15; a
    predictive regression here is a test of a relationship, never a forecast served
    to anyone); factor-timing strategies; macro scenarios and stress through factors
    (portable `risky`, later); the data quality of the series (fafnir's checks, with
    dorq in shadow); nightly diagnostics (later, once v1 shows which belong in a run);
    and extracting the generic layers into their own package (still ADR 0008
    decision 2: when a second consumer exists).

## Consequences

- fu gains the inference a macro question needs, in a layer any later consumer can
  lift out, at the cost of writing and testing about fourteen procedures. Bai-Perron,
  with its dynamic programme and critical-value tables, is the largest.
- Results are honest about time: each says its read mode, its share of `lag_rule` and
  `dated_by_rule` observations and whether it is in-sample. Before 2009 to 2014, a
  real-time read of many core series at a date falls before the values'
  `realtime_start`, so under the strict default it is a gap, and real-time results on
  fu's history from 1999 are shorter than the factor returns. Latest and as-of reads
  at later dates keep that back history.
- Results on real data wait for fafnir's EI-4 and EI-6 and for a long factor-return
  history (fu's M9 backfill). The generic layer waits for nothing.
- `fu macro` is a new interface. Its JSON and exit codes become part of the contract
  once released.

## Alternatives considered

- **statsmodels as a runtime dependency.** Covers less than half the catalogue, adds a
  large dependency to the extractable layer, and leaves the rest to write anyway.
  Allowed at Gate B as a test-only reference (decision 2).
- **The diagnostics in dorq.** dorq judges data quality; these judge models. Gate A Q4
  put them in fu.
- **The diagnostics in fafnir's SQL.** Inference does not belong in the warehouse, and
  fafnir's derived series are formulas without fitted parameters.
- **A macro factor model now** (a time-series or macro-mimicking family). Rejected at
  Gate A: a new model family, outside ADR 0002, with no evidence yet that it adds
  anything.
- **fu applying the availability rule or the transforms itself.** Faster to write;
  puts point-in-time logic in two places and invites differencing across vintages.
- **`fu diagnose macro`.** Breaks the positional form of `fu diagnose` that the daily
  pipeline calls.
- **Nightly macro diagnostics in v1.** Nothing yet says which are worth a nightly
  alert; on demand first.

## Gate B, 2026-12-06

The owner approved this record at Gate B ("Drop the probit; approve the rest of Gate
B"). What that settled for it:

- **statsmodels**: a test-only dependency, an independent reference for HAC, ADF, KPSS,
  Granger, Benjamini-Hochberg and CUSUM; the runtime stays numpy and scipy (decision 2).
- **`lag_rule` values**: answered by fafnir ADR 0032, accepted; excluded under strict
  reads only before their `realtime_start`, and flagged `dated_by_rule` per value
  (decision 12).
- **`fu macro`** in place of `fu diagnose macro` (decision 15), and the budgets in
  `ROADMAP.md`, as proposed; the budgets stay estimates until measured.
- **No recession probit** is built, here or anywhere in the operation. Nothing in this
  record estimates one; a predictive regression here remains a test of a relationship,
  never a forecast (decision 18, EI-R15).

## Amendment 2026-12-09: EI-7.4 as built (the indicator read)

The read of decisions 8 to 12, against fafnir 3.31.0 as built (rtrimble13/fu#15).
Where this record or the issue differs from fafnir's contract, fu follows fafnir and
the difference is recorded here; each is the owner's to revisit.

1. **The `lag_rule` boundary is one session stricter than decision 12's wording.**
   Decision 12 says such a value is excluded "only for as-of dates before its
   `realtime_start`". fafnir excludes it as of dates **on or before** it: the vintage
   that first publishes it is usable from the next session, like every vintage
   (fafnir ADR 0032, amendment 2026-12-07, accepted by the owner). fu reads it so, and
   a test holds the boundary.
2. **No "first usable session" column.** Decision 10 asks each value to carry the
   first session it may be used. fafnir carries `available_on`, the date the value was
   known, usable on sessions strictly after it, and on the session and month-end grids
   the row's own `session_date` and `age_days`. fu does not compute a first session
   (that would re-derive the rule); it refuses an answer with any value whose
   `available_on` is on or after the session, or the as-of date, it is used for.
3. **How the three modes map onto fafnir.** fafnir has two times, as of a date or
   latest; real time is its session and month-end grids, each row as known on its own
   session. fu's *real time* is one of those grids with a range (fafnir's `as_of` is
   the range's last day); *as of `T`* is the native grid as of `T`; *latest* is
   `latest=True` on any grid. A real-time read on the native grid, or an as-of read on
   another grid, is refused.
4. **The library is `duk.datasource.macro`**, not `duk.datasource.panels` (fafnir ADR
   0033, amendment). Decision 8's "`MIN_FAFNIR` rises" is built as a separate
   `MIN_FAFNIR_INDICATORS`, checked by this read only, as the roadmap and the issue
   require.
5. **Exit codes.** A read without a mode, or with arguments that do not fit together, is
   exit 2 (usage), being an error of the call rather than of the data; everything
   decision 16 lists (a fafnir too old, a value `dated_by_rule` without the option, an
   answer that fails its checks, a refusal by duk) is exit 3.
6. **Series are named.** The read takes codes, not a panel's name: a panel's members
   as of a date are fafnir's classification records, which the fixture does not hold
   yet. A series withheld under a `third_party` licence is refused, never dropped.
