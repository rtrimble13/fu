"""Reading statements, the universe and filings ahead and slicing them (fu.data.ReadAhead).

What can silently go wrong: a chunk served from a read that reaches past it sees a
statement version, a filing or a security it would not have read. A version known
after the chunk's end would be look-ahead; a version whose knowledge interval closed
before the chunk's start would replace the one in force; a filing dated after the
chunk would change a filer status early.

The source here answers the three reads by fafnir's rules (``panel_statements``,
``panel_filings`` and ``panel_universe``, migration 0053 and ADR 0030), over versions
whose knowledge intervals start and end on the edges of the engine's chunks, and every
chunk of a three-year run is compared with the plain read.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from fu.data import CONTRACT, READ_AHEAD_DAYS, CarriedPrices, Read, ReadAhead, chunk_source
from fu.exposures import LOOKBACK_DAYS, _months, chunk_inputs
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1
from fu.universe import EstuState, align_universe
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_source


def _chunks(start: date, end: date) -> list[tuple[date, date]]:
    """The ranges the engine asks for: each month with its lookback."""
    return [(lo - timedelta(days=LOOKBACK_DAYS), hi) for lo, hi in _months(start, end)]


RUN = (date(2015, 1, 1), date(2017, 12, 31))
CHUNKS = _chunks(*RUN)
#: Every date a chunk starts or ends on, and the days either side: the edges of a
#: knowledge interval that a slice could get wrong.
EDGES = sorted({d + timedelta(days=k) for c in CHUNKS for d in c for k in (-1, 0, 1)})

#: Per security, the spans it has bars over.
BARS: dict[int, list[tuple[date, date]]] = {
    1: [(date(2012, 1, 2), date(2018, 12, 31))],
    2: [(date(2016, 3, 15), date(2018, 12, 31))],  # lists mid-run
    3: [(date(2012, 1, 2), date(2014, 6, 30)), (date(2016, 9, 1), date(2018, 12, 31))],  # gap
    4: [(date(2012, 1, 2), date(2015, 8, 31))],  # delists
    5: [(date(2017, 11, 20), date(2018, 12, 31))],  # lists near the run's end
}


def _trades(sid: int, start: date, end: date) -> bool:
    return any(lo <= end and start <= hi for lo, hi in BARS[sid])


def _versions() -> list[dict[str, Any]]:
    """Versions of two items for every security, with knowledge intervals that open and
    close on the chunks' edges, and open ones (``known_to`` null)."""
    rows: list[dict[str, Any]] = []
    for sid in BARS:
        for k, opened in enumerate(EDGES[sid::7]):
            closed = None if k % 3 == 2 else opened + timedelta(days=[1, 30, 0, 61][k % 4])
            if closed is not None and closed <= opened:
                closed = opened + timedelta(days=1)
            for item, stmt, cls in (
                ("revenue", "income", "flow"),
                ("total_assets", "balance_sheet", "stock"),
            ):
                rows.append(
                    {
                        "security_id": sid,
                        "statement": stmt,
                        "item": item,
                        "item_class": cls,
                        "period_type": "quarter" if k % 2 else "annual",
                        "fiscal_date": opened - timedelta(days=45),
                        "value": float(sid * 1000 + k) if k % 5 else None,
                        "version_no": 1 + k % 3,
                        "known_from": opened,
                        "known_to": closed,
                        "knowledge_source": "estimated" if k % 4 == 1 else "filed",
                        "reported_currency": "EUR" if sid == 3 else "USD",
                    }
                )
    rows.sort(
        key=lambda r: (
            r["security_id"],
            r["statement"],
            r["item"],
            r["period_type"],
            r["fiscal_date"],
            r["known_from"],
        )
    )
    return rows


