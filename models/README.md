# Model files

Model versions outside the code (ADR 0009, amendment 2026-12-04): each is written by
`fu model new` and checked against its recorded `config_hash` on every use. A file is
never edited by hand: a change is a new version. `fu model publish FILE --yes` marks a
draft published, the owner's decision. The file's `.registry.json` is what
`fafnir factor registry sync` reads.

| File | Version | Status | What it changes |
|---|---|---|---|
| `us_equity_v1-2.json` | `us_equity_v1` 2 | draft | Version 1 with the domestic filer family extended: EDGAR's spellings of the small-business forms and the forms only a domestic issuer files (ADR 0003, amendment 2026-12-20). Made with `maps/siccodes49.txt` and `maps/industry_map.csv`. |

Version 1 is built in (`us_equity_v1@1`) and has no file.
