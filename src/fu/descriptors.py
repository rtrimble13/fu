"""Raw descriptors: the model-independent variables behind each style (ADR 0005).

A descriptor is a registered function. It declares the inputs it reads and the
sessions of lookback it needs, and returns one value per output session and security.
Adding a descriptor is one decorated function here and one line in a model's style
list; nothing else changes.

Every value for session ``t`` uses data dated ``t`` or earlier: price windows end at
``t``, and fundamental values are those known on ``t`` (``fu.fundamentals``).

Conventions fixed here (methodology, section 6):

- Daily returns are total returns from the previous bar. A return that spans more than
  one session (a halt, a delisting) enters cumulative sums (Momentum, Short-Term
  Reversal, the range of cumulative returns) but not the daily regressions and
  dispersions (Beta, the volatility descriptors), whose market return is for one day.
- Excess returns subtract the risk-free return of every session the return spans.
- The market return is the cap-weighted mean of the coverage universe's one-session
  returns, weighted by the previous session's cap. It depends on no model choice, so
  the descriptors that use it stay model-independent (ADR 0005, amendment
  2026-12-03).
- A ratio of a statement value to market cap is missing when the statements are not
  in USD or the security does not trade in USD: there is no exchange rate to apply.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property

import numpy as np

from fu.frames import PriceFrame, carry_forward, ew_weights, rolling_sum
from fu.fundamentals import FundamentalPanel

#: Lookback windows (sessions) and minimum observations. Part of each descriptor's
#: definition: changing one changes its ``definition_version``.
YEAR = 252
MONTH = 21


@dataclass
class Context:
    """What a descriptor reads: one chunk's frame, fundamentals, coverage and cap."""

    frame: PriceFrame
    fundamentals: FundamentalPanel
    coverage: np.ndarray
    cap: np.ndarray  # carried market cap
    out_rows: np.ndarray  # frame rows the descriptors are wanted for
    max_statement_age_days: int
    max_annual_age_days: int
    #: Each column's exchange as fafnir holds it today (``universe.exchange_code_current``);
    #: ``None`` where the universe read has no row. Only descriptors declaring that input
    #: read it.
    exchange: np.ndarray | None = None
    _memo: dict[str, object] = field(default_factory=dict)

    # ---- returns ---------------------------------------------------------------
    @cached_property
    def returns(self) -> np.ndarray:
        return self.frame.total_return

    @cached_property
    def one_session(self) -> np.ndarray:
        """Returns covering exactly one session; NaN otherwise."""
        r = self.returns
        return np.where(self.frame.sessions_spanned == 1, r, np.nan)

    @cached_property
    def _cum_log_rf(self) -> tuple[np.ndarray, np.ndarray]:
        rf = self.frame.rf
        missing = np.isnan(rf)
        return np.cumsum(np.where(missing, 0.0, np.log1p(rf))), np.cumsum(missing)

    @cached_property
    def log_excess(self) -> np.ndarray:
        """log(1 + r) less the log risk-free return of every session the return spans."""
        r = self.returns
        span = self.frame.sessions_spanned
        t = r.shape[0]
        cum, miss = self._cum_log_rf
        rows = np.arange(t)[:, None]
        start = rows - np.nan_to_num(span, nan=0.0).astype(np.int64)  # previous bar's row
        valid = np.isfinite(r) & (start >= 0)
        safe = np.clip(start, 0, t - 1)
        rf_log = cum[rows] - cum[safe]
        rf_missing = (miss[rows] - miss[safe]) > 0
        with np.errstate(invalid="ignore"):
            out = np.log1p(r) - rf_log
        masked: np.ndarray = np.where(valid & ~rf_missing, out, np.nan)
        return masked

    @cached_property
    def excess(self) -> np.ndarray:
        """One-session simple excess returns."""
        return np.asarray(self.one_session - self.frame.rf[:, None])

    @cached_property
    def market_excess(self) -> np.ndarray:
        """The cap-weighted coverage universe's one-session excess return per session."""
        r = self.one_session
        t = r.shape[0]
        out = np.full(t, np.nan)
        prev_cap = np.where(self.frame.has_bar, self.frame.market_cap, np.nan)
        for s in range(1, t):
            w = np.where(self.coverage[s - 1], prev_cap[s - 1], np.nan)
            ok = np.isfinite(w) & np.isfinite(r[s]) & (w > 0)
            if ok.any():
                out[s] = float(np.dot(w[ok], r[s][ok]) / w[ok].sum())
        return np.asarray(out - self.frame.rf)

    # ---- fundamentals ------------------------------------------------------------
    def fundamental(self, name: str, age: str = "stock") -> np.ndarray:
        """A fundamental field on the output rows, missing where its own value is too old.

        ``age`` names the limit that applies (``annual`` for the growth fields, else the
        statement limit); the age compared is the field's own, never its kind's newest.
        """
        f = self.fundamentals
        rows = f.at(self.out_rows)
        values = f.fields[name][rows]
        own = f.ages[name][rows]
        limit = self.max_annual_age_days if age == "annual" else self.max_statement_age_days
        ok = np.isfinite(own) & (own <= limit)
        masked: np.ndarray = np.where(ok, values, np.nan)
        return masked

    @cached_property
    def usd(self) -> np.ndarray:
        """Statements and the last bar both in USD, on the output rows."""
        bar = carry_forward(
            np.where(self.frame.has_bar, self.frame.currency_usd.astype(float), np.nan),
            self.frame.shape[0],
        )
        f = self.fundamentals
        return np.asarray(f.usd[f.at(self.out_rows)] & (bar[self.out_rows] == 1.0))

    def to_cap(self, numerator: np.ndarray) -> np.ndarray:
        cap = self.cap[self.out_rows]
        with np.errstate(all="ignore"):
            out = numerator / cap
        masked: np.ndarray = np.where(self.usd & (cap > 0), out, np.nan)
        return masked


