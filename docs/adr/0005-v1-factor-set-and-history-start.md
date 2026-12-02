# ADR 0005: The v1 factor set, its descriptors and where history starts

- Status: Accepted
- Date: 2026-12-02
- Related: [ADR 0002](0002-the-model.md), [ADR 0003](0003-universe-and-point-in-time-rules.md),
  [ADR 0004](0004-industries-from-point-in-time-sic.md),
  [ADR 0009](0009-model-versioning-factor-lifecycle-retention.md),
  [methodology](../methodology.md); fafnir ADR 0019 (the warehouse's own derived metrics)
- R-IDs: R1, R2, R9

## Context

The first model should be small enough to build, audit and backfill with confidence, and
conventional enough that its factor returns can be sanity-checked against public series.
The wider population of factors, which will be large and will change, arrives later
through the add-factor workflow, not in v1.

Terms used here:

- A **descriptor** is one raw measurement per security per date, such as book-to-price.
  It depends only on its definition and the source data, not on any model.
- A **style factor** is a weighted combination of one or more standardized descriptors.
- An **exposure** is a security's standardized score on a factor, within a model.

Every input the factors below need exists in the fafnir warehouse. The warehouse also
already computes about 40 fundamental ratios at each month-end in
`mart.fundamental_panel`, for stock screening, and had a plan for a small price-factor
panel. Defining the same quantity in two places invites two answers.

The data floor is 1998-01-01. Several descriptors need a year of prices or of trailing
statements; Growth needs several fiscal years.

## Decision

### The factors

`us_equity_v1` has one market factor, about 30 industry factors
([ADR 0004](0004-industries-from-point-in-time-sic.md)) and 14 style factors.

"TTM" means trailing twelve months: the sum of the last four quarters known on the date.
"Cap" is point-in-time market cap. All statement inputs obey the knowledge-date rule.
The descriptor weights are the v1 defaults; they are recorded per model and reviewed with
the one-year pilot before the full backfill.

| Style | Descriptors (weight) and formula sketch |
|---|---|
| Size | `ln(cap)` (1.0) |
| Nonlinear Size | `Size^3` (1.0), then orthogonalized on Size. Captures mid-cap behaviour that a straight line in Size misses |
| Beta | Slope from regressing the security's daily excess return on the cap-weighted ESTU excess return over 252 sessions, exponential weights with a 63-session half-life, at least 120 observations (1.0) |
| Residual Volatility | Standard deviation of daily excess returns over 252 sessions, 42-session half-life (0.75); range of cumulative monthly log excess returns over 12 months (0.15); standard deviation of the Beta regression's residuals (0.10). Then orthogonalized on Beta and Size |
| Momentum | Cumulative log excess return from session `t-252` to `t-21`, skipping the most recent 21 sessions; at least 126 observations (1.0) |
| Short-Term Reversal | Minus the cumulative log return over the most recent 21 sessions (1.0) |
| Value | Book-to-price: latest known common equity / cap (1.0). Missing when equity is not positive |
| Earnings Yield | TTM net income to common / cap (0.75); TTM operating cash flow / cap (0.25) |
| Growth | Trend growth over the last five fiscal years (at least three) in sales per share (0.5) and in earnings per share (0.5): slope of the annual values on time, divided by their mean absolute value |
| Leverage | Market leverage: (cap + total debt) / cap (0.5); total debt / total assets (0.5) |
| Liquidity | Log share turnover (volume / shares outstanding) summed over 21 sessions (0.35), averaged per month over 63 sessions (0.35) and over 252 sessions (0.30) |
| Dividend Yield | TTM cash dividends per share / price, both in the day's share terms (1.0) |
| Profitability | TTM gross profit / total assets (0.5); TTM net income / average common equity (0.5). The second is missing when equity is not positive |
| Investment | One-year growth in total assets (0.5); one-year net share issuance (0.5). A high exposure means heavy investment and issuance |

Signs follow the descriptor: a high Value exposure is a cheap stock, a high Leverage
exposure a more indebted one. No sign is flipped to make an expected premium positive,
except Short-Term Reversal, which is defined as minus the recent return.

### From descriptor to exposure

Each step uses only the cross-section of one date.

1. **Winsorize** each descriptor at `median +/- 5 x 1.4826 x MAD`, where MAD is the
   median absolute deviation and both statistics are taken over the ESTU. Values beyond
   the bounds are set to the bound. The count of hits is a diagnostic.
2. **Standardize** to a cap-weighted mean of 0 and an equal-weighted standard deviation of
   1 on the ESTU. With a cap-weighted mean of 0, the cap-weighted ESTU portfolio has zero
   exposure to every style, so the market factor is the market.
3. **Combine** a style's descriptors with the recorded weights. If some of a security's
   descriptors are missing, the weights of those present are rescaled.
4. **Re-standardize** the combination as in step 2.
5. **Orthogonalize** where the model says so: regress the style on the named styles
   (cap-weighted, on the ESTU), keep the residual, and re-standardize. In v1: Residual
   Volatility on Beta and Size; Nonlinear Size on Size.
6. **Impute** a missing style exposure from a cross-sectional regression of that style on
   Size and industry within the ESTU. Imputed values are flagged per security, date and
   factor.

Securities outside the ESTU are winsorized and standardized with the ESTU's statistics.

### Stored values

- **Raw**: the descriptor values.
- **Transformed**: the style exposure after step 4.
- **Neutralized**: the style exposure after step 5. It is defined per model. Where the
  model defines no orthogonalization for a factor it equals the transformed value and is
  not stored a second time.

### History start

- Model history starts on **1999-01-04**, the first session of 1999. Descriptors that
  need a year of prices or trailing statements are observable from then for securities
  with data back to the floor.
- **Growth** needs at least three fiscal years of statements known on the date. Until a
  security has them, its Growth exposure is imputed (step 6) and flagged.
- **Each factor records its first fully observed date**: the first date on which at
  least 90% of ESTU cap has an observed, not imputed, exposure. The dates are measured
  when the exposure engine is built and stored in the factor registry. Analyses of a
  factor before its date carry a warning.

### One definition per descriptor

fu defines every descriptor a model uses, in code under version control, with lineage to
the statements and prices it read. The warehouse's `mart.fundamental_panel` stays what it
is, a screening panel, and is used in fu's tests as an independent cross-check on the
fundamental descriptors at month-ends. The warehouse's proposed price-factor panel is
superseded by fu's descriptors and is not built separately.

## Consequences

- The first years of Growth are mostly imputed. Factor returns for Growth before its
  first fully observed date are of limited meaning, and reports say so.
- Liquidity uses share counts from filings, with no free-float adjustment.
- Descriptor weights are judgment. They are recorded, hashed with the model, and changing
  one makes a new model version.
- Because raw descriptors are model-independent, adding a model version does not
  recompute or re-store them.

## Alternatives considered

- **Start in 2003, when every factor is observed.** Loses four years, including the
  dot-com cycle.
- **A smaller core of about nine styles.** Would exercise the add-factor workflow sooner,
  at the cost of a less complete first model.
- **Read fundamental descriptors from `mart.fundamental_panel`.** It is month-end only,
  unwinsorized, and would put half the model's definitions outside fu's version control.
- **A common start date forced on all factors.** Rejected in favour of per-factor dates.
