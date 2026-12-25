# Running the model

`fu compute` calculates one range of dates and writes a **run**: a directory of Parquet
files with a `manifest.json` that says what was computed, by which code, from which
data. `fu` never writes to the warehouse; fafnir loads the directory.

Run these from a checkout, after `scripts/bootstrap.sh` and with its environment active
(`. .venv/bin/activate`).

## Set up

A run needs three things besides its data: the SIC to Fama-French map, the map from
those to the model's industries, and a directory for its state. The example also
overrides three model settings, because the fixture is short: it starts the model on the
fixture's first date, and shortens the history the risk model waits for (252 and 63
sessions in the real model).

```bash
export G=tests/fixtures/golden
export W=$(mktemp -d)
echo '{"start_date": "2020-03-25", "factor_cov_min_sessions": 20, "specific_min_obs": 20}' > $W/model.json
export MODEL="--sic-map $G/siccodes_synthetic.txt --industry-map $G/industry_map_synthetic.csv --config $W/model.json"
```

## Compute a run

```bash
fu --format json compute --fixture $G $MODEL --run-type research --allow-dirty \
   --from 2020-03-25 --to 2020-05-29 --state-dir $W/state --out $W/runs > $W/first.json
```

`--format json` goes before the command, and prints one JSON object. Its `artifact` is
the run's directory:

```bash
export RUN=$(python -c "import json, os; print(json.load(open(os.environ['W'] + '/first.json'))['artifact'])")
ls $RUN
```

| File | Holds |
|---|---|
| `manifest.json` | the model version and its hash, the code version, what was read, every file's checksum |
| `exposure/` | per security and date: exposures, industry, returns, specific return and risk |
| `descriptor/` | the raw descriptors behind the exposures |
| `factor_return.parquet` | each factor's return, standard error and t-statistic |
| `factor_covariance.parquet` | the factor covariance, once there is enough history |
| `index_level.parquet` | the factor indices |
| `regression_stat.parquet`, `diagnostic.parquet` | the regression's fit, and the [diagnostics](diagnostics.md) |

`--run-type research` is for trying things. `daily` and `backfill` runs are the ones
fafnir serves; they refuse a checkout with uncommitted changes, which `--allow-dirty`
permits for research only.

## Continue it

A run leaves its state in `--state-dir`, and the next run starts from it: the risk
model's sums, the index levels and the estimation universe carry on. Give the same model
and the next session.

```bash
fu --format json compute --fixture $G $MODEL --run-type research --allow-dirty \
   --from 2020-06-01 --to 2020-06-16 --state-dir $W/state --out $W/runs > $W/second.json
```

A run that starts after the model's first session and finds no state for the session
before it is refused (exit 3), rather than started from nothing.

For a long history use `fu backfill`, which does this chunk by chunk and skips the
chunks already done when it is run again. `--recompute` computes them again after the
warehouse's data was repaired ([ADR 0006](../adr/0006-data-through-duk-results-as-run-artifacts.md)).

## Check it

That the index levels follow from the factor returns, across both runs:

```bash
fu --format json index rebuild $W/runs/*
```

That the run can be reproduced. This computes it again from its manifest and compares
every value:

```bash
fu --format json run reproduce $RUN/manifest.json --fixture $G $MODEL \
   --state-dir $W/state --allow-dirty
```

It exits 0 when they match and 6 when they do not. On real data the usual cause of a
mismatch is that the warehouse's prices or statements were corrected after the run
([runbook](../runbooks/reproduce-run.md)).

## On the warehouse

Replace `--fixture` with `--dsn`, and name a published version instead of `--config`:

```sh
fu --format json compute --dsn "$DSN" --model-file models/us_equity_v1-4.json \
   --sic-map maps/siccodes49.txt --industry-map maps/industry_map.csv \
   --run-type research --from D1 --to D2 --state-dir scratch/state --out scratch/runs
```

The host's nightly run, its backfills and the loading of runs are fafnir's: see its
[operations guide](https://github.com/rtrimble13/fafnir/blob/main/doc/operations.md#the-nightly-factor-step).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done |
| 1 | unexpected error |
| 2 | wrong usage |
| 3 | an input is missing or invalid |
| 4 | an output broke one of the model's invariants; nothing is published |
| 5 | a diagnostic threshold was breached (`fu diagnose`) |
| 6 | a reproduction did not match |