VERSIONS = pa.Table.from_pylist(_versions(), schema=pa.schema(CONTRACT["statements"].items()))
SPLITS = pa.table(
    {
        "security_id": pa.array([1, 3, 3, 5], pa.int64()),
        "ex_date": pa.array(
            [date(2014, 5, 1), date(2013, 2, 1), date(2017, 6, 1), date(2018, 3, 1)], pa.date32()
        ),
        "split_ratio": [2.0, 3.0, 0.5, 4.0],
    }
)
FILINGS = pa.table(
    {
        "security_id": pa.array([s for s in BARS for _ in EDGES[s::11]], pa.int64()),
        "cik": [f"{s:010d}" for s in BARS for _ in EDGES[s::11]],
        "filing_date": pa.array([d for s in BARS for d in EDGES[s::11]], pa.date32()),
        "form_type": [
            ("10-K", "20-F", "10-Q")[i % 3] for s in BARS for i in range(len(EDGES[s::11]))
        ],
    }
)


class FafnirReads:
    """The three reads as fafnir answers them, counting what it is asked."""

    prior_days = None

    def __init__(self) -> None:
        self.asked: list[tuple[str, Any, Any]] = []
        #: Per statements read, in order: the securities it named (None: every one).
        self.statement_ids: list[frozenset[int] | None] = []

    def _lineage(self, name: str, start: date | None, end: date | None) -> dict[str, Any]:
        args = (
            {}
            if start is None or end is None
            else {
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            }
        )
        return {"read": f"panel_{name}", "sources": [], "args": args}

    def statements(
        self,
        items: tuple[str, ...],
        start: date,
        end: date,
        security_ids: Sequence[int] | None = None,
    ) -> Read:
        self.asked.append(("statements", start, end))
        self.statement_ids.append(None if security_ids is None else frozenset(security_ids))
        rows = [
            r
            for r in VERSIONS.to_pylist()
            if r["item"] in items
            and r["known_from"] <= end
            and (r["known_to"] is None or r["known_to"] > start)
            and (security_ids is None or r["security_id"] in set(security_ids))
        ]
        table = pa.Table.from_pylist(rows, schema=VERSIONS.schema)
        returned = set(table["security_id"].to_pylist())
        splits = SPLITS.filter(pa.array([s in returned for s in SPLITS["security_id"].to_pylist()]))
        return Read(table, self._lineage("statements", start, end), {"splits": splits})

    def universe(self, start: date, end: date) -> Read:
        self.asked.append(("universe", start, end))
        rows = [
            {"security_id": s, "share_class_role": "own", "first_trade_date": BARS[s][0][0]}
            for s in sorted(BARS)
            if _trades(s, start, end)
        ]
        return Read(pa.Table.from_pylist(rows), self._lineage("universe", start, end))

    def filings(self, start: date, end: date) -> Read:
        self.asked.append(("filings", start, end))
        keep = [
            _trades(s, start, end) and d <= end
            for s, d in zip(
                FILINGS["security_id"].to_pylist(), FILINGS["filing_date"].to_pylist(), strict=True
            )
        ]
        return Read(FILINGS.filter(pa.array(keep)), self._lineage("filings", start, end))

    def classification(self) -> Read:
        self.asked.append(("classification", None, None))
        return Read(
            pa.table({"security_id": pa.array([1], pa.int64())}), self._lineage("c", None, None)
        )

    def prices(self, start: date, end: date, security_ids: Sequence[int] | None = None) -> Read:
        raise AssertionError("not asked here")

    def rates(self, start: date, end: date) -> Read:
        raise AssertionError("not asked here")


def _traded(start: date, end: date) -> set[int]:
    return {s for s in BARS if _trades(s, start, end)}


def _decoded(table: pa.Table) -> pa.Table:
    """``table`` with its dictionary-encoded columns as text: the statements answers
    keep the text columns encoded, as held (fu#45); decoded, fafnir's own."""
    for i, f in enumerate(table.schema):
        if pa.types.is_dictionary(f.type):
            assert pa.types.is_int8(f.type.index_type), f.name  # a handful of values each
            table = table.set_column(i, f.name, table[f.name].cast(f.type.value_type))
    return table


