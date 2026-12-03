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
the day it delists. A security is in the ESTU when all of these hold:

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
