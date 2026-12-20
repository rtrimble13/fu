# ADR 0003: Universe, estimation universe and the point-in-time rules

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0002](0002-the-model.md), [ADR 0004](0004-industries-from-point-in-time-sic.md),
  [ADR 0006](0006-data-through-duk-results-as-run-artifacts.md),
  [test strategy](../test-strategy.md); fafnir ADR 0014 (a venue transfer is not a
  delisting), ADR 0016 (the 1998 survivorship floor), ADR 0018 (bitemporal fundamentals)
- R-IDs: R1, R2, R6

## Context

A factor model is only as honest as its inputs. Two questions decide that.

1. **Which securities?** Some get exposures (the *coverage universe*). A liquid subset is
   used to estimate factor returns (the *estimation universe*, ESTU). Both must be
   decided using only what was known on each date.
2. **What was known when?** A backtest that uses a number before the market could have
   known it has *look-ahead*. Its results look better than anything achievable.

What the fafnir warehouse provides, as found in discovery:

- Delisted securities are present from 1998-01-01 (the *survivorship floor*); before
  that only survivors are held.
- Fundamentals are bitemporal: each version of each statement has a `known_from` date and
  a `knowledge_source` of `filed` (the SEC filing date), `observed` (a restatement dated
  the day the warehouse loaded it) or `estimated`.
- Daily market cap is point in time: the raw close times the share count from the latest
  balance sheet in force that day.
- **Delisting returns are absent.** A dead security's price history ends at its last
  trade. Bankruptcies and forced delistings usually lose most of their remaining value
  after that, so ignoring the exit overstates returns and biases size, value and momentum
  factors. The *reason* for each delisting is recorded.
- There was no risk-free rate; a Treasury rate load is being added to fafnir.

## Decision

### Coverage universe

Every primary-share-class security that has financial statements and a point-in-time
market cap on the date. In practice this is what fafnir's Sharadar feed supports.
Exchange-traded funds, other funds and secondary share classes are excluded in v1: they
have no statements or no market cap of their own.

### Estimation universe

Membership is reviewed on the last trading day of each month, using data known that day,
and is then fixed until the next review. The one exception is that a security leaves on
the session after its delisting date (corrected 2026-12-04; see the amendment of that
date). A security is in the ESTU when all of these hold:

| Rule | Threshold |
|---|---|
| Type and venue | US-domiciled common stock listed on NYSE, NASDAQ or AMEX |
| Currency | Trades in USD and reports statements in USD |
| Price | Median raw close over the last 20 sessions is at least $1 |
| History | At least 60 sessions of price history |
| Trading | Traded on at least 90% of the last 63 sessions |
| Size | Enters when it is among the names that make up the top 98% of eligible total market cap; leaves when it falls outside the top 99% |
| Industry | Has a point-in-time industry ([ADR 0004](0004-industries-from-point-in-time-sic.md)) |

The gap between the 98% entry line and the 99% exit line is deliberate (*hysteresis*): a
security hovering at the boundary does not flip in and out each month. Every threshold
except the $1 price rule is relative, so none needs an inflation adjustment across 28
years.

The rule and its thresholds are part of the model configuration and are hashed with it
([ADR 0009](0009-model-versioning-factor-lifecycle-retention.md)).

### Knowledge-date rule for fundamentals

A statement value may be used in an exposure dated `t-1` only if its `known_from` is on
or before `t-1`. The period-end date is never used as an availability date. Each raw
fundamental descriptor stores the knowledge date of the latest statement it used.

- `filed` and `observed` versions are used as dated.
- `estimated` knowledge dates are used too. They are conservative lags, and dropping them
  would remove securities for no gain. The descriptor row is flagged as resting on an
  estimated date, and the share of such rows is a reported diagnostic.

Prices, volumes, market caps, corporate actions and classification are read as of the
date. The adjusted price series is used only to form returns, never as a price level.

### Delisting returns

