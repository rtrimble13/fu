"""Running the exposure engine on the golden fixture (test strategy, section 4).

Shared by the tests and by ``scripts/make_golden_fixture.py --expected``.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from fu.data import FixtureSource
from fu.exposures import build_exposures
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1, ModelConfig

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "golden"
#: The fixture's output window: its NYSE sessions from 2020-03-25 to 2020-06-16 (58).
OUTPUT_START = date(2020, 3, 25)
OUTPUT_END = date(2020, 6, 16)


def golden_source() -> FixtureSource:
    return FixtureSource(GOLDEN)


def golden_rows(
    source: FixtureSource | None = None,
    config: ModelConfig = US_EQUITY_V1,
    start: date = OUTPUT_START,
    end: date = OUTPUT_END,
) -> pd.DataFrame:
    """The engine's output over the golden window, as one frame."""
    chunks = build_exposures(
        source or golden_source(),
        config,
        load_sic_map(GOLDEN / "siccodes_synthetic.txt"),
        load_industry_map(GOLDEN / "industry_map_synthetic.csv"),
        start,
        end,
    )
    frames = [c.rows for c in chunks if len(c.rows)]
    return pd.concat(frames, ignore_index=True)
