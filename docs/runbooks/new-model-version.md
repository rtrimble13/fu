# Runbook: make a new model version

A published model version never changes (ADR 0009, decision 3). Any change that alters
outputs — adding or removing a factor, a parameter, a descriptor's definition, the
industry map — is a new version, made from an existing one.

## Make the draft

```bash
fu --format json model new --from us_equity_v1@1 --version 2 \
   --add factors/medium_term_trend/factor.json \
   --remove dividend_yield \
   --set winsor_mads=4.5 --set estu.cap_entry_share=0.97 \
   --sic-map maps/siccodes49.txt --industry-map maps/industry_map.csv \
   --out models/us_equity_v1-2.json --dry-run
```

Then without `--dry-run`. `--from` is a built-in version (`us_equity_v1@1`) or a model
file. `--add` takes a `factor.json` from `fu factor add`; `--remove` a style code;
`--set` a scalar setting (`estu.*` and `delisting.*` for the nested rules). `--name`
gives the version a new model name.

It writes:

| File | What it is |
|---|---|
| `models/us_equity_v1-2.json` | the model file: the full configuration, `status: draft`, its `config_hash`, the predecessor's name, version and hash, the added factors' rows and statuses |
| `models/us_equity_v1-2.registry.json` | the registry file for fafnir: the model as `draft`, added factors as `candidate`, the others `active` |
| any research module the version uses | copied beside the model file |

The new version is bound to the maps given: they are in its hash, and running it with
other maps is refused.

It refuses (exit 3): the source's own name and version, an output file that holds a
published version (or another version), a configuration identical to the source's,
removing `size` (the imputation anchor) or a style another is orthogonalized against, a
factor already present, a model file edited by hand (its configuration no longer hashes
to the recorded value), a research module that changed. A setting that is not one, or a
value of the wrong type, exits 2.

Making the same draft again with a different change, to the same `--out`, is allowed
while it is a draft.

## Run the draft

Every computing command takes `--model-file`:

```bash
fu --format json compute --model-file models/us_equity_v1-2.json --run-type research \
   --from D1 --to D2 --dsn "$DSN" --sic-map ... --industry-map ... \
   --state-dir scratch/state --out scratch/runs
fu --format json diagnose scratch/runs/RUN_ID
fu --format json index rebuild scratch/runs/RUN_ID
```

`--config` is refused with `--model-file`: a version's settings change only by a new
version.

## Publish (the owner's decision)

```bash
fu --format json model publish models/us_equity_v1-2.json --dry-run
fu --format json model publish models/us_equity_v1-2.json --yes
fu --format json registry export --model-file models/us_equity_v1-2.json \
   --sic-map ... --industry-map ... --out models/us_equity_v1-2.registry.json
```

**On the host, publish a copy outside the deployed checkout.** `fu model publish`
rewrites the file in place, and a changed file in `/opt/fu` is in the way of the next
`git checkout` of a release. Copy the draft beside the registry files fafnir reads
(version 2: `/mnt/fafnir-data/factor-artifacts/`), publish and export there, check
both files' sha256 against the same steps run from the repository, sync, and run the
version's backfills with `--model-file` on that copy. Then commit the published file
and registry file to `models/`, byte for byte, so the repository records the
publication.

**The agent's form of these steps** (fu#60): once the owner has authorized publishing
the version, the agent on the host runs them through `/usr/local/sbin/fu-host`
(`stage-model`, `publish --dry-run`, `publish --yes`, `export`), rehearses the same two
steps on the repository's file in a scratch directory, compares the sha256 of both
pairs, and syncs: fafnir's `fafnir-factors` skill, `references/commands.md`,
"Publishing a version". `fu-host` accepts only files in the artefact folder's `models/`
and fixes the maps, so the steps above cannot drift from them.

Without `--yes` it exits 2. A version using a research descriptor module is refused:
its descriptors go into `fu.descriptors`, in a release, first. Once published, the file
is never rewritten: `fu model new --out` onto it exits 3. fafnir freezes the version
when the published registry file is synced; promotion to production is
`fafnir factor promote`, level B: the owner authorizes it and the host agent runs it
([host hand-off](../../.claude/skills/add-factor/references/host-handoff.md)).

## Backfill a published version, and resume it

A version's history is one `fu backfill` (on the host, `fu-host backfill-history`, level
B) in year chunks, each starting from the state the chunk before it stored:

```bash
fu --format json backfill --model-file models/us_equity_v1-4.json --from 1999-01-04 \
   --to D --chunk year --dsn "$DSN" --sic-map ... --industry-map ... \
   --state-dir STATE --out RUNS
```

- **To resume, run the same command again** (after a recompute, without
  `--recompute`; below). A chunk whose state and artifact are
  stored is reported `already_done`; the first one missing is computed. A chunk killed
  without its handlers (an OOM kill under `MemoryMax`, SIGKILL) leaves a
  `.run-<uuid>.partial` directory in `RUNS`; the next run removes it, and never one a
  running backfill holds (ADR 0006, amendment 2026-12-22, item 2).
- **One configuration per `STATE` and `RUNS`.** A state or artifact written for another
  configuration under the same name and version is refused (exit 3), never reported
  as this one's history (item 1). Use new directories for another configuration.
- **A clean, tagged checkout.** `--allow-dirty` is refused for a backfill (item 3).

## Recompute years already computed

When input data under a finished history was repaired, compute it again from the first
year a repair touches to the history's end, with `--recompute` (0.30.0; ADR 0006,
amendment 2026-12-25):

```bash
fu --format json backfill --recompute --model-file models/us_equity_v1-4.json \
   --from 1999-01-04 --to D --chunk year ...   # the same STATE and RUNS as before
```

- **Nothing stored changes.** The new states are a new generation in `STATE`; the new
  runs are new artifacts in `RUNS`, beside the old ones, so allow the history's size
  again on disk. Load them in date order: each supersedes the old run for its dates.
- **Go to the end of the history.** From its first stored chunk on, the recompute is the
  chain every later run continues, the nightly's too. A run that starts beyond what it
  has reached is refused (exit 3), never continued from the old chain.
- **To resume, drop `--recompute`.** With it, the command starts over in another
  generation.
- **A repair made while it runs** can land in a year already recomputed. The report's
  `computed_at` for each chunk shows which. Recompute again from the first of them.

## Record the first fully observed dates

Once the full history is computed, measure each style's first fully observed date (ADR
0005: at least 90% of ESTU cap observed, not imputed) from the version's own runs, and
record it in the factor library (0.31.0):

```bash
fu --format json registry export --model-file models/us_equity_v1-4.json \
   --sic-map ... --industry-map ... --runs RUNS/RUN_1999 RUNS/RUN_2000 ... --out registry.json
```

Give only the current runs, from the model's first session on. A run of another
configuration, a gap or an overlap is refused (exit 3), so leave out the runs a recompute
replaced. The runs are read one at a time, and no further than the last date found. The
dates are not part of the model's hash. Syncing the file into fafnir is the owner's
decision, as every sync is.

## Index levels

Index levels are chained by the runs themselves. `fu index rebuild` rechains them from
the stored factor returns of the runs given and reports every level that differs (exit
4); it writes nothing. Use it after a restatement, a restore, or a draft's backfill:

```bash
fu --format json index rebuild runs/RUN_1 runs/RUN_2 ...
```

The runs must be of one version and configuration and not overlap; a missing run in
between shows as differing levels.
