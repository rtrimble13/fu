"""Turnover with NASDAQ's pre-2004 volume restated (us_equity_v1 version 2).

Gao and Ritter (2010, Appendix B): NASDAQ volume is divided by 2.0 before
2001-02-01, by 1.8 to the end of 2001, by 1.6 in 2002 and 2003, and by 1.0 from 2004.
"""

from __future__ import annotations

import numpy as np
import pytest

from fu import descriptors as desc
from fu.frames import PriceFrame
from fu.library import check_descriptor


def _frame(start: str, sessions: int, ids: int) -> PriceFrame:
    first = np.datetime64(start, "D")
    days = np.arange(first, first + np.timedelta64(sessions, "D"))
    rng = np.random.default_rng(7)
    shape = (sessions, ids)
    nan = np.full(shape, np.nan)
    return PriceFrame(
        sessions=days,
        ids=np.arange(1, ids + 1, dtype=np.int64),
        close_raw=np.full(shape, 10.0),
        total_return=nan,
        sessions_spanned=nan,
        volume=rng.uniform(1e5, 1e6, shape),
        shares=np.full(shape, 1e7),
        market_cap=np.full(shape, 1e8),
        currency_usd=np.ones(shape, bool),
        has_bar=np.ones(shape, bool),
        rf=np.zeros(sessions),
        rf_carried=np.zeros(sessions, bool),
    )


def _context(frame: PriceFrame, exchange: list[str | None] | None) -> desc.Context:
    return desc.Context(
        frame=frame,
        fundamentals=None,  # type: ignore[arg-type]  # turnover reads no statement
        coverage=np.ones(frame.shape, bool),
        cap=frame.market_cap,
        out_rows=np.arange(desc.YEAR, frame.shape[0]),
        max_statement_age_days=450,
        max_annual_age_days=550,
        exchange=None if exchange is None else np.asarray(exchange, dtype=object),
    )


@pytest.mark.parametrize(
    ("day", "divisor"),
    [
        ("1990-06-01", 2.0),
        ("2001-01-31", 2.0),
        ("2001-02-01", 1.8),
        ("2001-12-31", 1.8),
        ("2002-01-01", 1.6),
        ("2003-12-31", 1.6),
        ("2004-01-01", 1.0),
        ("2026-12-18", 1.0),
    ],
)
def test_the_divisor_follows_gao_and_ritter(day: str, divisor: float) -> None:
    got = desc.nasdaq_volume_divisor(np.array([np.datetime64(day, "D")]))
    assert got.tolist() == [divisor]


def test_nasdaq_turnover_is_restated_and_the_others_are_not() -> None:
    # 1999: every window lies before 2001-02-01, so NASDAQ's divisor is 2.0 throughout.
    frame = _frame("1998-01-01", desc.YEAR + 30, 4)
    ctx = _context(frame, ["NASDAQ", "NYSE", "AMEX", None])
    for raw, adjusted in (("stom", "stom_adj"), ("stoq", "stoq_adj"), ("stoa", "stoa_adj")):
        before = desc.REGISTRY[raw].compute(ctx)
        after = desc.REGISTRY[adjusted].compute(ctx)
        np.testing.assert_allclose(after[:, 0], before[:, 0] - np.log(2.0), rtol=0, atol=1e-12)
        np.testing.assert_array_equal(after[:, 1:], before[:, 1:])


def test_a_window_across_a_change_divides_each_bar_by_its_own_session() -> None:
    frame = _frame("2000-12-01", desc.YEAR + 40, 1)
    ctx = _context(frame, ["NASDAQ"])
    got = desc.REGISTRY["stom_adj"].compute(ctx)
    divisor = desc.nasdaq_volume_divisor(frame.sessions)
    daily = frame.volume[:, 0] / frame.shares[:, 0] / divisor
    for k, t in enumerate(ctx.out_rows):
        expected = np.log(daily[t - desc.MONTH + 1 : t + 1].sum())
        assert got[k, 0] == pytest.approx(expected, rel=1e-12)


def test_from_2004_the_adjusted_turnover_is_the_raw_one() -> None:
    frame = _frame("2004-01-01", desc.YEAR + 10, 2)
    ctx = _context(frame, ["NASDAQ", "NYSE"])
    np.testing.assert_array_equal(
        desc.REGISTRY["stoa_adj"].compute(ctx), desc.REGISTRY["stoa"].compute(ctx)
    )


def test_the_adjusted_descriptors_need_the_exchange() -> None:
    ctx = _context(_frame("1999-01-01", desc.YEAR + 2, 1), None)
    with pytest.raises(ValueError, match="exchange"):
        desc.REGISTRY["stom_adj"].compute(ctx)
    for code in ("stom_adj", "stoq_adj", "stoa_adj"):
        assert "universe.exchange_code_current" in check_descriptor(code).inputs


def test_the_engine_gives_the_adjusted_descriptors_each_column_s_exchange() -> None:
    """End to end on the golden fixture (24 NASDAQ, 24 NYSE names, 2019-20): the
    exposure engine passes the universe's exchange to the descriptors, and from 2004
    the adjusted turnover is the raw one, row for row."""
    from dataclasses import replace

    from fu.model import US_EQUITY_V1
    from golden_support import golden_rows

    adjusted = (("stom_adj", 0.35), ("stoq_adj", 0.35), ("stoa_adj", 0.30))
    config = replace(
        US_EQUITY_V1,
        version="nasdaq-test",
        styles=tuple(
            replace(s, descriptors=adjusted) if s.code == "liquidity" else s
            for s in US_EQUITY_V1.styles
        ),
    )
    v1 = golden_rows().set_index(["date", "security_id"]).sort_index()
    v2 = golden_rows(config=config).set_index(["date", "security_id"]).sort_index()
    assert v1.index.equals(v2.index)
    for raw in ("stom", "stoq", "stoa"):
        np.testing.assert_array_equal(v2[f"d_{raw}_adj"].to_numpy(), v1[f"d_{raw}"].to_numpy())
    for col in ("t_liquidity", "x_liquidity"):
        np.testing.assert_array_equal(v2[col].to_numpy(), v1[col].to_numpy())
