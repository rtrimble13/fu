# fu roadmap

fu is one of several repositories in a single project: adding a factor database to the
fafnir market-data warehouse. The project's milestones are numbered once, in the master
roadmap, and this file uses those numbers:
[`doc/plans/operation-fafnir-master-roadmap.md` in rtrimble13/fafnir](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md).

Status on 2026-12-04: **M1 built and released (0.1.0); M4 (0.2.0) and M5 (0.3.0) built
and released, with exit checks waiting for the warehouse; M4b built and released (0.4.0);
M8 built and released (0.5.0); manifest contract version 2 and portfolio exposures
(0.6.0); the estimation audit's fixes (0.7.0); M10's fu part, the factor lifecycle
commands, skills and runbooks (0.8.0).** The decisions are in
[`docs/adr/`](docs/adr/README.md).

Requirement IDs (R1 to R16) are defined in the master roadmap. In short: R1 the
Barra-style model; R2 to R4 stored exposures, factor returns and index levels; R5 fu
itself; R6 lineage; R7 the duk factor API; R8 diagnostics; R9 adding and removing
factors; R10 documentation; R11 automation; R12 tests; R13 roadmaps and ADRs; R14 fu's
scaffolding; R15 skills.

A second operation, Economic Indicators, has its own milestones (EI-7, EI-14, EI-L1),
**proposed and awaiting the owner's Gate B approval**: see
[Operation Fafnir: Economic Indicators](#operation-fafnir-economic-indicators-proposed)
at the end of this file. It changes none of the milestones below.

## Milestones in this repository

| ID | Milestone | Depends on | Status |
|---|---|---|---|
| M1 | Scaffold | — | built, released 0.1.0 |
| M4 | Exposure engine | M1; fafnir M3 | built, released 0.2.0; host checks open |
| M4b | Point-in-time domestic test in the ESTU | M4; fafnir `panel_filings` | built, released 0.4.0; fafnir read pending (3.20.0) |
| M5 | Estimation engine, risk model, run artifacts | M4 | built (0.3.0); host checks open |
| M8 | Diagnostics and analysis library | M5; fafnir M6 | built, released 0.5.0; portfolio exposures added in 0.6.0 |
| Audit | Audit of the estimation code before M9 (M9 step 3, brought forward) | M8 | all findings closed in 0.7.0 |
| M9 | Backfill (fu's part) | fafnir M0b reviewed, M6; M8 | not started |
| M10 | Daily automation and the factor-lifecycle skills (fu's part) | M9 | built, 0.8.0; the end-to-end run on a real factor is open |
| M12 | Documentation and handover (fu's part) | all | not started |

The fafnir milestones fu waits on: **M0a** Treasury rates, **M0b** point-in-time
classification from SEC EDGAR, **M2** the factor schema and store, **M3** bulk
point-in-time reads in duk, **M6** the loader, **M7** the duk factor API.

### M1 — Scaffold

**Status: built in 0.1.0**, apart from the one exit criterion that only a merge can
prove (see below).

R-IDs: R5, R10, R11, R13, R14. Decisions: [ADR 0001](docs/adr/0001-standalone-python-package.md),
[ADR 0010](docs/adr/0010-agent-operability.md).

Deliverables:

- `pyproject.toml`, `src/fu/` package skeleton with the module layout (`fu.data`,
  `fu.universe`, `fu.descriptors`, `fu.exposures`, `fu.estimation`, `fu.risk`,
  `fu.indices`, `fu.artifacts`, `fu.diagnostics.regression`, `fu.diagnostics.factor`,
  `fu.analysis`, `fu.cli`) and a `fu --version` command.
- `scripts/bootstrap.sh`, a `Makefile` (`install`, `lint`, `types`, `test`, `check`,
  `bump`, `version`).
- CI on Linux: lint, type check, tests, the version gate.
- Release automation: one version literal, `make bump`, tag and GitHub release on merge.
- `CLAUDE.md`, `CHANGELOG.md`, a documentation skeleton, the ADR index.

Exit criteria: a pull request that changes shipped code without a version bump fails CI;
merging a bumped pull request publishes a release; `make check` passes from a clean
clone using only `scripts/bootstrap.sh`.

As built:

- Also delivered: `scripts/install.sh`; the run-manifest contract (`fu.artifacts`, the
  vendored JSON Schema, `fu manifest validate` and a fixture manifest), brought forward
  from M5 because fafnir's M2 exit criterion needs fu to validate a fixture manifest;
  the full command surface of ADR 0010, each unbuilt command reporting its milestone
  with exit status 1.
- `jsonschema` is a runtime dependency, for manifest validation.
- Reconciled with fafnir's M2: the manifest and registry schemas are vendored from
  fafnir's `doc/schemas/`, the model hash (`fu.artifacts.config_hash`) reproduces
  fafnir's, and a manifest names its model by name, version and hash (ADR 0006,
  amendment of 2026-12-02).
- Verified locally: `make check` from a clean clone after `scripts/bootstrap.sh`, and
  the version gate failing a shipped change without a bump.
- **Not yet proven:** that merging publishes a release. The release workflow first runs
  on the merge of this milestone's pull request; check that `v0.1.0` appears.
- Deferred: `docs/runbooks/` (written in M10) and the usage guides (M12), listed in
  `docs/README.md`.

### M4 — Exposure engine

R-IDs: R1, R2, R5, R6, R9, R12. Decisions: ADRs
[0003](docs/adr/0003-universe-and-point-in-time-rules.md),
[0004](docs/adr/0004-industries-from-point-in-time-sic.md),
[0005](docs/adr/0005-v1-factor-set-and-history-start.md),
[0006](docs/adr/0006-data-through-duk-results-as-run-artifacts.md).

Deliverables:

- `fu.data`: the only module that calls duk; returns panels plus lineage blocks. A
  fixture implementation for tests.
- `fu.universe`: coverage universe, the monthly-reviewed ESTU, delisting-return
  imputation.
- The descriptor framework: a descriptor is a registered function declaring its inputs
  and lookback, so adding one needs no change elsewhere.
- The v1 descriptors, the industry mapping tables, and the pipeline: winsorize,
  standardize, combine, orthogonalize, impute.
- The frozen golden fixture (about 50 securities by 60 days) and the first tests: moment
  invariants and the point-in-time leakage test.
- Each factor's first fully observed date, measured and recorded.

Exit criteria: exposures for the fixture match the golden values; ESTU moments hold
(cap-weighted mean 0, standard deviation 1) to tolerance; the leakage test passes;
fundamental descriptors agree with the warehouse's screening panel at sampled month-ends
within a stated tolerance, with differences explained.

**Status: built in 0.2.0; three exit checks need the host.** As built:

- `fu.data` (`DukSource`, `FixtureSource`, the column contract), `fu.model` (the
  configuration), `fu.frames`, `fu.fundamentals`, `fu.industries`, `fu.universe`,
  `fu.descriptors` (a registry) and `fu.exposures` (the seven steps and the chunked
  engine). Every choice ADR 0005 left open, and the four places the engine departs from
  it, are in its amendment of 2026-12-03; ADRs 0003, 0004 and 0006 have amendments of
  the same date.
- The golden fixture (48 securities, 380 sessions in, 60 out) and its expected
  exposures, generated by `scripts/make_golden_fixture.py` from fixed seeds.
- Met here: the golden values match; ESTU moments hold to 1e-10 on every date and style;
  the leakage test passes bit for bit; chunked and resumed runs equal one run.
- Measured here (`scripts/time_exposures.py`, 4 cores): one synthetic year of 5,300
  securities, 1.38 million exposure rows, in 76 seconds at a peak of 1.34 GB, reading
  each chunk's range from Parquet. Inside the M4 budget pro rata (the daily and backfill
  budgets) and the 1.5 GB peak. The golden fixture runs in under a second.

Open, needing the warehouse:

1. **First fully observed dates.** `fu.exposures.first_fully_observed` implements ADR
   0005's measure; real values come from the M9 pilot and go into the factor registry.
2. **Screening-panel cross-check.** `scripts/compare_fundamental_panel.py` runs on the
   fixture; the run against `mart.fundamental_panel` at sampled month-ends, with each
   difference explained, needs the host (fafnir 3.18.0, its bulk reads and the
   classification backfill).
3. **The Fama-French map** (`Siccodes49`) and the model-industry merge order: loaded from
   French's library and built with `fu.industries.build_industry_map` on real ESTU
   counts before M9. Until then the industry step is tested on a synthetic map only.
4. **The ESTU's vendor categories** (`EstuRule.common_stock_categories` since M4b) are
   to be checked against the warehouse's vocabulary.
5. **Timing on real reads**: the engine's time above excludes reading; fafnir's
   `scripts/time_panel_reads.py` measures that side on the host.

### M4b — Point-in-time domestic test in the ESTU

R-IDs: R1, R6, R12. Decision: [ADR 0003, amendment 2026-12-03 (M4b)](docs/adr/0003-universe-and-point-in-time-rules.md);
the owner's option 2 on the estimation-universe look-ahead.

Deliverables (built, 0.4.0):

- The ESTU's domicile test reads each security's SEC filer status on the review date,
  from EDGAR form types (`fu.universe.filer_status_panel`); the vendor category keeps
  only the instrument type.
- `fu.data` reads fafnir's `panel_filings` (contract in the ADR amendment);
  `FixtureSource` reads `filings.parquet`; `MIN_FAFNIR` is 3.20.0.
- The leakage test adds filings dated after the cut; the golden fixture plants filer
  histories.
- `scripts/measure_estu_attributes.py`, the M9 pilot gate's measurement.

Waiting on fafnir: `panel_filings` (and the nightly attribute snapshot the measurement
reads with `--snapshot`). Until it ships, `DukSource` refuses to run against a fafnir
older than 3.20.0.

Also in 0.4.0, from fafnir's M6 loader: `breached` false where no threshold applies;
`config.artifact.transformed_rule` names every style's rule; the golden fixture keeps
only NYSE sessions; a run never publishes and then fails on its state (ADR 0006,
amendment).

**Done in 0.6.0 (fafnir contract version 2, fafnir 3.20.0):** the exposure file carries
`market_cap`, the cap the row's exposures were standardized with, and fu writes
`contract_version` 2; the vendored schemas and examples are fafnir's v2 files.

### M5 — Estimation engine, risk model, run artifacts

R-IDs: R1, R2, R3, R4, R6, R12. Decisions: ADRs [0002](docs/adr/0002-the-model.md),
[0006](docs/adr/0006-data-through-duk-results-as-run-artifacts.md),
[0007](docs/adr/0007-simple-risk-model.md).

Deliverables:

- Constrained weighted least squares; factor returns with standard errors and
  t-statistics; specific returns; regression statistics.
- Pure-factor portfolio weights and index levels.
- EWMA factor covariance and specific risk with the structural fallback.
- The run-artifact writer and manifest, `fu compute`, `fu backfill`, `fu run reproduce`.
- The synthetic recovery test, the estimation invariants and the artifact contract test.

Exit criteria: the synthetic recovery test recovers known factor returns within
tolerance; the industry constraint, pure-factor exposures and index consistency hold to
tolerance; a run reproduced from its manifest matches; one year for the full universe
runs inside the budgets.

Status (2026-12-03): **built** (0.3.0). As built:

- `fu.estimation`, `fu.risk`, `fu.indices`, the artifact writer (`fu.artifacts.writer`),
  the run state (`fu.state`), the run (`fu.run`) and reproduction (`fu.reproduce`);
  `fu compute`, `fu backfill`, `fu run reproduce` and `fu registry export`.
- Exit criteria met on fixtures: the synthetic recovery test (3,300 standardized errors,
  mean square 0.985, largest 3.7; without noise, largest error 7e-14); the industry
  constraint, pure-factor exposures and index consistency; a run reproduced from its
  manifest matches; one synthetic year of 5,300 securities end to end in 82 to 88 s at
  1.43 GB peak (budget 15 minutes and 2 GB), warehouse reads excluded.
- Decisions recorded as amendments: ADR 0002 (screen, absent factors, exit rows, what a
  row holds), ADR 0006 (run state, derived run id, exposure columns, the month's last
  session), ADR 0007 (complete-session covariance, fallback details), ADR 0010 (the
  commands).
- For fafnir's loader (M6): the exposure file's columns and the `fu_state` input
  (ADR 0006 amendment, items 4 and 5).
- Storage: a transformed column only for the orthogonalized styles; the others' are
  recovered exactly from the final value and the date's re-standardization constants
  (ADR 0006 amendment, item 4). 257 MB for the synthetic year, down from 344 MB.
- Open, needing the host: the real reads' timing, and a full-history run's real
  artifact size.

### M8 — Diagnostics and analysis library

R-IDs: R8, R9, R12, R15. Decision: [ADR 0008](docs/adr/0008-diagnostics-and-analysis-library.md).

Deliverables: `fu.diagnostics.regression` and `fu.diagnostics.factor`; `fu diagnose` with
thresholds and reports; `fu.analysis` (attribution, risk decomposition, candidate-factor
evaluation) and `fu factor evaluate`.

Exit criteria: the generic layer imports nothing from fu (tested); attribution and risk
decomposition reconcile to totals within tolerance on the fixture; a threshold breach
produces exit code 5 and a JSON list of breaches.

**Status (2026-12-04): built, fu 0.5.0.** All three exit criteria are met by tests:
import isolation (`tests/test_stubs.py`); attribution reconciles daily within 1e-8 (the
float32 exposures) with exact linking (below 1e-14), and risk decomposition by factor
and by security to the total variance within 1e-15 (`tests/test_analysis.py`); a
planted breach exits 5 with its JSON list (`tests/test_diagnostics_factor.py`).
Decisions are in ADR 0008's amendment (diagnostics configuration outside the model
hash, inside the run id; Koenker Breusch-Pagan; Ljung-Box; Carino linking) and ADR
0007's (bias statistics over the run, judged from 60 observations). Cost: one
synthetic year of 5,300 securities takes 88 to 89 s at 1.51 to 1.53 GB with the
diagnostics, against M5's 82 to 88 s and 1.43 GB.

Open, for M9 and M11: the default thresholds are first settings, to be reviewed on the
pilot's full-universe year; a rolling bias window over stored history belongs to the
model-health review (M11); first fully observed dates are an input to attribution's
limitations that fafnir's registry will supply.

### Audit before M9

R-IDs: R1, R6, R8, R12. An independent review of fu 0.5.0's estimation code against the
methodology and the point-in-time rules, brought forward from M9 step 3 so the pilot
runs on audited code. Findings and their status (2026-12-04):

| Finding | What | Status |
|---|---|---|
| C1 | An imputed delisting return landing after coverage ends was dropped silently | fixed, 0.7.0 (ADR 0003 amendment) |
| C2 | Fundamental staleness aged per kind, not per item | fixed, 0.7.0 (ADR 0005 amendment) |
| M1 | Eliminating a small industry costs precision; the condition number was unscaled | fixed, 0.7.0 (ADR 0002 amendment) |
| Minor 1 | Imputation's observation floor against parameters; an unfittable imputation left a style half-filled | decided by the owner (ten observations per parameter), fixed, 0.7.0 (ADR 0005 amendment) |
| Minor 2 | Bias test portfolios chosen on a return at `t`, imputed failures excluded | decided by the owner, fixed, 0.7.0 (ADR 0007 amendment); candidate evaluation's selection kept, a known limitation (ADR 0008 amendment) |
| Minor 3 | Own-history specific risk counted lifetime returns | decided by the owner, fixed, 0.7.0 (ADR 0007 amendment) |
| Minor 4 | The pure-factor check cannot catch a wrong weighting | independent KKT test added; constraint check made independent, 0.7.0 |
| Minor 5 | Attribution's tolerance reported, never enforced | enforced against the float32 rounding bound, 0.7.0 |
| Minor 6 | ADR 0003 said a security leaves on its delisting day | text corrected; no numbers change |

Each fix has a test in `tests/test_audit_fixes.py` (or `tests/test_risk.py`) that fails
on 0.6.0. M9 step 3 still applies to the full-history code path.

### M9 — Backfill (fu's part)

R-IDs: R1, R2, R3, R4, R6, R8.

1. A one-year pilot for the full universe, loaded into fafnir's development store.
2. A review of the pilot's diagnostics with the owner, including the descriptor weights
   and the question of return trimming.
   **Gate (M4b): the ESTU attribute measurement is reviewed before the full backfill.**
   `scripts/measure_estu_attributes.py` over the pilot year reports the ESTU
   security-dates on which the filer rule and the category rule disagree and the
   factor-return difference, and, with fafnir's snapshot, the securities whose
   attributes changed. A material difference stops the backfill for a decision.
3. An independent audit: a reviewer with no part in writing the estimation code checks it
   against the methodology and the point-in-time rules.
4. The full history from 1999-01-04, in resumable chunks.

Exit criteria: audit findings closed; the full backfill completes within the budget;
measured disk and memory use are reported against the estimates.

### M10 — Daily automation and the factor-lifecycle skills (fu's part)

R-IDs: R9, R10, R11, R15. Decisions: ADRs
[0009](docs/adr/0009-model-versioning-factor-lifecycle-retention.md),
[0010](docs/adr/0010-agent-operability.md).

Deliverables: `fu factor add`, `fu factor retire`, `fu model new`, `fu index rebuild`;
the add-factor and retire-factor skills under `.claude/skills/`; runbooks. fafnir owns
the systemd unit and the daily operations skill.

Exit criteria: the daily run completes under the scheduler inside the time and memory
budgets; an agent has run the add-factor and retire-factor skills end to end on at least
one real factor.

**Status (2026-12-04): fu's part built, fu 0.8.0.** Decisions are in the amendments to
ADR 0009 (fafnir holds the states and fu writes the registry files that move them;
model files; research descriptor modules; retiring out of production; the hard purge is
fafnir's; `fu index rebuild` is a consistency check) and ADR 0010 (the commands as
built, `fu model publish`, `--model-file`).

- `fu factor add`: a research factor from library descriptors or a descriptor module
  (inputs checked against `fu.data`'s reads, lookback against the engine's); its raw
  descriptors and its exposure over a range; a factors-only registry file. Tested: the
  export carries the factor at `research`, the production hash and every v1 style's
  exposure are unchanged, the factor does not look ahead, one value worked by hand.
- `fu model new` and `fu model publish`: a draft model file and its registry file from
  a built-in version or a model file; tested: a new hash, the predecessor byte for byte
  unchanged, a published version never edited, an edited file or other maps refused, a
  version with research modules not publishable.
- `fu factor retire`: tested to refuse a factor of the production model without a
  replacement, to allow only `deprecated` with one, and never to purge.
- `fu index rebuild`: reproduces every index level of the golden runs exactly and
  finds a level moved by 1e-12.
- The skills `.claude/skills/add-factor/` and `.claude/skills/retire-factor/`, with
  references; runbooks in `docs/runbooks/`.

Open, on the host: the daily unit under the scheduler is fafnir's (its M10 part); an
agent running both skills end to end on a real factor needs the warehouse, fafnir's
registry sync and loader, and the owner's decisions at each gate. Whether fafnir's
loader accepts a draft version's descriptor file with a research descriptor column is
checked on that first run.

### M12 — Documentation and handover (fu's part)

R-IDs: R10, R13.

Deliverables: the methodology guide completed from its
[planning draft](docs/methodology.md); usage guides with runnable examples for the CLI
and library, adding a factor, reading diagnostics and attribution; fu's rows of the
project's traceability matrix; this roadmap brought up to date.

Exit criteria: every example in the guides runs in CI or against the fixture.

## Later

Not in this project. Each would be its own ADR and, where it changes outputs, its own
model version.

- **Advanced risk adjustments**: Newey-West serial-correlation adjustment, a
  volatility-regime adjustment, eigenfactor adjustment, Bayesian shrinkage of specific
  risk. Ordered by what the v1 bias statistics show.
- **A wider factor library**: more technical and fundamental factors, through the
  add-factor workflow.
- **Other index constructions**: quintile long-short and investable portfolios on the
  same factors.
- **A statistical (PCA) model family**: the `model_family` field is reserved for it.
- **Return trimming and alternative regression weights**, if the pilot review calls for
  them.
- **C++ kernels**, only if a measured run misses a budget.
- **Extraction of the generic regression diagnostics** into their own package, when a
  second consumer exists.

## Operation Fafnir: Economic Indicators (proposed)

**Status (2026-12-06): proposed, awaiting the owner's Gate B approval. Nothing here is
built, and no issue or GitHub milestone exists yet.** Milestone and requirement ids are
the operation's master ids (EI-…), defined in its master roadmap in rtrimble13/fafnir;
until that lands, the Gate A decisions recorded in fafnir's
`doc/plans/indicators-decision-brief.md` are the rule, and this section follows them.

The operation stores U.S. leading, coincident and lagging indicators, with every
vintage, in fafnir, read point in time through `duk macro`. Gate A gave fu three things
(Q4 b, Q12 fu, Q12 regime):

- **diagnostics now**: a generic time-series layer and a macro layer (EI-7);
- **a statistical regime model**, Markov switching on fafnir's composites, estimated in
  fu and stored in fafnir nightly (EI-14, fu's part);
- **optionally, later, a macro style factor** through the add-factor workflow, only if
  the diagnostics show it adds explanatory power (EI-L1). No time-series model family.

Decisions: [ADR 0011](docs/adr/0011-indicator-diagnostics-in-two-layers.md) and
[ADR 0012](docs/adr/0012-business-cycle-regime-model.md), both **proposed**.

Requirement ids used here: EI-R3 minimal look-ahead and the leakage test; EI-R4
lineage; EI-R6 statistical diagnostics for factor modelling; EI-R8 documentation; EI-R9
automation, agent-operable; EI-R10 thoughtful tests; EI-R11 planning artifacts; EI-R12
skills; EI-R15 scope boundaries (no forecasting models, no paid data).

### Milestones in this repository

| ID | Milestone | Depends on | Status |
|---|---|---|---|
| EI-7 | Indicator diagnostics: `fu.diagnostics.timeseries` and `fu.diagnostics.macro`, the `fu macro` commands, the leakage test extended to indicators | generic layer: Gate B only. Macro layer: fafnir EI-4, EI-6. Real data: fafnir EI-8, fu M9 | proposed |
| EI-14 | The regime model, fu's part: a new model kind, the estimator, the run artifact, `fu regime` commands, evaluation and the owner's first publication | EI-7's generic layer; fafnir EI-4, EI-6, EI-13, fafnir ADR 0036 and its regime contract | proposed |
| EI-L1 | Optional, later: a macro style factor through the add-factor workflow, in a new model version | EI-7's evidence, reviewed by the owner | named, not scheduled |

The fafnir milestones fu waits on: **EI-4** the mart panels (as-of, latest and the
session and month-end grids, with availability applied and transforms within one
vintage); **EI-6** `duk macro`, in particular its *library* reads, which are what
`fu.data` calls; **EI-8** the backfill, for any result on real data; **EI-13** the
composites; and fafnir's part of **EI-14**: ADR 0036, the regime manifest schema, the
loader and table, DQ and the nightly unit. fu's own **M9** (the factor-return history
from 1999) is needed before EI-7 means anything on real data.

### EI-7 — Indicator diagnostics

R-IDs: EI-R3, EI-R4, EI-R6, EI-R8, EI-R9, EI-R10. Decision:
[ADR 0011](docs/adr/0011-indicator-diagnostics-in-two-layers.md) (amends ADR 0008's
scope).

Deliverables:

1. **`fu.diagnostics.timeseries`**, generic, importing nothing from fu, held to that
   by the same AST test as `fu.diagnostics.regression`: OLS with Newey-West (HAC) and
   Hodrick (1992) standard errors; ADF (MacKinnon p-values) and KPSS; AR(1)
   persistence with Stambaugh's bias correction; Campbell-Thompson out-of-sample
   R-squared with Clark-West; Diebold-Mariano; Granger causality; Harding-Pagan
   concordance; Benjamini-Hochberg and a Romano-Wolf step-down (seeded stationary
   bootstrap); Bai-Perron breaks and CUSUM. VIF and the condition number are reused
   from the regression layer.
2. **No new runtime dependency.** fu has numpy, scipy, pandas, pyarrow and jsonschema;
   statsmodels is not a dependency and covers six of the fourteen procedures.
   The layer is written on numpy and scipy, with critical-value tables held in the
   module and cited. *Proposed for Gate B:* statsmodels as a development dependency,
   used only by tests as an independent reference.
3. **`fu.diagnostics.macro`**: rolling macro betas of factor returns, with shrinkage;
   candidate macro betas of securities, shrunk, with their cross-sectional coverage and
   dispersion; VIF and condition number among indicators and against the model's
   styles; predictive regressions of factor returns on lagged indicators read from
   as-of panels (HAC or Hodrick errors, Stambaugh, out-of-sample R-squared and
   Clark-West); regime-conditional premia for a label series passed in; and the
   real-time against revised comparison. Every grid reports its family size and
   adjusted p-values. Functions take data, not connections.
4. **Reads.** A new `fu.data` read of indicator panels through `duk`'s library (never
   a vendor mode), with its column contract, lineage block and a `FixtureSource`
   table. Three read modes, always stated: real time, as of `T`, latest (revised). Each
   value carries the first session it may be used, applied by fafnir with the
   next-session rule; transforms come from fafnir, within one vintage; `lag_rule`
   values are excluded by default. The minimum fafnir version is checked for this read
   only, so the factor pipeline never waits on the indicators release.
