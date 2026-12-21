"""The dividend yield with a cap (us_equity_v1 version 3).

``dividend_to_price_capped`` is ``dividend_to_price`` (TTM dividends paid from the
cash-flow statement over market cap), missing where it is above 25%: a liquidating or
outsized special distribution, which the statement's dividends paid does not tell
apart from a regular one. The style imputes a missing value by its recorded rule.
"""

from __future__ import annotations

import numpy as np

from fu import descriptors as desc
from fu.frames import PriceFrame
from fu.fundamentals import FundamentalPanel
from fu.library import check_descriptor

CAP = 100.0


def _context(ttm_dividends: list[float], *, age: float = 100.0, usd: bool = True) -> desc.Context:
    """One output session; one column per value, every column capped at ``CAP``."""
    n = len(ttm_dividends)
    sessions = 3
    shape = (sessions, n)
    first = np.datetime64("1999-11-24", "D")
    frame = PriceFrame(
        sessions=np.arange(first, first + np.timedelta64(sessions, "D")),
        ids=np.arange(1, n + 1, dtype=np.int64),
        close_raw=np.full(shape, 10.0),
        total_return=np.full(shape, np.nan),
        sessions_spanned=np.full(shape, np.nan),
        volume=np.full(shape, 1e5),
        shares=np.full(shape, 10.0),
        market_cap=np.full(shape, CAP),
        currency_usd=np.ones(shape, bool),
        has_bar=np.ones(shape, bool),
        rf=np.zeros(sessions),
        rf_carried=np.zeros(sessions, bool),
    )
    values = np.tile(np.asarray(ttm_dividends, dtype=float), (sessions, 1))
    ages = np.where(np.isfinite(values), age, np.nan).astype(np.float32)
    panel = FundamentalPanel(
        fields={"ttm_dividends": values},
        ages={"ttm_dividends": ages},
        knowledge_date=np.full(shape, first),
        has_statement=np.ones(shape, bool),
        estimated=np.zeros(shape, bool),
        usd=np.full(shape, usd),
    )
    return desc.Context(
        frame=frame,
        fundamentals=panel,
        coverage=np.ones(shape, bool),
        cap=frame.market_cap,
        out_rows=np.array([sessions - 1]),
        max_statement_age_days=450,
        max_annual_age_days=550,
    )


def _both(ctx: desc.Context) -> tuple[np.ndarray, np.ndarray]:
    raw = desc.REGISTRY["dividend_to_price"].compute(ctx)[0]
    capped = desc.REGISTRY["dividend_to_price_capped"].compute(ctx)[0]
    return raw, capped


def test_above_the_cap_is_missing_and_at_or_below_it_is_the_yield() -> None:
    # MGI Properties on 1999-11-26: about $276M of trailing distributions, nearly all
    # liquidating, on a $73M company -- a "yield" near 380%.
    ctx = _context([0.0, 10.0, 25.0, 25.000001, 26.0, 380.0])
    raw, capped = _both(ctx)
    np.testing.assert_allclose(raw, [0.0, 0.10, 0.25, 0.25000001, 0.26, 3.80], rtol=1e-12)
    np.testing.assert_array_equal(capped[:3], raw[:3])
    assert np.isnan(capped[3:]).all()


def test_what_the_uncapped_descriptor_leaves_missing_stays_missing() -> None:
    # No dividends known, a value too old to use, a non-USD statement: missing in both.
    for ctx in (_context([np.nan]), _context([10.0], age=451.0), _context([10.0], usd=False)):
        raw, capped = _both(ctx)
        assert np.isnan(raw).all() and np.isnan(capped).all()


def test_the_cap_reads_what_the_uncapped_descriptor_reads() -> None:
    capped = check_descriptor("dividend_to_price_capped")
    plain = check_descriptor("dividend_to_price")
    assert capped.inputs == plain.inputs
    assert capped.lookback_sessions == plain.lookback_sessions
    assert desc.DIVIDEND_TO_PRICE_CAP == 0.25


def test_below_the_cap_the_engine_gives_version_2_s_numbers() -> None:
    """End to end on the golden fixture, whose yields are all below 25%: the capped
    descriptor and the dividend yield style are those of the uncapped one, row for row.
    A style's imputation of a capped value is the existing rule, tested with it."""
    from dataclasses import replace

    from fu.model import US_EQUITY_V1
    from golden_support import golden_rows

    config = replace(
        US_EQUITY_V1,
        version="dividend-cap-test",
        styles=tuple(
            replace(s, descriptors=(("dividend_to_price_capped", 1.0),))
            if s.code == "dividend_yield"
            else s
            for s in US_EQUITY_V1.styles
        ),
    )
    v1 = golden_rows().set_index(["date", "security_id"]).sort_index()
    v3 = golden_rows(config=config).set_index(["date", "security_id"]).sort_index()
    assert v1.index.equals(v3.index)
    assert (v1["d_dividend_to_price"].dropna() <= desc.DIVIDEND_TO_PRICE_CAP).all()
    np.testing.assert_array_equal(
        v3["d_dividend_to_price_capped"].to_numpy(), v1["d_dividend_to_price"].to_numpy()
    )
    for col in ("t_dividend_yield", "x_dividend_yield"):
        np.testing.assert_array_equal(v3[col].to_numpy(), v1[col].to_numpy())
