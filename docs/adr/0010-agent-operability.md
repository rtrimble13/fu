# ADR 0010: fu is operated by agents through a non-interactive CLI

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0001](0001-standalone-python-package.md),
  [ADR 0006](0006-data-through-duk-results-as-run-artifacts.md),
  [ADR 0008](0008-diagnostics-and-analysis-library.md),
  [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md)
- R-IDs: R9, R10, R11, R15

## Context

The platform is built and maintained by agents (R11). An agent can run a command and read
its output; it cannot answer a prompt reliably, interpret prose progress messages, or
guess whether a run half-finished. Daily production runs on the warehouse host under a
scheduler, chained after fafnir's nightly load.

The project's skills were split by where they run. Six read-only analysis skills live in
alpha-tango. The daily operations skill lives in fafnir, beside the loader, timers and
runbooks it drives. The add-factor and retire-factor workflows mostly change fu's own
code (a descriptor, its tests, a registry entry, an ADR, a pull request), so they belong
with that code.

## Decision

1. **Every operation is a non-interactive command.** Nothing prompts. Anything that would
   need a human answer has a flag that supplies it.

   | Command | Purpose |
   |---|---|
   | `fu compute` | Compute a date or date range for a model version and write a run artifact |
   | `fu backfill` | The same over a long range, in date chunks; resumable and idempotent by date range |
   | `fu diagnose` | Compute diagnostics for a run; exit non-zero on a threshold breach |
   | `fu factor add` | Register a factor from its definition and backfill its raw descriptor |
   | `fu factor evaluate` | Run the research path for a candidate against a model |
   | `fu factor retire` | Soft-retire a factor; `--purge --yes` for the hard purge |
   | `fu model new` | Create a new model version from a configuration |
   | `fu index rebuild` | Rebuild index levels from stored factor returns |
   | `fu run reproduce` | Re-run a manifest and compare with the original |

2. **Machine-readable output.** With `--format json`, each command prints one JSON object
   to stdout: status, the run id, what was written, counts, warnings and any threshold
   breaches. Logs and progress go to stderr.
3. **Deterministic exit codes.** `0` success; `1` unexpected error; `2` usage error;
   `3` input data unavailable or failed validation; `4` output validation failed (an
   invariant did not hold); `5` diagnostic threshold breached; `6` reproduction mismatch.
   The table is part of the CLI documentation and is covered by tests.
4. **Re-running is safe.** A command given the same model version, date range and inputs
   produces the same artifact. A backfill interrupted at any point resumes from its last
   completed chunk.
5. **Bounded resources.** Long ranges are processed in date chunks with a lookback buffer,
   so memory depends on chunk size, not on history. The daily unit runs under a 2 GB
   memory cap, the operator's backfill under 4 GB since 2026-12-19
   ([performance budgets](../performance-budgets.md)).
6. **`CLAUDE.md` at the repository root** is the standing instruction file for agents:
   the commands, the invariants that must never be broken (no look-ahead, immutability of
   published versions, no database access outside `fu.data`), the guardrails (what needs
   confirmation), and where the documents are. It is kept current in the same commit as
   any change that makes it wrong.
7. **Two skills live in this repository**, under `.claude/skills/`:
   - **add-factor**: specification, implementation, tests, raw backfill, diagnostics and
     candidate evaluation, an ADR, a pull request, and promotion into a new model version
     if wanted.
   - **retire-factor**: soft retirement keeping lineage; a hard purge only with explicit
     confirmation.

   Each calls the commands above. The steps that run on the warehouse host (loading a
   backfill, promoting a run) are handed to fafnir's operations skill and loader; these
   skills do not duplicate them.
8. **Runbooks** in `docs/runbooks/` cover what the skills do, in a form a person can
   follow: adding a factor, retiring a factor, creating a model version, reproducing a
   run.

## Consequences

- The daily pipeline is a chain of commands whose exit codes decide what happens next.
- An agent can add a real factor end to end, which is part of the project's definition
  of done.
- The skills are versioned and reviewed with the code they edit, so they cannot drift
  from it. They are not distributed through alpha-tango's marketplace.
- JSON output and exit codes are an interface. Changing either is a breaking change and
  is released as one.

## Alternatives considered

- **All skills in alpha-tango.** One catalogue, but the operations skills would sit apart
  from the code and runbooks they drive and would ship to analysts who cannot run them.
- **Interactive commands with a `--yes` flag.** The default would still be a prompt.
  Non-interactive by default is safer under a scheduler.