5. **The leakage test extended in the same commit as the read** (invariant 1): new
   observations after the cut, a revision of a pre-cut observation published after
   it, a value published on the cut date itself, and `lag_rule` values, each leaving
   every macro diagnostic as of the cut unchanged.
6. **On demand in v1**, through the `fu macro` group (below). Results are research
   outputs with a provenance file, not run artifacts; fafnir does not load them.

Command surface (proposed; non-interactive, `--format json`, ADR 0010):

| Command | What it does |
|---|---|
| `fu --format json macro series --indicators ID,... (--real-time \| --as-of D \| --latest) --from D --to D (--dsn DSN \| --fixture DIR) --out DIR [--report F]` | The indicators' own properties: ADF, KPSS, AR(1) half-life, breaks, concordance with NBER states (labelled ex post) |
| `fu --format json macro betas --indicators ID,... --from D --to D --window MONTHS (--artifact RUN ... \| --dsn DSN --model M@V) [--securities] --out DIR` | Rolling macro betas of factor returns, raw and shrunk; with `--securities`, candidate security-level betas with coverage, dispersion and collinearity against the styles |
| `fu --format json macro predict --indicators ID,... --horizons 1,3,12 --from D --to D ... [--compare-revised] [--seed N] --out DIR` | Predictive regressions in real time, out-of-sample evaluation, multiple-testing control; `--compare-revised` reruns on latest data and reports the difference |
| `fu --format json macro premia (--label-rule F \| --regime-artifact RUN ... \| --nber) --from D --to D ... --out DIR` | Mean factor returns by state, with the label's kind stated (`--nber` is ex post) |

