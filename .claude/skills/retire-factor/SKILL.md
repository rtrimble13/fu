---
name: retire-factor
description: Retire a factor from fu's library — soft retirement that keeps its definition, history and lineage. A research or candidate factor is retired with one registry change; a factor of the production model is first removed in a new model version (`fu model new --remove`), deprecated while that version is drafted, backfilled, compared and promoted, and retired after. Use whenever the task is dropping, deprecating or retiring a factor, `fu factor retire`, `fu model new --remove`, or "this factor is redundant / broken / no longer wanted". A hard purge is never fu's: it is fafnir's command, authorized by the owner one purge at a time. Host steps are handed to fafnir's fafnir-factors skill. For adding a factor use add-factor.
---

# Retire a factor

Retirement is **soft** (ADR 0009, decision 6): the factor's registry row, definition,
raw descriptor history and every run that used it stay. It stops being computed for new
dates once no current model version uses it. Reports that cite it remain reproducible
(`fu run reproduce`). A published model version is never edited: a factor leaves the
production model only by a new version without it.

Read first: `CLAUDE.md`, ADR 0009 and its amendment, `docs/runbooks/retire-factor.md`.

## What you may do, and what needs the owner

| You, without asking | The owner, before it happens |
|---|---|
| Find the factor's status and the production version (`duk factor models`) | Retiring any factor of a published model (the decision itself) |
| `fu factor retire` with `--dry-run`, or printing the change (no `--out`) | `fu model publish --yes` of the version without it |
| `fu model new --remove` (a **draft**), its research runs, `fu diagnose`, `fu index rebuild` | Syncing a registry file; the replacement's full-history load; `fafnir factor promote` (each level B: the owner authorizes, fafnir-factors runs it) |
| Writing the registry change to a file, the ADR draft, the pull request | Any hard purge: `fafnir factor purge` (level C: the owner authorizes that one purge after its dry run) |

## Decide which case it is

```bash
duk factor models --json            # on the host, through fafnir-factors: which version is production
```

| The factor is | Then |
|---|---|
| `research` or `candidate`, in no published version | Case A: one registry change |
| in a published version that is not production (a superseded or draft-only use) | Case A, after checking no retained version still needs it computed |
| in the production version | Case B: a new version first |

## Case A: not in production

```bash
fu --format json factor retire CODE --registry research/CODE/registry.json \
   --status retired --production-model us_equity_v1@1 --dry-run
fu --format json factor retire CODE --registry research/CODE/registry.json \
   --status retired --production-model us_equity_v1@1 --out research/CODE/retire.json
```

`--registry` is any registry file holding the factor's row (the one `fu factor add`
wrote, or a `fu registry export`). The output is a factors-only registry file: the row
with its new status, no model. Hand `fafnir factor registry sync research/CODE/retire.json
--dry-run` to fafnir-factors (level B: the owner authorizes the sync). Done.

## Case B: in the production model

1. **Make the version without it** (a draft; the production version is untouched):
   ```bash
   fu --format json model new --from us_equity_v1@1 --version 2 --remove CODE \
      --sic-map F --industry-map F --out models/us_equity_v1-2.json --dry-run
   ```
   then without `--dry-run`. Refused: removing `size` (every style is imputed on it), or
   a style another is orthogonalized against (remove both, or neither). Explain such a
   refusal; never work around it.
2. **Deprecate it** (allowed only with that replacement, and only `deprecated`). The
   factor's row is in the production version's registry file, not the replacement's:
   ```bash
   fu --format json registry export --sic-map F --industry-map F --out models/us_equity_v1-1.registry.json
   fu --format json factor retire CODE --registry models/us_equity_v1-1.registry.json \
      --status deprecated --production-model us_equity_v1@1 \
      --replacement-model models/us_equity_v1-2.json --out models/CODE-deprecated.json
   ```
   `retired` is refused while the factor is in production, and a replacement that still
   has the factor, or was not made from production, is refused.
3. **ADR and pull request**: why it goes (redundancy, a broken input, a failed
   diagnostic), the evidence, the replacement version's hash.
4. **The replacement's host steps**, exactly as add-factor's
   [host hand-off](../add-factor/references/host-handoff.md): sync the draft, backfill,
   compare, `fu model publish --yes`, sync it published, promote (each level B).
5. **Retire it** once the replacement is production:
   ```bash
   fu --format json factor retire CODE --registry models/CODE-deprecated.json \
      --status retired --production-model models/us_equity_v1-2.json --out models/CODE-retired.json
   ```
   and hand its sync to fafnir-factors (level B).

Never re-sync an older version's registry file after a retirement: it lists every
factor of that version as `active` and would undo the status.

## Hard purge

fu never purges, and `fu factor retire --purge` refuses with the steps below (exit 2).
fafnir keeps every factor's registry row (a sync never deletes one). What can be
removed is a **model version's** security-level files, once the version is no longer
retained (production plus one prior, ADR 0009 decision 10):

```bash
fafnir factor purge --model us_equity_v1 --version 1 --dry-run
fafnir factor purge --model us_equity_v1 --version 1 --yes
```

The purge is level C: the owner authorizes that one purge after seeing its dry run,
and the agent on the host runs it through fafnir-factors, alone, never inside a plan. The raw
descriptor history is model-independent and is not removed by retiring a factor.

## Reporting

Say which case it was, the production version you checked and how, the registry
change's content, every command handed to fafnir-factors with its dry-run output and level, and
what remains (the replacement's backfill, the final retirement).
