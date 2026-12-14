"""Carrying the price read from chunk to chunk (fu.data.CarriedPrices).

What can silently go wrong: a chunk served from held bars that differs from the read
it replaces. fafnir's ``panel_prices`` answers a security's first bar in a range from
the bar before the range only within 400 days, and every later bar from the bar
before it however far back, so the same bar can carry a return in one range and none
in another. A carried read that only sliced would hand the engine returns, previous
dates and spans a monthly read never gave, after a long gap or at a listing.

The source here computes fafnir's answer by that rule, from bars with gaps on both
sides of 400 days, a listing and a delisting, and every chunk of a three-year run is
compared with it row for row.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from fu.data import CARRIED_PRICE_COLUMNS, CarriedPrices, Read
from fu.exposures import LOOKBACK_DAYS, _months
from golden_support import OUTPUT_END, OUTPUT_START, golden_source

PRIOR_DAYS = 400


def _weekdays(start: date, end: date) -> list[date]:
    days, d = [], start
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


SESSIONS = _weekdays(date(2012, 1, 2), date(2020, 12, 31))
SESSION_NUMBER = {d: i for i, d in enumerate(SESSIONS)}


def _trading(*spans: tuple[date, date], every: int = 1) -> list[date]:
    out: list[date] = []
    for lo, hi in spans:
        out += [d for d in SESSIONS if lo <= d <= hi]
    return out[::every]


#: Per security, the sessions it has a bar on.
BARS: dict[int, list[date]] = {
    1: _trading((date(2013, 1, 2), date(2019, 12, 31))),  # every session
    2: _trading((date(2017, 3, 15), date(2019, 12, 31))),  # lists mid-run
    3: _trading((date(2013, 1, 2), date(2016, 1, 15)), (date(2017, 4, 3), date(2019, 12, 31))),
    4: _trading((date(2013, 1, 2), date(2015, 6, 30)), (date(2017, 6, 1), date(2019, 12, 31))),
    5: _trading((date(2013, 1, 2), date(2015, 2, 27)), (date(2017, 11, 24), date(2019, 12, 31))),
    6: _trading((date(2013, 1, 2), date(2016, 8, 31))),  # delists
    7: _trading((date(2013, 1, 2), date(2019, 12, 31)), every=63),  # a bar a quarter
    8: _trading((date(2013, 1, 2), date(2016, 3, 1)), (date(2017, 3, 16), date(2019, 12, 31))),
    9: _trading((date(2018, 6, 1), date(2018, 6, 1))),  # one bar ever
}


def _close(sid: int, day: date) -> float:
    return 10.0 * sid + (SESSION_NUMBER[day] % 37) * 0.25 + 1.0


class FafnirRule:
    """``panel_prices`` as ``mart.fn_total_return_panel`` computes it (fafnir 0053)."""

    prior_days = PRIOR_DAYS

    def __init__(self) -> None:
        self.rows_read = 0

    def prices(self, start: date, end: date, security_ids: Sequence[int] | None = None) -> Read:
        ids = sorted(BARS) if security_ids is None else sorted(set(security_ids))
        rows: list[dict[str, Any]] = []
        for sid in ids:
            days = BARS[sid]
            inside = [d for d in days if start <= d <= end]
            before = [d for d in days if start - timedelta(days=PRIOR_DAYS) <= d < start]
            prev = before[-1] if before else None
            for d in inside:
                rows.append(
                    {
                        "security_id": sid,
                        "trade_date": d,
                        "close_raw": _close(sid, d),
                        "close_adj": _close(sid, d) * 0.5,
                        "total_return": None
                        if prev is None
                        else _close(sid, d) / _close(sid, prev) - 1,
                        "prev_trade_date": prev,
                        "sessions_spanned": (
                            None if prev is None else SESSION_NUMBER[d] - SESSION_NUMBER[prev]
                        ),
                        "volume": 1000 + sid,
                        "shares_outstanding": 1e6 * sid,
                        "market_cap": _close(sid, d) * 1e6 * sid,
                        "currency": "USD",
                    }
                )
                prev = d
        # fafnir reads a calendar year a call: rows by year, then security and date.
        rows.sort(key=lambda r: (r["trade_date"].year, r["security_id"], r["trade_date"]))
        self.rows_read += len(rows)
        schema = pa.schema(
            [
                ("security_id", pa.int64()),
                ("trade_date", pa.date32()),
                ("close_raw", pa.float64()),
                ("close_adj", pa.float64()),
                ("total_return", pa.float64()),
                ("prev_trade_date", pa.date32()),
                ("sessions_spanned", pa.int32()),
                ("volume", pa.int64()),
                ("shares_outstanding", pa.float64()),
                ("market_cap", pa.float64()),
                ("currency", pa.string()),
            ]
        )
        table = pa.Table.from_pylist(rows, schema=schema)
        args = {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "security_ids": None if security_ids is None else ids,
        }
        return Read(table, {"read": "panel_prices", "sources": [], "args": args})


def _rows(table: pa.Table) -> list[dict[str, Any]]:
    keep = table.select(list(CARRIED_PRICE_COLUMNS)).to_pylist()
    return sorted(keep, key=lambda r: (r["security_id"], r["trade_date"]))


def _chunks(start: date, end: date) -> list[tuple[date, date]]:
    """The ranges the engine asks for: each month with its lookback."""
    return [(lo - timedelta(days=LOOKBACK_DAYS), hi) for lo, hi in _months(start, end)]


def test_every_chunk_is_the_read_it_replaces_row_for_row() -> None:
    plain, carried = FafnirRule(), CarriedPrices(FafnirRule())
    differing = 0
    for lo, hi in _chunks(date(2015, 1, 1), date(2019, 6, 30)):
        want = _rows(plain.prices(lo, hi).table)
        got = _rows(carried.prices(lo, hi).table)
        assert got == want, f"chunk {lo}..{hi}"
        # The case this is about: a held bar whose answer depends on the start.
        sliced = carried.inner.prices(date(2015, 1, 1) - timedelta(days=LOOKBACK_DAYS), hi)
        held = {
            (r["security_id"], r["trade_date"]): r
            for r in _rows(sliced.table)
            if r["trade_date"] >= lo
        }
        differing += sum(1 for r in want if held[(r["security_id"], r["trade_date"])] != r)
    assert differing > 0, "the fixture must hold bars that a plain slice would get wrong"


def test_it_reads_each_date_once_and_again_only_where_the_start_decides() -> None:
    inner = FafnirRule()
    carried = CarriedPrices(inner)
    chunks = _chunks(date(2015, 1, 1), date(2019, 6, 30))
    for lo, hi in chunks:
        carried.prices(lo, hi)
    whole = [(s, e) for s, e, ids in carried.reads if ids is None]
    assert whole[0] == chunks[0]
    for (_, prev_end), (start, _) in zip(whole, whole[1:], strict=False):
        assert start == prev_end + timedelta(days=1)  # only the dates not yet read
    again = {i for _, _, ids in carried.reads if ids for i in ids}
    # The listing (2, 9), the returns after gaps longer than 400 days (3, 4, 5) and
    # the security with a bar a quarter, never the securities that trade throughout.
    assert again <= {2, 3, 4, 5, 7, 9}
    assert {2, 3, 4, 5} <= again
    assert 1 not in again and 6 not in again and 8 not in again
    plain = FafnirRule()
    for lo, hi in chunks:
        plain.prices(lo, hi)
    assert inner.rows_read * 4 < plain.rows_read


def test_a_range_it_cannot_reach_is_read_whole() -> None:
    carried = CarriedPrices(FafnirRule())
    carried.prices(date(2016, 1, 1), date(2016, 6, 30))
    carried.prices(date(2017, 1, 1), date(2017, 6, 30))  # past the held dates
    carried.prices(date(2016, 3, 1), date(2017, 7, 31))  # before them
    assert [r[:2] for r in carried.reads if r[2] is None] == [
        (date(2016, 1, 1), date(2016, 6, 30)),
        (date(2017, 1, 1), date(2017, 6, 30)),
        (date(2016, 3, 1), date(2017, 7, 31)),
    ]
    want = _rows(FafnirRule().prices(date(2016, 3, 1), date(2017, 7, 31)).table)
    assert _rows(carried.prices(date(2016, 3, 1), date(2017, 7, 31)).table) == want


def test_the_lineage_is_each_read_made_as_the_source_returned_it() -> None:
    inner = FafnirRule()
    carried = CarriedPrices(inner)
    blocks: list[dict[str, Any]] = []
    for lo, hi in _chunks(date(2016, 12, 1), date(2017, 4, 30)):
        read = carried.prices(lo, hi)
        blocks += [read.lineage, *read.more_lineage]
    made = [
        {"start_date": s.isoformat(), "end_date": e.isoformat(), "security_ids": ids and list(ids)}
        for s, e, ids in carried.reads
    ]
    assert [b["args"] for b in blocks] == made  # every read once, in order, unchanged
    assert any(b["args"]["security_ids"] == [2] for b in blocks)  # the listing, read again


def test_a_fixture_source_is_sliced_unchanged() -> None:
    plain, carried = golden_source(), CarriedPrices(golden_source())
    assert carried.prior_days is None
    for lo, hi in _chunks(OUTPUT_START, OUTPUT_END):
        assert _rows(carried.prices(lo, hi).table) == _rows(plain.prices(lo, hi).table)
    assert all(ids is None for _, _, ids in carried.reads)


def test_a_request_by_security_passes_through() -> None:
    inner = FafnirRule()
    carried = CarriedPrices(inner)
    read = carried.prices(date(2016, 1, 1), date(2016, 3, 31), security_ids=[3])
    assert set(read.table["security_id"].to_pylist()) == {3}
    assert carried.reads == []  # nothing held


@pytest.mark.parametrize("sid", [3, 4, 5])
def test_the_bar_after_a_long_gap_matches_a_monthly_read(sid: int) -> None:
    """Spot check of the rule on the bar a gap ends at, in the chunk of its month and
    the chunks that hold it in their lookback."""
    resume = next(d for a, d in zip(BARS[sid], BARS[sid][1:], strict=False) if (d - a).days > 30)
    plain, carried = FafnirRule(), CarriedPrices(FafnirRule())
    for lo, hi in _chunks(date(2015, 1, 1), resume + timedelta(days=500)):
        want = [r for r in _rows(plain.prices(lo, hi).table) if r["security_id"] == sid]
        got = [r for r in _rows(carried.prices(lo, hi).table) if r["security_id"] == sid]
        assert got == want
        if lo <= resume <= hi:
            first = next(r for r in got if r["trade_date"] == resume)
            prev = first["prev_trade_date"]
            assert prev is None or np.isfinite(first["total_return"])