Every command also takes `--include-lag-rule` (off by default; marks every result).
Exit codes are fu's: `0` ok; `2` usage; `3` input unavailable or invalid (no vintage at
a required date, a `lag_rule` input without the option, too few observations, fafnir
too old); `4` an output invariant failed. `5` is not used: v1 judges no thresholds.
Not `fu diagnose macro`: `fu diagnose ARTIFACT`'s positional path is called by the
daily pipeline (invariant 9).

Exit checks:

- The import-isolation test holds `fu.diagnostics.timeseries`; it fails if the module
  imports fu.
- Each procedure matches a published or independently computed reference value, cited
  in its test (and statsmodels' result, where the owner approves it as a development
  dependency). Seeded procedures give identical results run twice.
- The extended leakage test passes, and fails if the availability rule is applied a
  session early or a transform is taken across vintages.
- On a fixture with planted revisions, the real-time against revised comparison
  reports the planted difference.
- One interface test per `fu macro` command: its JSON shape and exit codes.
- On the host (owner:operator): each command once over the warehouse, timed against
  the budget below; the report reviewed with the owner; its conclusion on added
  explanatory power recorded here, which decides whether EI-L1 opens.

Budget (proposed, an estimate until measured): each `fu macro` command over the full
history in under 30 minutes and under the 2 GB cap; security-level betas, the heaviest,
in monthly chunks.