fu adds one imputed final return for a security that delists, on the first session after
its last trade, by this rule:

| Recorded reason | Imputed return |
|---|---|
| Bankruptcy, liquidation, or delisting for performance or regulatory cause, on NYSE or AMEX | -30% |
| The same, on NASDAQ | -55% |
| Merger or acquisition | 0 (the last trade already reflects the terms) |
| Venue transfer | Not a delisting; nothing is imputed |
| Reason unknown | -30% |

The magnitudes follow Shumway (1997) and Shumway and Warther (1999). Every imputed return
is flagged, and the rule is versioned with the model configuration. Imputed returns enter
the security's return history and the regression on that day.

### Risk-free rate

The 3-month Treasury bill secondary-market rate (FRED series `DTB3`, quoted on a discount
basis), converted to a daily simple return. For day `t`, fu uses the latest value
published as of `t-1`. The conversion rule is recorded in the model configuration.

### The leakage standard

Changing any input dated after day `t` must leave every output for day `t` and earlier
unchanged, bit for bit. This is tested directly ([test strategy](../test-strategy.md)).

## Consequences

- The ESTU is a few thousand names on a typical day. Coverage is about 5,300.
- Model history cannot start before 1998, and factors with lookbacks start later
  ([ADR 0005](0005-v1-factor-set-and-history-start.md)).
- Delisting returns are an estimate, not an observation. Every document that reports
  factor returns says so.
- Restatements before the warehouse's 2026 backfill are dated to that backfill, so
  history reads *as first reported*. That is the conservative point-in-time view, and it
  is a stated limitation.
- Market cap steps at filing dates, has no free-float adjustment, and the primary share
  class carries the whole issuer. Weights and the Size factor are slightly stale between
  filings.

## Alternatives considered

- **No delisting adjustment.** Rejected: a known bias, when the data to reduce it is
  already held.
- **Wait for true delisting returns.** Would mean buying data, which is out of scope.
- **Fixed dollar size and liquidity floors.** Rejected: they need an inflation series to
  mean the same thing in 1999 and 2026.
- **Daily ESTU review.** Rejected: more churn in the regression for no benefit.
- **Drop `estimated` knowledge dates.** Rejected: see the rule above. A model
  configuration may still exclude them.

## Amendment 2026-12-03: what building the universe rules fixed

Written when the engine was built (milestone M4). R-IDs: R1, R2, R6.

1. **A delisting return lands when the delisting is known.** The decision places it on
   the first session after the last trade. Where the warehouse records the delisting
   date or the vendor's terminal event later than that, the return lands on the first
   session on or after the later of the two, covering every session since the last
   trade. Otherwise the return on that session would rest on a fact dated after it,
   and the leakage standard forbids that.
2. **Reasons outside the table.** `voluntarydelisting` and a bare `delisted` are treated
   as unknown (-30%). A distressed delisting on a venue other than NASDAQ is treated
   as NYSE or AMEX (-30%).
3. **Type, venue, category and trading currency are today's.** fafnir holds them only
   as of today (its `*_current` columns). The ESTU's type and venue rules therefore read
   a security's current or terminal attributes for every date, a mild look-ahead that
   the methodology states. The accepted vendor categories are configuration and are to
   be checked against the warehouse's vocabulary on the host.
4. **Coverage**, exactly: a primary share class (`share_class_role = own`) that is not
   a fund or ETF, with a market cap from a bar at most 21 sessions old, some statement
   version known by the date, and not past its delisting date.
5. **History** is counted in bars, and the trading rule needs at least 57 of the last
   63 sessions.
6. **Seeding the hysteresis.** The size rule depends on the previous review's members.
   A run given no stored state seeds the rule at the first month-end with a full
   63-session window in its lookback; every later chunk and run carries the state
   forward. A daily run continues from the stored state, so the ESTU is a function of
   the model's start, not of where a run happened to begin.

## Amendment 2026-12-03 (M4b): domicile from SEC filer status, point in time

