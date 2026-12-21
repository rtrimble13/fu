"""Winsorizing a descriptor among its nonzero values (``winsor_among_nonzero``).

us_equity_v1 version 4 winsorizes Dividend Yield among the payers: from July 1999 half
the ESTU paid nothing, the MAD over every value was 0, and nothing was clipped at all
(ADR 0008, amendment 2026-12-21).
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from fu.errors import InputError
from fu.model import US_EQUITY_V1


def _v3_like(**kw: object):
    styles = tuple(
        replace(s, descriptors=(("dividend_to_price_capped", 1.0),))
        if s.code == "dividend_yield"
        else s
        for s in US_EQUITY_V1.styles
    )
    return replace(US_EQUITY_V1, version="nonzero-test", styles=styles, **kw)


def test_an_empty_setting_is_left_out_of_the_hashed_configuration() -> None:
    """So versions 1 to 3, made before it, keep their documents and hashes."""
    assert "winsor_among_nonzero" not in US_EQUITY_V1.as_config()
    cfg = _v3_like(winsor_among_nonzero=("dividend_to_price_capped",))
    assert cfg.as_config()["winsor_among_nonzero"] == ["dividend_to_price_capped"]


def test_a_descriptor_the_model_does_not_use_is_refused() -> None:
    from fu.exposures import check_winsor_among_nonzero

    check_winsor_among_nonzero(_v3_like(winsor_among_nonzero=("dividend_to_price_capped",)))
    with pytest.raises(InputError, match="dividend_to_price$"):
        check_winsor_among_nonzero(_v3_like(winsor_among_nonzero=("dividend_to_price",)))


def test_on_the_golden_fixture_only_dividend_yield_changes_and_zeros_stay_zero() -> None:
    """End to end: the setting changes the Dividend Yield style and nothing upstream of
    it; a security with a zero descriptor keeps a zero descriptor."""
    from golden_support import golden_rows

    before = golden_rows(config=_v3_like()).set_index(["date", "security_id"]).sort_index()
    after = (
        golden_rows(config=_v3_like(winsor_among_nonzero=("dividend_to_price_capped",)))
        .set_index(["date", "security_id"])
        .sort_index()
    )
    assert before.index.equals(after.index)
    d = "d_dividend_to_price_capped"
    np.testing.assert_array_equal(after[d].to_numpy(), before[d].to_numpy())
    # The fixture has most of its yields at zero, as 1999 had: the style moves.
    assert (before[d] == 0.0).mean() > 0.5
    assert not np.allclose(after["x_dividend_yield"], before["x_dividend_yield"], equal_nan=True)
    for col in before.columns:
        if col.startswith(("t_", "x_")) and "dividend_yield" not in col:
            np.testing.assert_array_equal(after[col].to_numpy(), before[col].to_numpy(), col)
