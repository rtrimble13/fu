# Model files

Model versions outside the code (ADR 0009, amendment 2026-12-04): each is written by
`fu model new` and checked against its recorded `config_hash` on every use. A file is
never edited by hand: a change is a new version. `fu model publish FILE --yes` marks a
draft published, the owner's decision. The file's `.registry.json` is what
`fafnir factor registry sync` reads.

| File | Version | Status | What it changes |
|---|---|---|---|
| `us_equity_v1-2.json` | `us_equity_v1` 2 | published 2026-12-20 (the owner; synced into fafnir 15:44 UTC, config_hash `832fb34c…`) | Version 1 with the domestic filer family extended: EDGAR's spellings of the small-business forms and the forms only a domestic issuer files (ADR 0003, amendment 2026-12-20), and Liquidity with NASDAQ's pre-2004 volume restated (`stom_adj`, `stoq_adj`, `stoa_adj` at version 1's weights; ADR 0005, amendment 2026-12-20). Made with `maps/siccodes49.txt` and `maps/industry_map.csv` by `fu model new --from us_equity_v1@1 --version 2 --set 'estu.domestic_forms+=…' --style liquidity=stom_adj:0.35,stoq_adj:0.35,stoa_adj:0.30`. |
| `us_equity_v1-4.json` | `us_equity_v1` 4 | published 2026-12-21 (on the owner's authorization, by the agent through `fu-host`; synced into fafnir 19:00 UTC, config_hash `5f1f2e35…`) | Version 3 with Dividend Yield winsorized among the payers: `winsor_among_nonzero = ["dividend_to_price_capped"]`, so the 5-MAD rule still clips when half the ESTU pay nothing (ADR 0008, amendment 2026-12-21). Made with `maps/siccodes49.txt` and `maps/industry_map.csv` by `fu model new --from models/us_equity_v1-3.json --version 4 --set winsor_among_nonzero=dividend_to_price_capped`. |
| `us_equity_v1-3.json` | `us_equity_v1` 3 | published 2026-12-21 (the owner; synced into fafnir 14:24 UTC, config_hash `bb81d205…`) | Version 2 with Dividend Yield capped: `dividend_to_price_capped`, missing above 25% of cap, so a liquidating distribution is not read as a yield (ADR 0005, amendment 2026-12-21). Made with `maps/siccodes49.txt` and `maps/industry_map.csv` by `fu model new --from models/us_equity_v1-2.json --version 3 --style dividend_yield=dividend_to_price_capped:1.0`. |

Version 1 is built in (`us_equity_v1@1`) and has no file.
