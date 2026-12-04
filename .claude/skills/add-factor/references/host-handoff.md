# Handing a new model version to the host

fu ends at files: a model file, its registry file, run artifacts. Everything on the
warehouse host is fafnir's and goes through the **fafnir-factors** skill (in
rtrimble13/fafnir, `.claude/skills/fafnir-factors/`), whose standing rules apply:
operator commands are proposed with their dry-run output, never run by the agent.

The sequence for a draft version `us_equity_v1` version `2` (names illustrative):

| Step | Command | Who |
|---|---|---|
| 1 | deploy the fu release that holds the descriptor in `fu.descriptors` | operator |
| 2 | `fafnir factor registry sync models/us_equity_v1-2.registry.json --dry-run`, then without | operator |
| 3 | `fu --format json backfill --model-file models/us_equity_v1-2.json --from 1999-01-04 --to D --chunk year --dsn ... --state-dir ... --out ...` | the owner approves in advance (M9 rules) |
| 4 | `fafnir factor load <artifact> --dry-run`, then without, per chunk | operator (a full-history load) |
| 5 | compare: `duk factor returns` / `fu factor evaluate` / attribution, draft against production over the same dates | agent |
| 6 | `fu model publish models/us_equity_v1-2.json --dry-run`, then `--yes` | owner |
| 7 | `fu registry export --model-file models/us_equity_v1-2.json --sic-map F --industry-map F --out models/us_equity_v1-2.registry.json`, then step 2 again (the file now says `published`) | agent writes, operator syncs |
| 8 | `fafnir factor promote --model us_equity_v1 --version 2 --dry-run`, then `--yes` | operator |
| 9 | the nightly's settings name the new version; `fafnir factor status` the next morning | operator, then agent |

What the comparison (step 5) reports: each existing factor's return correlation and
tracking difference between the versions over the shared dates, the new factor's
diagnostics (`fu diagnose`), the regression R² change, and any diagnostic breach. A
difference is expected (the regression has one more factor); a breach of an invariant
(`constraint_residual`, `pure_factor_max_error`, `index_consistency_max_error`) is a
defect in fu: stop and escalate.

Never: sync a registry file the owner has not seen; promote a version whose full
history is not loaded; edit a published model file or a registry file by hand.
