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
   memory cap ([performance budgets](../performance-budgets.md)).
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