@dataclass(frozen=True)
class Descriptor:
    """A registered descriptor: what it reads, how far back, and its definition."""

    code: str
    inputs: tuple[str, ...]
    lookback_sessions: int
    definition_version: str
    compute: Callable[[Context], np.ndarray] = field(compare=False)


REGISTRY: dict[str, Descriptor] = {}


def descriptor(
    code: str, inputs: tuple[str, ...], lookback: int, version: str = "1"
) -> Callable[[Callable[[Context], np.ndarray]], Callable[[Context], np.ndarray]]:
    """Register ``fn`` as the descriptor ``code``."""

    def register(fn: Callable[[Context], np.ndarray]) -> Callable[[Context], np.ndarray]:
        if code in REGISTRY:
            raise ValueError(f"descriptor {code} is registered twice")
        REGISTRY[code] = Descriptor(code, inputs, lookback, version, fn)
        return fn

    return register


def max_lookback(codes: tuple[str, ...]) -> int:
    return max((REGISTRY[c].lookback_sessions for c in codes if c in REGISTRY), default=0)


def compute(codes: tuple[str, ...], ctx: Context) -> dict[str, np.ndarray]:
    """Each requested registered descriptor on the context's output rows."""
    out: dict[str, np.ndarray] = {}
    for code in codes:
        if code not in REGISTRY:
            continue  # derived in the exposure pipeline (size_cubed)
        values = np.asarray(REGISTRY[code].compute(ctx), dtype=float)
        expected = (len(ctx.out_rows), ctx.frame.shape[1])
        if values.shape != expected:
            raise ValueError(f"descriptor {code} returned {values.shape}, expected {expected}")
        out[code] = np.where(np.isfinite(values), values, np.nan)
    return out


# ---------------------------------------------------------------------------
# Window helpers
# ---------------------------------------------------------------------------
def _window_sum(
    values: np.ndarray, rows: np.ndarray, length: int, end_offset: int = 0
) -> tuple[np.ndarray, np.ndarray]:
    """Sum and count of non-NaN values: ``length`` rows ending ``end_offset`` before each row."""
    total, count = rolling_sum(values, length)
    idx = rows - end_offset
    ok = idx >= 0
    s = np.full((len(rows), values.shape[1]), np.nan)
    c = np.zeros((len(rows), values.shape[1]))
    s[ok] = total[idx[ok]]
    c[ok] = count[idx[ok]]
    return s, c


