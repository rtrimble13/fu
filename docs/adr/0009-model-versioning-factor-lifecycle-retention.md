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