def test_every_chunk_gets_the_statements_its_own_read_would() -> None:
    plain, ahead = FafnirReads(), ReadAhead(FafnirReads(), until=RUN[1])
    items = ("revenue", "total_assets")
    closed_in_lookback = 0
    for lo, hi in CHUNKS:
        want, got = plain.statements(items, lo, hi), ahead.statements(items, lo, hi)
        assert got.table.to_pylist() == want.table.to_pylist(), f"chunk {lo}..{hi}"
        assert _decoded(got.table).schema == want.table.schema
        assert pa.types.is_dictionary(got.table.schema.field("item").type)
        assert got.extras["splits"].to_pylist() == want.extras["splits"].to_pylist()
        held = ahead._held["statements"].table
        closed_in_lookback += sum(
            1 for t in held["known_to"].to_pylist() if t is not None and t <= lo
        )
    # The fixture is about edges: the held reads hold versions a chunk must not see.
    assert closed_in_lookback > 0
    assert any(r["known_from"] > CHUNKS[0][1] for r in ahead._held["statements"].table.to_pylist())


def test_a_request_for_some_securities_gets_fafnirs_answer_for_them() -> None:
    """The engine asks for its chunk's securities only (fu#45): the slice of the held
    read of every security is fafnir's own answer to the request naming them."""
    plain, ahead = FafnirReads(), ReadAhead(FafnirReads(), until=RUN[1])
    items = ("revenue", "total_assets")
    for k, (lo, hi) in enumerate(CHUNKS):
        ids = sorted(_traded(lo, hi))[k % 2 :: 2] or [99]  # a security with no versions
        want, got = plain.statements(items, lo, hi, ids), ahead.statements(items, lo, hi, ids)
        assert got.table.to_pylist() == want.table.to_pylist(), f"chunk {lo}..{hi}"
        assert _decoded(got.table).schema == want.table.schema
        assert got.extras["splits"].to_pylist() == want.extras["splits"].to_pylist()
        assert set(got.table["security_id"].to_pylist()) <= set(ids)
    # A held read reads each security once: a later request adds only those not held.
    _assert_each_security_read_once_a_range(ahead.inner)


def _assert_each_security_read_once_a_range(inner: FafnirReads) -> None:
    seen: dict[tuple[Any, Any], set[int]] = {}
    for (name, lo, hi), ids in zip(
        [a for a in inner.asked if a[0] == "statements"], inner.statement_ids, strict=True
    ):
        assert name == "statements" and ids is not None
        held = seen.setdefault((lo, hi), set())
        assert not held & ids, f"read again over {lo}..{hi}: {sorted(held & ids)}"
        held |= ids


def test_the_held_read_holds_only_the_securities_asked_for() -> None:
    """The engine's pattern: each chunk asks for the securities it trades. The held read
    is of those alone (fu#45: every security's versions passed the 2 GB cap), a later
    chunk's new listings are added by a read of their own, and every answer is still
    fafnir's."""
    plain, ahead = FafnirReads(), ReadAhead(FafnirReads(), until=RUN[1])
    items = ("revenue", "total_assets")
    for lo, hi in CHUNKS:
        ids = sorted(_traded(lo, hi))
        want, got = plain.statements(items, lo, hi, ids), ahead.statements(items, lo, hi, ids)
        assert got.table.to_pylist() == want.table.to_pylist(), f"chunk {lo}..{hi}"
        assert _decoded(got.table).schema == want.table.schema
        assert got.extras["splits"].to_pylist() == want.extras["splits"].to_pylist()
        held = ahead._held["statements"]
        assert held.ids is not None and set(held.table["security_id"].to_pylist()) <= held.ids
        assert held.ids <= {s for s in BARS if _trades(s, held.start, held.end)}
    _assert_each_security_read_once_a_range(ahead.inner)
    # Securities 2 and 5 list mid-run: added to a held read, not read with it.
    assert any(len(ids or ()) < len(BARS) for ids in ahead.inner.statement_ids[1:])


