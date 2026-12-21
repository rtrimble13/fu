---
name: add-factor
description: Add a factor to fu's library and, when the owner wants it, into a new model version — specification, a research descriptor, tests (the leakage test and values checked by hand), its raw history, `fu factor evaluate` against the production model, an ADR and a pull request, then promotion through `fu model new`, fafnir's registry sync, a backfill, a comparison and fafnir's promote. Use whenever the task is a new style, technical or fundamental factor, a new descriptor, `fu factor add`, `fu model new --add`, or "would X be a useful factor?". Host steps are handed to fafnir's fafnir-factors skill. For removing a factor use retire-factor.
---

# Add a factor

A factor's numbers feed attribution and risk. **A silently wrong number is the worst
failure here**: a descriptor that looks ahead, a factor promoted on a flattering
evaluation, a published model version edited in place. When in doubt, stop and explain.

Read first: `CLAUDE.md` (invariants), ADR 0005 (how a descriptor is registered and
turned into an exposure), ADR 0008 (the research path), ADR 0009 and its amendment (the
lifecycle, model files, what fafnir holds), `docs/methodology.md` (timing, units, signs).
The step-by-step for a person is `docs/runbooks/add-factor.md`; this file is the same
workflow with the rules an agent follows.

## What you may do, and what needs the owner

| You, without asking | The owner, before it happens |
|---|---|
| Write the specification, the descriptor, its tests, an ADR draft | Choosing to promote a factor into a model version |
| `fu factor add`, with or without `--dry-run`, on the fixture or over a research range through `--dsn` | Any full-history load into the warehouse (M9 rules; level B: the owner authorizes, fafnir-factors runs it) |
| `fu factor evaluate` against a loaded production run | `fu model publish --yes` (a published version is never undone; level B, on the host through `fu-host publish`) |
| `fu model new` (a **draft**), `fu registry export`, every `--dry-run` | `fafnir factor registry sync` of a file that adds or publishes a model (level B) |
| `fu compute` / `fu backfill` with `--run-type research` into a scratch `--out` | `fafnir factor promote` (level B) |
| `fu index rebuild`, `fu diagnose`, `fu run reproduce` | Merging the pull request; deploying the fu release on the host (level B: the owner authorizes it, the host agent runs `fafnir-host deploy fu vX.Y.Z`) |
| Opening the pull request, with the evaluation report attached | |

"The owner, before it happens" means the owner **authorizes** the item, after its dry
run was shown; the agent on the host then runs it through fafnir-factors, whose rule 3
sets each command's level (A yours, B authorized per item, C a purge authorized alone,
D the operator's; fafnir ADR 0010, amendment 2026-12-21, fu#60).

A factors-only registry file (`fu factor add` writes one; it holds no model) changes no
model version. Syncing it is still level B on the host: propose it, with its dry run,
through fafnir-factors.

## The workflow

1. **Specify.** Fill in [references/factor-spec.md](references/factor-spec.md) in the
   pull request or the ADR draft: the definition as a formula, its inputs (only those
   `fu.data` reads: `fu.library.KNOWN_INPUTS`), its lookback (at most 252 sessions), when
   each input is known, the expected sign and economic reason, the family, and which
   existing styles it overlaps (and whether it is orthogonalized against them). A factor
   whose input fu does not read needs `fu.data` (and duk, in fafnir) first, as its own
   change: stop and say so.
2. **Implement as research.** Write the descriptor in a module outside the package, as
   `tests/fixtures/research/medium_term_trend.py` does: `@descriptor(code, inputs,
   lookback)` returning one value per output row and security, reading only rows up to
   the output row. Never read a statement by period end; use the context's
   point-in-time helpers.
