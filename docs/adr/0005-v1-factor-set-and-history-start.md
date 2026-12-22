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
| Liquidity | Log share turnover (volume / shares outstanding) summed over 21 sessions (0.35), averaged per month over 63 sessions (0.35) and over 252 sessions (0.30). From version 2, NASDAQ's volume before 2004 is restated (amendment 2026-12-20) |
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

## Amendment 2026-12-03: what building the exposure engine fixed

Written when the engine was built (milestone M4). Where the decision above was silent,
this records what was chosen; where it is changed, it says so and why. The methodology
guide carries the same list. R-IDs: R1, R2, R9.

### Changes to the decision

1. **The market return behind Beta and Residual Volatility is the coverage universe's,
   not the ESTU's.** The cap-weighted ESTU return depends on the model's ESTU rule, so a
   descriptor built on it would not be model-independent, which the "Stored values" and
   "Consequences" sections require. The engine uses the cap-weighted one-session return
   of the coverage universe, weighted by the previous session's cap. At cap weights the
   two differ by the smallest few percent of cap.
2. **Nonlinear Size is the cube of the standardized Size exposure**, not of
   `ln(cap)`. Cubing `ln(cap)` (values near 20) gives a curve almost linear in Size,
   which orthogonalization then reduces to noise. The cube is taken in the exposure
   pipeline, so it is a derived quantity, not a stored raw descriptor.
3. **A seventh step: after imputation every style is re-standardized once more** on the
   ESTU, imputed values included. Without it the cap-weighted ESTU exposure is not
   exactly zero on a date with imputed values, and the market factor is no longer the
   cap-weighted market. Orthogonality then holds exactly only on dates with no imputed
   value for the styles concerned; the effect is a rescaling of a few values.
4. **A style can be absent on a date.** With fewer than 30 observed ESTU values it
   cannot be standardized or imputed from; every exposure for it is missing that date
   and the date is reported. It is never filled with a default. In the first years this
   is what happens to Growth before enough companies have three fiscal years known.

### Choices where the decision was silent

| Descriptor or step | Choice |
|---|---|
| Returns used | Daily regressions and dispersions (Beta, the volatility descriptors) use only returns covering one session; cumulative sums (Momentum, Short-Term Reversal, the range of cumulative returns) also use a return spanning a halt. Excess returns subtract the risk-free return of every session a return spans. |
| Beta | Simple excess returns; 252 sessions, half-life 63, at least 120. Residual sd from the same weighted fit. |
| Daily sd | Weighted (half-life 42) sd about the weighted mean, at least 120 of 252. |
| Range of cumulative returns | Cumulative log excess return over the last 1 to 12 months of 21 sessions; maximum minus minimum; needs 80% of 252 returns present. |
| Momentum | Equal weights over its 231 returns; at least 126. |
| Short-Term Reversal | At least 15 of 21 returns. |
| Liquidity | A session with no bar has zero volume; each window needs bars on at least half its sessions; the logs are of the sum, the sum over 3 and the sum over 12. |
| Value | Equity is `total_equity_parent`. |
| TTM | The four most recent quarters known, if each is 60 to 120 days after the last and all are present; otherwise the latest fiscal year, if it is later. Flows older than 450 days at the date are not used; stocks likewise; fiscal-year values behind Growth up to 550 days. |
| Dividend Yield | TTM cash dividends paid (cash-flow statement) over cap: the quantity the ADR names, aggregated. The bulk price read carries no per-share dividend records. |
| Profitability | Return on equity uses the average of the latest equity and the equity 330 to 400 days before it. |
| Investment | Asset growth over the fiscal date 330 to 400 days before; issuance from balance-sheet shares outstanding, both counts put in one share terms with the splits. |
| Growth | Fiscal-year rows only, consecutive years (330 to 400 days apart); per-share values use weighted-average shares put in one share terms. |
| Currency | A ratio of a statement value to market cap is missing when the statements are not in USD or the security does not trade in USD. |
| Winsorization | With a median absolute deviation of 0, nothing is clipped. |
| Orthogonalization | On the named styles' final exposures, cap-weighted with an intercept, on the ESTU. |
| Imputation | Weighted least squares with weights the square root of cap, on Size and one dummy per industry present; a security whose industry is not among them takes the ESTU cap-weighted average industry term. |
| Market cap | Carried from the last bar for at most 21 sessions. |

All of these are in `fu.model.ModelConfig` or in a descriptor's definition, so changing
one is a new model version (ADR 0009) or a new descriptor definition version.

## Amendment 2026-12-04: the audit before the backfill

From an independent audit of fu 0.5.0's estimation code before the backfill (ROADMAP, the M9 gate).

