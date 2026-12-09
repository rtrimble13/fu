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

## Amendment 2026-12-09: what building the generic layer fixed

Issues #12, #13 and #14 (EI-7.1 to 7.3), fu 0.10.0. Decisions 1 to 4 are built as
`fu.diagnostics.timeseries`. Each item below is a choice this record left open, or a
departure from it.

1. **One module, one error.** Every procedure is a function of arrays returning a frozen
   dataclass; arrays in a result are read-only. A broken assumption raises
   `TimeSeriesInputError`, a `ValueError`, so the macro layer can map it to exit code 3
   (decision 16). Refused: NaN or infinite values anywhere (nothing is dropped or
   filled), a constant regressor, a design that is rank deficient at numpy's default
   tolerance, an exact fit (residuals within 1e-12 of `y`'s norm), a sample too short
   for its lags, a lag rule or table entry that does not exist, a non-positive variance
   estimate. No argument that changes a number has a default.
2. **Variance inflation and the condition number stay where they are.** The module may
   not import `fu.diagnostics.regression` (decision 1: no fu imports), and copying them
   would break "reused, not copied". So the time-series layer only refuses an exactly
   rank-deficient design, and the macro layer (EI-7.5) calls the regression layer's
   functions for collinearity, as decision 1 intends.
3. **Newey-West.** Bartlett weights `1 - l/(L+1)`, the small-sample factor `n/(n-k)`,
   and Student t with `n - k` degrees of freedom: Stata's `newey`, matched to 1e-10.
   The lag is stated, or `"nw1994"`, `floor(4 (n/100)^(2/9))`, recorded with the
   result. No automatic plug-in bandwidth (Andrews 1991, Newey-West 1994's full
   procedure) is built.
4. **Hodrick.** The 1B covariance under the null of no predictability: the one-period
   residual is `r - mean(r)` over all `T` periods, the regression uses the `T - h + 1`
   overlapping sums, and t-ratios are referred to the standard normal (it is an
   asymptotic result, as in Hodrick 1992 and Ang and Bekaert 2007). Alignment is fixed
   for every predictive function: `y[t]` is realized after `x[t]` is known.
5. **ADF.** Deterministic terms none, constant, or constant and trend (no quadratic
   trend). Lags stated, or AIC or BIC over `0..max_lags` on one common sample, the
   first minimum on a tie, then refitted on all the data the chosen lag allows (the
   statsmodels and Greene procedure; matched to statsmodels). Lags are capped at
   `n/2 - (deterministic terms) - 1`. The p-value is MacKinnon's (1994) asymptotic
   response surface for `N = 1`; beyond the range it was fitted on it is reported as 0
   or 1 with `p_value_bound` saying it is a bound. The critical values are MacKinnon's
   (2010) finite-sample ones at the regression's observations. Only the `N = 1` rows
   are held.
6. **KPSS.** Bandwidth stated, or KPSS's own `l4` and `l12` rules with the integer part
   (statsmodels' `"legacy"` rounds up instead); Hobijn et al.'s automatic rule is not
   built. The p-value is interpolated linearly in KPSS's Table 1 and bounded at 0.10
   and 0.01, with `p_value_bound` set outside the table.
7. **Persistence.** AR(1) with a constant; Kendall's correction `rho + (1 + 3 rho)/T`
   is reported beside the raw coefficient, never in its place. The half-life is
   `ln 0.5 / ln rho`; none for `rho <= 0` (no monotone decay) and infinite for
   `rho >= 1`. Stambaugh's correction is the first-order plug-in with the sample
   `rho` (not iterated, and not Amihud and Hurvich's 2004 reduced-bias estimator), on
   the `n - 1` periods where both regressions are observed. It is a point estimate:
   its inference is the predictive regression's.
8. **Granger.** The SSR F-test with a constant and the same lags of `y` and `x`
   (R's `lmtest::grangertest`, matched).
9. **Out-of-sample evaluation.** Campbell-Thompson's benchmark at `t` is the mean of
   `y[0..t-1]`, so evaluation starts at `t >= 2`; their sign restrictions on the
   forecast are the caller's, applied before the call, and are not applied here. The
   result carries Clark-West against that benchmark. Clark-West uses `ols_newey_west`
   on a constant (so the `n/(n-1)` factor), one-sided against the standard normal.
   Diebold-Mariano uses the unweighted autocovariances to `h - 1` with divisor `T`,
   Harvey-Leybourne-Newbold's factor and t(`T - 1`), squared or absolute loss; a
   non-positive variance raises (it can be negative for `h > 1`) rather than falling
   back to another estimator.
10. **Concordance.** Harding and Pagan's (2006) test is the Newey-West t-ratio of the
    slope of the standardized states (population standard deviations), from
    `ols_newey_west`, so its reference is t(`n - 2`).
11. **Romano-Wolf.** The function takes the data (rows are periods, resampled jointly)
    and a statistic returning estimates and standard errors, so the macro layer can
    pass regression slopes; `column_means` is provided. Each resample's statistic is
    centred at the original estimate and studentized by its own standard error.
    Adjusted p-values are Romano and Wolf's (2016) efficient step-down, and every
    bootstrap p-value is `(1 + count)/(1 + B)`, never zero. `n_boot` is at least 99.
    The stationary bootstrap wraps circularly (Politis and Romano 1994) and draws
    starts, then block ends, from `numpy.random.default_rng(seed)`. The seed and the
    mean block length are required, with no automatic rule (Politis and White 2004 is
    not built): the caller chooses and records them (decision 3).
12. **Bai-Perron.** Pure structural change only (every coefficient of `z` may break; no
    regressors held fixed across regimes). Minimum segment `floor(eps n)`, as Perron's
    code; `eps` must be one of the tabulated 0.05, 0.10, 0.15, 0.20, 0.25, `q <= 10`,
    levels 10%, 5%, 2.5%, 1%. The F statistics assume serially uncorrelated,
    homoskedastic errors with one variance across regimes (Perron's `robust=0`,
    `hetvar=0`); the HAC and heteroskedasticity-robust versions are not built, so a
    persistent series needs its own lags in `z`. supF(k) is divided by `k`, not `k q`:
    that is the scale of Bai and Perron's tables and of Perron's `pftest`, and the
    tables rise with `q` accordingly. UDmax and WDmax are over `k = 1..M` with the
    tables' `M` (5, 5, 5, 3, 2 by trimming) and are reported only when `max_breaks >= M`.
    The sequential supF(l+1 | l) takes the global `l`-break dates and, in each segment
    at least `2h` long, the one-break F with that segment's own variance, as Perron's
    `spflp1`; the number of breaks is the first `l` where it does not reject (from
    supF(1)), and the dates are the global minimizer for that number. A break index is
    the 0-based first observation of the new regime, which equals Bai and Perron's
    1-based date of the last observation before it. Segment sums of squares are
    accumulated forward from each start (with `y` and `z` centred when `z` has a
    constant), not as differences of running sums, and checked against an exhaustive
    search in the tests. The critical values are transcribed from the tables Perron
    distributes with the R package mbreaks 1.0.1 (its `R/SysData` CSV files, identical
    to its `sysdata.rda`), checked against values printed in Bai and Perron (1998,
    2003) and for monotonicity in level, `q` and `l`.
13. **CUSUM.** The recursive residuals are scaled by their sample standard deviation
    (Harvey 1975, as statsmodels and gretl), not by Brown, Durbin and Evans's
    `sqrt(SSR/(T - k))`; the two agree under the null and the first keeps more power
    after a break. Levels are 10%, 5% and 1%, the ones `a` is published for. The
    p-value is twice the exact one-sided probability that Brownian motion crosses
    `s (1 + 2t)`, a bound that is tight at conventional levels.
14. **Tests.** statsmodels (`>=0.14`) is in the `dev` extra only, and a test holds
    `src/` free of it. References used: Stata `newey` and `dfuller`, R `tseries` (KPSS)
    and `lmtest` (Granger), gretl (CUSUM), all recorded in statsmodels' own test suite
    on its bundled macro data; MacKinnon's, KPSS's, Bai and Perron's and Brown, Durbin
    and Evans's published tables; Benjamini and Hochberg's worked example; and Bai and
    Perron's published break dates for the U.S. real interest rate (1961Q1-1986Q3,
    Garcia and Perron 1996), whose 103 published values are held in the test as a
    reference, not as a fixture of warehouse data. Stata held the ADF series in single
    precision: the comparison is on the data rounded as Stata held them, and a
    residual gap on one series (the eighth figure of the statistic, the sixth of the
    p-value) is recorded in the test, not hidden by a tolerance.

Not built: a HAC-robust Bai-Perron (rtrimble13/fu#25, below), partial structural
change, an automatic HAC bandwidth or bootstrap block length, the ADF quadratic trend
and MacKinnon's tables for `N > 1`.

**The owner's decisions, 2026-12-09.** The owner accepted every choice in this
amendment and in the EI-7.4 amendment above, with two conditions:

- **Bai-Perron is non-robust in v1, and says so.** Every `BaiPerronResult` carries
  `robust=False` beside its stated assumptions, and a HAC-robust version is an issue
  (rtrimble13/fu#25) to be built before any break date found in a macro series is acted
  on.
- **Published reference datasets may sit in tests.** The real-rate series (Garcia and
  Perron 1996, as distributed with the R package mbreaks; its checksum matches the
  package's own list) and statsmodels' bundled macro data reproduce published results.
  They are public research data, neither vendor nor warehouse data, and are the one
  exception to "fixtures are synthetic" (docs/test-strategy.md §9).

## Amendment 2026-12-09: EI-7.5 and 7.6 as built

Issues rtrimble13/fu#16 and #17, fu 0.11.0. Decisions 5 to 17 are built as
`fu.diagnostics.macro` (the arithmetic), `fu.macro` (the reads and the outputs) and the
`fu macro` commands ([ADR 0010, amendment](0010-agent-operability.md#amendment-2026-12-09-the-fu-macro-commands)).
Each item is a choice this record left open, a departure from it, or an open item; the
lead's decisions for these issues are items 1 to 12.

1. **Breaks are the non-robust Bai-Perron, labelled.** `fu macro series` calls
   `bai_perron` as built in 0.10.0, reports `robust: false` with every result and says
   in plain words that its dates are not to be acted on until rtrimble13/fu#25, which
   will swap the call, is built. The series is standardized before the call: dates and
   F statistics are invariant to an affine change of `y`, and the generic layer's rank
   check, which compares the lagged level with the constant column, refused a level far
   from zero in its own units as rank deficient when it was not (found by the leakage
   test, on a perturbed series). *Open:* that check itself is scale dependent; #25 is
   the place to revisit it.
2. **Factor returns come from one of two places, never both.** `--artifact RUN ...`
   reads each run's `factor_return.parquet`; the runs must name one model name, version
   and configuration hash, and their ranges must not overlap (which run's return stands
   is fafnir's current-run rule, so the refusal points to `--model`). `--model
   NAME@VERSION` reads through `duk.datasource.factors.factor_returns`, a new `fu.data`
   read with its column contract and checks (the provenance block names the model and
   range asked for; rows in range, one per session and factor, finite, each with its run
   id) and a `FixtureSource` table (`factor_returns.parquet` with a provenance block
   naming its model). It is gated by `MIN_FAFNIR_FACTOR_RETURNS = 3.22.2`, checked by
   this read only: the read shipped in fafnir 3.21.0, but importing duk's panels failed
   with a circular import until 3.22.2 (fafnir's history: fafnir #320 and #326). The
   leakage test is extended to factor returns (item 20).
3. **The month-end grid.** Months are calendar months wholly inside `--from` to `--to`.
   A factor's month is its daily returns compounded, only where it has a return on every
   session of the month in the model's calendar (the rates read, the sessions a run
   estimates on); a month short of a session is missing, never compounded from part of
   it, and a return dated on a day that is not a session is refused. Indicators are read
   real time on `grid="month_end"`, and a row whose session is not the calendar's last
   session of its month is refused (the indicator would not be the one known when the
   month's return is complete). fu never differences: every indicator is named
   `CODE:TRANSFORM`, with no default transform, and fafnir computes it within one
   vintage. Betas pair the return over month `m` with the indicator at the end of `m`
   (contemporaneous, and every result says so); predictive regressions pair the
   indicator at the end of `m` with the return over `m+1 .. m+h`.
4. **Shrinkage.** Vasicek's form throughout: with `tau^2 = max(0, mean (b - target)^2 -
   mean se^2)`, the dispersion net of the mean sampling variance floored at zero, each
   weight is `tau^2 / (tau^2 + se^2)` and `shrunk = target + weight (b - target)`. Factor
   level: toward zero, across factors, per indicator, in every window and over the whole
   sample. Security level: toward the cap-weighted mean of the ESTU's raw betas. Raw,
   shrunk, the weight, the target and the dispersion are reported; a floored dispersion
   is marked. *Correction to decision 5:* "shrunk toward the cap-weighted ESTU mean (as
   the Beta descriptor is)": fu's Beta descriptor is not shrunk (`fu.descriptors.beta`
   is the exponentially weighted regression on the market, unshrunk). The security
   betas are shrunk; the comparison is withdrawn.
5. **Security betas** (`--securities`). The ESTU and market cap are the artifacts'
   exposure files at each month's last session; a security's monthly return is the
   files' `total_return` compounded over every session of the month (complete months
   only). The files are read one month at a time and the betas streamed to
   `security_betas.parquet`, so memory follows the window. A name has a beta only with a
   return in every month of the window. Refused without `--artifact` (exit 2): the
   factor-return read carries no exposure files. Coverage counts names and cap;
   dispersion compares the spread of the raw betas about the target with their average
   sampling error. *Open:* the returns are total returns, not in excess of the
   risk-free rate (the factor returns are the model's, whose regression is on excess
   returns, so a constant absorbs the difference only while the rate is flat); imputed
   delisting returns are included and counted (`imputed_return_months`), not removed;
   and a full window is required, with no minimum-history rule short of it.
6. **Collinearity** is the variance inflation of each indicator against the others and
   the condition number of the indicators standardized (so it measures collinearity, not
   units), per window and over the whole sample; and, for candidate security betas,
   the variance inflation of the shrunk candidate against the model's styles and the
   condition number of the standardized candidate with the styles, both weighted by
   `sqrt(cap)` as the model's regression is. All through `fu.diagnostics.regression`.
7. **Multiple testing** (decision 6). One family per grid: betas, factors times
   indicators; predictive regressions, factors times indicators times horizons; premia,
   factors. Each reports its size, Benjamini-Hochberg adjusted p-values and Romano-Wolf
   step-down adjusted p-values from a stationary bootstrap of the months, every resample
   studentized by Newey-West at the regression's lags (computed for many series at once
   by `nw_slopes`, which a test holds to `ols_newey_west`). `--seed`, `--block-length`
   and `--n-boot` are required wherever Romano-Wolf runs (the issue's optional `--seed`
   became required) and are recorded in `provenance.json`. Rolling and security-level
   betas carry no p-value: they are estimates, and the tested family is the whole
   sample's. *Open:* with `--se hodrick` the bootstrap still studentizes by Newey-West,
   because Hodrick's errors need the one-month return series that a resample of
   forecast months does not keep.
8. **Out of sample** (decision 7). An expanding window and a required `--min-window`
   (at least 3): the forecast at `t` is the OLS fit on the pairs realized by `t`
   (`s + h <= t`) and the benchmark is their mean. At `h = 1` this is Campbell and
   Thompson's R-squared from the generic layer; at `h > 1` the generic function's
   benchmark (the mean of `y[0..t-1]`) would include pairs not yet realized, so fu
   computes the R-squared with the realized-pairs benchmark and calls `clark_west` at lag
   `h - 1`. No sign restriction. A leakage-style test changes everything after `t` and
   requires every forecast made at or before `t` to be unchanged; a forecaster with one
   pair too many fails it.
9. **Predictive regressions** use log returns (Hodrick's errors sum one-month returns,
   so the `h`-month return is the sum of monthly log returns), one common sample of
   forecast months for every horizon, Newey-West at lag `max(L, h - 1)` (`--lags` and
   `--se` required), and Stambaugh's correction at `h = 1` only, being a one-period
   result; each indicator's ADF, KPSS and AR(1) are reported beside the grid.
10. **Real time against revised** (`--compare-revised`). The latest (revised) values
    are read on the same month-end grid; both grids are rerun, with the same parameters
    and seed, on the contiguous months where the returns and both reads are observed, and
    the differences, latest minus real time, in slope, t-statistic and out-of-sample
    R-squared are reported, with the latest grid's own tables. A test plants a factor
    predicted only by a revised value and finds the look-ahead; a series never revised
    differs by exactly zero.
11. **Premia.** `--nber` takes the label's code, `USREC` or `USRECM` (a departure from
    a bare flag: which label is stated, not defaulted); it is read latest on the
    month-end grid, a value other than 0 or 1 is refused, and every result is labelled
    *ex post (NBER dates, known with hindsight)*; `--include-lag-rule` is refused with
    it. `--label-rule F` is a TOML file with `name`, `code`, `transform`, `comparison`
    (`<`, `<=`, `>`, `>=`) and `threshold`, every key required and no other allowed, read
    real time; state 1 where the comparison holds. `--regime-artifact` raises through
    `fu._planned.planned` naming EI-14 (exit 1, `not_implemented`), and is the one
    planned stub left in the package (a test lists it). Means by state come from the
    return on a constant and the state with Newey-West errors; the slope is the
    difference, tested; each state needs two months. The state is contemporaneous and
    labelled so.
12. **Labels are never regressors** (decision 13). `USREC` and `USRECM` are refused in
    every command's `--indicators` and as a label rule's code (exit 2).
13. **A strict read that withholds a value is refused, not shortened.** Where a strict
    read leaves a `strict_gap` in the range (a `lag_rule` value inside its window before
    `realtime_start`), the command exits 3 naming `--include-lag-rule` (decision 16's
    "a value `dated_by_rule` without the option"), rather than starting the sample after
    the gap. A missing month inside a sample is likewise refused, never filled or
    skipped; missing months at either end bound the sample, which every result reports.
    *Open:* either rule could later give way to a stated `--sample-start`.
14. **Every result states** (decisions 7 and 12) its read mode as fafnir labels it, the
    `lag_rule` marking, in-sample or out-of-sample, and the share of its indicator
    observations by `vintage_source` and `dated_by_rule`, as columns of every table and
    in the summary.
15. **`fu macro series`.** Real time and latest are read on the month-end grid; as of a
    date on the native grid, the only one fafnir serves as of a date. ADF with a
    constant, lags by AIC up to Schwert's `12 (n/100)^(1/4)` (capped by the generic
    limit), KPSS with a constant and `l4`, AR(1) and its half-life, Bai-Perron on a
    constant and the series' own lag (trimming 0.15, at most five breaks, 5%), and with
    `--nber` (month-end grids only) Harding and Pagan's concordance of the state
    `value < 0` with the label, Newey-West at `nw1994`, labelled ex post. *Open:* the
    state `value < 0` is a convention; a series whose state never changes is refused with
    advice to read a transform that changes sign.
16. **Outputs** (decision 15). Parquet tables written as run artifacts' are (the same
    bytes for the same table), `summary.json`, `provenance.json` (fu's version and
    commit and whether the checkout had uncommitted changes, every read's lineage block,
    the read mode, every parameter, the bootstrap's seed, block length and resamples),
    Markdown with `--report`. They are written beside `--out` and renamed into place, so
    a refusal leaves nothing behind; `--out` must not exist or be empty; `--dry-run`
    computes and writes nothing (ADR 0010, amendment 3). *Open:* a checkout with
    uncommitted changes is recorded, not refused, as these are research outputs.
17. **Exit codes** (decision 16): 0, 2, 3, and 4 only for a result key that would
    overwrite the envelope; 5 is never used. The planned `--regime-artifact` is 1.
18. **Determinism.** The tables and the summary are a function of the inputs and the
    parameters, seed included: a test runs `betas --securities` and `predict` twice and
    compares every file's bytes, and another seed moves only the Romano-Wolf p-values.
    `provenance.json` carries each read's lineage block as fafnir sent it, whose
    `read_at` is the time of the read.
19. **No new runtime dependency.** `fu.diagnostics.macro` imports numpy, pandas, the two
    generic layers and fu's errors; `fu.macro` adds pyarrow and `tomllib` (standard
    library) for the label rule. statsmodels stays test-only.
20. **The leakage test** (decision 14) covers the macro outputs: the four indicator
    perturbations, and factor returns changed after the cut, on a long synthetic fixture
    with the golden panel's codes (`tests/macro_support.py`). Every output computed to
    the cut is unchanged bit for bit, but for a run with `--include-lag-rule`, which may
    move only where its rows' `dated_by_rule_share` is above zero; rolling betas and
    forecasts dated on or before the cut are unchanged inside a run past it; something
    after the cut moves. Latest reads (`--compare-revised`'s revised side) and the NBER
    labels are left out of it: they are hindsight by design, and labelled so.

Still open after this amendment: the HAC-robust Bai-Perron (rtrimble13/fu#25), which
comes before any break date is acted on; and EI-7.7 (rtrimble13/fu#18), the first macro
diagnostics on the warehouse and the owner's review. Nothing here has run on warehouse
data: the commands are tested on synthetic fixtures and a stand-in for duk.

## Amendment 2026-12-09: the robust Bai-Perron (#25)

Issue rtrimble13/fu#25, fu 0.12.0. It builds what the generic-layer amendment's item 12
left out and the owner made a condition of acting on any break date, settles the rank
check that the EI-7.5 and 7.6 amendment's item 1 left open, and swaps the call in
`fu macro series`. Where Bai and Perron's papers leave a detail open, Perron's own code
decides it: the R package mbreaks 1.0.1 (`R/Test.R`, `R/Variance.R`, `R/Utilities.R`,
`R/Procedures.R`, `R/mdl.R`), read as a reference and not run; nothing of it is copied.

1. **A second function, not an argument.** `bai_perron_robust(y, z, *, max_breaks, trim,
   alpha, prewhiten, regime_variances, kernel, bandwidth)` sits beside `bai_perron`,
   whose signature, arithmetic and results are unchanged bit for bit (one shared core;
   checked on 35 inputs, the real rate among them, and by every earlier test). Every
   option is a required keyword: none has a default (decision 1). The result is the same
   `BaiPerronResult`, with `robust=True` and the options recorded in `prewhiten`,
   `regime_variances`, `kernel` and `bandwidth_rule`; each `BreakTest` records the
   bandwidths behind its statistic (empty when not robust).
2. **The dates come from the SSR; only the tests change.** The partitions, the dates and
   the sequential procedure are `bai_perron`'s global SSR minimizers, and each robust F
   is evaluated at them, as Perron's `dotest` and `doseqtests` do (the F is not
   maximized over dates). supF(l+1 | l) takes, in each segment of the `l`-break
   partition at least `2h` long, the segment's one-break SSR minimizer and forms the
   robust F on that segment alone, as `spflp1` does; where no segment can hold a break
   the statistic is None (Perron prints 0).
3. **The statistic.** With `delta` the regimes' OLS coefficients, `R` their successive
   differences and `V = (Zbar'Zbar)^-1 H (Zbar'Zbar)^-1`, `H` block diagonal in
   `T_j Omega_j`: `F = (T - (k + 1) q) / (T k) (R delta)' (R V R')^-1 (R delta)`
   (`pftest`, `pvdel` with `p = 0`). The division by `k` is the non-robust supF(k)'s
   (item 12 of the generic-layer amendment), so the same tables apply.
4. **Kernel and bandwidth.** The quadratic-spectral kernel over every lag (`kern`,
   `jhatpr`; Andrews 1991), with the long-run covariance divided by `T - q` (`jhatpr`'s
   small-sample factor). The bandwidth is Andrews' (1991) AR(1) plug-in for that kernel,
   `1.3221 (alpha(2) T)^(1/5)`, as `bandw` computes it: each column of the scores an
   AR(1) without a constant, innovation variance `SSR / (T - 1)`, every column weighted
   equally (the constant's score included). `kernel` and `bandwidth` take one value
   each, `"quadratic-spectral"` and `"andrews-ar1"`; they are arguments so a later rule
   is a stated choice, not a silent change. Two numerical details are fu's: the kernel's
   Taylor series below `6 pi x / 5 = 1e-3`, where the closed form cancels, and a weight
   of zero for every lag when the bandwidth is exactly zero (the kernel's limit). An
   AR(1) coefficient within 1e-8 of 1 is refused.
5. **Prewhitening** (Andrews and Monahan 1992, `correct`): a VAR(1) without a constant,
   fitted equation by equation (by least squares here, by normal equations in Perron's
   code; they agree to rounding), the kernel estimate of its residuals with their own
   bandwidth, recoloured by `(I - B)^-1`. Andrews and Monahan's bound on `B`'s
   eigenvalues (0.97) is not applied, as in Perron's code; an eigenvalue within 1e-8 of
   1 is refused. Prewhitening needs a minimum segment of `q + 2` observations.
6. **Heterogeneity.** `regime_variances=True` estimates the long-run covariance regime
   by regime (`hetvar = 1`); `False` estimates one over the whole sample from the
   alternative's residuals, weighted by the regimes' shares (`hetvar = 0`, `pvdel`'s
   `kron(lambda, hac)`). mbreaks' vignette says `hetvar = 0` "is not allowed" with
   `robust = 1`, but its code computes it and it is well defined, so it is built and
   stated; the macro layer uses `True`. The moment matrices are always the regime's own
   (`hetdat = 1`): Perron's code returns zeros with a warning for `hetdat = 0` with
   `robust = 1`, so it is not an option. `hetq` and `hetomega` concern confidence
   intervals for the dates, which are not built. A regime fitted exactly (its residuals
   all zero) is refused, naming its observations: its long-run variance is undefined.
7. **What `z` may hold.** No lagged dependent variable: with serially correlated errors
   its coefficient is inconsistent, and Perron's documentation of `robust` says not to.
   The statistics are invariant to an affine change of `y` when `z` holds a constant,
   not to a linear change of `z`'s columns (the bandwidth weights each score column
   equally). Because the HAC sandwich is computed on `z` as given, the robust path also
   checks `z` as given (item 10).
8. **Size, as measured.** On a stationary AR(1) with `rho = 0.5` and no break, supF(1) at
   5% with Perron's defaults rejected 7.4% of 1000 seeded series at `T = 360`, 7.0% of
   600 at `T = 480` and 13.7% of 1000 at `T = 120` (9.9% with independent errors at
   `T = 120`); the non-robust test rejected 50% and more. The test held in the suite
   (300 series at `T = 360`, issue criterion 3) is within its binomial bound (25 against
   28; other seeds gave 16 and 18), and the non-robust test over-rejects on the same
   series (171). The robust test is oversized in short samples, far less than the test it
   replaces; no small-sample correction is applied. *Open:* whether to add one, or a
   stricter level, for the macro layer's shorter series.
9. **References, and criterion 2 open.** The robust path reproduces Perron's code: mbreaks'
   vignette prints, for the real rate with `mdl()`'s defaults (prewhitened, `hetvar = 1`,
   trimming 0.15, five breaks), supF(1..5) = 57.906, 43.014, 33.323, 24.771, 18.326 and
   supF(l+1 | l) = 57.906, 33.927, 14.725, 0.033, and fu matches every figure to its
   three decimals (a test holds them, labelled as the package's output). statsmodels,
   test-only, is the reference for what it covers: the kernel-weighted sum of
   autocovariances (`S_hac_simple`, given Andrews' weights), the AR(1) and VAR(1) fits;
   it has no quadratic-spectral kernel, no Andrews bandwidth and no recolouring. The
   Wald statistic is also written out in the tests for `q = 2` under every option.
   **Issue criterion 2 is open:** Bai and Perron's (2003a) published robust statistics
   for the real rate could not be read in the session that built this, so the
   comparison with the paper's table is pending; no value from it is in the code or the
   tests. On the real rate fu gives, at 5%: UDmax 57.906 and WDmax 57.906 (critical
   values 8.88 and 9.91), three breaks by the sequential tests, at indices 24, 47 and
   79 (the last quarters of their regimes 1966Q4, 1972Q3 and 1980Q3), the same dates as
   the non-robust global minimizer with three breaks.
10. **The rank check.** The EI-7.5 and 7.6 amendment's item 1 found that a level far from
    zero in its own units was refused as rank deficient. It was real: numpy's
    `matrix_rank` on `z` as given, with a tolerance relative to the largest singular
    value, refuses `[1, 1e8 + x]`. Bai-Perron's segment sums of squares are computed on
    columns centred beside the constant, so its check is now made there, each column
    scaled to unit length, and the segment-wise check is on the moment matrices scaled to
    unit diagonal: neither depends on a column's units or level. The generic check used
    by Newey-West, Hodrick, ADF, Granger and CUSUM is unchanged, on purpose: those
    compute on the design as given, and a scale-free check let `ols_newey_west` on a
    regressor 1e9 from zero through to a NaN standard error. Only refusals changed.
11. **The macro layer.** `fu macro series` reports the robust Bai-Perron of a **mean
    shift** in each series (`z` a constant), with Perron's defaults for the robust
    tests, the ones Bai and Perron use for the real rate (`mdl()`: `robust = 1`,
    `prewhit = 1`, `hetvar = 1`, `hetdat = 1`): prewhitened, regime variances, the
    quadratic-spectral kernel and Andrews' bandwidth; trimming 0.15, at most five
    breaks, the sequential tests at 5%, as before. The model is no longer the series on
    its own lag, because item 7 rules that out; the persistence is the HAC covariance's
    to absorb. The options are recorded in the specification, in every result, and in
    the series table (`breaks_options`); the label states them and no longer says the
    dates are not to be acted on. The 0.11.0 result, the non-robust tests on a constant
    and the own lag, is kept beside it as a **secondary** result, labelled "secondary,
    not robust" in the summary, the series table (`n_breaks_secondary`) and the breaks
    table (`result` is `primary` or `secondary`), for comparison and never in its place:
    the two specifications ask different questions, and the gap between them shows how
    much of the non-robust result was serial correlation. The series is no longer
    standardized before either call: item 10 made that unnecessary, and the dates and
    statistics do not depend on the units.
12. **Nothing else moves.** No runtime dependency (statsmodels' `VAR` and
    `sandwich_covariance` are used by tests only), no exit code, no model hash, no
    golden output. Determinism holds: the robust path draws nothing at random.

Still open after this amendment: issue criterion 2, the comparison with Bai and Perron's
(2003a) published robust statistics for the real rate (item 9); whether the macro layer
needs a small-sample correction (item 8); and EI-7.7 (rtrimble13/fu#18). Nothing here
has run on warehouse data.

## Amendment 2026-12-09: Bai and Perron's published table (#25, criterion 2)

Item 9 of the amendment above left open the comparison with Bai and Perron's published
robust statistics for the real rate. With `papyrus.bib.umontreal.ca` and its successor
host allowed (the owner's decision, 2026-12-09), the working-paper version of the paper
was read: Bai and Perron, "Computation and Analysis of Multiple Structural-Change
Models", Cahier 9807, Département de sciences économiques, Université de Montréal,
September 1998 (<https://hdl.handle.net/1866/457>), Table 8. The journal version (Journal
of Applied Econometrics 18(1), 2003) is on a host the session cannot reach, so its table
was not read.

1. **The specification is fu's.** Table 8 states `z = {1}`, `q = 1`, `p = 0`, `h = 15`,
   `M = 5`, the quadratic-spectral kernel with Andrews' AR(1) bandwidth, residuals
   prewhitened by a VAR(1), and the sequential tests at 5%: the options `fu macro
   series` uses (item 11 above).
2. **Reproduced exactly:** the three break dates (1966:4, 1972:3, 1980:3, as `T_j`, the
   last quarter of a regime); the number of breaks the sequential tests choose (3);
   every test's verdict at 5% (supF(1..5), UDmax, WDmax, supF(2|1) and supF(3|2)
   significant, supF(4|3) not); and the four regime means to the printed two decimals
   (1.82, 0.87, -1.80, 5.64).
3. **Not reproduced exactly: the statistics.** The table prints supF(1..5) = 59.42,
   44.17, 33.96, 24.94, 18.46, UDmax = WDmax = 59.42 and supF(2|1), (3|2), (4|3) = 34.31,
   14.32, 0.03. fu, which equals Perron's current code (mbreaks 1.0.1) to three
   decimals, gives 57.906, 43.014, 33.323, 24.771, 18.326, 57.906 and 33.927, 14.725,
   0.033: between 0.7% and 2.8% from the printed values, in both directions. The cause
   is not established; the table came from the GAUSS program of 1998, and the gap is
   not a constant factor. The test holds every printed value and bounds each statistic
   by the largest measured gap, so a change that moves one further from the paper
   fails; the gap is recorded there and here, not hidden.
4. **Criterion 2** of rtrimble13/fu#25 is met as far as this table allows: the dates and
   the number of breaks the paper publishes are reproduced, and the statistics are not
   to their printed digits. Whether that closes the issue, or the journal version's
   table is still wanted, is the owner's decision.

