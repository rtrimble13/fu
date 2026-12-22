# ADR 0009: Model versioning, the factor lifecycle and retention

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0002](0002-the-model.md), [ADR 0005](0005-v1-factor-set-and-history-start.md),
  [ADR 0006](0006-data-through-duk-results-as-run-artifacts.md),
  [ADR 0008](0008-diagnostics-and-analysis-library.md),
  [ADR 0010](0010-agent-operability.md)
- R-IDs: R2, R6, R9, R11

## Context

Factors will be added and removed continually (R9), and the population will grow large.
Three facts shape how that can work.

- In a multivariate cross-sectional regression, adding or removing one factor changes the
  estimated return of every other factor. A model's factor set cannot be edited in place
  without silently rewriting its history.
- Raw descriptors depend only on their definition and the source data. Standardized
  exposures, factor returns and everything after them depend on the whole model.
- Source data gets revised, and storage on the warehouse host is limited.

## Decision

### Library and models

1. **The factor library and the models are separate things.**
   - The **library** is the set of factor definitions and their raw descriptor values.
     Adding a factor to the library means a registry entry, a descriptor implementation
     with tests, a backfill of its raw values, and diagnostics. It needs no schema
     change and does not touch any model.
   - A **model** is a named, versioned selection of library factors plus a methodology:
     the ESTU rule, weighting, constraint, transformation parameters, descriptor weights,
     orthogonalization order, industry map and risk parameters.
2. **A model version is identified by the hash of its full configuration.** fu refuses to
   run a published version whose configuration no longer hashes to the recorded value.
3. **Published model versions are immutable.** Any change that alters outputs creates a
   new version: a change to the factor set, to any parameter above, to a descriptor's
   definition, or to the industry map. A change that cannot alter outputs (a refactor,
   documentation, performance) does not, and the golden test is what shows it.

### Factor states

4. A factor moves through these states, recorded in the registry:

   | State | Meaning |
   |---|---|
   | research | Defined and computable; being explored |
   | candidate | Evaluated against the production model through the research path ([ADR 0008](0008-diagnostics-and-analysis-library.md)); proposed for a model |
   | active | Part of a published model version |
   | deprecated | Still in a published version, marked for removal in the next |
   | retired | In no current model version |

5. **Promotion to active happens only by publishing a new model version** that includes
   the factor. The evaluation report and an ADR accompany the change.
6. **Retirement is soft by default.** The definition, its raw history and its lineage are
   kept; the factor simply stops being computed for new dates once no retained model
   uses it.
7. **A hard purge** deletes a factor's stored values. It exists only as an explicit
   command that requires a confirmation flag, refuses a factor in any retained model
   version, and records what it removed.

### Runs and revisions

8. **The latest successful run for a model version and date range is current.** When
   source data is revised, a new run supersedes the old one. The run history stays: every
   run keeps its record and its manifest.
9. **There is no full bitemporal history of factor values.** A past report can be
   reproduced by re-running its manifest
   ([ADR 0006](0006-data-through-duk-results-as-run-artifacts.md)), not by reading
   superseded values from the store.

### Retention

10. **Full security-level data is kept for the production model version and one prior
    version.** Older versions keep their factor returns, covariance matrices, index
    levels, regression statistics and diagnostics, which are small. Raw descriptors are
    model-independent and are kept once.
11. Run manifests are kept indefinitely. The retention of superseded runs' security-level
    files is a fafnir store policy; fu only requires that the current run of each
    retained version is present.

### Commands

12. The lifecycle is driven by `fu factor add`, `fu factor evaluate`, `fu factor retire`
    and `fu model new` ([ADR 0010](0010-agent-operability.md)), so an agent can carry out
    each step end to end.

## Consequences

- Research can proceed at any pace without disturbing production numbers.
- Comparing the production version with its predecessor needs no re-run; anything older
  does.
- Each new model version means a full-history re-estimation. At the measured compute cost
  that is minutes; the loading and storage are the real cost.
- Storage grows with the number of retained versions and the size of the library. The
  sizing figures are in fafnir's sizing report.

## Alternatives considered

- **Edit a model's factor set in place.** Rewrites published history. Rejected.
- **Full bitemporal factor history.** Multiplies the largest data sets and complicates
  every read. Worth it only if past reports must be reproduced exactly as issued without
  a re-run, which is not a current need.