3. **Test.** In the same change:
   - a value worked by hand from the golden fixture, as
     `tests/test_lifecycle.py::test_the_research_descriptor_by_hand` does;
   - the leakage test: the factor's descriptors and exposure up to the cut must not move
     when every input after it does
     (`test_the_research_descriptor_does_not_look_ahead`). Once the descriptor is in
     `fu.descriptors`, `test_every_library_descriptor_is_held_to_the_leakage_test` holds
     it with no further edit; check that it now runs your descriptor (it returns early
     only while every library descriptor is v1's);
   - an edge or two: a security with no history, a missing statement.
   `make check` green before anything else runs.
4. **Define it and compute its history.**
   ```bash
   fu --format json factor add CODE --descriptor DESC[:W] ... --from-module path/to/module.py \
      --out research/CODE --from D1 --to D2 --dsn "$DSN" --sic-map F --industry-map F --dry-run
   ```
   then without `--dry-run`. It writes `factor.json`, a factors-only `registry.json`
   (status `research`), `descriptors.parquet` and `candidate.parquet`. It reads the base
   model only; the production hash does not change (a test holds it to that). Read the
   `computed` block: `estu_observed_share_mean` well below 1 means the factor is mostly
   imputed; say so in the evaluation.
5. **Evaluate.** Against a loaded production run of the same dates:
   ```bash
   fu --format json factor evaluate --candidate research/CODE/candidate.parquet \
      --artifact RUN_DIR --report research/CODE/evaluation.md
   ```
   It residualizes the candidate against the model first, so every figure is what the
   model does not already span. Report the IC and rank IC by horizon, the quantile
   spread, the return net of the model, the incremental R², the variance inflation and
   correlation with each style, the turnover and the limitations, exactly as printed. A
   weak or redundant factor stays `research`: say so and stop. The bar for promotion is
   the owner's; ADR 0008 makes no decision. Never re-run with other
   dates or weights to make a result look better without reporting every run.
6. **ADR and pull request.** Copy [references/adr-template.md](references/adr-template.md)
   to the next number in `docs/adr/`. The pull request carries the specification, the
   module, the tests, the evaluation report and the ADR. It changes no model.
7. **Promote — only when the owner says so.** A published version runs nightly from the
   released fu, so the descriptor moves into `fu.descriptors` first, in a release
   (`make bump BUMP=minor`): the golden test must not move (v1 does not use it), the
   leakage test now holds it. Then define the factor again without `--from-module`, and
   make the draft:
   ```bash
   fu --format json factor add CODE --descriptor DESC ... --out factors/CODE
   fu --format json model new --from us_equity_v1@1 --version 2 --add factors/CODE/factor.json \
      --sic-map F --industry-map F --out models/us_equity_v1-2.json --dry-run
   ```
   then without `--dry-run`. It writes the model file and `models/us_equity_v1-2.registry.json`
   (model `draft`, the factor `candidate`). The predecessor is untouched; a version that
   already exists, or a published file, is refused.
8. **Check the draft on the fixture and a research range.**
   `fu compute --model-file models/us_equity_v1-2.json --run-type research ...`,
   `fu diagnose`, `fu index rebuild` on the result. Breaches are evidence: report them.
9. **Host steps (fafnir-factors, by level).** On the host, through fafnir-factors, each
   with its dry run's output, and each level-B item only once the owner authorizes it:
   `fafnir factor registry sync models/us_equity_v1-2.registry.json --dry-run`; the
   full-history backfill (`fu-host backfill-history` then `fafnir factor load` per chunk,
   level B); a comparison against production; then
   `fu model publish --yes` (owner) and the published registry file synced; then
   `fafnir factor promote --model us_equity_v1 --version 2 --dry-run`, then `--yes`.
   See [references/host-handoff.md](references/host-handoff.md). Do not re-describe those
   commands' internals: fafnir's skill owns them.

## Refusals you will meet, and what they mean

| Exit | Message says | Meaning |
|---|---|---|
| 3 | `declares inputs fu does not read` | extend `fu.data` first, in its own change |
| 3 | `looks back N sessions` | the engine reads 252 sessions; a longer window is an engine change |
| 3 | `already a style of` | the code is taken; pick another, never reuse a code |
| 3 | `is the version this is made from` / `holds a published model version` | a version is never edited: give a new `--version` |
| 3 | `same config_hash` | nothing changed; a version needs a change |
| 3 | `has changed since it was recorded` / `the file was edited` | a definition changed: define again, make a new version |
| 3 | `uses research descriptor modules` | step 7: the descriptor goes into `fu.descriptors` first |
| 2 | usage | a flag is wrong; read `fu factor add --help` |

## Reporting

Say which model version the factor was evaluated against and over which dates, the
evaluation's figures as printed, what the owner must decide, and the exact commands
handed to fafnir-factors with their dry-run output and level. Never say a factor "works" or is
"significant" beyond what the report states.
