# fu methodology

This is the model as fu 0.31.0 computes it. The tables give `us_equity_v1` version 4;
section 11 says what each earlier version did differently. Where this guide and an
[ADR](adr/README.md) disagree, the ADR governs, and the guide has a bug. To follow one
stock through every step first, start with the [worked example](#13-a-worked-example).

## 1. What the model is

`us_equity_v1` is a daily cross-sectional equity factor model for US common stocks, of
the kind usually called Barra-style ([ADR 0002](adr/0002-the-model.md)). Each security's
*exposure* to each factor is computed from its own characteristics. Each trading day,
one regression of that day's security returns on the previous day's exposures estimates
the *factor returns*. What the factors do not explain is the security's *specific
return*.

```text
r_n(t) = f_mkt(t) + sum_i X_n,i(t-1) f_i(t) + sum_s X_n,s(t-1) f_s(t) + u_n(t)
```

`i` runs over industries and `s` over style factors.

## 2. Conventions

| Item | Convention |
|---|---|
| Frequency | Daily, on fafnir's NYSE trading calendar |
| History | From 1999-01-04 |
| Timing | Exposures known at the close of `t-1` explain returns over `t` |
| Date stamps | Exposures carry `t-1`; factor returns, specific returns and index levels carry `t` |
| Returns | Total returns, as decimals (0.01 = 1%) |
| Excess returns | Used only inside descriptors that need them (Beta, Residual Volatility, Momentum) |
| Risk-free rate | 3-month Treasury bill (FRED `DTB3`), converted to a daily simple return, latest value published as of `t-1` |
| Signs | A high exposure means more of the named characteristic; Short-Term Reversal is minus the recent return |

## 3. Universe

- **Coverage universe**: primary-share-class securities with statements and a
  point-in-time market cap. Funds and secondary share classes are excluded.
- **Estimation universe (ESTU)**: common stock of a domestic SEC filer on NYSE, NASDAQ or
  AMEX, in USD, with a 20-day median price of at least $1, at least 60 sessions of history, trading on at
  least 90% of the last 63 sessions, a point-in-time industry, and size inside the names
  making up the top 98% of eligible market cap (leaving beyond 99%). Reviewed on the last
  session of each month. A delisted security is a member of both universes through its
  delisting date and leaves on the next session.
- **Domestic filer**, point in time: on a review date, a security is a domestic filer
  when its latest EDGAR filing of either family, filed on or before that date, is a
  10-K or 10-Q form (10-K, 10-K405, 10-KSB, 10-KSB40, 10-KT, 10-Q, 10-QSB, 10-QT and
  their `/A` amendments) rather than a foreign private issuer's (20-F, 40-F, 6-K and
  amendments). Version 2 adds EDGAR's own spellings of the small-business forms
  (`10KSB`, `10QSB`, `10KSB40`, `10KT405`; version 1's list never matched them) and
  the forms only a domestic issuer files: S-1, SB-2, S-3, S-3ASR, S-4, S-11, 10-12B,
  10-12G, 10SB12B, 10SB12G, 8-K, 8-K12B, 8-K12G3, DEF 14A, DEFM14A and PRE 14A
  (ADR 0003, amendment 2026-12-20). Other forms say nothing. A day with filings of both families changes
  nothing. A security with no filing of either family yet is not a domestic filer.
  The vendor category, read as of today, contributes only the instrument type: common
  stock of any domicile prefix, never an ADR.

Details and reasons: [ADR 0003](adr/0003-universe-and-point-in-time-rules.md).

## 4. Point-in-time rules

- A statement value is used only from its knowledge date, never from its period end.
- Prices, market cap, corporate actions, classification and SEC filer status are read
  as of the date.
- A delisted security receives one imputed final return, by a rule based on the recorded
  reason for delisting. Imputed returns are flagged. The return lands on the first
  session on or after the later of the delisting date and the vendor's terminal event,
  which can be after the security has left the coverage universe; its last covered row
  (exposures, industry, cap, ESTU membership, specific risk) is kept for up to 252
  sessions so the return always meets the cross-section it belongs to, and a return
  with no such row is counted, never dropped
  ([ADR 0003, amendment](adr/0003-universe-and-point-in-time-rules.md#amendment-2026-12-04-the-audit-before-the-backfill)).
- Every fundamental value is aged by its own fiscal date: one item last reported years
  ago is not used because another item of the same statement is current
  ([ADR 0005, amendment](adr/0005-v1-factor-set-and-history-start.md#amendment-2026-12-04-the-audit-before-the-backfill)).
- Economic indicators (read for diagnostics only, never for exposures;
  [ADR 0011](adr/0011-indicator-diagnostics-in-two-layers.md)) are read through fafnir's
  `panel_indicators`, which applies the availability rule and the transforms; fu checks
  the answer and never re-derives either. Every read states its mode, and none is a
  default:
  - **real time**: on fafnir's session or month-end grid, each row as known on its own
    session (the month-end grid uses the month's last session). This is the mode for
    anything indexed by date: a value enters the row of session `s` only if fafnir
    knew it before `s`;
  - **as of `T`**: every observation as known before `T`, on the native grid, one
    vintage set;
  - **latest (revised)**: today's knowledge, labelled so; used only beside a real-time
    result to measure what revisions add, never as a backtest's input.
- A value known on day `d` is used from the session after `d`, never on `d` (fafnir
  ADR 0032 section 3): ALFRED dates a daily spread on its own day. fafnir carries `d` as
  `available_on`; fu refuses an answer with a value whose `available_on` is on or after
  the session (or the as-of date) it is used for.
- A change, percent change, log change or year-on-year change is fafnir's, computed
  within one vintage set: both ends as known at the same date. fu never differences a
  real-time series itself; that mixes vintages and is a plausible, wrong number.
- Back history dated by fafnir's lag rule (`vintage_source` `lag_rule`) is right in time
  but revised in value until its first real vintage (`realtime_start`). Reads are
  strict by default: such a value is left out as of any date on or before its
  `realtime_start` (a gap, `strict_gap`, never an older observation), and is ordinary as of
  the sessions after it. Including it in that window is an explicit option
  (`include_lag_rule`, fafnir's `dated`), and every row it reaches is marked
  `dated_by_rule`. Every read reports the share of its observations by `vintage_source`
  and the share `dated_by_rule`.
- Changing any input dated after `t` must not change any output for `t` or earlier. This
  is tested, for the indicator reads too.

## 5. Factors

- **Market**: every security has exposure 1.
- **Industries** (26): membership is 0 or 1. A security's industry comes from the SEC's
  SIC code as assigned at the time, mapped through the Fama-French 49 industries, with
  thin industries merged by rule
  ([ADR 0004](adr/0004-industries-from-point-in-time-sic.md)).
- **Styles** (14): a weighted combination of one or more descriptors
  ([ADR 0005](adr/0005-v1-factor-set-and-history-start.md)).

**The industries.** Apparel & Household Goods; Autos & Parts; Banks; Building Materials;
Business Services; Capital Goods; Chemicals & Packaging; Computer Hardware; Construction;
Financial Services & Real Estate; Food, Beverages & Tobacco; Health Care Services;
Insurance; Lab & Measuring Equipment; Medical Equipment; Metals & Mining; Oil & Gas;
Pharmaceuticals; Restaurants & Leisure; Retail; Semiconductors; Software;
Telecommunications; Transportation; Utilities; Wholesale. The factor codes, the
Fama-French industries each holds and their number of names are in
[`maps/README.md`](../maps/README.md).

**The styles and their descriptors.** "TTM" is trailing twelve months, "cap" is market
cap at the close of the date, and every statement value is the one known on the date
(section 4).

| Style | Descriptor | Weight | Definition |
|---|---|---|---|
| `size` | `log_cap` | 1.00 | `ln(cap)` |
| `nonlinear_size` | `size_cubed` | 1.00 | the cube of the standardized Size exposure |
| `beta` | `beta` | 1.00 | slope of the security's daily excess return on the market's, 252 sessions, 63-session half-life, at least 120 returns |
| `residual_volatility` | `dastd` | 0.75 | standard deviation of daily excess returns, 252 sessions, 42-session half-life, at least 120 returns |
| | `cmra` | 0.15 | cumulative log excess return over the last 1, 2, … 12 months of 21 sessions: the largest less the smallest; at least 80% of the 252 returns |
| | `hsigma` | 0.10 | standard deviation of the residuals of the Beta regression |
| `momentum` | `momentum` | 1.00 | cumulative log excess return over the 231 sessions that end 21 sessions before the date, at least 126 returns |
| `short_term_reversal` | `short_term_reversal` | 1.00 | minus the cumulative log total return over the last 21 sessions, at least 15 returns |
| `value` | `book_to_price` | 1.00 | common equity of the parent / cap; missing where equity is not positive |
| `earnings_yield` | `earnings_to_price` | 0.75 | TTM net income to common / cap |
| | `cash_flow_to_price` | 0.25 | TTM operating cash flow / cap |
| `growth` | `sales_growth` | 0.50 | slope on time of sales per share over the last five fiscal years (at least three), divided by their mean absolute value |
| | `earnings_growth` | 0.50 | the same for earnings per share |
| `leverage` | `market_leverage` | 0.50 | (cap + total debt) / cap |
| | `debt_to_assets` | 0.50 | total debt / total assets |
| `liquidity` | `stom_adj` | 0.35 | log of turnover (volume / shares outstanding) summed over 21 sessions |
| | `stoq_adj` | 0.35 | log of (turnover summed over 63 sessions / 3) |
| | `stoa_adj` | 0.30 | log of (turnover summed over 252 sessions / 12) |
| `dividend_yield` | `dividend_to_price_capped` | 1.00 | TTM cash dividends paid / cap; missing above 25% |
| `profitability` | `gross_profit_to_assets` | 0.50 | TTM gross profit / total assets |
| | `return_on_equity` | 0.50 | TTM net income to common / the average of common equity now and a year ago; missing where that average is not positive |
| `investment` | `asset_growth` | 0.50 | total assets / total assets a year ago, less 1 |
| | `share_issuance` | 0.50 | shares outstanding / shares outstanding a year ago, less 1, in the same share terms |

Rules that hold for all of them:

- A TTM flow is the sum of the last four fiscal quarters where they are contiguous and
  all known; otherwise it is the latest fiscal year, if that is later. A missing quarter
  is never filled.
- A flow or a stock more than 450 days old at the date is not used, nor a fiscal-year
  value behind Growth more than 550 days old. "A year ago" is the fiscal date 330 to 400
  days before.
- A ratio of a statement value to cap is missing when the statements or the security's
  price are not in USD: there is no exchange rate to apply.
- A turnover window needs bars on at least half its sessions. NASDAQ's volume before 2004
  is restated (section 6).
- Cap is carried from the last bar for at most 21 sessions.

A high exposure means more of the thing named: a high Value exposure is a cheap stock, a
high Investment exposure is heavy investment and issuance. No sign is turned to make an
expected premium positive.

**First fully observed dates.** A style is fully observed from the first date on which at
least 90% of ESTU cap has an observed exposure, not an imputed one (ADR 0005). Measured on
version 4's stored history on 2026-12-30:

| Styles | First fully observed | Share of ESTU cap observed on 1999-01-04 |
|---|---|---|
| the other 12 | 1999-01-04, the model's first session | 99% or more |
| `investment` | 1999-03-26 | 81% |
| `growth` | 2000-03-27 | 82% |

Before its date, 10% to 19% of the ESTU's cap has that style filled in from size and
industry, so its returns mean less.

## 6. From descriptors to exposures

For each date, using that date's cross-section only:

1. Winsorize each descriptor at `median +/- 5 x 1.4826 x MAD` over the ESTU. A
   descriptor the model lists in `winsor_among_nonzero` takes its median and MAD over
   the ESTU's nonzero values and leaves a zero as it is: version 4's Dividend Yield,
   whose zero is a non-payer (ADR 0008, amendment 2026-12-21). With a MAD of 0 nothing
   is clipped.
2. Standardize to cap-weighted mean 0 and equal-weighted standard deviation 1 on the ESTU.
3. Combine descriptors into a style with the recorded weights.
4. Re-standardize. The result is the **transformed** exposure.
5. Orthogonalize where the model says so (Residual Volatility on Beta and Size; Nonlinear
   Size on Size) and re-standardize. The result is the **neutralized** exposure, which
   equals the transformed exposure for the other styles.
6. Impute missing exposures from a regression on Size and industry within the ESTU, and
   flag them.
7. Re-standardize once more, so the final exposures, imputed values included, have
   cap-weighted mean 0 and standard deviation 1 on the ESTU exactly.

The regression uses the final exposures. Securities outside the ESTU are scored with the
ESTU's statistics.

**What is stored.** Every style's final exposure is stored. Its transformed exposure is
stored as a second column only where it is a different variable, the orthogonalized
styles (Residual Volatility, Nonlinear Size). For Size the two are the same. For every
other style the transformed exposure is recovered exactly from the final one: on rows
not imputed, `transformed = final * scale + shift`, with the date's step-7 shift and
scale stored in the run's diagnostics; imputed rows have no transformed value. The rule
is part of the model configuration, which names it for every style
(`config.artifact.transformed_rule`: `stored`, `equal` or `recovered`)
([ADR 0006, amendment](adr/0006-data-through-duk-results-as-run-artifacts.md#amendment-2026-12-03-what-building-the-run-fixed),
item 4). Nonlinear Size is the cube of the standardized Size exposure. A style
with fewer than 30 observed ESTU values on a date is absent that date: missing, reported,
never filled with a default. So is a style with values to impute when fewer than 10
observed ESTU values per parameter can fit the imputation regression, the parameters
being the Size slope plus one level per industry present among those values (an
industry with no observed value is not one: its names take the average industry term).
A thin fit would give noisy fills, collinear with Size and industry, whose error leaks
into those factors' returns; the style is absent instead, never half-filled
([ADR 0005, amendment](adr/0005-v1-factor-set-and-history-start.md#amendment-2026-12-04-the-audit-before-the-backfill)).

**Diagnostic rows.** Every row of a run's `diagnostic.parquet` says whether it breached
a threshold. A statistic with no threshold has `threshold` null and `breached` false,
never null: fafnir's `factor.diagnostic.breached` is NOT NULL.

Every choice the ADRs left open (windows, minimum observations, the TTM rule, the
equity item, the treatment of returns spanning a halt, the currency rule, imputation
weights) is listed in [ADR 0005's amendment](adr/0005-v1-factor-set-and-history-start.md#amendment-2026-12-03-what-building-the-exposure-engine-fixed).
The market return inside Beta and Residual Volatility is the cap-weighted coverage
universe's, so raw descriptors stay model-independent.

**NASDAQ volume before 2004** (`us_equity_v1` version 2 on). NASDAQ's reported volume
counted both the trade with a market maker and the trades among market makers, so
version 2's Liquidity reads `stom_adj`, `stoq_adj` and `stoa_adj`: turnover with a
NASDAQ bar's volume divided by 2.0 before 2001-02-01, by 1.8 to the end of 2001 and by
1.6 in 2002 and 2003 (Gao and Ritter 2010), each bar by its own session's divisor. The
venue is the security's exchange today
([ADR 0005, amendment](adr/0005-v1-factor-set-and-history-start.md#amendment-2026-12-20-nasdaqs-pre-2004-volume-in-liquidity-us_equity_v1-version-2)).
Version 1 reads raw volume.

**A cap on the dividend yield** (`us_equity_v1` version 3 on). The cash-flow statement's
dividends paid holds a liquidating distribution with the regular ones, so version 3's
Dividend Yield reads `dividend_to_price_capped`: TTM dividends paid over cap, missing
(and then imputed by the style's rule) where it is above 25%, kept at 25%
([ADR 0005, amendment](adr/0005-v1-factor-set-and-history-start.md#amendment-2026-12-21-a-cap-on-the-dividend-yield-us_equity_v1-version-3)).
Versions 1 and 2 read `dividend_to_price`.

## 7. Estimation

Weighted least squares on the ESTU with weights proportional to the square root of market
cap at `t-1`. The market and industry columns are collinear, so the solution is made
unique by requiring the cap-weighted industry factor returns to sum to zero, the shares
being each industry's part of the regression rows' cap. The constraint eliminates the
industry with the largest cap share that day (dividing by a small share loses
precision). Outputs per day: factor returns with classical WLS standard errors and
t-statistics, specific returns, the number of observations, R-squared, adjusted
R-squared and the condition number of the restricted normal matrix scaled to a unit
diagonal, so it measures collinearity, not units
([ADR 0002, amendment](adr/0002-the-model.md#amendment-2026-12-04-the-audit-before-the-backfill)).

The regression takes one-session total returns only. A return at or below -100% or above
+500% is screened out as a data error and flagged; a return spanning a halt is left out;
an imputed delisting return enters on the session it is placed, with its security's
last covered row when it has left the coverage universe. A factor the day cannot
estimate (a style with no exposures, an industry with no regression member) is absent
that day and reported, never zero. Every covered security gets a specific return; a
security that leaves the coverage universe on a day it had a return gets an exit row
carrying it ([ADR 0002, amendment](adr/0002-the-model.md#amendment-2026-12-03-what-building-the-estimation-fixed)).

## 8. Pure-factor portfolios and indices

The estimator is linear in returns: `f(t) = Omega(t-1) r(t)` with
`Omega = R (R' X' W X R)^-1 R' X' W`. Each row of `Omega` is a portfolio over the ESTU,
the pure-factor (factor-mimicking) portfolio, with exposure 1 to its own style and 0 to
the other styles. Each factor's index compounds its returns:
`I_k(t) = I_k(t-1) (1 + f_k(t))`, from a base of 100 on the model's first date; on a day
the factor is absent its level is carried and its return is null.

## 9. Risk

- Factor covariance: exponentially weighted, 126-session half-life, mean zero, over
  complete sessions (every factor estimated); produced once 252 complete sessions exist.
  Positive semi-definite by construction.
- Specific risk: exponentially weighted squared specific returns, 84-session half-life,
  used once the decayed weight of a security's returns reaches that of 63 consecutive
  recent sessions (`sum lambda^age >= (1 - lambda^63) / (1 - lambda)`); below that,
  including after a long gap, a structural forecast from a regression of log
  volatility on exposures and industry, flagged
  ([ADR 0007, amendment](adr/0007-simple-risk-model.md#amendment-2026-12-04-the-audit-before-the-backfill-the-owners-decisions)).
- Security covariance: `X F X' + D`.

Both are recursive: a run stores its sums, and the next run starts from them
([ADR 0007, amendment](adr/0007-simple-risk-model.md#amendment-2026-12-03-what-building-the-risk-model-fixed)).
This is a deliberately simple model. It is fit for decomposing and comparing risk. It is
expected to understate the risk of optimized portfolios until the deferred adjustments
are added.

## 10. Diagnostics and analysis

Every run writes summary diagnostics, per date and per run, in fafnir's
`factor.diagnostic` shape: exposure moments and coverage, imputation and winsorization
rates, collinearity (variance inflation), persistence and turnover; residual
heteroskedasticity (Koenker's Breusch-Pagan), influence (Cook's distance), the industry
constraint and the pure-factor portfolios' exposures; each factor's t-statistics,
volatility, autocorrelation and cumulative return; index consistency; and bias
statistics for the factors and two test portfolios. The test portfolios are the
previous close's ESTU, weighted by the previous close's cap or equally, whether or not
a member has a return at `t`; an imputed delisting return counts, a member with no
usable return adds nothing and its weight is reported, and a session where that weight
exceeds 5% is left out and counted. Thresholds are a versioned
diagnostics configuration, outside the model's hash and inside the run's identity;
`fu diagnose` lists breaches and exits 5
([ADR 0008, amendment](adr/0008-diagnostics-and-analysis-library.md#amendment-2026-12-03-what-building-the-diagnostics-and-the-analysis-library-fixed)).

`fu.analysis` is the one implementation of:

- **Performance attribution.** Weights at the close of `d` earn the returns over the
  next session. Each day the held names are attributed (factor exposures times factor
  returns, plus specific returns), unattributed (a return with no specific return) or
  missing (no return); the parts add to the portfolio's return each day within the
  bound the float32 exposures' rounding implies (`2^-23 sum_i |a_i| sum_j |x_ij f_j|`),
  and the linked parts to the period's return within 1e-8 once that rounding is set
  aside; a break beyond either raises `ReconciliationError` rather than being reported
  ([ADR 0008, amendment](adr/0008-diagnostics-and-analysis-library.md#amendment-2026-12-04-the-audit-before-the-backfill)). Days are linked by Carino's method:
  `k_t = ln(1 + R_t) / R_t`, `K = ln(1 + R) / R`, contributions scaled by `k_t / K`;
  for an active return, `(ln(1 + R_p) - ln(1 + R_b)) / (R_p - R_b)` in both places. The
  linked parts add to the compounded (or active) return exactly. Carino re-weights days
  by their return, slightly more for large-return days; it was chosen over Menchero for
  its closed form and its independence of the order of days.
- **Risk decomposition** at one close: factor variance `x' F x`, specific variance
  `sum a_i^2 s_i^2`, contributions by factor (`x_k (F x)_k`) and by security
  (`a_i (X F x)_i + a_i^2 s_i^2`), each summing to the total, annualized by 252.
- **Portfolio exposures** (`portfolio_exposures`) on each date: a portfolio's exposure
  to every factor is the weight-sum of its covered names' exposures,
  `sum_i w_i x_ik`, with the benchmark's beside it and active = portfolio - benchmark.
  **Weights are not renormalised:** a held name with no exposure that date adds nothing,
  is listed, and its weight shows in the coverage figures, so the market exposure is the
  covered weight. The exposure as if the uncovered weight held the covered names'
  average (`portfolio_covered_basis`) is reported beside it, never in its place. The
  weight on names with an imputed exposure is reported per style and in total.
- **Candidate evaluation** (the research path): the candidate residualized against the
  model's industries and styles, then IC and rank IC by horizon, quantile spread, its
  return net of the model, incremental R-squared, variance inflation and turnover.

### Time-series diagnostics (the generic layer)

`fu.diagnostics.timeseries` (fu 0.10.0) is the time-series inference the macro
diagnostics need ([ADR 0011](adr/0011-indicator-diagnostics-in-two-layers.md), decisions
1 to 4, and its amendment of 2026-12-09). Like `fu.diagnostics.regression` it takes arrays,
returns statistics and imports nothing else from fu; it is written on numpy and scipy, and
every table it reads is held in it with its source. Each result is a frozen dataclass
naming its statistic, p-value or critical value, reference distribution, observations and
lags. A NaN, a sample too short for its lags, a constant or collinear regressor, or a
choice no table covers raises `TimeSeriesInputError`; nothing is dropped, filled or
defaulted. Lags, trend terms, horizons, trimming, levels, seeds and block lengths are
always stated by the caller, and a lag rule is used only when named.

Alignment: in a predictive function `y[t]` is realized after `x[t]` is known, and a
forecast `f[t]` of `y[t]` uses only data usable before it.

| Procedure | What is computed | Reference distribution |
|---|---|---|
| `ols_newey_west` | OLS on a constant and `x`; covariance `n/(n-k) (X'X)^-1 S (X'X)^-1`, `S` the Bartlett-weighted (`1 - l/(L+1)`) autocovariances of the scores to lag `L`, stated or `floor(4 (n/100)^(2/9))` (Newey and West 1994) | Student t(`n - k`), as Stata's `newey` |
| `ols_hodrick` | `r[t] + .. + r[t+h-1]` on a constant and `x[t]`; Hodrick's (1992) 1B covariance `(X'X)^-1 (sum w w') (X'X)^-1`, `w_t = (r[t] - mean r)(X_t + .. + X_{t-h+1})` | standard normal |
| `adf` | `dy_t` on `y_{t-1}`, `p` lagged differences and none, a constant, or a constant and trend; `p` stated or by AIC or BIC over `0..max` on a common sample, then refitted | MacKinnon (1994) p-value (a bound beyond its range); MacKinnon (2010) finite-sample critical values |
| `kpss` | `sum S_t^2 / (n^2 s^2)`, `s^2` the Bartlett long-run variance with a stated bandwidth or KPSS's `l4`, `l12` | KPSS (1992) Table 1, p-value interpolated between 0.10 and 0.01 (a bound outside) |
| `ar1` | AR(1) coefficient, Kendall's correction `rho + (1 + 3 rho)/T`, half-life `ln 0.5 / ln rho` (none for `rho <= 0`, infinite for `rho >= 1`) | a point estimate |
| `stambaugh` | the predictive slope plus `gamma (1 + 3 rho)/T`, `gamma = cov(u, v)/var(v)` (Stambaugh 1999) | a point estimate |
| `granger` | F-test of `p` lags of `x` in `y` on a constant and `p` lags of `y` | F(`p`, `N - 2p - 1`) |
| `campbell_thompson` | `1 - sum (y - f)^2 / sum (y - ybar_t)^2`, `ybar_t` the mean of `y[0..t-1]`, with Clark-West beside it | — |
| `clark_west` | t-ratio of the mean of `(y - r)^2 - [(y - u)^2 - (r - u)^2]`, Newey-West at a stated lag (`h - 1`) | standard normal, upper tail |
| `diebold_mariano` | `mean(d) / sqrt(V/T)`, `V` the autocovariances of `d` truncated at `h - 1`, times Harvey, Leybourne and Newbold's `sqrt((T + 1 - 2h + h(h-1)/T)/T)`; a non-positive `V` raises | Student t(`T - 1`), two-sided |
| `concordance` | Harding and Pagan's share of periods in the same state; `rho_S = 0` tested by the Newey-West t of the standardized regression | Student t(`n - 2`) |
| `benjamini_hochberg` | step-up adjusted p-values `min_{j >= i} m p_(j) / j` | — |
| `romano_wolf` | step-down adjusted p-values (Romano and Wolf 2005, 2016) over a stationary bootstrap (Politis and Romano 1994) of the rows, from `numpy.random.default_rng(seed)`; p-values `(1 + count)/(1 + B)` | the bootstrap |
| `bai_perron` | global SSR minimizers for 1..M breaks by dynamic programming, minimum segment `floor(eps n)`; supF(k), UDmax, WDmax, sequential supF(l+1 \| l); the number of breaks by the sequential tests | Bai and Perron (2003) critical values for `eps` in 0.05..0.25, `q <= 10` |
| `bai_perron_robust` | `bai_perron`'s dates, partitions and sequential procedure; each F a Wald statistic on the regimes' coefficient differences with a HAC covariance (below), the options stated | the same tables |
| `cusum` | cumulative recursive residuals over their standard deviation, against `a (sqrt(N) + 2j/sqrt(N))` | Brownian-motion crossing, `a` = 0.850, 0.948, 1.143 at 10%, 5%, 1% |

Two assumptions are the caller's to meet. `bai_perron`'s tests assume errors that are
serially uncorrelated and homoskedastic, one variance across regimes; a persistent series
meets that only with its own lags among the regressors, and `bai_perron_robust` does not
need it. And a multiple-testing family is the caller's to define: ADR 0011 decision 6 has
every macro grid report its size and both adjusted p-values.

**The robust Bai-Perron** (`bai_perron_robust`, fu 0.12.0; Bai and Perron's 2003a
`robust` option, as Perron's code computes it for a pure structural change model;
[ADR 0011, amendment for #25](adr/0011-indicator-diagnostics-in-two-layers.md#amendment-2026-12-09-the-robust-bai-perron-25)).
The dates are `bai_perron`'s, the global SSR minimizers; only the F statistics change.
At a partition with `k` breaks, `delta` the regimes' OLS coefficients and `R` their
successive differences,

    F = (T - (k + 1) q) / (T k) (R delta)' (R V R')^-1 (R delta)
    V = (Zbar'Zbar)^-1 H (Zbar'Zbar)^-1,   H = diag(T_1 Omega_1, .., T_{k+1} Omega_{k+1})

divided by `k`, as the non-robust supF(k), so Bai and Perron's tables apply unchanged.
`Omega_j` is the long-run covariance of the scores `v_t = z_t u_t` (`u` the residuals of
the regimes' fits) over regime `j` (`regime_variances=True`, Perron's `hetvar = 1`) or
over the whole sample (`False`); the moment matrices `Z_j'Z_j` are always the regime's
own (`hetdat = 1`, the only value Perron's code allows with `robust = 1`):

    Omega = (sum_t v_t v_t' + sum_{j=1}^{T-1} k(j/S) (Gamma_j + Gamma_j')) / (T - q),
    Gamma_j = sum_t v_{t+j} v_t'

with the quadratic-spectral kernel over every lag,
`k(x) = 25 / (12 pi^2 x^2) (sin(6 pi x/5) / (6 pi x/5) - cos(6 pi x/5))`, and Andrews'
(1991) AR(1) plug-in bandwidth `S = 1.3221 (alpha(2) T)^(1/5)`,
`alpha(2) = sum_a 4 rho_a^2 sigma_a^4 / (1 - rho_a)^8 / sum_a sigma_a^4 / (1 - rho_a)^4`,
each column `a` of the scores fitted as an AR(1) without a constant,
`sigma_a^2 = SSR / (T - 1)`, every column weighted equally. With `prewhiten=True`
(Andrews and Monahan 1992) the scores are first filtered by a VAR(1) without a constant,
`v_t = B v_{t-1} + v*_t`; the kernel estimate `J*` of `v*` (its own bandwidth, `T - 1`
rows, divisor `T - 1 - q`) is recoloured, `Omega = (I - B)^-1 J* (I - B)^-1'`, with no
bound on `B`'s eigenvalues; one within 1e-8 of 1 is refused. The sequential
supF(l+1 | l) adds, in each segment at least `2h` long, that segment's one-break SSR
minimizer, and forms the same F on the segment alone. The kernel and the bandwidth rule
are arguments (one of each is built) and, with `prewhiten` and `regime_variances`, are
stated by the caller and recorded with the result.

`z` must not hold a lagged dependent variable: with serially correlated errors its OLS
coefficient is inconsistent, and Perron's documentation rules it out. The statistics are
invariant to an affine change of `y` when `z` holds a constant, not to a linear change
of `z`'s columns, because the bandwidth weights each score column equally. In
simulation (a stationary AR(1), `rho = 0.5`, no break, 5%, prewhitened, regime-specific
variances) supF(1) rejected 7.4% of 1000 seeded series at `T = 360`, 7.0% of 600 at
`T = 480` and 13.7% of 1000 at `T = 120`, against 50% and more for the non-robust test:
it is oversized in short samples, though far less than the test it replaces.

### Macro diagnostics (`fu macro`)

`fu.diagnostics.macro` (fu 0.11.0) relates fafnir's economic indicators to factor
returns ([ADR 0011](adr/0011-indicator-diagnostics-in-two-layers.md), decisions 5 to 17,
and its amendment for EI-7.5 and 7.6); `fu.macro` reads the inputs and writes the
outputs, and the `fu macro` commands call it. These are research outputs, never a run
artifact, and nothing in them is a forecast served to anyone.

**Months.** Everything is on calendar months wholly inside `--from` to `--to`. A factor's
month is its daily returns compounded, `prod(1 + r) - 1`, and only if it has a return on
every session of the month in the model's calendar (the sessions of the rates read); a
month missing a session is missing, never compounded from part of it. Indicators are read
on fafnir's month-end grid, each month as known on its last session; a grid whose session
is not the calendar's last session of the month is refused. fu never differences an
indicator: every series is named with its transform (`CODE:TRANSFORM`), which fafnir
computes within one vintage. A regression's sample is the contiguous run of months with
every series observed; a missing month inside it is refused, not skipped. A strict read
that withholds a `lag_rule` value in the range (`strict_gap`) is refused, naming
`--include-lag-rule`, rather than shortening the sample silently.

**Alignment.** Macro betas and premia are contemporaneous and labelled so: the return
over month `m` against the indicator, or the state, at the end of `m`. A predictive
regression pairs the indicator at the end of `t` with the log of the compounded return
over `t+1 .. t+h`; every horizon of a family uses the same `n = T - H` months `t`.

**Betas.** Each factor's monthly return on a constant and every indicator jointly, with
Newey-West errors at a stated lag (or `nw1994`): over rolling windows of `--window`
months, which carry no p-value, and over the whole sample, which is the tested family.
Each beta is shrunk toward zero across factors, per indicator and window (Vasicek's
form): with `tau^2 = max(0, mean b^2 - mean se^2)`, the dispersion of the betas net of
their mean sampling variance, the weight on a raw beta is `tau^2 / (tau^2 + se^2)` and
the shrunk beta is that weight times the raw one. Raw, shrunk and the weight are all
reported. Collinearity among the indicators is the variance inflation of each and the
condition number of the indicators standardized, by `fu.diagnostics.regression`.

**Security betas** (`--securities`, from run artifacts only). Each month, the ESTU at the
month's last session with a positive cap; each name's monthly total return (the exposure
files' `total_return` compounded over every session; an imputed delisting return counts
and is counted) over a full window, regressed as above. The betas are shrunk toward their
cap-weighted mean, by the same form. Coverage is the share of ESTU names and of ESTU cap
with a beta; dispersion is the spread of the raw betas about the target against their
average sampling error (`signal_share = tau^2 / mean (b - target)^2`); collinearity is the
variance inflation of the shrunk candidate against the model's styles and the condition
number of the standardized candidate and the styles, weighted by `sqrt(cap)` as the
model's regression is. No p-value: these are candidates. Exposure files are read one
month at a time, so memory follows the window, not the history.

**Predictive regressions.** Per factor, indicator and horizon, the slope with Newey-West
errors at lag `max(L, h - 1)` or Hodrick's 1B errors, with Stambaugh's correction beside
it at `h = 1`. Out of sample, an expanding window: the forecast at `t` is the OLS fit on
the pairs realized by `t` (`s + h <= t`), once there are `--min-window` of them, and the
benchmark is their mean of the `h`-month return; the out-of-sample R-squared is
`1 - sum (y - f)^2 / sum (y - benchmark)^2` (Campbell and Thompson's, equal to theirs at
`h = 1`), with Clark-West at lag `h - 1`. No sign restriction is applied. Each
indicator's ADF, KPSS and AR(1) persistence are reported beside it. With
`--compare-revised` the same grid is rerun on the latest (revised) values over the months
both reads observe, and the differences, latest minus real time, in slope, t-statistic
and out-of-sample R-squared are the revision look-ahead the revised result carries.

**Premia.** Each factor's monthly return on a constant and a 0/1 state with Newey-West
errors: the constant is the mean in state 0, the slope the difference, and each state
needs two months. The state is a stated rule on real-time data (`--label-rule`: one
series and transform, a comparison and a threshold; state 1 where it holds), or NBER's
recession months (`--nber USREC` or `USRECM`), read latest and labelled *ex post (NBER
dates, known with hindsight)*. A recession label is never a regressor: it is refused in
every `--indicators`.

**Multiple testing.** Every tested grid is one family (betas: factors times indicators;
predictive: factors times indicators times horizons; premia: factors) and reports its
size, Benjamini-Hochberg adjusted p-values and Romano-Wolf step-down adjusted p-values
from a stationary bootstrap of the months (rows resampled jointly), each resample
studentized by Newey-West at the same lags. The seed, mean block length and number of
resamples are required and recorded.

**Series** (`fu macro series`). Each indicator's ADF (constant; lags by AIC up to
`12 (n/100)^(1/4)`), KPSS (constant, `l4`), AR(1) half-life, Bai-Perron breaks, and,
with `--nber`, Harding and Pagan's concordance of the state `value < 0` with NBER's
months, labelled ex post. The breaks reported are the HAC-robust ones
(`bai_perron_robust`, fu 0.12.0) of a mean shift in the series, trimming 0.15, at most
five breaks, the sequential tests at 5%, with Perron's defaults for the robust tests:
prewhitened, long-run variances by regime, the quadratic-spectral kernel and Andrews'
AR(1) bandwidth, every option stated with the result. The model is a mean shift, not
the series on its own lag, because the robust option is not for a lagged dependent
variable; the persistence is left to the HAC covariance. Beside them, labelled
secondary and never in their place, are the non-robust breaks of the series on a
constant and its own lag (the 0.11.0 specification), for comparison. The series is not
standardized: the dates and F statistics do not depend on its units. Real time and
latest are on the month-end grid; as of a date is the native grid, the only one fafnir
serves as of a date.

**What every result states.** Its read mode (real time, as of `T`, latest (revised)),
whether `lag_rule` values were included before their `realtime_start`, in-sample or
out-of-sample, and the share of its indicator observations by `vintage_source` and
`dated_by_rule`.

### The regime estimator

`fu.regime.switching` (fu 0.16.0) is the estimator of the business-cycle regime model
([ADR 0012](adr/0012-business-cycle-regime-model.md), decisions 5 to 10). It takes an
array and returns an estimate, and like the generic diagnostics layers it imports
nothing else from fu (a test holds it to that); it is written on numpy and scipy.

**The model.** Two states, contraction (state 0) and expansion (state 1). In state `j`
the series is normal with mean `mu_j` and standard deviation `sigma_j`; the state is a
first-order Markov chain with staying probabilities `p_cc` and `p_ee`, and the first
month's state is drawn from the chain's ergodic distribution,
`pi_c = (1 - p_ee) / ((1 - p_cc) + (1 - p_ee))`. No autoregressive term.

**Identification and parameters.** The optimizer works on
`theta = (mu_e, d, u_c, u_e, a_c, a_e)`: `mu_c = mu_e - exp(d)`, so the contraction
state is always the lower-mean one and labels cannot switch between runs;
`sigma_j = floor + exp(u_j)`, the log of each standard deviation above its stated floor;
and `p_jj = 1 / (1 + exp(-a_j))`.

**The likelihood.** The Hamilton filter, with the ergodic start. The filtered
probability of month `t` uses months 1 to `t` only. The gradient is exact: by the Fisher
identity it is the complete-data score averaged over the smoothed state probabilities
(Kim's smoother) and the smoothed transition counts, chained through the transforms.
statsmodels' Markov-switching regression is the test-only reference for the likelihood,
the filter and the smoother at stated parameters (settled in EI-14.1); no module under
`src/` imports it.

**The outlier limit** (`outliers` in the model document; optional, fafnir's regime
contract version 2). With it, each value of the window is first limited to the window's
median plus or minus `max_robust_sd` robust standard deviations (1.4826 times the median
absolute deviation from the median), both over the same window, so nothing later than `T`
is used. A value is limited, never dropped, and the manifest's input record and digest
stay those of the values as read. The model is estimated, filtered and smoothed on the
limited values. It keeps one extreme month, April 2020 above all, from widening the
contraction state until an ordinary recession no longer registers.

**The search.** scipy's BFGS minimizes the negative log-likelihood from every start,
on the series standardized by its sample mean and standard deviation. The model is
affine-equivariant, so the estimate is scaled back exactly (the log-likelihood shifts by
`n log(scale)`), and the optimizer's tolerances and the gradient check mean the same
whether the series is in percent or in log changes of order 0.005.
The starts come from the series and a seed, never from NBER dates: for each stated
quantile `q`, the months at or below the sample's `q`-quantile are the contraction
state, and the start is each side's mean and standard deviation and its staying
probability counted from the split (each count plus one); then a stated number of draws
from `numpy.random.default_rng(seed)` scaled by the sample's median, 90th percentile and
standard deviation. Starts whose log-likelihoods lie within a stated tolerance of the
best reached the same optimum, and the earliest of them that converged is chosen.

**The convergence record.** For every start: where it came from, whether the optimizer
reported success and its message, its iterations, its final log-likelihood and the
largest absolute element of the gradient at its end point; and how many converged starts
reached the best value.

**Refusal.** No estimate is returned (`SwitchingRefused`, with the record) when:

| Code | Rule |
|---|---|
| `sigma_at_floor` | at the best log-likelihood a standard deviation is within `floor x floor_margin` of its floor: one state fits a handful of months and the likelihood grows without bound |
| `optimizer_failed` | no start that reached the best log-likelihood reports convergence |
| `gradient_above_tolerance` | the gradient's largest element at the chosen optimum is above `grad_tolerance` |
| `too_few_agreeing_starts` | fewer converged starts than `min_agreeing_starts` reach the best value |

An input that cannot be estimated (fewer months than `min_obs`, a NaN, a constant series)
is refused before any search. Every option changes a number, so none is defaulted.

**Standard errors.** From the observed information: the numerical Hessian of the exact
score (central differences in `theta`), inverted and carried to the natural parameters by
the delta method. Where the information is not positive definite, there are none and the
reason is recorded.

**What it never produces.** No probability is projected past the last month: the
filter's one-step predictions are internal to the recursion and are not returned, and no
transition matrix is applied forward (EI-R15). The Kim smoother's result is labelled
"smoothed (uses data after each month; evaluation only)"; it is for `fu regime evaluate`
and never enters a run.

### The regime model's review: `fu regime evaluate`

The report the owner reads before publishing a version (ADR 0012, decisions 15 and 18;
`fu.regime.evaluate`). It takes the version's runs and reads two things more: NBER's
label (`USREC` or `USRECM`, latest, so ex post) and, for the smoothed path, the input as
known at the last run's as-of date.

- **The real-time path** is one value per reference month: the filtered probability of
  contraction from the first run that reported the month (the earliest as-of date; at
  one date, a daily run before a backfill run before a research run). A later run never
  rewrites a month: that would be hindsight.
- **The state** is contraction where `P(contraction) >= level`, with `--level` stated
  (none is defaulted), in the month and in the `--confirm-months` N − 1 months before
  it, one after the other (N is 1 unless stated: the month alone). A missing month
  starts the count again, and the first month below the level ends the state. The
  earlier months are taken as first reported, so a month's state uses nothing later.
  The rule reads the model's output; it is not part of the model or its hash.
- **Concordance** is Harding and Pagan's, with the state against NBER's
  (`fu.diagnostics.timeseries.concordance`, Newey-West lags by the rule of thumb). It is
  not computed where either series never changes.
- **Scores.** The quadratic probability score is `mean((p - r)^2)`. The log score is
  `-mean(r log p + (1 - r) log(1 - p))`. Nothing is clipped: a certain wrong answer
  scores `inf`.
- **Turning points.** A peak is the month before a recession's first month, and a
  trough is its last month. A turn is detected by the first run, by as-of date, whose
  reference month is after the turn (and no later than the next turn) and whose
  state is contraction (after a peak) or is not (after a trough).
  Lags are whole calendar months from the turn's month to the detecting run's as-of
  date, and from NBER's announcement where fafnir serves it with the label read
  (negative: before NBER said so).
- **False signals** are runs of consecutive reference months in the contraction state
  that hold no NBER recession month.
- **Past recessions under the last parameters**: the last run's parameters are run over
  its whole input, and each NBER recession in the span is recognised or not by the rule
  above. The real-time path cannot show this, because it classified each recession with
  that day's parameters. It uses data after each month, so it is evaluation only.
- **The parameters' path** is every run's estimates and standard errors, by as-of date.
- **Genuine and pseudo real time.** A run whose input rested on a `lag_rule` value
  (`dated_by_rule > 0`; only a research run may) is pseudo real time. Every measure is
  given for all months and for each basis apart.
- **Smoothed probabilities** are the Kim smoother over the input as known at the last
  run's as-of date, with that run's parameters. They are refused unless the read is the
  one the run digested. They are labelled "smoothed (uses data after each month;
  evaluation only)" and are in `smoothed.parquet` alone.

Nothing is projected past a run's reference month (EI-R15). The outputs are research
outputs in an empty `--out`: never a run artifact.

## 11. Versions and lineage

A model version is the hash of its full configuration and is never changed once
published. Every stored value carries a run id; the run's manifest records the code
version, the configuration hash and what was read from the warehouse
([ADR 0006](adr/0006-data-through-duk-results-as-run-artifacts.md),
[ADR 0009](adr/0009-model-versioning-factor-lifecycle-retention.md)).

The published versions of `us_equity_v1` have the same factors, estimation, risk model
and start date. Each changes one or two rules of the one before:

| Version | Configuration hash | What it changed |
|---|---|---|
| 1 | `bbc3719b…` | the first: ADRs 0002 to 0007 |
| 2 | `832fb34c…` | the domestic-filer rule reads EDGAR's own form spellings and the domestic-only forms (section 3); Liquidity restates NASDAQ's volume before 2004 (section 6) |
| 3 | `bb81d205…` | Dividend Yield is missing above 25% of cap (section 6) |
| 4 | `5f1f2e35…` | Dividend Yield is winsorized among the payers (section 6, step 1) |

Published means the definition is fixed. Which version is production is fafnir's to
say, after the review and the promotion there; the full histories are kept in the
warehouse by version, and never overwrite each other.

## 12. Known data limitations

These come from the source data and are stated wherever results are reported.

| Limitation | Effect |
|---|---|
| Survivorship floor at 1998 | No history before 1999; nothing to be done without earlier data |
| Delisting returns are imputed, not observed | Factor returns around failures are estimates; Size, Value and Momentum are the most affected |
| Market cap steps at filing dates, has no free-float adjustment, and the primary share class carries the whole issuer | Regression weights, cap-weighted means and the Size and Liquidity factors are slightly stale or coarse |
| Restatements before the warehouse's 2026 backfill are dated to it | Fundamentals read as first reported, which is the conservative point-in-time view |
| Some knowledge dates are estimated | Used, flagged, and reported as a share of rows |
| SEC SIC codes are coarse and sometimes odd; securities with no SEC filer match have no history | Industry factors are noisier than with a commercial classification; unclassified names are outside the ESTU |
| Industry codes carried back before a company's first filing | A mild, flagged look-ahead in early months |
| Venue, fund or ETF status, the vendor's instrument category and trading currency are held only as of today | The ESTU reads them as current or terminal attributes for every date: a mild look-ahead in membership. Version 2's Liquidity restates pre-2004 volume by today's venue, so a company that changed venue is restated, or not, by where it lists now. Domicile is point in time (SEC filer status); fafnir's nightly snapshot accrues history of the rest from 2026, and the M9 pilot measures the effect before the full backfill |
| SEC filer status comes from the headers fafnir lands, one per company and quarter | Status changes are dated to the quarter's landed filing; a company with no landed filing of either family is outside the ESTU until it has one |
| fafnir links a security to its current CIK only | A company whose registrant is a later holding company or successor has no filing before that registrant's first, and is outside the ESTU until then (113 securities in 1999, among them Comcast until 2002; about 1,130 across the history). No look-ahead fills it: the fix is a CIK history in fafnir, for which no source is known |
| Which industries are merged is decided over the whole history | The industry map's thin rule counts ESTU names from 1999 to 2026, so a 1999 security's model industry reflects later counts: a fixed look-ahead in the grouping, not in any security's code (ADR 0004, amendment 2026-12-21). Versions 2 to 4 use the map built on version 1's ESTU, by decision |
| The model industries are coarse: 26 | Thin Fama-French industries are merged by rule (`maps/README.md` lists the groups; ADR 0004, amendments 2026-12-17 and 2026-12-18). Metals & Mining holds steel, gold, coal and other mining, for example, whose returns differ |
| Spin-off price adjustment depends on manually maintained rows in the warehouse | Possible one-day return errors on spin-off dates; screened and flagged |
| Growth needs several fiscal years, and Investment a year-ago balance sheet | Growth is imputed for 10% to 18% of ESTU cap until 2000-03-27, and Investment for up to 19% until 1999-03-26 (section 5): their factor returns before those dates mean less |
| No risk forecast in the model's first year, or longer | The covariance needs 252 complete sessions, so a style absent early in history delays it further |

## 13. A worked example

One stock and one session, from filing to forecast: General Motors, from the close of
2026-09-30 to the close of 2026-10-01. The numbers are version 4's, as stored by run
`14d4703c-f187-5d3b-815b-5e88b2ff668f` (fu 0.31.0, 2026-01-02 to 2026-12-23). A later
repair of the prices and a recompute can change them.

**From filings to descriptors.** GM closed at 77.00, a cap of $67,564 million. The latest
quarter known that day was June's, filed on 2026-07-21. Three descriptors, in $ millions:

| Descriptor | Statement value | Over cap |
|---|---|---|
| `book_to_price` | common equity 62,000 | 0.9177 |
| `earnings_to_price` | net income of the last four quarters: 1,297 - 3,330 + 2,614 + 1,287 = 1,868 | 0.0276 |
| `cash_flow_to_price` | operating cash flow of the same four: 7,103 + 6,795 + 2,950 + 6,354 = 23,202 | 0.3434 |

**From descriptors to exposures** (section 6). The limits, mean and standard deviation come
from that day's 1,664 ESTU stocks:

| Descriptor | Winsor limits | GM, clipped | Cap-weighted mean | Standard deviation | Standardized |
|---|---|---|---|---|---|
| `book_to_price` | -1.1323 to 1.7774 | 0.9177 | 0.2045 | 0.3401 | 2.0967 |
| `earnings_to_price` | -0.1548 to 0.2312 | 0.0276 | 0.0362 | 0.0629 | -0.1366 |
| `cash_flow_to_price` | -0.2009 to 0.3399 | 0.3399 | 0.0503 | 0.0839 | 3.4522 |

- **Value** has one descriptor. Filling in the 84 ESTU stocks with no usable book value
  moves the mean and the spread a little, so the last step gives
  (2.0967 - 0.0012) / 0.9803 = **2.1376**. GM is a cheap stock on book.
- **Earnings Yield** combines two: 0.75 x -0.1366 + 0.25 x 3.4522 = 0.7606. Its standard
  deviation over the ESTU is 0.8821, so the style is 0.7606 / 0.8821 = 0.8623, and
  **0.8624** after the last step. GM's earnings are a little below the market's average for
  its price and its cash flow is far above it; the winsor limit binds on the second.

**From exposures to a return.** GM closed at 79.31 the next day, a return of 3.0000%. Each
exposure of 09-30 is multiplied by its factor's return over 10-01:

| Factor | Exposure, 09-30 | Factor return, 10-01 (%) | Contribution (%) |
|---|---|---|---|
| `market` | 1.0000 | 0.2291 | 0.2291 |
| `ind_autos_parts` | 1.0000 | 0.5746 | 0.5746 |
| `size` | -1.2145 | -0.3749 | 0.4553 |
| `nonlinear_size` | 0.4138 | 0.3730 | 0.1543 |
| `beta` | 0.0829 | 0.2629 | 0.0218 |
| `residual_volatility` | -0.6430 | 0.3720 | -0.2392 |
| `momentum` | 0.3721 | 0.2961 | 0.1102 |
| `short_term_reversal` | 1.0477 | 0.1635 | 0.1713 |
| `value` | 2.1376 | 0.0407 | 0.0869 |
| `earnings_yield` | 0.8624 | 0.1954 | 0.1685 |
| `growth` | -0.0698 | -0.0516 | 0.0036 |
| `leverage` | 2.4119 | -0.1511 | -0.3644 |
| `liquidity` | 0.4320 | 0.0232 | 0.0100 |
| `dividend_yield` | 0.3221 | -0.0187 | -0.0060 |
| `profitability` | -1.4586 | 0.2224 | -0.3244 |
| `investment` | -1.4432 | -0.1337 | 0.1930 |
| **All factors** | | | **1.2446** |
| **Specific return** | | | **1.7554** |
| **Total return** | | | **3.0000** |

The model explains 1.24 of the 3.00 points: 0.23 from the market, 0.57 from the industry and
0.44 from the styles. The other 1.76 is GM's own. A negative exposure to a factor that fell
adds to the return: GM is small by the cap-weighted average, and large companies did worse
that day.

**Where a factor return comes from** (sections 7 and 8). One regression of the 1,664 stocks'
returns gives all 41 factor returns; its R-squared was 0.247. Value's return, 0.0407%, is
also the return of a portfolio: 715 stocks long and 949 short, gross 1.26 and net 0, with an
exposure of 1 to Value and 0 to every other factor. GM's weight in it is +0.44%. Value's
t-statistic was 0.47, so its return that day cannot be told from zero, and Size's was -6.07.
Value's index went from 105.6432 to 105.6432 x 1.000407 = 105.6861.

**Risk** (section 9), forecast at the close of 09-30, a year's volatility in percent:

| Portfolio | Factor | Specific | Total | Factor share of variance |
|---|---|---|---|---|
| GM | 26.17 | 27.08 | 37.66 | 48% |
| Microsoft | 22.92 | 25.78 | 34.50 | 44% |
| Half of each | 18.87 | 18.70 | 26.57 | 50% |

GM's total is `sqrt(26.17^2 + 27.08^2) = 37.66`. The factor and specific parts add as
variances, never as volatilities. Holding both stocks cuts the risk because their specific
returns are taken as independent, and because their factors partly offset: the model's
correlation between the two is 0.08. The market is 31% of the pair's variance.

**To read the same numbers** from the warehouse
([Factor data](https://github.com/rtrimble13/fafnir/blob/main/doc/factors.md)):

```bash
duk fs GM --statement balance --period quarter --as-of 2026-09-30
duk factor exposures GM --date 2026-09-30 --raw --model us_equity_v1@4
duk factor exposures GM --date 2026-09-30 --model us_equity_v1@4
duk factor returns -s 2026-10-01 -e 2026-10-01 --model us_equity_v1@4
duk factor specific GM -s 2026-09-30 -e 2026-10-01 --model us_equity_v1@4
duk factor covariance --date 2026-09-30 --model us_equity_v1@4
```

**How it was checked** (2026-12-30). The day was computed again from the stored descriptors,
caps and returns by separate code that does not use fu. Over all 5,502 covered stocks the
exposures agree with the stored ones within 4e-6 and the specific returns within 4e-9; the
41 factor returns agree within 2e-10. The covariance matrix was read, not recomputed.