- **Keep only the production version.** Smallest footprint, but every comparison with the
  previous version would need a re-run.
- **Hard deletion on retirement.** Destroys lineage for values that reports may cite.

## Amendment 2026-12-04: the lifecycle commands as built (M10)

R-IDs: R9, R10, R11, R15.

Building the commands settled what is fu's and what is fafnir's, and four questions the
decision above left open.

1. **fafnir holds the states; fu writes the files that move them.** A factor's state
   is `factor.factor_def.status` in fafnir; a model's is `factor.model_def.status`.
   fu's commands write registry files (`registry_version` 1, fafnir's schema, vendored)
   that `fafnir factor registry sync` applies, run by the operator. A file that names
   only factors (`fu factor add`, `fu factor retire`) changes no model version: fafnir
   adds or updates the factors it names and leaves everything else. `draft` and
   `published` are written by fu; `production` and `superseded` only by
   `fafnir factor promote`.
2. **A model version outside the code is a model file.** `fu model new --from
   NAME@VERSION|FILE` writes a JSON file holding the full configuration, its status
   (`draft`), its `config_hash`, the predecessor's name, version and hash, and the rows
   and statuses of the factors it adds; and the registry file for it. Every computing
   command takes `--model-file`; `--config` is refused beside it. The file is checked on
   every use: a configuration that no longer hashes to the recorded value (an edit by
   hand, other industry maps) is refused (decision 2). The predecessor is only read. A
   version with the source's name and version, an output file holding a published
   version, and a configuration identical to the source's are refused.
   `fu model publish FILE --yes` marks a draft published, the owner's decision; the file
   is never rewritten after.
3. **A research factor is a descriptor module outside the package.** `fu factor add
   --from-module` imports a Python file registering descriptors, checks every declared
   input against what `fu.data` reads and the lookback against the engine's 252
   sessions, and records the file's sha256 in the factor's definition. A model that
   uses one lists `(file name, sha256)` in its configuration (`descriptor_modules`), so
   in its hash; a changed module is refused before it runs. The list is left out of the
   configuration when empty, so no existing model's hash changed. **A version that uses
   a research module cannot be published**: a published version runs nightly from the
   released fu, so the descriptor moves into `fu.descriptors`, in a release, first.
   `fu factor add` computes the factor's raw descriptors and its exposure over a range
   by appending it as a style to the base model; adding a style changes no other
   style's exposure (each is standardized, imputed and orthogonalized on its own
   definition), so the candidate is exactly what it would be in a new version, and a
   test holds both that and the production hash. The first fully observed date it
   measures over a range is reported, not recorded: the registry's is measured over the
   full history (ADR 0005).
