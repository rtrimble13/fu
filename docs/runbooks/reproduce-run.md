# Runbook: reproduce a run

A past result is reproduced by re-running its manifest (ADR 0006, ADR 0009 decision 9),
not by reading superseded values.

```bash
fu --format json run reproduce RUN_DIR/manifest.json --dsn "$DSN" \
   --sic-map ... --industry-map ... --state-dir STATE_DIR [--model-file models/NAME-V.json]
```

- The model is the built-in one unless the run was of a version `fu model new` made:
  then give its model file (a model file edited since, or one with no `config_hash`, is
  refused before anything is computed). A configuration that does not hash to the
  manifest's `config_hash` is reported as a mismatch (exit 6) before anything is
  computed, for a later chunk as for the first, never compared as if it were the same
  model.
- Exit 0: identical. Exit 6: a mismatch, listed in the JSON; the usual cause is source
  data revised since the run (the lineage blocks say which reads moved).
- A run that did not start on the model's first session needs the state the run before
  it left, in `--state-dir`. A run whose years were recomputed since still finds it: the
  state is looked up by the sha256 the manifest records (ADR 0006, amendment 2026-12-25).

To check that a run's index levels follow its factor returns, without re-running:

```bash
fu --format json index rebuild RUN_DIR [MORE_RUN_DIRS ...]
```