def test_a_request_for_every_security_after_some_reads_them_all() -> None:
    inner = FafnirReads()
    ahead = ReadAhead(inner, until=RUN[1])
    lo, hi = CHUNKS[0]
    ahead.statements(("revenue",), lo, hi, [1])
    got = ahead.statements(("revenue",), lo, hi)
    assert got.table.to_pylist() == FafnirReads().statements(("revenue",), lo, hi).table.to_pylist()
    assert inner.statement_ids == [frozenset({1}), None]
    ahead.statements(("revenue",), lo, hi, [3])  # served from the read of every security
    assert len(inner.statement_ids) == 2


def test_the_lineage_names_every_read_an_answer_was_made_from() -> None:
    inner = FafnirReads()
    ahead = ReadAhead(inner, until=RUN[1])
    lo, hi = CHUNKS[0]
    first = ahead.statements(("revenue",), lo, hi, [1])
    second = ahead.statements(("revenue",), lo, hi, [1, 3])
    assert first.more_lineage == []
    assert second.lineage == first.lineage and len(second.more_lineage) == 1
    assert inner.statement_ids == [frozenset({1}), frozenset({3})]


def test_a_version_known_after_the_chunk_is_never_served() -> None:
    ahead = ReadAhead(FafnirReads(), until=RUN[1])
    for lo, hi in CHUNKS:
        known = ahead.statements(("revenue",), lo, hi).table["known_from"].to_pylist()
        assert max(known) <= hi


def test_filings_and_the_universe_agree_on_every_security_with_a_bar() -> None:
    plain, ahead = FafnirReads(), ReadAhead(FafnirReads(), until=RUN[1])
    extra = 0
    for lo, hi in CHUNKS:
        traded = _traded(lo, hi)
        want_f = plain.filings(lo, hi).table.to_pylist()
        got_f = [r for r in ahead.filings(lo, hi).table.to_pylist() if r["security_id"] in traded]
        assert got_f == want_f
        assert max(ahead.filings(lo, hi).table["filing_date"].to_pylist()) <= hi
        want_u = plain.universe(lo, hi).table.to_pylist()
        got_all = ahead.universe(lo, hi).table.to_pylist()
        assert [r for r in got_all if r["security_id"] in traded] == want_u
        extra += len(got_all) - len(want_u)
    assert extra > 0, "the fixture must list securities that trade only after a chunk"


def test_each_read_is_made_about_once_a_year_and_never_past_the_run() -> None:
    inner = FafnirReads()
    ahead = ReadAhead(inner, until=RUN[1])
    for lo, hi in CHUNKS:
        ahead.statements(("revenue",), lo, hi)
        ahead.universe(lo, hi)
        ahead.filings(lo, hi)
        ahead.classification()
    for name in ("statements", "universe", "filings"):
        made = [(s, e) for n, s, e in inner.asked if n == name]
        assert len(made) == 3  # 36 chunks, a year a read
        assert made[0] == (CHUNKS[0][0], CHUNKS[0][1] + timedelta(days=READ_AHEAD_DAYS))
        assert made[-1][1] == RUN[1]
    assert [n for n, *_ in inner.asked].count("classification") == 1
    plain = FafnirReads()
    for lo, hi in CHUNKS:
        plain.statements(("revenue",), lo, hi)
    assert len([a for a in plain.asked if a[0] == "statements"]) == len(CHUNKS)


def test_a_request_the_held_read_does_not_cover_is_read_again() -> None:
    inner = FafnirReads()
    ahead = ReadAhead(inner, until=date(2018, 12, 31), ahead_days=90)
    ahead.statements(("revenue",), date(2016, 1, 1), date(2016, 1, 31))
    ahead.statements(("revenue",), date(2015, 12, 1), date(2016, 1, 31))  # starts earlier
    ahead.statements(("revenue",), date(2016, 1, 1), date(2016, 6, 30))  # ends later
    ahead.statements(("total_assets",), date(2016, 1, 1), date(2016, 1, 31))  # other items
    assert inner.asked == [
        ("statements", date(2016, 1, 1), date(2016, 4, 30)),
        ("statements", date(2015, 12, 1), date(2016, 4, 30)),
        ("statements", date(2016, 1, 1), date(2016, 9, 28)),
        ("statements", date(2016, 1, 1), date(2016, 4, 30)),
    ]