- **A long-running service.** Nothing here needs one; batch commands under systemd are
  simpler to operate and to reason about.

## Amendment 2026-12-03: the M5 commands

`fu compute`, `fu backfill` and `fu run reproduce` are built (M5; `run reproduce` was
listed under M9 and arrived with the run itself). `fu registry export` is added: it
writes the registry file fafnir reads. Arguments that parse but do not fit together
(both or neither of `--fixture` and `--dsn`, a date that is not one) exit 2, like any
other usage error.

## Amendment 2026-12-04: the M10 commands, skills and runbooks

R-IDs: R9, R10, R11, R15.

1. **Built**: `fu factor add`, `fu factor retire`, `fu model new` and `fu index rebuild`,
   and one command the table above lacked, `fu model publish`. Every computing command,
   and `fu registry export`, takes `--model-file`. The planned-command machinery is
   gone: no command fixed by this ADR is unbuilt.

   | Command | As built |
   |---|---|
   | `fu factor add CODE --descriptor D[:W] ... [--from-module F] --out DIR [--from D --to D (--fixture DIR \| --dsn DSN) --sic-map F --industry-map F] [--dry-run]` | defines a research factor; writes its definition, a factors-only registry file and, over a range, its raw descriptors and exposure |
   | `fu factor retire CODE --registry F --status deprecated\|retired --production-model M [--replacement-model F] [--out F] [--dry-run]` | the registry change; `--purge` refuses |
   | `fu model new --from M --version V [--name N] [--add F ...] [--remove C ...] [--set P=V ...] --sic-map F --industry-map F --out F [--registry-out F] [--dry-run]` | a draft model file and its registry file |
   | `fu model publish F (--dry-run \| --yes)` | marks a draft published; without either flag exits 2 |
   | `fu index rebuild RUN ...` | rechains index levels from stored factor returns and compares; exit 4 on a difference |

2. **The hard purge is not fu's** (the table's `--purge --yes` is withdrawn):
   `fu factor retire --purge` exits 2 and names fafnir's operator command
   (ADR 0009, amendment, point 5).
3. **`--dry-run` on every command that writes**: `factor add` (computes, writes
   nothing), `factor retire`, `model new` (checks and hashes), `model publish`.
   `index rebuild` writes nothing.
