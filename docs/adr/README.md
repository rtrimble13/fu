# Architecture decision records

Each record states one decision: the context that forced it, what was decided, what
follows from it, and the alternatives that were rejected. A decision is changed by
writing a new record that supersedes the old one, never by editing an accepted record's
decision.

Format: the header block gives Status, Date, Related records and `R-IDs`, the project
requirements the decision serves (defined in the
[master roadmap](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md)).
Then: Context, Decision, Consequences, Alternatives considered. Files are named
`NNNN-slug.md`; the next free number is 0013. Records of the Economic Indicators
operation cite its requirement ids (`EI-R…`), defined in that operation's master roadmap
in rtrimble13/fafnir. A proposed record's number is claimed when it merges; 0011 and
0012 were accepted at that operation's Gate B, 2026-12-06.

| ADR | Decision | R-IDs |
|---|---|---|
| [0001](0001-standalone-python-package.md) | fu is a standalone Python package, released on every merge | R5, R11, R13, R14 |
| [0002](0002-the-model.md) | The model is a daily Barra-style cross-sectional regression | R1, R3, R4, R9 |
| [0003](0003-universe-and-point-in-time-rules.md) | Universe, estimation universe and the point-in-time rules | R1, R2, R6 |
| [0004](0004-industries-from-point-in-time-sic.md) | Industry factors come from point-in-time SEC SIC codes | R1, R2, R6 |
| [0005](0005-v1-factor-set-and-history-start.md) | The v1 factor set, its descriptors and where history starts | R1, R2, R9 |
| [0006](0006-data-through-duk-results-as-run-artifacts.md) | Data comes in through duk; results go out as run artifacts | R2, R5, R6, R11 |
| [0007](0007-simple-risk-model.md) | A simple risk model in v1 | R1, R2, R8 |
| [0008](0008-diagnostics-and-analysis-library.md) | Diagnostics in two layers, and one analysis library | R8, R9, R15 |
| [0009](0009-model-versioning-factor-lifecycle-retention.md) | Model versioning, the factor lifecycle and retention | R2, R6, R9, R11 |
| [0010](0010-agent-operability.md) | fu is operated by agents through a non-interactive CLI | R9, R10, R11, R15 |
| [0011](0011-indicator-diagnostics-in-two-layers.md) | Indicator diagnostics in two layers, and no macro model | EI-R3, EI-R4, EI-R6, EI-R10, EI-R15; R8 |
| [0012](0012-business-cycle-regime-model.md) | The business-cycle regime model | EI-R3, EI-R4, EI-R6, EI-R9, EI-R10, EI-R15 |
