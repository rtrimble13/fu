"""Descriptors checked against independent arithmetic on the golden fixture's inputs."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from fu.data import V1_ITEMS
from fu.errors import InputError
from fu.frames import build_price_frame
from fu.fundamentals import fundamental_panel
from fu.industries import (
    IndustryMap,
    build_industry_map,
    industry_panel,
    load_industry_map,
    load_sic_map,
)
from fu.model import US_EQUITY_V1
from fu.universe import align_universe, delisting_return, impute_delisting_returns
from golden_support import GOLDEN, golden_rows, golden_source

DAY = pd.Timestamp("2020-04-15")
SEC = 1021


@pytest.fixture(scope="module")
def rows() -> pd.DataFrame:
    return golden_rows()


@pytest.fixture(scope="module")
def prices() -> pd.DataFrame:
    return pd.read_parquet(GOLDEN / "prices.parquet")


def _row(rows: pd.DataFrame, sid: int = SEC) -> pd.Series:
    return rows[(rows["security_id"] == sid) & (rows["date"] == DAY)].iloc[0]


def _history(prices: pd.DataFrame, sid: int = SEC) -> pd.DataFrame:
    p = prices[prices["security_id"] == sid].copy()
    p["trade_date"] = pd.to_datetime(p["trade_date"])
    return p.set_index("trade_date").loc[:DAY]


def test_log_cap(rows: pd.DataFrame, prices: pd.DataFrame) -> None:
    cap = _history(prices)["market_cap"].iloc[-1]
    assert _row(rows)["d_log_cap"] == pytest.approx(np.log(cap), rel=1e-12)


def test_momentum_skips_the_last_month(rows: pd.DataFrame, prices: pd.DataFrame) -> None:
    h = _history(prices)
    r = h["total_return"].to_numpy()
    # Every bar is one session here, so returns t-251 .. t-21 are positions -252 .. -22.
    window = r[-252:-21]
    expected = float(np.sum(np.log1p(window) - np.log1p(0.0001)))
    assert _row(rows)["d_momentum"] == pytest.approx(expected, rel=1e-12)


def test_short_term_reversal(rows: pd.DataFrame, prices: pd.DataFrame) -> None:
    r = _history(prices)["total_return"].to_numpy()[-21:]
    assert _row(rows)["d_short_term_reversal"] == pytest.approx(-np.sum(np.log1p(r)), rel=1e-12)


def test_one_month_turnover(rows: pd.DataFrame, prices: pd.DataFrame) -> None:
    h = _history(prices).iloc[-21:]
    expected = np.log(np.sum(h["volume"] / h["shares_outstanding"]))
    assert _row(rows)["d_stom"] == pytest.approx(expected, rel=1e-12)


def test_book_to_price_uses_the_equity_known_on_the_date(
    rows: pd.DataFrame, prices: pd.DataFrame
) -> None:
    st = pd.read_parquet(GOLDEN / "statements.parquet")
    eq = st[(st["security_id"] == SEC) & (st["item"] == "total_equity_parent")]
    eq = eq[pd.to_datetime(eq["known_from"]) <= DAY]
    latest = eq.sort_values(["fiscal_date", "known_from"]).iloc[-1]
    assert latest["fiscal_date"] == date(2019, 12, 31)  # Q1 2020 is not known until May
    cap = _history(prices)["market_cap"].iloc[-1]
    assert _row(rows)["d_book_to_price"] == pytest.approx(latest["value"] / cap, rel=1e-12)


def test_ttm_uses_a_restatement_only_once_it_is_known() -> None:
    src = golden_source()
    sessions = np.array(["2020-02-07", "2020-02-10"], dtype="datetime64[D]")
    ids = np.array([1001])
    st = src.statements(V1_ITEMS, date(2020, 2, 1), date(2020, 2, 10))
    fp = fundamental_panel(st.table, st.extras["splits"], sessions, ids)
    before, after = fp.fields["ttm_net_income"][:, 0]
    q3 = pd.read_parquet(GOLDEN / "statements.parquet")
    q3 = q3[
        (q3["security_id"] == 1001)
        & (q3["item"] == "net_income_common")
        & (q3["fiscal_date"] == date(2019, 9, 30))
        & (q3["period_type"] == "quarter")
    ]
    v1, v2 = q3.sort_values("version_no")["value"].tolist()
    assert before - after == pytest.approx(v1 - v2, rel=1e-9)


def test_share_issuance_is_measured_in_one_share_terms_across_a_split() -> None:
    src = golden_source()
    sessions = np.array(["2020-06-01"], dtype="datetime64[D]")
    st = src.statements(V1_ITEMS, date(2020, 6, 1), date(2020, 6, 1))
    fp = fundamental_panel(st.table, st.extras["splits"], sessions, np.array([1003]))
    # Raw counts double across the split; restated, issuance is the planted 0.5% a quarter.
    assert fp.fields["share_issuance"][0, 0] == pytest.approx(1.16 / 1.14 - 1, rel=1e-6)


def test_estimated_knowledge_dates_are_flagged(rows: pd.DataFrame) -> None:
    assert rows.loc[rows["security_id"] == 1005, "estimated_fundamentals"].any()
    assert not rows.loc[rows["security_id"] == 1002, "estimated_fundamentals"].any()


# ---------------------------------------------------------------------------
# Delisting returns
# ---------------------------------------------------------------------------
def test_delisting_returns_by_reason_and_venue() -> None:
    rule = US_EQUITY_V1.delisting
    assert delisting_return("bankruptcyliquidation", "NASDAQ", rule) == -0.55
    assert delisting_return("regulatorydelisting", "NYSE", rule) == -0.30
    assert delisting_return("acquisitionby", "NASDAQ", rule) == 0.0
    assert delisting_return("voluntarydelisting", "NYSE", rule) == -0.30
    assert delisting_return(None, "NYSE", rule) == -0.30


def test_delisting_return_lands_when_the_delisting_is_known() -> None:
    src = golden_source()
    lo, hi = date(2019, 6, 1), date(2020, 6, 16)
    frame = build_price_frame(src.prices(lo, hi).table, src.rates(lo, hi).table)
    impute_delisting_returns(
        frame, align_universe(src.universe(lo, hi).table, frame.ids), US_EQUITY_V1.delisting
    )
    j5, j6 = list(frame.ids).index(1006), list(frame.ids).index(1007)
    r5, r6 = (
        np.flatnonzero(frame.imputed_return[:, j5]),
        np.flatnonzero(frame.imputed_return[:, j6]),
    )
    assert str(frame.sessions[r5[0]]) == "2020-04-30"  # the session after its last trade
    assert frame.total_return[r5[0], j5] == -0.55
    # The merger's event was recorded two sessions after the last trade: it lands then,
    # covering the two sessions since.
    assert str(frame.sessions[r6[0]]) == "2020-05-12"
    assert frame.total_return[r6[0], j6] == 0.0
    assert frame.sessions_spanned[r6[0], j6] == 2


# ---------------------------------------------------------------------------
# Industries
# ---------------------------------------------------------------------------
def test_sic_map_parses_and_refuses_overlaps(tmp_path: pytest.TempPathFactory) -> None:
    sic = load_sic_map(GOLDEN / "siccodes_synthetic.txt")
    assert sic.industry_of(1500) == 1 and sic.industry_of(9999) == 0
    bad = tmp_path / "bad.txt"  # type: ignore[operator]
    bad.write_text(" 1 A x\n          1000-2000\n 2 B y\n          1999-2999\n")
    with pytest.raises(InputError, match="overlap"):
        load_sic_map(bad)


def test_industry_as_of_ignores_when_an_interval_ends() -> None:
    src = golden_source()
    sessions = np.array(["2020-04-21", "2020-04-22"], dtype="datetime64[D]")
    panel = industry_panel(
        src.classification().table,
        load_sic_map(GOLDEN / "siccodes_synthetic.txt"),
        load_industry_map(GOLDEN / "industry_map_synthetic.csv"),
        sessions,
        np.array([1017, 1014]),
    )
    names = panel.industries
    assert names[panel.code[1, 0]] == "Alpha"
    assert panel.code[0, 1] == -1  # security 13 has no SIC history


def test_build_industry_map_merges_thin_industries_into_named_neighbours() -> None:
    counts = {
        1: np.array([40, 42, 45]),
        2: np.array([5, 6, 4]),  # thin
        3: np.array([30, 25, 35]),
        0: np.array([1, 2, 1]),  # thin
    }
    imap = build_industry_map(
        counts, {2: (3,), 0: (1,)}, {1: "Alpha", 2: "Beta", 3: "Gamma"}, min_names=20
    )
    assert imap.model_industry == {1: "Alpha", 0: "Alpha", 2: "Gamma", 3: "Gamma"}
    assert imap.merges == ((0, 1), (2, 3))
    with pytest.raises(InputError, match="named neighbours"):
        build_industry_map(counts, {0: (1,)}, {}, min_names=20)


def test_a_map_without_the_unmapped_bucket_is_refused(tmp_path: pytest.TempPathFactory) -> None:
    path = tmp_path / "map.csv"  # type: ignore[operator]
    path.write_text("ff_code,model_industry\n1,Alpha\n")
    with pytest.raises(InputError, match="unmapped"):
        load_industry_map(path)
    assert isinstance(load_industry_map(GOLDEN / "industry_map_synthetic.csv"), IndustryMap)


def test_fixture_contract_refuses_a_wrong_type() -> None:
    import pyarrow as pa

    src = golden_source()
    table = src.table("rates")
    bad = table.set_column(1, "rf_return", pa.array([str(v) for v in table["rf_return"]]))
    with pytest.raises(InputError, match="rf_return"):
        src.replace("rates", bad)
