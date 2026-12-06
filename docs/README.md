# fu documentation

| Document | What it is | State |
|---|---|---|
| [`adr/`](adr/README.md) | Architecture decision records: why fu is what it is | ADRs 0001–0012 accepted (0011–0012 at Gate B, 2026-12-06) |
| [`methodology.md`](methodology.md) | The model, conventions, transformations, estimation, risk, known data limitations | planning draft; completed in M12 |
| [`test-strategy.md`](test-strategy.md) | What is tested and what is deliberately not | current |
| [`performance-budgets.md`](performance-budgets.md) | Time and memory budgets and the measurements behind them | current |
| [`runbooks/`](runbooks/) | Adding a factor, retiring a factor, a new model version, reproducing a run | current (M10) |
| [`../ROADMAP.md`](../ROADMAP.md) | Milestones and exit criteria | current |
| [`../CHANGELOG.md`](../CHANGELOG.md) | What each release changed | current |
| [`../CLAUDE.md`](../CLAUDE.md) | Working agreement for agents: invariants, commands, guardrails | current |

Still to come, with the milestone that writes each:

- Usage guides with runnable examples for the CLI and the library (M12).
- The data contract reference for run artifacts, generated from the manifest schema in
  `src/fu/artifacts/schema/` (M5).