R-IDs: R1, R6, R12. Decided by the owner (option 2 of the estimation-universe
look-ahead brief).

**Context.** Item 3 of the amendment above left the ESTU reading a security's exchange,
vendor category, fund or ETF flags and trading currency as of today. The category
carried the domicile test, and domicile changes with corporate events (a
re-incorporation abroad, a foreign issuer becoming a domestic filer), so a company was
judged by its current state across its whole history.

**Decision.**

1. **Domicile is the security's SEC filer status on the date.** On a review date a
   security is a *domestic filer* when the latest of its filings of either family with
   `filing_date` on or before the review session is of the domestic family:
   `10-K`, `10-K405`, `10-KSB`, `10-KSB40`, `10-KT`, `10-Q`, `10-QSB`, `10-QT`. The
   foreign family is `20-F`, `40-F`, `6-K`. An amendment (`/A`) counts as its form.
   Any other form says nothing and does not interrupt a status. A day whose filings
   include both families changes nothing: the status before it stands. With no filing
   of either family yet the status is unknown, and an unknown security is not a
   domestic filer (`EstuRule.unknown_filer_is_domestic = False`; true would admit it on
   the current category alone, a look-ahead). The knowledge cut is the review
   session's own, the cut a statement's `known_from` and a SIC interval's start use.
   "Domestic filer" replaces "US-domiciled": it is the SEC's test (a company that has
   lost foreign-private-issuer status files 10-K and 10-Q), and it is dated.
2. **The vendor category keeps only the instrument type**, still read as of today:
   common stock of any domicile prefix, `Domestic`, `Canadian` or `Foreign`, each as
   `Common Stock`, `Common Stock Primary Class` or `Common Stock Secondary Class`
   (`EstuRule.common_stock_categories`). An ADR is a depositary receipt, another
   instrument, and stays out. The list is to be checked against the warehouse's
   vocabulary on the host, as before.
3. **What stays current-state in v1:** the exchange, the fund and ETF flags, the
   trading currency and the instrument category. fafnir snapshots these four nightly
   from now on (its half of M4b), so their history accrues.
4. **The M9 pilot measures the effect before the full backfill**
   (`scripts/measure_estu_attributes.py`): the ESTU security-dates on which the filer
   rule and the category rule it replaced disagree, the securities behind them, and
   each factor's daily return under both; and, once the snapshot exists, the
   securities whose snapshot attributes differ from today's and their ESTU
   security-dates. The result is reviewed, and a material difference stops the
   backfill for a decision.

**The read fafnir provides: `panel_filings`.** fafnir implements this contract in
`duk.datasource.panels`, beside the M3 reads:

```
panel_filings(*, dsn, start_date, end_date, security_ids=None) -> Panel  # (pyarrow.Table, lineage)

Rows: one per EDGAR filing header landed in landing.edgar_filing_header (M0b) whose
      CIK is linked to a security, for every security with a price bar in
      [start_date, end_date] (or, when security_ids is given, for those securities),
      with filing_date <= end_date. Every such filing, including those before
      start_date: the as-of rule needs the status in force when the range begins.
      A CIK linked to several securities gives one row per security.
Columns (in this order, these Arrow types):
  security_id   int64    fafnir's security_id
  cik           string   10 digits, zero-padded
  filing_date   date32   the date EDGAR's index gives the filing
  form_type     string   as EDGAR's index writes it: "10-K", "10-K405", "10-Q",
                         "20-F", "40-F", "6-K", "10-K/A", "SC 13G", ...
Order: security_id, filing_date, form_type.
Lineage: the M3 lineage block (read "panel_filings"; relations naming the landing
         table and the CIK link; sources with the highest ingestion_run_id among
         the rows returned; read_at; fafnir_version; args), valid against the
         manifest schema's lineage_block.
Served over the HTTP API under the M3 row limit; over it, refused with the same
message.
```