4. **A result never overwrites the envelope.** A command's own fields are named so they
   cannot collide with `command`, `fu_version`, `status` or `error` (a factor's status
   is `factor_status`, a model's `model_status`); `main` refuses a collision as an
   output invariant (exit 4) rather than print it.
5. **The skills** are `.claude/skills/add-factor/` and `.claude/skills/retire-factor/`,
   each with references (a specification and ADR template, the host hand-off, the
   states). Each states what the agent does without asking (code, tests, research runs,
   drafts, dry runs) and what needs the owner (publishing a version, promotion, any
   full-history load, a hard purge). Host steps go to fafnir's `fafnir-factors` skill.
6. **The runbooks** are in `docs/runbooks/`: adding a factor, retiring a factor, making
   a model version, reproducing a run.

## Amendment 2026-12-09: the `fu macro` commands

R-IDs: EI-R3, EI-R4, EI-R8, EI-R9. Issues rtrimble13/fu#16 and #17 (EI-7.5, 7.6); the
decisions behind them are [ADR 0011](0011-indicator-diagnostics-in-two-layers.md)'s,
with its amendment for EI-7.5 and 7.6.

1. **Built**: a `macro` command group, beside `fu diagnose` rather than under it (ADR
   0011, decision 15). Every command reads through `--fixture DIR` or `--dsn DSN`, takes
   `--from` and `--to`, writes research outputs to `--out` (a directory that does not
   exist or is empty), takes `--report F` for Markdown, `--include-lag-rule` and
   `--dry-run`.

   | Command | As built |
   |---|---|
   | `fu macro series --indicators C:T,... (--real-time \| --latest \| --as-of D) [--nber USREC\|USRECM]` | the indicators' own properties: ADF, KPSS, AR(1) half-life, Bai-Perron breaks (HAC-robust since 0.12.0, options stated; the non-robust ones beside them, labelled secondary), NBER concordance (ex post) |
   | `fu macro betas --indicators C:T,... (--artifact RUN ... \| --model NAME@VERSION) [--factors F,...] --lags L --window M [--securities] --seed N --block-length B --n-boot K` | factor betas, rolling and whole-sample, raw and shrunk; with `--securities` (artifacts only) candidate security betas with coverage, dispersion and collinearity |
   | `fu macro predict --indicators C:T,... (--artifact ... \| --model ...) --horizons H,... --se newey-west\|hodrick --lags L --min-window M [--compare-revised] --seed N --block-length B --n-boot K` | predictive regressions, in and out of sample; with `--compare-revised`, the same on latest values and the differences |
   | `fu macro premia (--label-rule F \| --nber USREC\|USRECM \| --regime-artifact RUN ...) (--artifact ... \| --model ...) --lags L --seed N --block-length B --n-boot K` | mean factor returns by state and their difference |

2. **Nothing that changes a number has a default**: the transform of every indicator,
   the read mode of `series`, the lags, the window, the horizons, the error method, the
   first out-of-sample window and the label are stated on every call. The issue's
   `[--seed N]` became required, with `--block-length` and `--n-boot`, on every command
   that runs the Romano-Wolf bootstrap; a missing one exits 2.
3. **Exit codes**: `0`; `2` for a call that does not fit together (a recession label in
   `--indicators`, an indicator without its transform, both or neither of `--artifact`
   and `--model`, `--securities` without artifacts, `--nber` with `--as-of`, an `--out`
   that holds files, a label rule on a label); `3` for an input unavailable or invalid
   (a `TimeSeriesInputError`, too few months, a gap inside a sample, a strict read that
   withholds `lag_rule` values in the range, artifacts of two model versions or with
   overlapping ranges, a factor-return read that is not the one asked for, a fafnir too
   old for it); `4` only for a result key that would overwrite the envelope. `5` is never
   used: no threshold is judged (ADR 0011, decision 16). `fu macro premia
   --regime-artifact` is planned for EI-14 and exits `1` with the code
   `not_implemented`, as every planned stub does.
4. **The JSON result** is `out`, `files` (the names written, or those a dry run would
   write), `report`, `dry_run` and `summary`, the same document as `summary.json`.
   Outputs are written beside `--out` and renamed into place at the end, so a refused
   or failed command leaves nothing half-written; `--dry-run` computes everything and
   writes nothing.

## Amendment 2026-12-21: the owner authorizes, the agent on the host runs (fu#60)

R-IDs: R9, R11.

1. **What changes.** Point 5 of the 2026-12-04 amendment gave publishing to the owner
   and the host steps (sync, full-history loads, promotion, a hard purge) to the
   operator. They stay the owner's **decisions**. Who runs them changes: the owner
   authorizes each item after its dry run is shown, and the agent on the warehouse host
   runs it. fafnir's ADR 0010 (amendment 2026-12-21) holds the levels and the rule for
   what an authorization is; in short, **A** the agent runs (research and pilots of at
   most 2 calendar years, comparisons, staging and exporting a model file), **B** the
   owner authorizes per item (publishing, sync, promotion, a full history), **C** a
   purge authorized alone, **D** the operator's (deploys, and anything that changes the
   agent's own access).
2. **How the agent reaches `fu` on the host.** Only through fafnir's `fu-host`
   (`/usr/local/sbin/fu-host`), which runs a fixed list of this repository's commands
   (`compute --run-type research`, `backfill`, `diagnose`, `model publish`,
   `registry export`) as the service user with fixed maps, state and output
   directories, the backfill lock and the 4 GB cap. Nothing in fu changes: the commands,
   their JSON output and their exit codes are already the interface it needs (decisions
   1 to 3), which is what made this possible.
3. **Unchanged.** `fu model publish` without `--yes` or `--dry-run` still exits 2; a
   published version is still never edited (ADR 0009); `fu factor retire --purge`
   still refuses. The skills, `CLAUDE.md`'s "Ask before" line, the host hand-off and
   the new-model-version runbook now say who runs each step.
4. **Deploys and the other platforms (fafnir's ADR 0010, amendment 2026-12-21 (2),
   fafnir 3.76.0).** The same day the owner extended the levels to fafnir, norn and
   dismal. `fu-host` became one wrapper, `fafnir-host`, still installed as `fu-host`
   for fu (its calls above are unchanged), and gained `deploy`: a **released tag**
   only, into a clean checkout, never while a nightly unit runs. Deploying a fu
   release therefore moves from **D** to **B**: the owner authorizes it, the agent
   runs `fafnir-host deploy fu vX.Y.Z`. Routine recovery (what the nightly runs
   itself) needs no one; a permission hook on the host sorts every command by level.
