"""The memory changes of fu#45 change no value (test strategy, section 2).

Each one narrows or drops something a run held without reading it: the fundamentals
of a chunk's lookback rows, the columns of securities coverage can never hold, the
statement versions of securities outside the chunk. What could go wrong silently is
that something did read them after all; these tests change or drop exactly that and
require the same numbers. The golden tests (``tests/test_golden.py``) hold the outputs
themselves.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pytest

from fu import memory
from fu.data import V1_ITEMS, FixtureSource, chunk_source
from fu.exposures import LOOKBACK_DAYS, chunk_inputs
from fu.frames import build_price_frame
from fu.fundamentals import FIELDS, fundamental_panel
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1
from fu.universe import EstuState, align_universe, coverable_ids
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_rows

SIC = GOLDEN / "siccodes_synthetic.txt"
IND = GOLDEN / "industry_map_synthetic.csv"
#: The golden fixture's secondary share class and its ETF.
SECONDARY, ETF = 1011, 1012


def _panel_inputs() -> tuple[pa.Table, pa.Table, np.ndarray, np.ndarray]:
    source = FixtureSource(GOLDEN)
    start, end = OUTPUT_START - timedelta(days=LOOKBACK_DAYS), OUTPUT_END
    frame = build_price_frame(source.prices(start, end).table, source.rates(start, end).table)
    statements = source.statements(V1_ITEMS, start, end)
    return statements.table, statements.extras["splits"], frame.sessions, frame.ids


def test_fundamentals_held_from_a_row_are_those_rows_of_the_whole_panel() -> None:
    table, splits, sessions, ids = _panel_inputs()
    whole = fundamental_panel(table, splits, sessions, ids)
    first = int(np.searchsorted(sessions, np.datetime64(OUTPUT_START, "D")))
    part = fundamental_panel(table, splits, sessions, ids, first)
    assert part.first_row == first and whole.first_row == 0
    assert part.fields["ttm_revenue"].shape == (len(sessions) - first, len(ids))
    rows = np.arange(first, len(sessions))
    for f in FIELDS:
        np.testing.assert_array_equal(part.fields[f][part.at(rows)], whole.fields[f][rows])
        np.testing.assert_array_equal(part.ages[f][part.at(rows)], whole.ages[f][rows])
    for name in ("knowledge_date", "estimated", "usd"):
        np.testing.assert_array_equal(
            getattr(part, name)[part.at(rows)], getattr(whole, name)[rows]
        )
    np.testing.assert_array_equal(part.has_statement, whole.has_statement)  # every row
    assert np.isfinite(part.fields["total_assets"]).any()


def test_a_row_before_the_held_rows_is_refused_not_answered() -> None:
    table, splits, sessions, ids = _panel_inputs()
    part = fundamental_panel(table, splits, sessions, ids, 100)
    assert part.at(100) == 0
    with pytest.raises(IndexError, match="before the first row"):
        part.at(99)
    with pytest.raises(IndexError, match="before the first row"):
        part.at(np.array([150, 99]))


def test_coverable_securities_are_the_static_part_of_coverage() -> None:
    universe = pa.table(
        {
            "security_id": pa.array([1, 2, 3, 4, 5, 6, 7], pa.int64()),
            "share_class_role": ["own", "secondary", "own", "own", None, "own", "none"],
            "is_etf_current": pa.array([False, False, True, None, False, False, False]),
            "is_fund_current": pa.array([False, False, False, None, False, True, False]),
        }
    )
    got = sorted(coverable_ids(universe).to_pylist())
    aligned = align_universe(
        universe.append_column("exchange_code_current", pa.array(["NYSE"] * 7, pa.string()))
        .append_column("vendor_category_current", pa.array(["x"] * 7, pa.string()))
        .append_column("trading_currency_current", pa.array(["USD"] * 7, pa.string()))
        .append_column("last_trade_date", pa.nulls(7, pa.date32()))
        .append_column("delisted_date", pa.nulls(7, pa.date32()))
        .append_column("delist_event_date", pa.nulls(7, pa.date32()))
        .append_column("delist_reason", pa.nulls(7, pa.string())),
        np.arange(1, 8),
    )
    base = aligned.present & aligned.own_class & ~aligned.fund  # coverage_mask's
    assert got == [1, 4] == (np.flatnonzero(base) + 1).tolist()


def test_a_chunk_builds_columns_for_coverable_securities_only() -> None:
    source = chunk_source(FixtureSource(GOLDEN), OUTPUT_END)
    inputs = chunk_inputs(
        source,
        US_EQUITY_V1,
        load_sic_map(SIC),
        load_industry_map(IND),
        date(2020, 5, 1),
        date(2020, 5, 31),
        EstuState(),
    )
    ids = inputs.frame.ids.tolist()
    assert SECONDARY not in ids and ETF not in ids
    assert len(ids) == 46  # the fixture's 48, less those two
    assert inputs.fundamentals.fields["ttm_revenue"].shape[1] == 46


def test_what_a_non_coverable_security_trades_at_changes_nothing() -> None:
    """The ETF's and the secondary class's bars and statements, wildly changed, leave
    every output where it was: no value reads their columns."""
    plain = golden_rows()
    source = FixtureSource(GOLDEN)
    prices = source.table("prices")
    other = pc.is_in(prices["security_id"], value_set=pa.array([SECONDARY, ETF], pa.int64()))
    for name in ("close_raw", "close_adj", "market_cap", "total_return"):
        i = prices.schema.get_field_index(name)
        changed = pc.if_else(other, pc.multiply(prices[name], 1000.0), prices[name])
        prices = prices.set_column(i, name, changed)
    source.replace("prices", prices)
    statements = source.table("statements")
    keep = pc.invert(
        pc.is_in(statements["security_id"], value_set=pa.array([SECONDARY, ETF], pa.int64()))
    )
    source.replace("statements", statements.filter(keep))
    pd.testing.assert_frame_equal(golden_rows(source), plain)


def test_memory_configuration_leaves_an_operators_choice_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ARROW_DEFAULT_MEMORY_POOL", "mimalloc")
    monkeypatch.setenv("MALLOC_MMAP_THRESHOLD_", "65536")
    assert memory.configure() == {}
    memory.release()  # a no-op where glibc is not the C library; never an error
