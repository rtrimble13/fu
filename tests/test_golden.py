"""The exposure engine on the frozen golden fixture (test strategy, sections 2 to 4)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pytest

from fu.data import FixtureSource
from fu.exposures import build_exposures, first_fully_observed
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1, V1_STYLES
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_rows, golden_source

ID = {j: 1001 + j for j in range(48)}


@pytest.fixture(scope="module")
def rows() -> pd.DataFrame:
    return golden_rows()


def _wmean(x: pd.Series, w: pd.Series) -> float:
    return float(np.dot(x, w) / w.sum())


def test_matches_the_frozen_expected_exposures(rows: pd.DataFrame) -> None:
    """A change that moves these values changes model output (a new model version)."""
    expected = pd.read_parquet(GOLDEN / "expected_exposures.parquet")
    expected = expected.astype(rows.dtypes.to_dict())  # Parquet stores dates in ms
    pd.testing.assert_frame_equal(
        rows.reset_index(drop=True), expected, check_exact=False, rtol=1e-9, atol=1e-12
    )


def test_estu_moments_hold_on_every_date_and_style(rows: pd.DataFrame) -> None:
    for _, day in rows[rows["in_estu"]].groupby("date"):
        for style in V1_STYLES:
            x = day[f"x_{style}"]
            assert x.notna().all(), style
            assert _wmean(x, day["cap"]) == pytest.approx(0.0, abs=1e-10), style
            assert np.std(x) == pytest.approx(1.0, abs=1e-10), style


def test_orthogonalized_styles_have_no_cap_weighted_covariance(rows: pd.DataFrame) -> None:
    pairs = [
        ("residual_volatility", "beta"),
        ("residual_volatility", "size"),
        ("nonlinear_size", "size"),
    ]
    bits = {s: i for i, s in enumerate(V1_STYLES)}
    for _, day in rows[rows["in_estu"]].groupby("date"):
        for style, other in pairs:
            mask = day["imputed_mask"].to_numpy()
            imputed = ((mask >> bits[style]) & 1) | ((mask >> bits[other]) & 1)
            if imputed.any():
                continue  # step 7 rescales imputed values too; tested on clean dates
            w = day["cap"] / day["cap"].sum()
            a, b = day[f"x_{style}"], day[f"x_{other}"]
            cov = float(np.dot(w, (a - np.dot(w, a)) * (b - np.dot(w, b))))
            assert cov == pytest.approx(0.0, abs=1e-10), (style, other)


def test_the_estu_rule_excludes_the_planted_cases(rows: pd.DataFrame) -> None:
    in_estu = set(rows.loc[rows["in_estu"], "security_id"])
    covered = set(rows["security_id"])
    # penny stock, non-USD reporter, ADR, unclassified: covered but never in the ESTU
    for j in (7, 8, 12, 13):
        assert ID[j] in covered and ID[j] not in in_estu, j
    # secondary share class and ETF: not even covered
    assert ID[10] not in covered and ID[11] not in covered
    # an unmapped SIC code is placed by the map, so the security can be in the ESTU
    assert ID[14] in in_estu
    # the bankrupt security leaves after its delisting date
    last = rows.loc[rows["security_id"] == ID[5], "date"].max()
    assert pd.Timestamp(last) <= pd.Timestamp("2020-04-29")


def test_carried_back_and_changed_industries(rows: pd.DataFrame) -> None:
    sec15 = rows[rows["security_id"] == ID[15]]
    assert not sec15["industry_carried_back"].any()  # its filed interval started in 2019
    sec16 = rows[rows["security_id"] == ID[16]].set_index("date")["industry"]
    assert sec16.loc[pd.Timestamp("2020-04-22")] == "Alpha"
    assert sec16.loc[pd.Timestamp("2020-04-21")] != "Alpha"


def test_chunks_and_runs_resumed_from_state_agree(rows: pd.DataFrame) -> None:
    sic = load_sic_map(GOLDEN / "siccodes_synthetic.txt")
    imap = load_industry_map(GOLDEN / "industry_map_synthetic.csv")
    first = list(
        build_exposures(golden_source(), US_EQUITY_V1, sic, imap, OUTPUT_START, date(2020, 4, 30))
    )
    second = list(
        build_exposures(
            golden_source(),
            US_EQUITY_V1,
            sic,
            imap,
            date(2020, 5, 1),
            OUTPUT_END,
            state=first[-1].state,
        )
    )
    resumed = pd.concat([c.rows for c in first + second], ignore_index=True)
    pd.testing.assert_frame_equal(resumed, rows.reset_index(drop=True), check_exact=True)
    # With no state, a run must not start where no review covers it.
    assert first[-1].state.review_date is not None


def test_first_fully_observed_dates(rows: pd.DataFrame) -> None:
    dates = first_fully_observed(rows, V1_STYLES)
    assert dates["size"] == "2020-03-25"
    assert set(dates) == set(V1_STYLES)


def test_a_style_with_too_few_observations_is_absent_not_filled() -> None:
    config = replace(US_EQUITY_V1, min_style_observations=1000)
    chunk = next(
        build_exposures(
            golden_source(),
            config,
            load_sic_map(GOLDEN / "siccodes_synthetic.txt"),
            load_industry_map(GOLDEN / "industry_map_synthetic.csv"),
            OUTPUT_START,
            OUTPUT_START,
        )
    )
    assert chunk.absent
    assert chunk.rows["x_beta"].isna().all()


# ---------------------------------------------------------------------------
# Point-in-time leakage (test strategy, section 3)
# ---------------------------------------------------------------------------
CUT = date(2020, 4, 30)


def _after(table: pa.Table, column: str) -> pa.ChunkedArray:
    return pc.greater(table[column], pa.scalar(CUT, pa.date32()))


def _perturbed() -> FixtureSource:
    src = golden_source()
    prices = src.table("prices")
    late = _after(prices, "trade_date")
    for col, factor in (
        ("total_return", -3.0),
        ("close_raw", 7.0),
        ("market_cap", 0.1),
        ("shares_outstanding", 5.0),
    ):
        prices = prices.set_column(
            prices.schema.get_field_index(col),
            col,
            pc.if_else(late, pc.multiply(prices[col], factor), prices[col]),
        )
    src.replace("prices", prices)

    st = src.table("statements")
    late = _after(st, "known_from")
    st = st.set_column(
        st.schema.get_field_index("value"),
        "value",
        pc.if_else(late, pc.multiply(st["value"], -9.0), st["value"]),
    )
    # The second form: a new version, known after the cut, of a period that ended before it.
    early = st.filter(pc.equal(st["fiscal_date"], pa.scalar(date(2019, 12, 31), pa.date32())))
    restated = early.set_column(
        early.schema.get_field_index("known_from"),
        "known_from",
        pa.array([date(2020, 5, 20)] * early.num_rows, pa.date32()),
    )
    restated = restated.set_column(
        restated.schema.get_field_index("value"), "value", pc.multiply(restated["value"], 13.0)
    )
    restated = restated.set_column(
        restated.schema.get_field_index("version_no"),
        "version_no",
        pa.array([9] * early.num_rows, pa.int32()),
    )
    src.replace("statements", pa.concat_tables([st, restated]))

    cl = src.table("classification")
    extra = pa.table(
        {
            "security_id": pa.array([ID[20], ID[21]], pa.int64()),
            "scheme": ["sic", "sic"],
            "code": ["3500", "9999"],
            "valid_from": pa.array([date(2020, 5, 4), date(2020, 6, 1)], pa.date32()),
            "knowledge_source": ["filed", "filed"],
        }
    )
    src.replace("classification", pa.concat_tables([cl, extra]))

    rates = src.table("rates")
    late = _after(rates, "date")
    rates = rates.set_column(
        rates.schema.get_field_index("rf_return"),
        "rf_return",
        pc.if_else(late, pa.scalar(0.01), rates["rf_return"]),
    )
    src.replace("rates", rates)

    uni = src.table("universe").to_pylist()
    for r in uni:
        if r["security_id"] == ID[22]:  # a delisting announced after the cut
            r.update(
                delisted_date=date(2020, 5, 15),
                delist_reason="bankruptcyliquidation",
                delist_event_date=date(2020, 5, 15),
            )
    src.replace("universe", pa.Table.from_pylist(uni, schema=src.table("universe").schema))
    return src


def test_changing_inputs_after_t_leaves_outputs_at_t_unchanged(rows: pd.DataFrame) -> None:
    perturbed = golden_rows(_perturbed())
    cut = pd.Timestamp(CUT)
    before = rows[rows["date"] <= cut].reset_index(drop=True)
    after = perturbed[perturbed["date"] <= cut].reset_index(drop=True)
    pd.testing.assert_frame_equal(after, before, check_exact=True)
    # The perturbation is real: outputs after the cut moved.
    assert not perturbed[perturbed["date"] > cut]["x_momentum"].equals(
        rows[rows["date"] > cut]["x_momentum"]
    )