fu filters the form types itself; fafnir returns every landed form. fafnir's loader
lands one header per CIK and quarter, preferring a 10-K or 10-Q, else the first filing
of any form, so a status change is dated to the quarter's landed filing, not
necessarily the day the company's status changed: a stated limitation.
`fu.data.MIN_FAFNIR` is 3.20.0, the fafnir minor planned after M6's 3.19.0, to be
confirmed when the read ships.

**Consequences.** The model configuration changes (new `EstuRule` fields), so the
model hash changes; no model version had been published. A security with no landed
filing of either family is outside the ESTU, which costs nothing the industry rule did
not already exclude (no SEC filer match means no point-in-time industry either). The
leakage test adds filings dated after the cut. The golden fixture gains
`filings.parquet` with planted filer histories, and its expected exposures were
regenerated.

**Alternatives considered.** Accepting the look-ahead with no change (option 1), and
reconstructing every attribute's history before the backfill (option 3: exchange from
vendor events, category from a source that does not exist), both declined by the owner.

## Amendment 2026-12-20 (M9 pilot): the filer forms EDGAR writes; version 2

R-IDs: R1, R6, R12. Decided by the owner on the M9 pilot's ESTU gate (option A of the
gate review, 2026-12-20).

**Context.** The gate (`scripts/measure_estu_attributes.py`, item 4 of the M4b
amendment) ran on the 1999 pilot of `us_equity_v1` version 1. The filer rule admitted
701,017 ESTU security-dates against the category rule's 733,987: 5.2% changed, from
236 securities, a material difference. All 236 were classified from fafnir's landed
headers:

| Cause | Securities |
|---|---|
| The current CIK is a later holding company or successor; the predecessor's filings are not in the warehouse | 137 |
| EDGAR writes the small-business forms without a hyphen; version 1's list never matches them | 15 |
| A new listing is unknown from its IPO to its first 10-Q; its prospectus does not count | 17 |
| Foreign forms in the year: the rule working as meant | 8 |
| Knock-on: the size rule keeps the top 98% of *eligible* cap, so the cut moves | 59 |

1. **The spelling.** EDGAR's index writes `10KSB`, `10QSB`, `10KSB40` and `10KT405`
   (and their `/A`), never `10-KSB`. They were filed from 1994 to 2009, and the M4b
   list never matched them. In fafnir's headers, about 1,000 securities a year in
   1996–2007 filed only these, so the rule held them unknown, and so outside the ESTU,
   for as long as they filed them. Most are below the size cut, which is why only 15
   showed in 1999.
2. **Forms only a domestic issuer files.** A foreign private issuer files a different
   form for each of these, so each says *domestic* as reliably as a 10-K does:
   - registration: S-1, SB-2, S-3, S-3ASR, S-4, S-11, 10-12B, 10-12G, 10SB12B, 10SB12G
     (a foreign issuer files F-1, F-3, F-4, 20-F or 40-F registrations);
   - current reports: 8-K, 8-K12B, 8-K12G3 (a foreign issuer files 6-K);
   - proxies: DEF 14A, DEFM14A, PRE 14A (foreign private issuers are exempt from the
     proxy rules).

   fafnir lands one header per CIK and quarter, preferring a 10-K or 10-Q, so these
   are landed exactly in the quarters with no periodic report: a new holding
   company's S-4 or 8-K12B, an IPO's S-1, a spin-off's 10-12B. Measured on fafnir's
   headers against the nearest periodic report of the same CIK within a year, they
   agree with the domestic family in 98.6% (S-4) to 100% of the classifiable cases.
   Over all landed years, about 50 filings disagree (S-4 18, 8-K 18, DEF 14A 6, S-1 5,
   others 1 each). Such a foreign issuer counts as domestic only until its next landed
   foreign report, typically the next quarter.

**Decision.**

