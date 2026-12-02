# fu

fu is a factor-modeling utility for the [fafnir](https://github.com/rtrimble13/fafnir)
market-data warehouse. It will compute, for US equities and reproducibly from
point-in-time data:

- **factor exposures**: each security's standardized score on market, industry and style
  factors;
- **factor returns**: estimated each trading day by a cross-sectional regression
  (a Barra-style model);
- **specific returns** and a simple **risk model** (factor covariance and specific risk);
- **factor-mimicking index levels**.

fu reads the warehouse only through fafnir's `duk` utility and writes its results as
self-describing files, which fafnir loads, stores and serves.

## Status

**Planning stage. Nothing is built yet, and there is nothing to install.** As of
2026-12-02 this repository holds the decisions and the plan:

| Document | What it is |
|---|---|
| [`docs/adr/`](docs/adr/README.md) | The architecture decision records: why fu is what it is |
| [`ROADMAP.md`](ROADMAP.md) | Milestones, exit criteria and dependencies on other repositories |
| [`docs/methodology.md`](docs/methodology.md) | The model, in outline (planning draft) |
| [`docs/test-strategy.md`](docs/test-strategy.md) | What will be tested, and what will not |
| [`docs/performance-budgets.md`](docs/performance-budgets.md) | Time and memory budgets and the measurements behind them |

fu is one repository in a larger project. The project's master roadmap lives in fafnir:
[`doc/plans/operation-fafnir-master-roadmap.md`](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md).

## What it will be

A pure-Python package (3.11 or later, Linux only), installable with pip, with a
non-interactive command line (`fu compute`, `fu backfill`, `fu diagnose`, `fu factor ...`,
`fu model new`) and a library (`fu.analysis`) for attribution and risk decomposition.
See [ADR 0001](docs/adr/0001-standalone-python-package.md).

## License

See [`LICENSE`](LICENSE).
