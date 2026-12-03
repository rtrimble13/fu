# Changelog

What changed in each release of fu. Every version that reaches `main` is a release
([ADR 0001](docs/adr/0001-standalone-python-package.md)); the section for a version
is the text of its GitHub release. Write changes under `[Unreleased]` as you make
them; `make bump` turns that section into the release's dated one.

## [Unreleased]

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
