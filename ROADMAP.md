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

## Downstream: norn (forecast platform)

A second project, the forecast platform, adds return and volatility forecasts to
fafnir. Its engine is a new package, `norn`, built on fu's pattern. Its milestones and
decisions are in its own master roadmap, which this file does not number:
[`doc/plans/operation-fafnir-forecasts-master-roadmap.md` in rtrimble13/fafnir](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-forecasts-master-roadmap.md).
norn reads fu's published outputs as fafnir serves them, through `duk`, and never
imports fu or reads its artifacts:

- **Phase A: the delisting return.** A security's last return before it delists, as
  fu's ADR 0003 rule imputes it: the `total_return` on a row that `return_imputed`
  marks, in `duk factor specific`. norn uses it in realized targets whose window spans
  a delisting. Such a target stays pending until fu's backfill (M9) is loaded; nothing
  else in Phase A waits on fu.
- **Phase B, after M9 is loaded: the factor model.** Exposures, specific returns,
  specific risk and the factor covariance (`duk factor exposures`, `specific`,
  `covariance`), for factor-based security risk and factor-implied expected returns.

**No fu change is required.** Every read above already exists. A change to the meaning
of any of these outputs is a contract change for norn as well as for fafnir, decided
under ADR 0009 like any other: the imputation rule, the timing or units of a return,
or how specific risk or the covariance is scaled. It is a new model version and is
named in the release notes.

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