def _ew_regression(ctx: Context, half_life: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Exponentially weighted beta on the market, its residual sd, and the count."""
    key = f"ew_regression:{half_life}"
    if key not in ctx._memo:
        ctx._memo[key] = _ew_regression_uncached(ctx, half_life)
    cached: tuple[np.ndarray, np.ndarray, np.ndarray] = ctx._memo[key]  # type: ignore[assignment]
    return cached


def _ew_regression_uncached(
    ctx: Context, half_life: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    y_all = ctx.excess
    x_all = ctx.market_excess
    n = y_all.shape[1]
    beta = np.full((len(ctx.out_rows), n), np.nan)
    sigma = np.full_like(beta, np.nan)
    count = np.zeros_like(beta)
    for k, t in enumerate(ctx.out_rows):
        lo = max(0, t - YEAR + 1)
        y = y_all[lo : t + 1]
        x = x_all[lo : t + 1][:, None]
        w = ew_weights(t + 1 - lo, half_life)[:, None]
        valid = np.isfinite(y) & np.isfinite(x)
        wv = np.where(valid, w, 0.0)
        xv, yv = np.where(valid, x, 0.0), np.where(valid, y, 0.0)
        sw = wv.sum(axis=0)
        with np.errstate(all="ignore"):
            mx = (wv * xv).sum(axis=0) / sw
            my = (wv * yv).sum(axis=0) / sw
            sxy = (wv * xv * yv).sum(axis=0) - sw * mx * my
            sxx = (wv * xv * xv).sum(axis=0) - sw * mx * mx
            syy = (wv * yv * yv).sum(axis=0) - sw * my * my
            b = sxy / sxx
            resid_var = np.maximum(syy - b * sxy, 0.0) / sw
        beta[k] = b
        sigma[k] = np.sqrt(resid_var)
        count[k] = valid.sum(axis=0)
    return beta, sigma, count


# ---------------------------------------------------------------------------
# The v1 descriptors (ADR 0005)
# ---------------------------------------------------------------------------
@descriptor("log_cap", ("prices.market_cap",), 0)
def log_cap(ctx: Context) -> np.ndarray:
    cap = ctx.cap[ctx.out_rows]
    with np.errstate(all="ignore"):
        masked: np.ndarray = np.where(cap > 0, np.log(cap), np.nan)
        return masked


_BETA_MIN = 120


@descriptor("beta", ("prices.total_return", "rates.rf_return", "prices.market_cap"), YEAR)
def beta(ctx: Context) -> np.ndarray:
    b, _, count = _ew_regression(ctx, half_life=63)
    return np.where(count >= _BETA_MIN, b, np.nan)


@descriptor("hsigma", ("prices.total_return", "rates.rf_return", "prices.market_cap"), YEAR)
def hsigma(ctx: Context) -> np.ndarray:
    _, s, count = _ew_regression(ctx, half_life=63)
    return np.where(count >= _BETA_MIN, s, np.nan)


@descriptor("dastd", ("prices.total_return", "rates.rf_return"), YEAR)
def dastd(ctx: Context) -> np.ndarray:
    """Exponentially weighted (half-life 42) sd of one-session excess returns, 252 sessions."""
    y_all = ctx.excess
    out = np.full((len(ctx.out_rows), y_all.shape[1]), np.nan)
    for k, t in enumerate(ctx.out_rows):
        lo = max(0, t - YEAR + 1)
        y = y_all[lo : t + 1]
        w = ew_weights(t + 1 - lo, 42)[:, None]
        valid = np.isfinite(y)
        wv = np.where(valid, w, 0.0)
        yv = np.where(valid, y, 0.0)
        sw = wv.sum(axis=0)
        with np.errstate(all="ignore"):
            mean = (wv * yv).sum(axis=0) / sw
            var = (wv * (yv - mean) ** 2).sum(axis=0) / sw
        out[k] = np.where(valid.sum(axis=0) >= _BETA_MIN, np.sqrt(var), np.nan)
    return out


@descriptor("cmra", ("prices.total_return", "rates.rf_return"), YEAR)
def cmra(ctx: Context) -> np.ndarray:
    """Range of the cumulative log excess return over the last 1..12 months of 21 sessions."""
    el = ctx.log_excess
    n = el.shape[1]
    sums = []
    for months in range(1, 13):
        s, _ = _window_sum(el, ctx.out_rows, MONTH * months)
        sums.append(np.nan_to_num(s, nan=0.0))
    stack = np.stack(sums)
    _, count = _window_sum(el, ctx.out_rows, YEAR)
    out = stack.max(axis=0) - stack.min(axis=0)
    full = (ctx.out_rows >= YEAR - 1)[:, None] & np.ones((1, n), bool)
    masked: np.ndarray = np.where(full & (count >= 0.8 * YEAR), out, np.nan)
    return masked


@descriptor("momentum", ("prices.total_return", "rates.rf_return"), YEAR)
def momentum(ctx: Context) -> np.ndarray:
    """Cumulative log excess return over sessions t-251 .. t-21 (231 returns), at least 126."""
    s, count = _window_sum(ctx.log_excess, ctx.out_rows, YEAR - MONTH, end_offset=MONTH)
    return np.where(count >= 126, s, np.nan)


@descriptor("short_term_reversal", ("prices.total_return",), MONTH)
def short_term_reversal(ctx: Context) -> np.ndarray:
    """Minus the cumulative log total return over the last 21 sessions, at least 15."""
    with np.errstate(invalid="ignore"):
        logs = np.log1p(ctx.returns)
    s, count = _window_sum(logs, ctx.out_rows, MONTH)
    return np.where(count >= 15, -s, np.nan)


def _turnover(ctx: Context) -> np.ndarray:
    f = ctx.frame
    with np.errstate(all="ignore"):
        daily = f.volume / f.shares
    # A session with no bar is a session with no trading.
    masked: np.ndarray = np.where(f.has_bar, np.where(np.isfinite(daily), daily, np.nan), 0.0)
    return masked


def _log_turnover(ctx: Context, length: int, months: float) -> np.ndarray:
    total, _ = _window_sum(_turnover(ctx), ctx.out_rows, length)
    bars, _ = _window_sum(ctx.frame.has_bar.astype(float), ctx.out_rows, length)
    with np.errstate(all="ignore"):
        out = np.log(total / months)
    masked: np.ndarray = np.where((bars >= length / 2) & (total > 0), out, np.nan)
    return masked


@descriptor("stom", ("prices.volume", "prices.shares_outstanding"), MONTH)
def stom(ctx: Context) -> np.ndarray:
    return _log_turnover(ctx, MONTH, 1.0)


@descriptor("stoq", ("prices.volume", "prices.shares_outstanding"), 3 * MONTH)
def stoq(ctx: Context) -> np.ndarray:
    return _log_turnover(ctx, 3 * MONTH, 3.0)


@descriptor("stoa", ("prices.volume", "prices.shares_outstanding"), YEAR)
def stoa(ctx: Context) -> np.ndarray:
    return _log_turnover(ctx, YEAR, 12.0)


# ---------------------------------------------------------------------------
# Turnover with NASDAQ's pre-2004 volume restated (us_equity_v1 version 2)
# ---------------------------------------------------------------------------
#: Gao and Ritter (2010, Appendix B): NASDAQ's reported volume counted both the trade
#: with a market maker and the trades among market makers. Its volume is divided by
#: 2.0 before 2001-02-01, by 1.8 to the end of 2001 (the "riskless principal" rule) and
#: by 1.6 in 2002 and 2003 (commissions in place of mark-ups); from 2004 by 1.0. Each
#: row is (first session it applies to, divisor), ascending; before the first, 2.0.
NASDAQ_VOLUME_DIVISORS: tuple[tuple[str, float], ...] = (
    ("2001-02-01", 1.8),
    ("2002-01-01", 1.6),
    ("2004-01-01", 1.0),
)
NASDAQ_EARLY_DIVISOR = 2.0
_NASDAQ = "NASDAQ"


def nasdaq_volume_divisor(sessions: np.ndarray) -> np.ndarray:
    """The divisor for NASDAQ volume on each session (Gao and Ritter 2010)."""
    days = np.asarray(sessions, dtype="datetime64[D]")
    out = np.full(len(days), NASDAQ_EARLY_DIVISOR)
    for start, divisor in NASDAQ_VOLUME_DIVISORS:
        out[days >= np.datetime64(start, "D")] = divisor
    return out


def _turnover_adjusted(ctx: Context) -> np.ndarray:
    """Daily turnover with NASDAQ volume divided by its divisor on the bar's session.

    The venue is the security's exchange today: fafnir holds no exchange history. A
    company that moved between NASDAQ and another exchange is restated, or not, for
    its whole history by where it lists now (methodology, section 6).
    """
    if ctx.exchange is None:
        raise ValueError("the adjusted turnover descriptors need the context's exchange")
    nasdaq = np.asarray([e == _NASDAQ for e in ctx.exchange], dtype=bool)
    divisor = np.where(nasdaq[None, :], nasdaq_volume_divisor(ctx.frame.sessions)[:, None], 1.0)
    return np.asarray(_turnover(ctx) / divisor)


def _log_turnover_adjusted(ctx: Context, length: int, months: float) -> np.ndarray:
    total, _ = _window_sum(_turnover_adjusted(ctx), ctx.out_rows, length)
    bars, _ = _window_sum(ctx.frame.has_bar.astype(float), ctx.out_rows, length)
    with np.errstate(all="ignore"):
        out = np.log(total / months)
    masked: np.ndarray = np.where((bars >= length / 2) & (total > 0), out, np.nan)
    return masked


_ADJUSTED_TURNOVER_INPUTS = (
    "prices.volume",
    "prices.shares_outstanding",
    "universe.exchange_code_current",
)


@descriptor("stom_adj", _ADJUSTED_TURNOVER_INPUTS, MONTH)
def stom_adj(ctx: Context) -> np.ndarray:
    return _log_turnover_adjusted(ctx, MONTH, 1.0)


@descriptor("stoq_adj", _ADJUSTED_TURNOVER_INPUTS, 3 * MONTH)
def stoq_adj(ctx: Context) -> np.ndarray:
    return _log_turnover_adjusted(ctx, 3 * MONTH, 3.0)


@descriptor("stoa_adj", _ADJUSTED_TURNOVER_INPUTS, YEAR)
def stoa_adj(ctx: Context) -> np.ndarray:
    return _log_turnover_adjusted(ctx, YEAR, 12.0)


@descriptor("book_to_price", ("statements.total_equity_parent", "prices.market_cap"), 0)
def book_to_price(ctx: Context) -> np.ndarray:
    equity = ctx.fundamental("equity")
    return ctx.to_cap(np.where(equity > 0, equity, np.nan))


@descriptor("earnings_to_price", ("statements.net_income_common", "prices.market_cap"), 0)
def earnings_to_price(ctx: Context) -> np.ndarray:
    return ctx.to_cap(ctx.fundamental("ttm_net_income", "flow"))


@descriptor("cash_flow_to_price", ("statements.net_cash_operating", "prices.market_cap"), 0)
def cash_flow_to_price(ctx: Context) -> np.ndarray:
    return ctx.to_cap(ctx.fundamental("ttm_cfo", "flow"))


@descriptor("dividend_to_price", ("statements.dividends_paid", "prices.market_cap"), 0)
def dividend_to_price(ctx: Context) -> np.ndarray:
    return ctx.to_cap(ctx.fundamental("ttm_dividends", "flow"))


#: The largest trailing year's dividends paid, as a share of market cap, that
#: ``dividend_to_price_capped`` takes for a recurring yield (us_equity_v1 version 3).
#: Above it the year held a liquidating distribution or a special one far larger than
#: any regular payout, which the cash-flow statement's dividends paid does not tell
#: apart; the value is missing, and the style imputes it by its recorded rule. At the
#: cap it is kept. The 25% is the NYSE's line between an ordinary distribution and one
#: that moves the ex-date to after the payment date (ADR 0005, amendment 2026-12-21).
DIVIDEND_TO_PRICE_CAP = 0.25


@descriptor("dividend_to_price_capped", ("statements.dividends_paid", "prices.market_cap"), 0)
def dividend_to_price_capped(ctx: Context) -> np.ndarray:
    """``dividend_to_price``, missing where it is above :data:`DIVIDEND_TO_PRICE_CAP`."""
    dtop = dividend_to_price(ctx)
    with np.errstate(invalid="ignore"):
        return np.where(dtop <= DIVIDEND_TO_PRICE_CAP, dtop, np.nan)


@descriptor("sales_growth", ("statements.revenue", "statements.weighted_average_shares"), 0)
def sales_growth(ctx: Context) -> np.ndarray:
    return ctx.fundamental("sales_growth", "annual")


@descriptor(
    "earnings_growth", ("statements.net_income_common", "statements.weighted_average_shares"), 0
)
def earnings_growth(ctx: Context) -> np.ndarray:
    return ctx.fundamental("earnings_growth", "annual")


@descriptor("market_leverage", ("statements.total_debt", "prices.market_cap"), 0)
def market_leverage(ctx: Context) -> np.ndarray:
    debt = ctx.fundamental("total_debt")
    ratio = ctx.to_cap(debt)
    return np.where(np.isfinite(ratio), 1.0 + ratio, np.nan)


@descriptor("debt_to_assets", ("statements.total_debt", "statements.total_assets"), 0)
def debt_to_assets(ctx: Context) -> np.ndarray:
    assets = ctx.fundamental("total_assets")
    with np.errstate(all="ignore"):
        masked: np.ndarray = np.where(assets > 0, ctx.fundamental("total_debt") / assets, np.nan)
        return masked


@descriptor("gross_profit_to_assets", ("statements.gross_profit", "statements.total_assets"), 0)
def gross_profit_to_assets(ctx: Context) -> np.ndarray:
    assets = ctx.fundamental("total_assets")
    gp = ctx.fundamental("ttm_gross_profit", "flow")
    with np.errstate(all="ignore"):
        masked: np.ndarray = np.where(assets > 0, gp / assets, np.nan)
        return masked


@descriptor(
    "return_on_equity", ("statements.net_income_common", "statements.total_equity_parent"), 0
)
def return_on_equity(ctx: Context) -> np.ndarray:
    avg = ctx.fundamental("equity_avg")
    ni = ctx.fundamental("ttm_net_income", "flow")
    with np.errstate(all="ignore"):
        masked: np.ndarray = np.where(avg > 0, ni / avg, np.nan)
        return masked


@descriptor("asset_growth", ("statements.total_assets",), 0)
def asset_growth(ctx: Context) -> np.ndarray:
    return ctx.fundamental("asset_growth")


@descriptor("share_issuance", ("statements.shares_outstanding",), 0)
def share_issuance(ctx: Context) -> np.ndarray:
    return ctx.fundamental("share_issuance")


#: Descriptors the exposure pipeline derives from another style's exposure (ADR 0005,
#: amendment 2026-12-03): Nonlinear Size is the cube of the standardized Size exposure.
DERIVED = {"size_cubed": "size"}
#: The definition version of each derived descriptor, as :class:`Descriptor` holds one
#: for a registered descriptor. Changing how one is derived changes it.
DERIVED_DEFINITION_VERSION = {"size_cubed": "1"}


def definition_version(code: str) -> str:
    """The definition version of a registered or derived descriptor.

    A descriptor not registered (its research module not loaded) has no known version,
    and is refused rather than given one: the version is part of the model's hash.
    """
    if code in REGISTRY:
        return REGISTRY[code].definition_version
    if code in DERIVED_DEFINITION_VERSION:
        return DERIVED_DEFINITION_VERSION[code]
    raise KeyError(f"descriptor {code} is not registered: load the module that defines it")