### EI-14 — The regime model (fu's part)

R-IDs: EI-R3, EI-R4, EI-R6, EI-R9, EI-R10, EI-R15. Decision:
[ADR 0012](docs/adr/0012-business-cycle-regime-model.md).

Deliverables:

1. **The estimator**, generic and importing nothing from fu: the Hamilton filter,
   maximum likelihood over transformed parameters with scipy, fixed and seeded
   starting values derived from the data (never from NBER dates), a convergence
   record, and refusal on non-convergence or a degenerate solution. The Kim smoother,
   for evaluation only.
2. **A new model kind**: a regime model document (inputs, specification, window rule,
   optimizer, starts, seed, refusal rules), hashed by `fu.artifacts.registry`'s
   canonical form in that module; draft and published model files as ADR 0009's;
   `fu regime new` and `fu regime publish FILE --yes` (the owner's decision).
3. **Runs**: `fu regime compute --as-of T` reads the composite as known at `T`,
   re-estimates on the expanding window ending at `T`, and writes a run artifact with
   the reference month's filtered probability only, its parameters, its convergence
   record and the lineage of every read. `fu regime backfill --from D --to D` runs each
   as-of date at which an input's usable vintage changed, resumably. `fu run reproduce`
   reproduces a regime run (exit 6 on a mismatch).
4. **The contract**: fafnir's regime manifest schema (fafnir ADR 0036), vendored byte
   for byte under `src/fu/artifacts/schema/` with its checksum test, after fafnir
   publishes it. No regime artifact is written before.
5. **`fu regime evaluate`**: the review report, against NBER dates as labels: Harding-
   Pagan concordance, probability scores, detection lags from each turning point and
   from its announcement, false signals, the parameters' path; smoothed probabilities
   appear here only, labelled; genuine and pseudo real time reported apart.
6. **Tests** (ADR 0012, decision 22): leakage, recovery on a synthetic two-state series
   with known parameters, determinism, refusal, label isolation and the no-forecast
   checks, and the contract test.

What stays with fafnir: the composites, the loader and table for regime artifacts
(separate from the factor artifacts), DQ on the stored series, `duk macro` and MCP
reads of it, and the nightly unit that runs `fu regime compute` after the composites.

Exit checks:

- The recovery, leakage, determinism, refusal, label-isolation and contract tests pass.
- A regime artifact written on the fixture is accepted by fafnir's loader in its
  contract test.
- `fu regime evaluate` on the warehouse produces the report, and the owner reviews it
  (owner:operator); the owner publishes the first version with
  `fu regime publish --yes`, or sends it back with changes, which make a new draft
  version.
- Nightly runs on the host for two weeks inside the budget, with every refusal raised
  in fafnir's nightly report (fafnir operates the unit).

Budget (proposed, an estimate until measured): one as-of date in under one minute and
under 0.5 GB; the backfill of the real-time series in under one hour.

### EI-L1 — A macro style factor (optional, later)

R-IDs: EI-R6, EI-R12; the factor platform's R9.

Taken only if EI-7's review shows a macro beta adds explanatory power net of the model
(its incremental R-squared and IC through `fu factor evaluate`, after multiple-testing
control), and only through the add-factor skill and ADR 0009: research factor,
evaluation, an ADR, a new model version, published by the owner. Two constraints found
in the code, each its own change first:

- A descriptor may declare only inputs `fu.data` reads into the exposure engine
  (`fu.library.KNOWN_INPUTS`: prices, rates and statements). A macro input there is a
  change to the engine's reads, beyond EI-7's on-demand read.
- A descriptor may look back at most 252 sessions (`fu.library.MAX_LOOKBACK_SESSIONS`).
  A 60-month beta does not fit; a daily or weekly series (spreads, claims, financial
  conditions) inside one year does, or the engine's lookback is changed first, under its
  own ADR.

### Draft issues

For Gate B review; none is opened in Phase 1. fu has no labels, and none are proposed:
the milestone field carries the master id. Every issue that changes `src/` raises the
version with `make bump` and writes its `CHANGELOG.md` section (a minor release while
fu is 0.y.z), and passes `make check`.

**EI-7.1 Generic time-series layer: inference, stationarity, persistence, causality**

- Goal: `fu.diagnostics.timeseries` with OLS and HAC (Newey-West) and Hodrick standard
  errors, ADF and KPSS, AR(1) with Stambaugh's correction, Granger.
- Acceptance: each function matches a cited reference value; the AST isolation test
  covers the module; a too-short sample raises; no runtime dependency added.
- Dependencies: Gate B (and its answer on statsmodels as a development dependency).
- Milestone: EI-7. R-IDs: EI-R6, EI-R10.
- Files: `src/fu/diagnostics/timeseries.py`, `tests/test_diagnostics_timeseries.py`,
  `tests/test_stubs.py`, `pyproject.toml` (only if statsmodels is approved, dev only).
- Docs: `docs/methodology.md` §10, `docs/test-strategy.md` §8, `CLAUDE.md` (where
  things go), ADR 0011 accepted with an as-built amendment, `CHANGELOG.md`.
- Labels: none. Owner: —.

**EI-7.2 Generic layer: forecast evaluation, cycles and multiple testing**

- Goal: Campbell-Thompson out-of-sample R-squared, Clark-West, Diebold-Mariano (with
  the small-sample correction), Harding-Pagan concordance, Benjamini-Hochberg,
  Romano-Wolf over a seeded stationary bootstrap.
- Acceptance: reference values matched; Romano-Wolf identical across two runs with the
  same seed and different with another; a planted true effect among null ones is found
  and the nulls controlled at the stated rate on a seeded simulation.
- Dependencies: EI-7.1. Milestone: EI-7. R-IDs: EI-R6, EI-R10.
- Files: `src/fu/diagnostics/timeseries.py`, `tests/test_diagnostics_timeseries.py`.
- Docs: `docs/methodology.md` §10, `CHANGELOG.md`. Labels: none. Owner: —.

**EI-7.3 Generic layer: structural breaks**

- Goal: Bai-Perron (dynamic programming, sup-F and sequential tests, cited critical
  values) and CUSUM of recursive residuals.
- Acceptance: breaks planted in a synthetic series are found at the right dates within
  a stated tolerance; none is found in a series without one at more than the nominal
  rate; reference values matched.
- Dependencies: EI-7.1. Milestone: EI-7. R-IDs: EI-R6, EI-R10.
- Files: `src/fu/diagnostics/timeseries.py`, its tests.
- Docs: `docs/methodology.md` §10, `CHANGELOG.md`. Labels: none. Owner: —.

**EI-7.4 Indicator reads in `fu.data`, the fixture panel, and the leakage test**

- Goal: `fu.data` reads indicator panels and their lineage through `duk`'s library;
  `FixtureSource` serves the same from Parquet; the golden fixture gains a synthetic
  indicator panel with vintages, a `lag_rule` stretch and a same-day release; the
  leakage test is extended in the same commit.
- Acceptance: the column contract checked on read; a read without a stated mode is
  refused; `lag_rule` excluded unless asked; the leakage test's four perturbations
  leave every result as of the cut unchanged and move later ones; only `fu.data`
  imports `duk` (existing test); the factor pipeline runs on a fafnir without the
  indicators release.
- Dependencies: fafnir EI-4 and EI-6 (the library read's contract, including the
  first usable session per value and transforms within one vintage). Milestone: EI-7.
  R-IDs: EI-R3, EI-R4, EI-R10.
- Files: `src/fu/data.py`, `scripts/make_golden_fixture.py`, `tests/fixtures/golden/`,
  `tests/test_golden.py`.
- Docs: `docs/methodology.md` §4, `docs/test-strategy.md` §3, ADR 0006 (an amendment
  naming the new read), `CHANGELOG.md`. Labels: none. Owner: —.

**EI-7.5 Macro betas, coverage, dispersion and collinearity; `fu macro betas` and `fu macro series`**

- Goal: `fu.diagnostics.macro`'s beta functions (factor-level and security-level,
  raw and shrunk), coverage, dispersion, VIF and condition number; the indicators'
  own properties; the two commands with provenance files.