4. **Retiring a factor of the production model** (decision 7's refusal, made precise):
   `fu factor retire` refuses it unless a replacement version made from production
   without it is given, and then only to `deprecated`; it is `retired` once the
   replacement is production. Retirement stays soft.
5. **The hard purge is fafnir's, not fu's** (replaces decision 7's command). fu never
   writes to the warehouse (CLAUDE.md, invariant 3) and holds no stored values to
   delete. fafnir keeps every factor's registry row; what can be removed is a model
   version's security-level files, by `fafnir factor purge --model M --version V`, which
   has a dry run, requires `--yes`, and is run by the operator once the owner has
   confirmed the version is no longer retained (decision 10). `fu factor retire --purge` refuses (exit 2) and says so.
6. **`fu index rebuild` is a consistency check, not a builder.** Index levels come only
   from runs: a run chains them in passing (ADR 0002), and a restated history is a new
   run that chains them again. A second writer of the same numbers outside a run would
   be an artifact the loader cannot trace to a run (invariant 4), so the command builds
   none. It rechains each factor's stored returns across the runs given, from the first
   stored level, and reports every level or index return that differs (exit 4); it
   writes nothing. On the golden fixture it reproduces every level exactly.

Promotion still happens only by publishing a new version (decision 5), and the steps
on the host (sync, backfill load, promote, purge) stay with fafnir's `fafnir-factors`
skill. fu's skills, `add-factor` and `retire-factor`, hand those steps over rather than
repeat them (ADR 0010, amendment).

## Amendment 2026-12-19: publishing a built-in version (M9)

fafnir's loader takes a `backfill` or `daily` run only of a version its registry holds
as `published` (fafnir ADR 0026), and `fafnir factor registry sync` publishes a version
when the file says so. A version made with `fu model new` reaches that through
`fu model publish`. The built-in `us_equity_v1@1` has no model file, and `fu registry
export` without `--model-file` writes every configuration as `draft`, so nothing could
export version 1 as published, and M9's pilot could not load (found 2026-12-19, fu#45).

- **`--model-file` also takes `NAME@VERSION` of a built-in version**, as `--base-model`,
  `--source` and `--production-model` already do (`resolve_model`). A built-in version
  is published: it is in the released package, reviewed with it, and the package never
  changes it. `fu registry export --model-file us_equity_v1@1` therefore writes the file
  that publishes version 1, with the same `config_hash` as the plain export.
- **The owner's decision is the sync.** Exporting the file changes nothing; `fafnir
  factor registry sync` with it is the operator's step that publishes the version in the
  warehouse, after which it never changes (decision 5).
- **`--config` stays refused beside it**, as beside any published version: a setting
  overridden for a timing run (2026-12-19's `start_date`) cannot ride into the file that
  publishes the version.
- On the run commands, `--model-file us_equity_v1@1` computes what the default
  computes. The plain export is unchanged, so fafnir's nightly identity check (name,
  version and hash) reads the same either way.

## Amendment 2026-12-22: what a model version's hash must cover (the audit before M9)

Findings R2-2, R2-7 and R2-8 of M9 step 3, the independent audit of 0.27.0 (fu#67),
deferred by the owner from 0.28.0 to 0.29.0. Decision 2 says fu refuses a published
version whose configuration no longer hashes to the recorded value; the audit found
three ways around it. None changes a computed number or a published hash: version 4
still hashes to `5f1f2e35…`, and versions 2 and 3 to theirs.

1. **A style lists each descriptor once** (R2-2). The model document holds a style's
   descriptors as a mapping (fafnir's `descriptor_weights`), so a descriptor listed
   twice collapsed to one entry there while the exposure added it twice: a hand-edited
   file with Earnings Yield as `cash_flow_to_price` 0.25, `earnings_to_price` 0.75,
   `cash_flow_to_price` 0.25 hashed as version 4 and moved its factor returns by up to
   0.6% a day under version 4's run ids. `fu model new` already refused it; now
   `fu.model.Style` itself does, so no route (a model file, `config_from_dict`, the API)
   builds such a configuration.
2. **A model file records its hash** (R2-2). A file with `config_hash` null was not
   checked at all, so any edit ran under the version's name. `load_model_file` refuses
   it, and `check_model_hash` passes an unhashed model only when it is a built-in
   version exactly as built (`resolve_model` gives those no file and no recorded hash).
3. **A descriptor's definition version is in the hash** (R2-7). ADR 0005 and
   `fu.descriptors` say a changed definition changes the descriptor's
   `definition_version`, but the model document wrote the constant `"1"` for every
   factor, so a bumped descriptor left `config_hash` unchanged. A style factor's
   `definition_version` in the document (and in its registry row) is now its
   descriptors': `"1"` while every one is at `"1"`, otherwise each descriptor's
   `code=version` in the style's order (`fu.run.style_definition_version`). Every
   descriptor is at `"1"` today, so every document, and every published hash, is
   byte for byte what it was. A descriptor whose definition fu does not know (its
   research module not loaded) is refused, never given a version. The market and
   industry factors stay at `"1"`: their definitions are fu's estimation and industry
   rules, and the industry map is hashed in the configuration. New descriptor codes
   (`stom_adj`, `dividend_to_price_capped`) remain the way a changed definition has been
   made so far; a bumped version is now an equally safe one.
4. **A reproduction under another configuration is a mismatch** (R2-8). `fu run
   reproduce` compared the configuration's hash only after recomputing, and a run that
   starts from stored state stopped before that, at the state's hash check (exit 3).
   The hash is now compared first, before anything is computed, and another
   configuration is reported as a mismatch (exit 6) for every chunk, as the reproduce
   runbook says.
