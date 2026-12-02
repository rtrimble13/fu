# ADR 0001: fu is a standalone Python package

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0006](0006-data-through-duk-results-as-run-artifacts.md) (how fu reads
  and writes), [ADR 0010](0010-agent-operability.md) (the CLI);
  fafnir ADR 0022 and portable ADR 0049 (the release pattern copied here);
  [performance budgets](../performance-budgets.md)
- R-IDs: R5, R11, R13, R14

## Context

fu is the factor-modeling utility of the fafnir platform. It computes factor exposures,
factor returns, a simple risk model and factor-mimicking indices from the price and
fundamental data held in the fafnir warehouse (`rtrimble13/fafnir`). Two things had to
be settled before anything else: where the code lives, and what language it is in.

**Location.** The alternative to a repository of its own was a command inside
`rtrimble13/portable`, the portfolio-analysis CLIs. portable's rules make that
impractical:

- A lint rule forbids binary floating point anywhere under its `src/`, with no opt-out in
  the package where business logic must live. A factor model is float arithmetic.
- Its runtime dependencies are `typer` and `rich` only. fu needs NumPy, pandas, SciPy and
  pyarrow.
- It must run on Windows. fu targets Linux only.
- Any compiled code there needs a pure-Python twin and may not pass doubles across the
  boundary.

fu also has several consumers (the fafnir loader, analysis skills in alpha-tango, later
portable) and its own release cadence.

**Language.** The working assumption going in was C++ for speed. The evidence did not
support it:

- `duk`, the only sanctioned way to read the warehouse, is a Python library. A C++ core
  could not call it and would need a file hand-off or a Python shell around it anyway.
- A timing spike ran one synthetic year of the full pipeline in Python (NumPy): 5,300
  securities, 20 style factors, 30 industries, rolling descriptors, winsorizing,
  standardizing, orthogonalizing and a constrained weighted regression per day with
  specific returns. It took 4.6 seconds and peaked at 0.64 GB. Twenty-eight years is
  about two minutes of compute. The heavy operations already run in compiled code inside
  NumPy.
- The measured bottleneck is reading data, not arithmetic.
- New factors will be added continually, often by agents. In Python a descriptor is a
  short function with a test; in C++ it is a build and a release.

**Release automation.** The original requirement (R14) said to mirror alpha-tango's
automated versioning and release publication. alpha-tango's automation is built for a
catalogue of skills: each skill carries its own version in its front-matter, and a
script publishes one zip per skill. It has no notion of a single installable package.
fafnir (its ADR 0022) and portable (its ADR 0049) share a pattern that does fit.

## Decision

1. **fu lives in its own repository, `rtrimble13/fu`.**
2. **fu is a pure-Python package**, Python 3.11 or later, depending on NumPy, pandas,
   SciPy and pyarrow. It is installed with pip from a `pyproject.toml`.
3. **Compiled kernels are a fallback, not a plan.** A C++ kernel is added only where a
   measured run misses a budget in [performance-budgets.md](../performance-budgets.md)
   and profiling shows the time is in fu's own arithmetic. Any such kernel keeps the
   Python implementation as its reference and is tested against it.
4. **Linux is the only operating environment.** CI runs on Linux.
5. **Every version that reaches `main` is a release**, following fafnir and portable:
   - The version is written once, as `__version__` in `src/fu/__init__.py`.
   - A pull request that changes what ships raises it with `make bump BUMP=patch|minor|major`,
     which also turns the changelog's `[Unreleased]` section into the dated release
     section.
   - A CI job (the version gate) fails a pull request that changes shipped files without
     raising the version.
   - Merging to `main` tags `vX.Y.Z` and publishes a GitHub release. Nobody tags by hand.
   - A change that alters model outputs is at least a minor release, and also requires a
     new model version ([ADR 0009](0009-model-versioning-factor-lifecycle-retention.md)).
6. **Development is ADR-driven.** Decisions are recorded in `docs/adr/`, in the format
   fafnir uses, with one extra header line naming the requirement IDs the decision serves.
   Progress is tracked in [`ROADMAP.md`](../../ROADMAP.md).
7. **Build and install are scripted.** `scripts/bootstrap.sh` creates the virtual
   environment and installs fu in editable mode; `make check` runs everything CI runs.

## Consequences

- fu can be released, installed on the database host and pinned by its consumers
  independently of fafnir and portable.
- Adding a factor needs no compiler.
- portable keeps its no-float rule intact. It will read factor data through `duk`, as
  decimal text, like every other fafnir read it makes.
- R14 is met in substance (automated versioning and release publication, README, docs,
  build and install scripts, pip, Linux) but not to the letter: the automation is copied
  from fafnir and portable, not from alpha-tango. This ADR is the record of that.
- If a later workload does need native code, the build system changes to
  scikit-build-core with Ninja, still installable with pip. That would be a new ADR.

## Alternatives considered

- **A CLI inside portable.** Rejected: it would overturn portable's first invariant and
  its dependency and platform rules, for no benefit to portable.
- **Pure C++ (CMake, Ninja).** Rejected: no measured need, no direct path to `duk`, and
  every factor addition becomes a compile-and-release cycle.
- **Python with C++ kernels from day one.** Rejected for now: a heavier build with nothing
  to speed up. Kept as the fallback in point 3.
- **Copy alpha-tango's `skillkit` release tooling.** Rejected: it versions skills, not a
  package.