- Acceptance: betas recovered on synthetic returns built with known macro
  sensitivities; shrinkage moves a noisy beta toward its target by the stated weight;
  each result states its read mode and `lag_rule` share; interface tests for both
  commands.
- Dependencies: EI-7.1, EI-7.3, EI-7.4. Milestone: EI-7. R-IDs: EI-R6, EI-R9, EI-R10.
- Files: `src/fu/diagnostics/macro.py`, `src/fu/cli.py`, `tests/test_diagnostics_macro.py`,
  `tests/test_cli.py`.
- Docs: `docs/methodology.md` (a macro diagnostics section), `CLAUDE.md` (commands,
  where things go), ADR 0010 (an amendment for the `macro` group), `CHANGELOG.md`.
- Labels: none. Owner: —.

**EI-7.6 Predictive regressions, real-time against revised, and premia; `fu macro predict` and `fu macro premia`**

- Goal: predictive regressions of factor returns on lagged indicators from real-time
  reads, with HAC or Hodrick errors, Stambaugh, out-of-sample evaluation and
  multiple-testing control; `--compare-revised`; regime-conditional premia for a label
  passed in, with NBER labels marked ex post.
- Acceptance: a planted predictive relation is found and a null one is not beyond the
  controlled rate; a planted revision look-ahead shows in the comparison; out-of-sample
  figures at each date use only data usable then (a leakage-style test); interface
  tests.