1. **Every fundamental field is aged by its own value.** The rule above (flows and stocks
   older than 450 days, annual values older than 550, are not used) was applied to one
   age per kind, measured from the newest fiscal date of *any* item of that kind. A stale
   item therefore passed whenever another was current: total debt last reported for
   fiscal 2014 was used in June 2020 because total assets were current, and the same for
   a flow that stopped being reported (dividends, gross profit, operating cash flow).
   Each derived field now carries the fiscal date of the value it holds (its newest
   constituent for a derived field), and a descriptor masks it by that age alone
   (`FundamentalPanel.ages`). Leverage, dividend yield and profitability are the
   descriptors affected.
2. **A style whose imputation cannot be fitted is absent that date.** Step 6 imputes on
   size and industry within the ESTU; when values were missing and too few rows could fit
   that regression, it returned the style unchanged, leaving holes the regression then
   skipped without the style being marked absent. It is now marked absent for the date,
   like a style below the observation floor.
3. **Imputation needs ten observations per parameter (decided by the owner,
   2026-12-04).** The audit's minor finding 1: the imputation regression was fitted
   from as few rows as it has parameters plus one, so a date with 30 observed values
   over 25 industries was filled from an almost exact fit. Thin fits produce noisy fills
   that are collinear with Size and industry, and since the filled values enter the
   regression as exposures, their error leaks into the Size and industry factors'
   returns. Now, on a date with values to impute, the style is imputed only when the
   observed ESTU values fitting the regression number at least
   `min_obs_per_imputation_parameter` (10, in the model configuration and so in the
   model hash) times its parameters. The parameters are the Size slope plus one level
   per industry **present among the fitted rows**; an industry with no observed value is
   not a parameter, since its names take the cap-weighted average of the industry terms.
   So 25 observed values over 3 industries (floor 40) leave the style absent, and 45
   impute it. Below the floor the style is absent that date exactly as below
   `min_style_observations` (30), which stays as the absolute floor: NaN everywhere,
   listed in `absent`, a `style_absent` diagnostic, never flagged imputed. A date with
   nothing to impute is not held to this floor. The golden fixture sits exactly at it
   (30 to 34 observed values over 2 industries, floor 30), so its numbers are unchanged.

## Amendment 2026-12-20: NASDAQ's pre-2004 volume in Liquidity (us_equity_v1 version 2)

Decided by the owner on the review of the 1999 pilot (ROADMAP, M9 step 2), with
version 2 still a draft.

**Context.** Before 2004, NASDAQ reported more volume than the NYSE for the same
trading: it counted both the trade with a market maker and the trades among market
makers. Liquidity's descriptors are log turnover from raw volume, so before 2004 every
NASDAQ name's turnover is too high against NYSE and AMEX names. That is a level shift
by venue (ln 2 = 0.69 in 1999), and in 1999–2001 it falls mostly on technology.

The published adjustment is Gao and Ritter (2010, *The Marketing of Seasoned Equity
Offerings*, JFE, Appendix B). It divides NASDAQ volume by 2.0 before 2001-02-01, by 1.8
from then to 2001-12-31 (the "riskless principal" rule, about 10% less reported
volume), by 1.6 in 2002 and 2003 (commissions in place of mark-ups, about 10% less
again), and by 1.0 from 2004. In fafnir's data, NASDAQ's median annual turnover over
NYSE names of the same size (the three largest of five size groups of the two venues)
is 1.84–2.50 in 1999, 1.41–1.63 in 2003 and 1.11–1.28 in 2006. After the divisors it is
0.92–1.25, 0.88–1.02 and 1.11–1.28. The schedule fits the warehouse, and the 1999 excess
is not the bubble alone.

**Decision.**

1. **Three new raw descriptors, `stom_adj`, `stoq_adj`, `stoa_adj`.** They are `stom`,
   `stoq` and `stoa` with each NASDAQ bar's volume divided by the divisor of its own
   session, so a window across a change uses both divisors. They depend on no model
   setting, so raw descriptors stay model-independent. `stom`, `stoq` and `stoa` are
   unchanged.
2. **Version 2's Liquidity uses them at version 1's weights** (0.35, 0.35, 0.30), made
   with `fu model new --style liquidity=stom_adj:0.35,stoq_adj:0.35,stoa_adj:0.30`.
   Version 1 is unchanged and keeps its hash (`bbc3719b…`).
3. **The venue is the security's exchange today** (`universe.exchange_code_current`, a
   new input a descriptor may declare). fafnir holds no exchange history before its
   2026 snapshot, and no source of one is known. A company that left NASDAQ for the NYSE
   after 2003 keeps its inflated volume, and one that moved to NASDAQ is divided for
   years it traded elsewhere. A delisted company carries its last venue, which for most
   is the venue it traded on. This is the same limitation the ESTU's venue rule has, and
   it is stated with it (methodology, section 12).
