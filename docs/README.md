# fu documentation

| Document | What it is | State |
|---|---|---|
| [`adr/`](adr/README.md) | Architecture decision records: why fu is what it is | ADRs 0001–0012 accepted (0011–0012 at Gate B, 2026-12-06) |
| [`guides/`](guides/README.md) | Running the model, reading diagnostics, attribution and risk from Python; CI runs every example | current (M12) |
| [`methodology.md`](methodology.md) | The model, conventions, transformations, estimation, risk, known data limitations | current for version 4; its measured dates and real worked example wait for a history on repaired prices (#75, fafnir#515) |
| [`test-strategy.md`](test-strategy.md) | What is tested and what is deliberately not | current |
| [`performance-budgets.md`](performance-budgets.md) | Time and memory budgets and the measurements behind them | current |
| [`runbooks/`](runbooks/) | Adding a factor, retiring a factor, a new model version, reproducing a run | current (M10) |
| [`../ROADMAP.md`](../ROADMAP.md) | Milestones and exit criteria | current |
| [`../CHANGELOG.md`](../CHANGELOG.md) | What each release changed | current |
| [`../CLAUDE.md`](../CLAUDE.md) | Working agreement for agents: invariants, commands, guardrails | current |

The files a run writes are fafnir's contract, documented there and not repeated here: the
[manifest and registry schemas](https://github.com/rtrimble13/fafnir/blob/main/doc/schemas/README.md),
and every column in the
[data dictionary](https://github.com/rtrimble13/fafnir/blob/main/doc/data_dictionary.md#the-factor-store-parquet-files-under-factor-store_dir).