def test_the_lineage_is_the_read_made_as_the_source_returned_it() -> None:
    inner = FafnirReads()
    ahead = ReadAhead(inner, until=RUN[1])
    blocks = [ahead.statements(("revenue",), lo, hi).lineage for lo, hi in CHUNKS]
    made = [
        {"start_date": s.isoformat(), "end_date": e.isoformat()}
        for n, s, e in inner.asked
        if n == "statements"
    ]
    assert [b["args"] for b in blocks if b["args"] not in made] == []
    assert sorted({tuple(b["args"].items()) for b in blocks}) == sorted(
        tuple(m.items()) for m in made
    )


def test_prices_and_rates_pass_through() -> None:
    source = golden_source()
    ahead = ReadAhead(source, until=OUTPUT_END)
    assert ahead.prior_days is None
    lo, hi = _chunks(OUTPUT_START, OUTPUT_END)[0]
    assert ahead.prices(lo, hi).table.equals(source.prices(lo, hi).table)
    assert ahead.rates(lo, hi).table.equals(source.rates(lo, hi).table)
    assert ahead.reads == []


@pytest.mark.parametrize("until", [OUTPUT_END, OUTPUT_END + timedelta(days=400)])
def test_the_engine_inputs_of_every_golden_chunk_are_unchanged(until: date) -> None:
    """The chunk inputs the ESTU and the exposures are decided from, read plainly and
    through :func:`chunk_source`, on the golden fixture (whose filings, statements and
    universe run past its window)."""
    sic_map = load_sic_map(GOLDEN / "siccodes_synthetic.txt")
    industry_map = load_industry_map(GOLDEN / "industry_map_synthetic.csv")
    config = US_EQUITY_V1
    state = EstuState()
    plain, carried = golden_source(), chunk_source(golden_source(), until)
    assert isinstance(carried, CarriedPrices) and isinstance(carried.inner, ReadAhead)
    for start, end in _months(OUTPUT_START, OUTPUT_END):
        a = chunk_inputs(plain, config, sic_map, industry_map, start, end, state)
        b = chunk_inputs(carried, config, sic_map, industry_map, start, end, state)
        assert (a.frame.ids == b.frame.ids).all()
        for name in ("cap", "coverage", "filer"):
            pd.testing.assert_frame_equal(
                pd.DataFrame(getattr(a, name)), pd.DataFrame(getattr(b, name))
            )
        for part in ("fields", "ages"):
            for f, values in getattr(a.fundamentals, part).items():
                np.testing.assert_array_equal(values, getattr(b.fundamentals, part)[f])
        for part in ("knowledge_date", "has_statement", "estimated", "usd"):
            np.testing.assert_array_equal(
                getattr(a.fundamentals, part), getattr(b.fundamentals, part)
            )
        for field in vars(a.universe):
            assert pd.Series(getattr(a.universe, field)).equals(
                pd.Series(getattr(b.universe, field))
            ), field
    reads = carried.inner.reads
    assert [n for n, *_ in reads].count("statements") == 1
    assert [n for n, *_ in reads].count("classification") == 1


def test_align_universe_ignores_a_security_outside_the_frame() -> None:
    """What the universe answer's extra securities rely on."""
    table = pa.Table.from_pylist(
        [
            {
                "security_id": s,
                "share_class_role": "own",
                "is_etf_current": False,
                "is_fund_current": False,
                "exchange_code_current": "NYSE",
                "vendor_category_current": "x",
                "trading_currency_current": "USD",
                "last_trade_date": None,
                "delisted_date": None,
                "delist_event_date": None,
                "delist_reason": None,
            }
            for s in (1, 2, 9)
        ]
    )
    with_extra = align_universe(table, np.array([1, 2]))
    without = align_universe(table.slice(0, 2), np.array([1, 2]))
    for field in vars(with_extra):
        assert pd.Series(getattr(with_extra, field)).equals(pd.Series(getattr(without, field)))
