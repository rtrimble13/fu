"""Dense date x security panels built from the bulk reads, and the rolling helpers.

A :class:`PriceFrame` holds one chunk's sessions (rows) by securities (columns), with
the lookback the descriptors need. Rows are fafnir's NYSE sessions as the rates read
lists them; a security with no bar on a session has NaN there, never a carried value,
except where a rule below carries a value explicitly and says so.

Nothing here looks forward: every rolling quantity for row ``t`` uses rows ``<= t``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from fu.errors import InputError

FloatArray = np.ndarray


@dataclass
class PriceFrame:
    """One chunk of prices, returns, volume and market cap, by session and security."""

    sessions: np.ndarray  # datetime64[D], ascending
    ids: np.ndarray  # int64, ascending
    close_raw: FloatArray
    total_return: FloatArray  # from the previous bar; NaN on a session with no bar
    sessions_spanned: FloatArray  # sessions the return covers; NaN where no return
    volume: FloatArray  # NaN where no bar
    shares: FloatArray  # shares outstanding in the day's terms; NaN where no bar
    market_cap: FloatArray  # NaN where no bar or no count in force
    currency_usd: np.ndarray  # bool: the bar trades in USD
    has_bar: np.ndarray  # bool
    rf: FloatArray  # risk-free simple return per session (NaN where none published)
    rf_carried: np.ndarray  # bool per session
    imputed_return: np.ndarray = field(default_factory=lambda: np.zeros((0, 0), bool))

    @property
    def shape(self) -> tuple[int, int]:
        return (len(self.sessions), len(self.ids))

    def row(self, day: np.datetime64) -> int:
        i = int(np.searchsorted(self.sessions, day))
        if i >= len(self.sessions) or self.sessions[i] != day:
            raise InputError(f"{day} is not a session of this frame")
        return i


def _to_days(column: pa.ChunkedArray | pa.Array) -> np.ndarray:
    return np.asarray(column.to_numpy(zero_copy_only=False), dtype="datetime64[D]")


def build_price_frame(prices: pa.Table, rates: pa.Table) -> PriceFrame:
    """Pivot the prices read onto the rates read's sessions.

    A bar on a date that is not a session is refused: the warehouse's calendar and its
    bars disagree, and guessing which is right would hide a data error.
    """
    sessions = np.unique(_to_days(rates["date"]))
    if len(sessions) == 0:
        raise InputError("the rates read returned no sessions; the risk-free rate is required")
    rf_by_day = dict(
        zip(
            _to_days(rates["date"]).tolist(),
            rates["rf_return"].to_numpy(zero_copy_only=False),
            strict=True,
        )
    )
    carried_by_day = dict(
        zip(
            _to_days(rates["date"]).tolist(),
            rates["rate_carried"].to_numpy(zero_copy_only=False),
            strict=True,
        )
    )
    rf = np.array([rf_by_day[d] for d in sessions.tolist()], dtype=float)
    rf_carried = np.array([bool(carried_by_day[d]) for d in sessions.tolist()])

    sid = prices["security_id"].to_numpy(zero_copy_only=False).astype(np.int64)
    day = _to_days(prices["trade_date"])
    ids = np.unique(sid)
    rows = np.searchsorted(sessions, day)
    outside = (rows >= len(sessions)) | (sessions[np.minimum(rows, len(sessions) - 1)] != day)
    if outside.any():
        bad = sorted({str(d) for d in day[outside]})[:5]
        raise InputError(f"price bars on dates that are not sessions: {', '.join(bad)}")
    cols = np.searchsorted(ids, sid)
    shape = (len(sessions), len(ids))

    def place(name: str) -> FloatArray:
        out = np.full(shape, np.nan)
        values = prices[name].to_numpy(zero_copy_only=False)
        out[rows, cols] = np.asarray(
            [np.nan if v is None else v for v in values] if values.dtype == object else values,
            dtype=float,
        )
        return out

    has_bar = np.zeros(shape, bool)
    has_bar[rows, cols] = True
    currency = np.zeros(shape, bool)
    usd = pc.fill_null(pc.equal(prices["currency"], "USD"), False)
    currency[rows, cols] = np.asarray(usd.to_numpy(zero_copy_only=False), dtype=bool)
    return PriceFrame(
        sessions=sessions,
        ids=ids,
        close_raw=place("close_raw"),
        total_return=place("total_return"),
        sessions_spanned=place("sessions_spanned"),
        volume=place("volume"),
        shares=place("shares_outstanding"),
        market_cap=place("market_cap"),
        currency_usd=currency,
        has_bar=has_bar,
        rf=rf,
        rf_carried=rf_carried,
        imputed_return=np.zeros(shape, bool),
    )


def carry_forward(values: FloatArray, limit: int) -> FloatArray:
    """Each column's last non-NaN value, carried down at most ``limit`` rows."""
    out = values.copy()
    t, n = values.shape
    last = np.full(n, np.nan)
    age = np.full(n, limit + 1)
    for i in range(t):
        seen = ~np.isnan(values[i])
        last = np.where(seen, values[i], last)
        age = np.where(seen, 0, age + 1)
        out[i] = np.where(age <= limit, last, np.nan)
    return out


def rolling_sum(values: FloatArray, window: int) -> tuple[FloatArray, FloatArray]:
    """Sum and count of non-NaN values over the last ``window`` rows, inclusive.

    Row ``t`` covers rows ``t-window+1 .. t``. Rows before a full window cover what
    there is, and the count says how much that was.
    """
    present = ~np.isnan(values)
    filled = np.where(present, values, 0.0)
    csum = np.cumsum(filled, axis=0)
    ccount = np.cumsum(present, axis=0, dtype=np.int64)
    total = csum.copy()
    count = ccount.astype(float)
    total[window:] -= csum[:-window]
    count[window:] -= ccount[:-window]
    return total, count


def ew_weights(length: int, half_life: float) -> np.ndarray:
    """Weights for the last ``length`` rows, oldest first, newest 1, halving every ``half_life``."""
    age = np.arange(length - 1, -1, -1, dtype=float)
    return np.asarray(0.5 ** (age / half_life))


def session_month_ends(sessions: np.ndarray, complete_through: np.datetime64) -> np.ndarray:
    """Row indices of the last session of each calendar month.

    A month's last row is its last session only if the calendar is known through the
    month's last day (``complete_through``); a month still in progress has none.
    """
    months = sessions.astype("datetime64[M]")
    last = [int(i) for i in np.flatnonzero(months[1:] != months[:-1])]
    final_month_end = (months[-1] + np.timedelta64(1, "M")).astype(
        "datetime64[D]"
    ) - np.timedelta64(1, "D")
    if complete_through >= final_month_end:
        last.append(len(sessions) - 1)
    return np.asarray(last, dtype=np.int64)
