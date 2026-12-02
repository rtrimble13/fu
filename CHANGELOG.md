# Changelog

What changed in each release of fu. Every version that reaches `main` is a release
([ADR 0001](docs/adr/0001-standalone-python-package.md)); the section for a version
is the text of its GitHub release. Write changes under `[Unreleased]` as you make
them; `make bump` turns that section into the release's dated one.

## [Unreleased]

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