4. **No other venue is adjusted.** AMEX reported as the NYSE did.

**Rejected.**
- **No rule.** It leaves the venue bias in pre-2004 Liquidity.
- **Standardizing Liquidity within each venue before 2004.** It also removes the real
  difference in liquidity between venues, and needs the venue too.
- **An exchange history first.** No source of one is known.

The ESTU does not read Liquidity, so the gate run on version 2's filer forms
(ADR 0003, amendment 2026-12-20) stands.


## Amendment 2026-12-21: a cap on the dividend yield (us_equity_v1 version 3)

Decided by the owner on the review of version 2's 1999 pilot (ROADMAP, M9 step 2).

**Context.** Version 2's pilot loaded with a `factor_return_outlier`: Dividend Yield
returned +6.52% on 1999-11-26, 46.8 times its trailing standard deviation (t = 51),
against −0.004% in version 1. One security did it: MGI Properties, a REIT liquidating
under a plan its shareholders approved in October 1998. Its 1999 distributions were all
liquidating ($24.16 a share, its FY1999 10-K), and the cash-flow statement's dividends
paid holds them with the regular ones. On 1999-11-26 its trailing year's distributions
were about $276 million ($19.99 a share over the four quarters to August, 13.77 million
shares) against a market cap near $73 million: a "yield" of about 380%, the top of the
cross-section after winsorizing. fafnir
also held its $4.50 distribution one session after its real ex-date, so its total return
read −45% on 11-24 and +80% on 11-26; fafnir corrected the date on 2026-12-21 (the
company's 8-K of 1999-11-04: payable 11-23, so ex 11-24). With the date wrong, that one
observation's Cook's distance was 66.8 (0.55 in version 1, where it was outside the
ESTU). With the date right, its exposure is still a liquidation's, not a yield.

Dividend Yield is meant to measure a recurring payout. A liquidating distribution returns
capital, and the descriptor cannot tell it apart: it reads one aggregate from the
cash-flow statement, never the distributions themselves (the limitations table above).

**Decision.**

1. **A new raw descriptor, `dividend_to_price_capped`.** It is `dividend_to_price`,
   missing where the value is above 0.25 (`DIVIDEND_TO_PRICE_CAP`), kept at 0.25. A
   missing value is imputed by the style's recorded rule (size and industry within the
   ESTU) and flagged imputed. It depends on no model setting; `dividend_to_price` is
   unchanged.
2. **Why 25%.** A year's dividends above a quarter of a company's value is not a
   recurring yield: it is a liquidation, a special distribution far larger than any
   regular payout, or a price that collapsed under an unchanged dividend. 25% is also
   where the NYSE stops treating a single distribution as ordinary (above it the ex-date
   moves to after the payment date). It is a definition, not a fit: no sample chose it.
3. **Version 3's Dividend Yield reads it**, weight 1.0, made from version 2 with
   `fu model new --style dividend_yield=dividend_to_price_capped:1.0`. Versions 1 and 2
   are unchanged and keep their hashes (`bbc3719b…`, `832fb34c…`).
4. **Returns are untouched.** A liquidating distribution reached its holders: total
   returns, and so every regression's left-hand side, keep it.

**Limitations.** A special distribution between about 10% and 25% of cap still counts as
yield for a year. A company whose price collapsed under a dividend it kept paying loses
its observed yield while it is above the cap. Both are measured after the full history
(the share of observations above the cap, by year, from `imputed_share`).

**Rejected.**
- **Per-distribution records, dropping any one above 25% of the prior close.** More
  exact, but fu reads no distributions: it needs a new read through `duk` (fafnir), a
  contract change and a descriptor on another source. Left for a later version, decided
  after the full history.
- **Return trimming.** Decided against on 2026-12-20 (ADR 0008, amendment) and not
  reopened on one case, which was in any event a data error that trimming would have
  hidden.
- **No rule.** It leaves liquidations as the highest yields in the market.

## Amendment 2026-12-22: a descriptor's definition version reaches the hash

The text above offers "a new descriptor definition version" as one way to change a
definition. Until 0.29.0 that was a dead safeguard: the model document wrote the
constant `"1"` for every factor, so bumping a descriptor's `definition_version` left the
model's hash unchanged (M9 step 3's audit, finding R2-7). A style's definition version
is now its descriptors' (ADR 0009, amendment 2026-12-22, item 3); with every descriptor
at `"1"`, as today, every published hash is unchanged.
