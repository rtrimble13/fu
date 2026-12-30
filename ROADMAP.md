# fu roadmap

fu is one of several repositories in a single project: adding a factor database to the
fafnir market-data warehouse. The project's milestones are numbered once, in the master
roadmap, and this file uses those numbers:
[`doc/plans/operation-fafnir-master-roadmap.md` in rtrimble13/fafnir](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md).

Status on 2026-12-28: **M1 built and released (0.1.0); M4 (0.2.0) and M5 (0.3.0) built
and released, with exit checks waiting for the warehouse; M4b built and released (0.4.0);
M8 built and released (0.5.0); manifest contract version 2 and portfolio exposures
(0.6.0); the estimation audit's fixes (0.7.0); M10's fu part, the factor lifecycle
commands, skills and runbooks (0.8.0); EI-7's diagnostics (0.9.0 to 0.12.0); the
industry census and map build (0.13.0); cheaper warehouse reads (0.14.0, 0.15.0);
EI-14's regime model (0.16.0 to 0.18.0); the neighbour order approved (0.18.1, #39) and
the map built (0.19.0); the backfill inside its memory cap (0.20.0 to 0.22.0, #45); the
M9 pilot's fixes and versions 2 to 4 of `us_equity_v1` (0.22.1 to 0.27.0); the audit's
findings closed (0.28.0, 0.29.0); `fu backfill --recompute` (0.30.0); alert limits set on
the full history (0.31.0). The census passed
fafnir's M0b coverage gate on 2026-12-16. M9 is under way: the full year 2025 ran on the
host on 2026-12-19 (0.22.0); version 4 (`5f1f2e35…`) was published on 2026-12-21 after the
pilot reviews, and the audit found nothing critical or major (#67); its full history,
1999 to 2026, was reviewed on 2026-12-27, which found Symantec's market cap 54 times too
large until 2011 (fafnir#515). That was repaired, and the history recomputed with 0.31.0
and loaded, the same day. Next: the owner's review of the new diagnostics, then
promotion.** The decisions are in
[`docs/adr/`](docs/adr/README.md).

Requirement IDs (R1 to R16) are defined in the master roadmap. In short: R1 the
Barra-style model; R2 to R4 stored exposures, factor returns and index levels; R5 fu
itself; R6 lineage; R7 the duk factor API; R8 diagnostics; R9 adding and removing
factors; R10 documentation; R11 automation; R12 tests; R13 roadmaps and ADRs; R14 fu's
scaffolding; R15 skills.

A second operation, Economic Indicators, has its own milestones (EI-7, EI-14, EI-L1),
**approved at Gate B on 2026-12-06; EI-7's indicator read built in 0.9.0, its generic
time-series layer in 0.10.0, its macro layer and `fu macro` commands in 0.11.0, and the
robust Bai-Perron (#25) in 0.12.0; its comparison with Bai and Perron's published robust
statistics, EI-7.7 and EI-14 are open**: see
[Operation Fafnir: Economic Indicators](#operation-fafnir-economic-indicators) at the
end of this file. It changes none of the milestones below.

## Milestones in this repository

| ID | Milestone | Depends on | Status |
|---|---|---|---|
| M1 | Scaffold | — | built, released 0.1.0 |
| M4 | Exposure engine | M1; fafnir M3 | built, released 0.2.0; host checks open |
| M4b | Point-in-time domestic test in the ESTU | M4; fafnir `panel_filings` | built, released 0.4.0; fafnir serves `panel_filings` (3.20.0); read by the census on the host |
| M5 | Estimation engine, risk model, run artifacts | M4 | built (0.3.0); host checks open |
| M8 | Diagnostics and analysis library | M5; fafnir M6 | built, released 0.5.0; portfolio exposures added in 0.6.0 |
| Audit | Audit of the estimation code before M9 (M9 step 3, brought forward) | M8 | all findings closed in 0.7.0 |
| M9 | Backfill (fu's part) | fafnir M0b reviewed, M6; M8 | in progress (2026-12-28): version 4 published and its 1999 pilot reviewed; step 3's audit done (fu#67), its guards in 0.28.0, the other minor findings in 0.29.0; step 4, the full history, computed on the host 2026-12-24 with 0.29.0 and loaded in fafnir by 2026-12-25 (1999 to 2026); recomputed after the price repairs with 0.30.0 (`fu backfill --recompute`, fu#71) and loaded 2026-12-25; its diagnostics reviewed 2026-12-27, which found Symantec's market cap 54 times too large until 2011 (fafnir#515); repaired, recomputed with 0.31.0 and loaded again 2026-12-27; the owner's review of the new diagnostics, then promotion, are next |
| M10 | Daily automation and the factor-lifecycle skills (fu's part) | M9 | built, 0.8.0; the end-to-end run on a real factor is open |
| M12 | Documentation and handover (fu's part) | all | in progress (2026-12-28): the README, the usage guides and the methodology's text written (#73, #74, #75); the methodology's measured dates and worked example added 2026-12-30; recording the dates in the factor registry is the host's (#75) |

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
   counts before M9. The engine's tests use a synthetic map.
   The tools are built (0.13.0): `fu industries census` counts the ESTU's names per
   Fama-French industry on every review date and measures the M0b gate's coverage, and
   `fu industries build` merges by the neighbour order in `maps/ff49_neighbours.csv`
   (approved by the owner on 2026-12-16, with Other merging into Util first, and Unmapped
   into BusSv first since 2026-12-17). The census
   ran on the host from 1999-01 to 2026-11 (2026-12-14 to 16, fu 0.14.0): gate passed,
   lowest classified ESTU cap share 99.88%, 26 of the 50 buckets thin. French's file is
   committed as `maps/siccodes49.txt` (2026-12-16; sha256 5d0c29b0…c24827f, the file
   fafnir loaded as `ff49-v1` and the census read). **Done 2026-12-17 (0.19.0):** the map
   is built, `maps/industry_map.csv`, 26 model industries (ADR 0004, amendment
   2026-12-17), named by the owner's labels since 2026-12-18 (amendment 2026-12-18).
4. **The ESTU's vendor categories** (`EstuRule.common_stock_categories` since M4b) are
   to be checked against the warehouse's vocabulary.
5. **Timing on real reads**: the engine's time above excludes reading; fafnir's
   `scripts/time_panel_reads.py` measures that side on the host. The census measured
   it: about 7.6 minutes a month on fu 0.14.0 with fafnir 3.42.1 to 3.49.0 (fu#32,
   rtrimble13/fafnir#428); 0.15.0's read-ahead is not yet measured on the host.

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
2. A review of the pilot's diagnostics with the owner, including the descriptor weights,
   the question of return trimming, and pre-2004 NASDAQ volume: it double-counts
   dealer trades (Gao and Ritter 2010), and Liquidity's turnover uses raw volume
   (`fu.descriptors._turnover`), so the review decides whether the full backfill needs a
   rule first. The pilot year cannot show it.
   **Gate (M4b): the ESTU attribute measurement is reviewed before the full backfill.**
   `scripts/measure_estu_attributes.py` over the pilot year reports the ESTU
   security-dates on which the filer rule and the category rule disagree and the
   factor-return difference, and, with fafnir's snapshot, the securities whose
   attributes changed. A material difference stops the backfill for a decision.
   `scripts/compare_french_factors.py` sets the model's market, size, value and
   momentum returns over the pilot against Kenneth French's published Mkt-RF, SMB, HML
   and Mom: daily and monthly correlation, slope, volatility and the expected sign. It
   sets no pass mark; the review judges.
3. An independent audit: a reviewer with no part in writing the estimation code checks it
   against the methodology and the point-in-time rules.
4. The full history from 1999-01-04, in resumable chunks.

Exit criteria: audit findings closed; the full backfill completes within the budget;
measured disk and memory use are reported against the estimates.

The first real run (2026-12-18, fu#45): a month took 11 minutes and 3.8 GB against 1.4
minutes and 2 GB. 0.20.0 logs each stage's time and memory (`--log-stages`); 0.21.0
brings a month on a fixture shaped like the real reads to 1.6 to 1.7 GB with the same
outputs. The pilot waits on the host re-run of a 2025 quarter with `--chunk year`
under `MemoryMax=2G` (docs/performance-budgets.md). That ran on 0.21.2 (2026-12-18), and
the full year 2025 on 0.22.0 (2026-12-19): 15 minutes 21 seconds, peak 1,985 MiB under
2 GB, about 7 hours projected for the full history. The owner raised the backfill's cap
to 4 GB the same day for headroom; the daily run stays at 2 GB.

**The pilot (2026-12-20).** `us_equity_v1` version 1 was loaded for 1999 and reviewed
with the owner:
- **The ESTU gate found a material difference** (236 securities). Version 2 fixes the
  filer forms (ADR 0003, amendment 2026-12-20; fu 0.23.0), and its gate run leaves
  only the stated successor-CIK limitation.
- **The four review questions were decided** (ADR 0008, amendment 2026-12-20): 5 MADs
  kept, with the alert judged per style (0.24.0); no return trimming, with
  `share_high_cooks` reviewed by year after the full history; the descriptor weights
  as published; value as book-to-price alone.
- **Pre-2004 NASDAQ volume** (ADR 0005, amendment 2026-12-20): version 2's Liquidity
  divides NASDAQ volume by Gao and Ritter's (2010) divisors, by the security's exchange
  today (0.25.0).

Version 2 (`832fb34c…`) was published by the owner and synced into fafnir on
2026-12-20, and its 1999 pilot started the same day.

**Version 2's pilot (loaded 2026-12-21).** One `factor_return_outlier`: Dividend Yield
+6.52% on 1999-11-26 (t = 51), from one liquidating REIT (MGI Properties) whose
distributions the cash-flow statement holds as dividends, and whose $4.50 distribution
fafnir held one session late (corrected 2026-12-21). The owner decided a cap (ADR 0005,
amendment 2026-12-21): version 3's Dividend Yield reads `dividend_to_price_capped`,
missing above 25% of cap (0.26.0; `bb81d205…`, a draft).

Version 3 was published by the owner and synced into fafnir on 2026-12-21 (14:24 UTC),
and its 1999 pilot was loaded the same day (fafnir ingestion run 2153): on 1999-11-26
Dividend Yield returns +0.04% (t = 0.55; largest Cook's distance 0.53), and the cap
raises Dividend Yield's imputed share over 1999 from 1.28% to 1.43%. The only load
warning left is the IUSACELL coverage hole every version has.

Version 3's pilot was reviewed on 2026-12-21. Against French's factors and in its
diagnostics it is version 1's or better. The review found that Dividend Yield was not
winsorized at all from 1999-07-01: half the ESTU paid nothing, so the MAD was 0. The
owner decided on version 4 (ADR 0008, amendment 2026-12-21), which winsorizes the
style among the payers (`winsor_among_nonzero`, 0.27.0), and on the winsor alert's own
thresholds for Profitability, Investment and Leverage (diagnostics configuration
version 3).

Version 4 was published on 2026-12-21 (19:00 UTC) on the owner's authorization, by the
agent on the host through `fu-host` (fu#60; fafnir ADR 0010, amendment 2026-12-21), and
synced into fafnir; the published files match a rehearsal of the same steps byte for
byte. Its 1999 pilot was loaded the same day (fafnir ingestion run 2154) and reviewed:
no diagnostic breaches (version 3: 558); Dividend Yield winsorized at about 1.5% of the
covered names every day (version 3: 11-34% in the first half, none from July); fit and the
French correlations unchanged or better (HML 0.231). Leverage's new threshold (0.16)
is the thin one, 1.7 points above 1999's highest daily rate. The owner decided to take
version 4 forward.

**Step 3, the audit of 0.27.0 (2026-12-21, fu#67).** Two fresh reviewers and a verifier:
no critical or major finding, eleven minor, none changing the full history's numbers as
it will be run. R1-1 and R1-2 are recorded (ADR 0004, amendment 2026-12-21: version 1's
census stands for versions 2 to 4). The owner chose the guards for the long run before
step 4: R2-1, R2-5, R2-6 and R1-3 in 0.28.0 (ADR 0006 and ADR 0004, amendments
2026-12-22); R2-2, R2-3, R2-4, R2-7 and R2-8 in 0.29.0 (ADR 0009, ADR 0008 and ADR
0005, amendments 2026-12-22: a model file's hash covers duplicates, a missing hash and
the descriptors' definition versions; a reproduction under another configuration exits
6; diagnostics configuration version 4 corrects `cumulative_return_year` and
`winsor_hit_rate_mean`; no number or hash changes). The 1999
dividends over 10% of the price with no ex-date drop were classified and the misdated
and spurious ones repaired in fafnir (2026-12-21).

**Step 4, the full history (2026-12-24, fu#71).** Version 4 was computed on the host from
2000 to 2026 in about five hours with 0.29.0; 1999 is the pilot of 2026-12-21. Five price
repairs landed in years already computed while it ran. 0.30.0 adds `fu backfill
--recompute` (ADR 0006, amendment 2026-12-25), which fu did not have.

Loaded in fafnir by 2026-12-25 (28 yearly runs, 1999 to 2026), then recomputed from 1999
with 0.30.0 and loaded again the same day.

The recomputed history's diagnostics were reviewed 2026-12-27 (fafnir#512, H1):

- **A price fault, fafnir#515.** Three splits that never happened make Symantec's market
  cap 54.5 times too large until April 2011. The model weights by cap, so the history is
  distorted from 1999 to early 2013, most clearly the software industry and Liquidity.
- **The alert limits, set on 1999 alone, were too low** (14,055 breaches). 0.31.0 sets
  them on the full history and judges `max_cooks_distance` (ADR 0008, amendment
  2026-12-27).

The prices were repaired, and the history recomputed from 1999 with 0.31.0 (28 yearly
runs, 1999-01-04 to 2026-12-23) and loaded, on 2026-12-27. Under the new limits 337
diagnostic rows are breached: 324 bias statistics, and 13 days of `max_cooks_distance`
above 3, the largest 6.30 on 2022-09-01. The highest value in 2005 fell from 19.1 to 1.7.

Next: the owner reviews those diagnostics, compares the two histories and decides the
promotion. The first fully observed dates are recorded from the new history (`fu registry
export --runs`).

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

R-IDs: R10, R13. Scoped 2026-12-25 with fafnir's part (rtrimble13/fafnir#508 to #512).

| Work | Issue | Status |
|---|---|---|
| The README and the documentation index describe fu as built | #73 | done |
| Usage guides ([`docs/guides/`](docs/guides/README.md)): running and reproducing, diagnostics, attribution and risk from Python. Adding a factor is the [runbook](docs/runbooks/add-factor.md)'s | #74 | done; `tests/test_guides.py` runs every example |
| The [methodology guide](docs/methodology.md) completed: its text for version 4 (`tests/test_methodology.py` holds its tables to the model file); then each factor's first fully observed date and a worked example from the real history | #75 | done 2026-12-30 (`tests/test_methodology.py` holds the example to its arithmetic); recording the dates in the factor registry, with `fu registry export --runs`, is open on the host |
| fu's rows of the project's traceability matrix, and the handover checks | rtrimble13/fafnir#511, rtrimble13/fafnir#512 | fafnir's |

Exit criteria: every example in the guides runs in CI or against the fixture; the
methodology states the measured numbers.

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
- **A wider factor library**: planned, and approved on 2026-12-20, as the
  [factor library expansion](#next-the-factor-library-expansion) below.
- **Other index constructions**: quintile long-short and investable portfolios on the
  same factors.
- **A statistical (PCA) model family**: the `model_family` field is reserved for it.
- **Return trimming and alternative regression weights**, if the pilot review calls for
  them.
- **C++ kernels**, only if a measured run misses a budget.
- **Extraction of the generic regression diagnostics** into their own package, when a
  second consumer exists.

## Next: the factor library expansion

Approved by the owner on 2026-12-20; not started. It follows this project and changes
none of its milestones. The plan, with its order, dependencies and gates, is fafnir's
[`doc/plans/factor-library-roadmap.md`](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/factor-library-roadmap.md);
the evidence for every candidate is its
[research report](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/factor-library-research.md).
Every candidate goes through the add-factor skill, and every change to the model is a
new model version that only the owner promotes (ADR 0009). Versions 2 and 3 of
`us_equity_v1` are the M9 pilot's, so FL-1's version takes the next free number.

fu's part:

| ID | What fu builds | Depends on |
|---|---|---|
| FL-0 | Verify the formulas and vendor definitions FL-1 needs against primary sources (the research could not reach most of them) | — |
| FL-1 | Batch A from today's inputs. New-style candidates, at most three promoted: Earnings Quality (cash-flow accruals), Earnings Momentum (SUE, quarterly ΔROA), Industry Momentum (relative to the model industry), Earnings Variability. Variants of existing styles: ROA, margin and turnover in Profitability; residual momentum and moving-average distance in Momentum; industry-adjusted and volatility-scaled Short-Term Reversal; sales-to-price in Value; Amihud in Liquidity. Cheap tests: Non-linear Beta, the Frazzini-Pedersen beta | M9's full history loaded; M10 nightly |
| FL-2 | `fu.data` reads the further statement items and daily open/high/low that fafnir's `duk` serves; each new input in `KNOWN_INPUTS`, the leakage test and the manifest's lineage | M12; fafnir's half |
| FL-3 | Batch B: EBITDA/EV and FCF/EV, cash-based profitability, ΔNOA, capex and inventory growth, net debt issuance, the Payout Yield redesign, interest coverage, range-based volatility | FL-1's version published; FL-2 |
| FL-4 | `MAX_LOOKBACK_SESSIONS` to about 1,260, with an ADR and a measured budget under the daily 2 GB cap; Long-Term Reversal, composite issuance, full-window residual momentum | FL-3 |
| FL-5 | A Short Interest style from fafnir's FINRA archive; implied-volatility descriptors with the options expansion | about three years of archive; the options expansion |

Two questions for FL-1's first change: whether a descriptor may declare the model
industry (Industry Momentum and the industry-adjusted reversal need it), and whether
`fu.data` serves quarterly values as first reported (SUE's q−4 comparator leaks if
not). Earnings Quality, FL-1's first candidate, can be the real factor that M10's
end-to-end add-factor run needs.

Declined as styles, with reasons in the research report: distress scores, F-score and
QMJ composites, downside beta, classic trader indicators (RSI, MACD, stochastics,
Bollinger bands, OBV and their kin, which Momentum and Short-Term Reversal already
span), skewness, ROIC, ESG. Fast factors (1-day reversal, Seasonality) wait for an
optional trading-horizon variant.

## Operation Fafnir: Economic Indicators

**Status: approved at Gate B, 2026-12-06; EI-7's indicator read (EI-7.4) built in 0.9.0,
its generic time-series layer (EI-7.1 to 7.3) in 0.10.0, and its macro layer and the
`fu macro` commands (EI-7.5, 7.6) in 0.11.0, and the robust Bai-Perron (#25) in 0.12.0;
and EI-14's code in 0.16.0 to 0.18.0; #25's comparison with Bai and Perron's published
table is done (closed). Open: EI-7.7, after M9, and EI-14's run on the warehouse, the
owner's review and the first publication (#22).** The owner's words: "Drop the probit;
approve the rest of Gate B." The decisions are recorded
[below](#gate-b-decisions-2026-12-06). The GitHub milestones and issues exist (see
[Issues](#issues)). Milestone and requirement ids are the operation's
master ids (EI-…), defined in its
[master roadmap](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-indicators-master-roadmap.md)
in rtrimble13/fafnir, with the Gate A decisions in fafnir's
`doc/plans/indicators-decision-brief.md`.

The operation stores U.S. leading, coincident and lagging indicators, with every
vintage, in fafnir, read point in time through `duk macro`. Gate A gave fu three things
(Q4 b, Q12 fu, Q12 regime):

- **diagnostics now**: a generic time-series layer and a macro layer (EI-7);
- **a statistical regime model**, Markov switching on fafnir's composites, estimated in
  fu and stored in fafnir nightly (EI-14, fu's part);
- **optionally, later, a macro style factor** through the add-factor workflow, only if
  the diagnostics show it adds explanatory power (EI-L1). No time-series model family.

Decisions: [ADR 0011](docs/adr/0011-indicator-diagnostics-in-two-layers.md) and
[ADR 0012](docs/adr/0012-business-cycle-regime-model.md), both **accepted** at Gate B
(2026-12-06).

Requirement ids used here: EI-R3 minimal look-ahead and the leakage test; EI-R4
lineage; EI-R6 statistical diagnostics for factor modelling; EI-R8 documentation; EI-R9
automation, agent-operable; EI-R10 thoughtful tests; EI-R11 planning artifacts; EI-R12
skills; EI-R15 scope boundaries (no forecasting models, no paid data).

### Milestones in this repository

| ID | Milestone | Depends on | Status |
|---|---|---|---|
| [EI-7](https://github.com/rtrimble13/fu/milestone/1) | Indicator diagnostics: `fu.diagnostics.timeseries` and `fu.diagnostics.macro`, the `fu macro` commands, the leakage test extended to indicators | generic layer: nothing (Gate B approved). Macro layer: fafnir EI-4, EI-6. Real data: fafnir EI-8, fu M9 | indicator read built (0.9.0, #15); generic layer built (0.10.0, #12 to #14); macro layer and `fu macro` built (0.11.0, #16, #17); robust Bai-Perron built (0.12.0, #25; checked against Bai and Perron's table); the warehouse run (EI-7.7, #18) open |
| [EI-14](https://github.com/rtrimble13/fu/milestone/2) | The regime model, fu's part: a new model kind, the estimator, the run artifact, `fu regime` commands, evaluation and the owner's first publication | EI-7's generic layer; fafnir EI-4, EI-6, EI-13, fafnir ADR 0036 and its regime contract | built: the estimator (0.16.0), the model kind and the runs (0.17.0), `fu regime evaluate` (0.18.0); open: the report on the warehouse and the owner's review and publication (#22) |
| [EI-L1](https://github.com/rtrimble13/fu/milestone/3) | Optional, later: a macro style factor through the add-factor workflow, in a new model version | EI-7's evidence, reviewed by the owner (EI-7.7) | named, not scheduled; no issue unless EI-7.7 finds added power |

The fafnir milestones fu waits on: **EI-4** the mart panels (as-of, latest and the
session and month-end grids, with availability applied and transforms within one
vintage); **EI-6** `duk macro`, in particular its *library* reads, which are what
`fu.data` calls; **EI-8** the backfill, for any result on real data; **EI-13** the
composites; and fafnir's part of **EI-14**: ADR 0036, the regime manifest schema, the
loader and table, DQ and the nightly unit. fu's own **M9** (the factor-return history
from 1999) is needed before EI-7 means anything on real data.

### EI-7 — Indicator diagnostics

**Status: deliverable 1, the generic layer, built in 0.10.0** (EI-7.1 to 7.3, issues #12
to #14): `fu.diagnostics.timeseries`, with every choice ADR 0011 left open recorded in
its [amendment of 2026-12-09](docs/adr/0011-indicator-diagnostics-in-two-layers.md#amendment-2026-12-09-what-building-the-generic-layer-fixed).
Each procedure is matched to a published or independently computed reference value, and
to statsmodels (test-only) where it covers it. Deliverables 4 and 5, the indicator read
and the leakage test, were built in 0.9.0 (EI-7.4, #15; ADR 0011's EI-7.4 amendment).
Deliverables 3 and 6, the macro layer and `fu macro`, were built in 0.11.0 (EI-7.5 and
7.6, #16 and #17), with every choice and open item in ADR 0011's
[amendment for them](docs/adr/0011-indicator-diagnostics-in-two-layers.md#amendment-2026-12-09-ei-75-and-76-as-built)
and the commands as built in ADR 0010's amendment of 2026-12-09. The HAC-robust
Bai-Perron (#25), which comes before any break date is acted on, was built in 0.12.0 and
is what `fu macro series` reports
([ADR 0011, amendment for #25](docs/adr/0011-indicator-diagnostics-in-two-layers.md#amendment-2026-12-09-the-robust-bai-perron-25));
it reproduces Perron's own code on the real rate, and Bai and Perron's own table for it
(Table 8 of the 1998 working paper) in its dates, number of breaks, verdicts and regime
means, with the statistics within 2.8%. Still open: EI-7.7 (#18), the
first run on the warehouse and the owner's review.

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
2. **No new runtime dependency.** fu has numpy, scipy, pandas, pyarrow and jsonschema.
   The layer is written on numpy and scipy, with critical-value tables held in the
   module and cited. *Decided at Gate B:* statsmodels is a **test-only** dependency,
   used by tests as an independent reference for the six procedures it covers (HAC,
   ADF, KPSS, Granger, Benjamini-Hochberg, CUSUM). It is added to `pyproject.toml`'s
   `dev` extra by the first issue that uses it (EI-7.1), and no module under `src/`
   imports it.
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
   next-session rule; transforms come from fafnir, within one vintage. Reads are
   strict by default (fafnir ADR 0032): a `lag_rule` value is excluded only as of
   dates before its `realtime_start`, and including it there is an option keyed on
   fafnir's per-value flag `dated_by_rule`. The minimum fafnir version is checked for
   this read only, so the factor pipeline never waits on the indicators release.
5. **The leakage test extended in the same commit as the read** (invariant 1): new
   observations after the cut, a revision of a pre-cut observation published after
   it, a value published on the cut date itself, and `lag_rule` values in their window
   before `realtime_start`, each leaving
   every macro diagnostic as of the cut unchanged.
6. **On demand in v1**, through the `fu macro` group (below). Results are research
   outputs with a provenance file, not run artifacts; fafnir does not load them.

Command surface (approved at Gate B; non-interactive, `--format json`, ADR 0010):

| Command | What it does |
|---|---|
| `fu --format json macro series --indicators ID,... (--real-time \| --as-of D \| --latest) --from D --to D (--dsn DSN \| --fixture DIR) --out DIR [--report F]` | The indicators' own properties: ADF, KPSS, AR(1) half-life, breaks, concordance with NBER states (labelled ex post) |
| `fu --format json macro betas --indicators ID,... --from D --to D --window MONTHS (--artifact RUN ... \| --dsn DSN --model M@V) [--securities] --out DIR` | Rolling macro betas of factor returns, raw and shrunk; with `--securities`, candidate security-level betas with coverage, dispersion and collinearity against the styles |
| `fu --format json macro predict --indicators ID,... --horizons 1,3,12 --from D --to D ... [--compare-revised] [--seed N] --out DIR` | Predictive regressions in real time, out-of-sample evaluation, multiple-testing control; `--compare-revised` reruns on latest data and reports the difference |
| `fu --format json macro premia (--label-rule F \| --regime-artifact RUN ... \| --nber) --from D --to D ... --out DIR` | Mean factor returns by state, with the label's kind stated (`--nber` is ex post) |

As built (0.11.0; ADR 0010's amendment of 2026-12-09), every indicator is
`CODE:TRANSFORM` with no default transform, `--lags` is required, `--seed`,
`--block-length` and `--n-boot` are required wherever Romano-Wolf runs, `predict`
requires `--se` and `--min-window`, `--nber` takes the label's code (`USREC` or
`USRECM`), and every command takes `--dry-run`; `--regime-artifact` is planned for EI-14
(exit 1, `not_implemented`).

Every command also takes `--include-lag-rule` (off by default; includes values
`dated_by_rule`, that is `lag_rule` values before their `realtime_start`, and marks every
result).
Exit codes are fu's: `0` ok; `2` usage; `3` input unavailable or invalid (no vintage at
a required date, a value `dated_by_rule` without the option, too few observations, fafnir
too old); `4` an output invariant failed. `5` is not used: v1 judges no thresholds.
Not `fu diagnose macro`: `fu diagnose ARTIFACT`'s positional path is called by the
daily pipeline (invariant 9).

Exit checks:

- The import-isolation test holds `fu.diagnostics.timeseries`; it fails if the module
  imports fu.
- Each procedure matches a published or independently computed reference value, cited
  in its test, and statsmodels' result where it covers the procedure (test-only).
  Seeded procedures give identical results run twice.
- The extended leakage test passes, and fails if the availability rule is applied a
  session early or a transform is taken across vintages.
- On a fixture with planted revisions, the real-time against revised comparison
  reports the planted difference.
- One interface test per `fu macro` command: its JSON shape and exit codes.
- On the host (owner:operator): each command once over the warehouse, timed against
  the budget below; the report reviewed with the owner; its conclusion on added
  explanatory power recorded here, which decides whether EI-L1 opens.

Budget (approved at Gate B; an estimate until measured): each `fu macro` command over
the full history in under 30 minutes and under the 2 GB cap; security-level betas, the
heaviest, in monthly chunks.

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
   record and the lineage of every read. No forward-projected (predicted next-period)
   probability is ever produced (EI-R15). The input is the coincident composite
   alone (Gate B). `fu regime backfill --from D --to D` runs each as-of date at which
   an input's usable vintage changed, resumably. `fu run reproduce` reproduces a regime
   run (exit 6 on a mismatch).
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

Budget (approved at Gate B; an estimate until measured): one as-of date in under one
minute and under 0.5 GB; the backfill of the real-time series in under one hour.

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

### Issues

Opened on 2026-12-06, after Gate B, each on its GitHub milestone. Every issue that
changes `src/` raises the version with `make bump` and writes its `CHANGELOG.md` section
(a minor release while fu is 0.y.z), and passes `make check`. fu's one label,
`owner:operator` (as fafnir's), marks the issues that need the owner or the host.

EI-7 ([milestone](https://github.com/rtrimble13/fu/milestone/1)):

- [#12](https://github.com/rtrimble13/fu/issues/12) EI-7.1 Generic time-series layer: inference, stationarity, persistence, causality
- [#13](https://github.com/rtrimble13/fu/issues/13) EI-7.2 Generic layer: forecast evaluation, cycles and multiple testing
- [#14](https://github.com/rtrimble13/fu/issues/14) EI-7.3 Generic layer: structural breaks
- [#15](https://github.com/rtrimble13/fu/issues/15) EI-7.4 Indicator reads in `fu.data`, the fixture panel, and the leakage test
- [#16](https://github.com/rtrimble13/fu/issues/16) EI-7.5 Macro betas, coverage, dispersion and collinearity; `fu macro betas` and `fu macro series`
- [#17](https://github.com/rtrimble13/fu/issues/17) EI-7.6 Predictive regressions, real-time against revised, and premia; `fu macro predict` and `fu macro premia`
- [#18](https://github.com/rtrimble13/fu/issues/18) EI-7.7 First macro diagnostics on the warehouse, and the owner's review (`owner:operator`)

EI-14 ([milestone](https://github.com/rtrimble13/fu/milestone/2)):

- [#19](https://github.com/rtrimble13/fu/issues/19) EI-14.1 The Markov-switching estimator
- [#20](https://github.com/rtrimble13/fu/issues/20) EI-14.2 The regime model kind: model files, hash and publication
- [#21](https://github.com/rtrimble13/fu/issues/21) EI-14.3 Regime runs and artifacts: `fu regime compute` and `backfill`
- [#22](https://github.com/rtrimble13/fu/issues/22) EI-14.4 `fu regime evaluate`, and the first version's review and publication (`owner:operator`)

EI-L1 ([milestone](https://github.com/rtrimble13/fu/milestone/3)) has **no issue**. Its
draft below stays a conditional draft: it is filed only if EI-7.7 finds that a macro
beta adds explanatory power net of the model, and closed with EI-7.7's record otherwise.

**EI-L1 A macro style factor (conditional draft; filed only if EI-7.7 finds added power)**

- Goal: one macro-sensitivity factor through the add-factor skill: research
  descriptor, evaluation, ADR, new model version.
- Acceptance: the add-factor skill's checks (leakage, a value by hand, `fu factor
  evaluate` net of the model); the production hash unchanged until the owner
  publishes; any change to the engine's inputs or lookback made first, under its own
  ADR.
- Dependencies: EI-7.7. Milestone: EI-L1. R-IDs: EI-R6, EI-R12; R9.
- Files: per the add-factor skill. Docs: per the add-factor skill.
- Labels: `owner:operator` (publication and any full-history load).

### Gate B decisions (2026-12-06)

The owner approved Gate B on 2026-12-06: "Drop the probit; approve the rest of Gate B."
The questions this roadmap put to Gate B, answered:

1. **statsmodels**: allowed as a **test-only** dependency, an independent reference for
   the procedures it covers (HAC, ADF, KPSS, Granger, Benjamini-Hochberg, CUSUM). The
   runtime stays numpy and scipy (ADR 0011, decision 2). `pyproject.toml` changes with
   EI-7.1, not before.
2. **The regime model's first input**: the coincident composite alone, as recommended
   (ADR 0012, decision 4).
3. **`lag_rule` values: answered by fafnir.** fafnir's ADR 0032 (vintages and
   availability, accepted at Gate B) settles it: a `lag_rule` row is excluded under
   strict reads only for as-of dates before its `realtime_start`, the real first
   vintage. From that date on it is an ordinary vintage, and reads carry a per-value
   flag, `dated_by_rule`, true when a value is served before its `realtime_start`. fu
   reads strict by default and keys its option and its refusals on that flag (ADR
   0011, decision 12; ADR 0012, decision 16).
4. **The `fu macro` command group** in place of `fu diagnose macro`: approved (ADR 0011,
   decision 15).
5. **The budgets**: approved as proposed; they remain estimates until measured at
   EI-7.7 and EI-14.3.

Decided for the whole operation at the same gate, and binding here:

- **No recession probit.** The owner dropped it. No probit is built, in fu or anywhere
  else; alpha-tango's `recession-indicators` reports the real-time Sahm rule, the
  term-spread inversion history as known at `T`, the composites, the filtered regime
  probability and a lead/lag table labelled as measured on revised data. EI-R15
  stands: nothing in fu forecasts, and the regime model never produces a
  forward-projected probability (ADR 0012, decision 13).
- ADRs 0011 and 0012 move to Accepted, keeping their numbers.