1. **Version 2 of `us_equity_v1`** (`models/us_equity_v1-2.json`, made by
   `fu model new --from us_equity_v1@1 --version 2 --set 'estu.domestic_forms+=…'`
   with the repository's maps) has version 1's configuration with the domestic family
   extended by the forms of items 1 and 2. It is a draft; publishing it is the owner's
   decision (`fu model publish`). Version 1 is published and does not change
   (CLAUDE.md, invariant 6): its list, and its hash `bbc3719b…`, are held by a test.
2. **The foreign family is unchanged.** For membership, foreign and unknown are the
   same (neither is domestic), so a foreign form adds nothing to an unknown status. It
   could only interrupt a domestic one, wrongly when the form is ambiguous: F-4
   disagrees with the nearest periodic report in 10% of cases. S-8 is in neither
   family, because foreign issuers file it too.
3. **No look-ahead is added.** An unknown status stays not domestic
   (`unknown_filer_is_domestic = False`). The owner declined both letting an unknown
   status take its first later filing's family (a look-ahead) and the category's
   domicile (the rule M4b replaced).
4. **`fu model new --set` takes a list setting**: `KEY=A,B,C` replaces the list and
   `KEY+=A,B` appends to the source's. An empty, repeated or already present item is
   refused. The gate script takes `--model-file`, so the gate can be run on version 2.

**Consequences.**
- Version 2 recovers the 15 small-business filers and the 17 new listings, the six
  holding companies whose only 1999 filing was an S-4, C-Cube's 10-12G, and those of
  the 16 reorganised in 1998–99 that landed an S-4 or 8-K before their first 10-Q:
  about 55 of the 123 securities outside the knock-on. The knock-on moves with them.
  The gate is run again on version 2 before the full backfill.
- **Stated limitation: a successor CIK.** fafnir links a security to one CIK (its
  current one) and lands headers only for linked CIKs. A company whose current
  registrant is a later holding company or successor has no filing before that
  registrant's first. It stays unknown, and outside the ESTU, until then: 113
  securities in 1999 (Comcast until 2002, Exelon and T. Rowe Price until 2000, MGE
  Energy, Walgreens Boots Alliance, APA, Viatris…). Across the history, about 1,130
  securities traded at least a year before their current CIK's first filing, most of
  them with a first filing in 1999–2002. The fix is in fafnir, a CIK history that
  links a registrant to its predecessor. No source for it is known, so it is not
  planned. methodology.md lists it as a limitation.

## Amendment 2026-12-04: the audit before the backfill

From an independent audit of fu 0.5.0's estimation code before the backfill (ROADMAP, the M9 gate).

1. **An imputed delisting return always meets a cross-section.** It lands on the first
   session on or after the later of the delisting date and the vendor's terminal event
   (amendment 2026-12-03, item 1), but coverage ends at the delisting date and a carried
   cap lapses after 21 sessions. When the return landed after coverage ended it reached
   nothing: no regression row, no specific return, no exit row, no diagnostic. On the
   golden fixture 1007's merger return was dropped this way; a terminal event recorded
   after the delisting date, or a delisting dated more than about 22 sessions after the
   last trade, dropped a -55% bankruptcy return the same way. Now a security that leaves
   the coverage universe keeps its last covered row (exposures, industry, cap, ESTU
   membership as its last review left it, specific risk) in the run's state for up to
   `DelistingRule.carry_sessions` (252) sessions. On the session its imputed return lands,
   that row joins the previous session's cross-section: the return enters the regression
   if the row was an ESTU member, gets a specific return, and is stored as an exit row.
   Nothing in the row is dated after the session it was covered on, so the point-in-time
   rule holds. An imputed return with no row to meet is counted
   (`delisting_returns_unplaced`), never dropped silently; one that meets a carried row is
   counted too (`delisting_returns_carried`).
2. **The exit day, as built.** A delisted security is a member through its delisting date
   and leaves on the next session (`sessions <= delisted` in both the coverage and the
   ESTU masks). The text above said "on the day it delists"; it is corrected to match.
   There is no effect on any number: the security has no bar after its last trade.