- Dependencies: EI-7.2, EI-7.4, EI-7.5. Milestone: EI-7. R-IDs: EI-R3, EI-R6, EI-R10,
  EI-R15.
- Files: `src/fu/diagnostics/macro.py`, `src/fu/cli.py`, their tests.
- Docs: `docs/methodology.md`, `CHANGELOG.md`. Labels: none. Owner: —.

**EI-7.7 First macro diagnostics on the warehouse, and the owner's review**

- Goal: run every `fu macro` command over the warehouse on the host; measure time and
  memory; review the results with the owner; record whether any macro beta adds
  explanatory power.
- Acceptance: timings in `docs/performance-budgets.md`; the owner's conclusion recorded
  in this roadmap; EI-L1 opened or closed on it.
- Dependencies: EI-7.6; fafnir EI-8; fu M9. Milestone: EI-7. R-IDs: EI-R6, EI-R8.
- Files: none in `src/`. Docs: `docs/performance-budgets.md`, `ROADMAP.md`.
- Labels: none. Owner: owner:operator (host access and the owner's review).

**EI-14.1 The Markov-switching estimator**

- Goal: the Hamilton filter, maximum likelihood with fixed and seeded starts, the
  convergence record and refusal rules, the Kim smoother for evaluation; generic,
  importing nothing from fu.
- Acceptance: the recovery test on a synthetic two-state series with known parameters;
  a three-month hand-worked filter; byte-identical results run twice; planted
  degenerate and non-converging inputs refused; AST isolation.
- Dependencies: Gate B. Milestone: EI-14. R-IDs: EI-R6, EI-R10.
- Files: `src/fu/regime/switching.py` (or beside the generic layers; settled in the
  issue), `tests/test_regime_switching.py`, `tests/test_stubs.py`.
- Docs: `docs/methodology.md` (a regime section), `CHANGELOG.md`. Labels: none.
  Owner: —.

**EI-14.2 The regime model kind: model files, hash and publication**

- Goal: the regime model document and its hash in `fu.artifacts.registry`;
  `fu regime new` (draft) and `fu regime publish FILE --yes`; the proposed first
  version's configuration as a draft.
- Acceptance: a changed parameter changes the hash; a published file is never
  rewritten; publish without `--yes` or `--dry-run` exits 2; the factor models' hashes
  are unchanged (existing test).
- Dependencies: EI-14.1; fafnir ADR 0036's model document fields. Milestone: EI-14.
  R-IDs: EI-R4, EI-R9.
- Files: `src/fu/regime/model.py`, `src/fu/artifacts/registry.py`, `src/fu/cli.py`,
  `tests/test_regime_model.py`.
- Docs: `CLAUDE.md` (invariant 11's wording, commands, where things go), ADR 0012
  accepted with an as-built amendment, `CHANGELOG.md`. Labels: none. Owner: —.

**EI-14.3 Regime runs and artifacts: `fu regime compute` and `backfill`**

- Goal: runs as of `T` from the composite's as-of read, the expanding window, the
  run artifact under fafnir's vendored regime contract, the backfill, and
  `fu run reproduce` for regime manifests.
- Acceptance: the leakage test (four perturbations, and equality with a run on
  truncated inputs); label isolation; no smoothed value and no row after the reference
  month in any artifact; the contract test against fafnir's schema and example; a
  reproduced run matches.
- Dependencies: EI-14.2; EI-7.4; fafnir EI-13 and the regime manifest schema.
  Milestone: EI-14. R-IDs: EI-R3, EI-R4, EI-R10, EI-R15.
- Files: `src/fu/regime/run.py`, `src/fu/data.py`, `src/fu/artifacts/schema/`,
  `src/fu/reproduce.py`, `src/fu/cli.py`, `tests/test_regime_run.py`,
  `tests/test_registry.py` (checksums).
- Docs: `docs/test-strategy.md` (§3, and the recovery test beside §1),
  `docs/performance-budgets.md`, `CHANGELOG.md`. Labels: none. Owner: —.

**EI-14.4 `fu regime evaluate`, and the first version's review and publication**

- Goal: the evaluation report; run on the warehouse; the owner's review; the first
  version published or redrafted.
- Acceptance: the report states genuine and pseudo real time apart and labels every
  smoothed value; the owner's decision recorded here; on publication, fafnir's
  nightly unit enabled by the operator (fafnir's issue).
- Dependencies: EI-14.3; EI-7.2 (concordance); fafnir EI-8. Milestone: EI-14. R-IDs:
  EI-R6, EI-R9, EI-R15.
- Files: `src/fu/regime/evaluate.py`, `src/fu/cli.py`, their tests.
- Docs: `ROADMAP.md`, `docs/methodology.md`, `CHANGELOG.md`. Labels: none.
  Owner: owner:operator (the owner publishes; the operator runs it on the host).

**EI-L1 A macro style factor (draft; opened only if EI-7.7 finds added power)**

- Goal: one macro-sensitivity factor through the add-factor skill: research
  descriptor, evaluation, ADR, new model version.
- Acceptance: the add-factor skill's checks (leakage, a value by hand, `fu factor
  evaluate` net of the model); the production hash unchanged until the owner
  publishes; any change to the engine's inputs or lookback made first, under its own
  ADR.
- Dependencies: EI-7.7. Milestone: EI-L1. R-IDs: EI-R6, EI-R12; R9.
- Files: per the add-factor skill. Docs: per the add-factor skill.
- Labels: none. Owner: owner:operator (publication and any full-history load).

### Questions for Gate B

1. statsmodels as a development-only dependency, for tests (ADR 0011, decision 2).
2. The regime model's first input: the coincident composite alone (recommended), or
   with the leading composite (ADR 0012, decision 4).
3. For fafnir's EI-4: a read must tell, per value and as-of date, whether the value had
   really been published by then, so `lag_rule` exclusion removes only values that look
   ahead and a run today keeps the genuinely known back history (ADR 0012, decision
   16).
4. The `fu macro` command group in place of `fu diagnose macro` (ADR 0011, decision 15).
5. The proposed budgets above.
