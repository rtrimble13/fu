# Changelog

What changed in each release of fu. Every version that reaches `main` is a release
([ADR 0001](docs/adr/0001-standalone-python-package.md)); the section for a version
is the text of its GitHub release. Write changes under `[Unreleased]` as you make
them; `make bump` turns that section into the release's dated one.

## [Unreleased]

## [0.4.0] - 2026-12-03

Diagnostics and the analysis library (roadmap milestone M8).

- `fu.diagnostics.regression`, the generic layer (nothing imported from fu): variance
  inflation, the condition number, Koenker's Breusch-Pagan, Ljung-Box, autocorrelation,
  leverage and Cook's distance, weighted or not.
- `fu.diagnostics.factor`: ADR 0008's catalogue, computed in every run and written to
  `diagnostic.parquet` as summaries per date and per run (exposures, the regression,
  factor returns, index consistency, and ADR 0007's bias statistics for the factors and
  two test portfolios). Thresholds are a versioned diagnostics configuration: outside
  the model's hash, recorded in the manifest as a `fu_diagnostics` input and part of the
  run id. Every diagnostic row now has a `breached` value (rows written before had none).
- `fu diagnose <artifact> [--report PATH] [--diagnostics FILE]`: breaches as JSON, a
  Markdown report, exit 5 on a breach. `fu compute`, `fu backfill` take `--diagnostics`;
  `fu run reproduce` re-uses the configuration the original recorded.
- `fu.analysis`: performance attribution (factor, specific and unattributed parts,
  linked by Carino's method, exact), risk decomposition (by factor and by security,
  adding to the total variance) and candidate-factor evaluation (residualized against
  the model; IC and rank IC by horizon, quantile spread, return net of the model,
  incremental R-squared, VIF, turnover). `fu factor evaluate` runs the last against an
  artifact. `fu.artifacts.reader` reads an artifact back for them.
- The run's computed values are unchanged; its diagnostic rows and run ids are new, so
  this is a minor release.

## [0.3.0] - 2026-12-03

The estimation engine, the risk model and run artifacts (roadmap milestone M5). fu now
computes a model end to end and publishes it in fafnir's artifact contract.

- `fu.estimation`: one day's constrained WLS (weights the square root of cap, the
  cap-weighted industry returns summing to zero), factor returns with standard errors
  and t-statistics, regression statistics, pure-factor portfolio weights and specific
  returns; absent factors reported, never zero; a data-error screen.
- `fu.risk`: EWMA factor covariance over complete sessions (half-life 126, from 252
  sessions) and EWMA specific risk (half-life 84, from 63 returns) with a flagged
  structural fallback. `fu.indices`: pure-factor index levels from 100.
- `fu.run`, `fu.state`, `fu.reproduce`, `fu.artifacts.writer`: a run publishes one
  artifact (descriptor and exposure datasets, the five small files, the manifest) and
  stores the state the next run starts from; the run id is derived from the inputs, so
  a repeated run publishes nothing new.
- Commands: `fu compute`, `fu backfill` (resumable), `fu run reproduce` (exit 6 on a
  mismatch) and `fu registry export`.
- The model configuration gains the estimation and risk parameters, a version label,
  and the exposure files' storage rule: a transformed column only for the orthogonalized
  styles, the others recovered from the final value and the date's re-standardization
  constants in `diagnostic.parquet`.
- Tests: synthetic recovery, the estimation invariants, the risk model against hand
  EWMAs, the artifact contract, chunked and daily runs equal to one run, point-in-time
  leakage end to end, reproduction, and recovery of every transformed exposure by the
  storage rule. `scripts/time_run.py` times a synthetic year and sizes its artifact.

## [0.2.0] - 2026-12-03

The exposure engine (roadmap milestone M4). fu computes raw descriptors and the 14 v1
style exposures, industries and the estimation universe from fafnir's bulk reads. It
does not yet estimate factor returns or write run artifacts (M5).

- `fu.data`: the reads behind one interface. `DukSource` calls fafnir's bulk panel reads
  (fafnir 3.18.0 or later, installed beside fu on the host); `FixtureSource` serves the
  same tables from Parquet for tests. Each read's columns are checked against the
  contract and its lineage block kept.
- `fu.fundamentals`: statement values as known on each date, from the version with the
  latest knowledge date on or before it; TTM flows, latest and year-ago stocks, and
  five-year growth, with share counts put in one share terms across splits.
- `fu.industries`: SIC codes as of each date, through a Fama-French map file to model
  industries; `build_industry_map` merges thin industries into named neighbours.
- `fu.universe`: the coverage universe, the monthly ESTU with its size hysteresis
  carried between runs, and delisting returns by reason and venue, on the session the
  delisting is known.
- `fu.descriptors`: a registry of descriptors, each declaring inputs and lookback, and
  the v1 set (ADR 0005 and its amendment).
- `fu.exposures`: winsorize, standardize, combine, orthogonalize, impute and
  re-standardize, one date at a time; `build_exposures` runs a month per chunk.
- The golden fixture (48 securities, 60 output sessions) with its expected exposures,
  and tests for the ESTU moments, orthogonality, point-in-time leakage, chunking,
  descriptors checked by hand, delisting returns and the industry maps.
- `scripts/compare_fundamental_panel.py` (fu against fafnir's screening panel) and
  `scripts/time_exposures.py` (one synthetic year, timed).

## [0.1.0] - 2026-12-02

The scaffold (roadmap milestone M1). Nothing is computed yet.

- The `fu` package and command, installable with pip on Linux, Python 3.11 or later.
- `fu --version`, and `--format json` output with the exit-code table of ADR 0010.
- `fu manifest validate`: checks a run manifest against the artifact contract
  (contract version 1) that fafnir's factor loader reads. The schema, and the
  registry-file schema beside it, are copies of fafnir's authoritative files.
- `fu.artifacts.config_hash`: the hash that identifies a model version to fafnir,
  taken over the model document (configuration plus factor list).
- The command surface of ADR 0010 (`compute`, `backfill`, `diagnose`, `factor`,
  `model`, `index`, `run`) is present and reports the milestone that delivers each
  command; none of them does anything yet.
- Every module of the planned layout exists; unbuilt functions raise
  `NotImplementedError` naming their milestone.
- Release automation: one version literal, `make bump`, a version gate in CI, and a
  tag and GitHub release on merge to `main`.
- The model hash writes a number with an integral value as an integer, so `5.0`
  and `5` are one number with one hash; a factor's absent or null optional fields
  hash as their defaults; the manifest's `summary` refuses unknown keys.
