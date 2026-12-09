"""The exposure engine on the frozen golden fixture (test strategy, sections 2 to 4)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

import fu.data
from fu.data import FixtureSource
from fu.errors import InputError
from fu.exposures import build_exposures, first_fully_observed
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1, V1_STYLES
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_rows, golden_source
from indicator_support import (
    CAL_END,
    CAL_START,
    CODES,
    FORMS,
    breaches,
    moved_after,
    moved_as_of,
    perturb,
    perturb_all,
    results,
)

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


def test_the_estu_follows_each_securitys_filer_status_on_the_date(rows: pd.DataFrame) -> None:
    """ADR 0003, amendment M4b: domestic is the SEC filer status on the review date."""

    def in_estu(j: int) -> pd.Series:
        return rows[rows["security_id"] == ID[j]].set_index("date")["in_estu"]

    def days_in(j: int) -> tuple[pd.Timestamp, pd.Timestamp]:
        s = in_estu(j)
        return s[s].index.min(), s[s].index.max()

    # 17 files a 20-F on 2020-05-14: out from the 2020-05-29 review.
    assert days_in(17)[1] == pd.Timestamp("2020-05-28")
    # 26 files its first 10-K on 2020-04-15, 23 its first report on 2020-04-14: in
    # from the 2020-04-30 review, not before.
    for j in (23, 26):
        assert days_in(j)[0] == pd.Timestamp("2020-04-30"), j
    # 27 turned foreign (a 6-K on 2020-01-15) and back by an amendment (a 10-K/A on
    # 2020-02-18): domestic again at the 2020-02-28 review, so in throughout.
    assert in_estu(27).all()
    # 28 filed a 10-Q and a 6-K on one day: nothing changes.
    assert in_estu(28).all()
    # 24 is a domestic filer the vendor calls Canadian today: common stock, in.
    assert in_estu(24).all()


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

    fl = src.table("filings")
    later = pa.table(
        {
            # 30 turns foreign after the cut; 12 (the ADR) files a 10-K after it.
            "security_id": pa.array([ID[30], ID[12]], pa.int64()),
            "cik": pa.array([f"{9000030:010d}", f"{9000012:010d}"], pa.string()),
            "filing_date": pa.array([date(2020, 5, 20), date(2020, 5, 21)], pa.date32()),
            "form_type": pa.array(["20-F", "10-K"], pa.string()),
        }
    )
    src.replace("filings", pa.concat_tables([fl, later]))

    uni = src.table("universe").to_pylist()
    for r in uni:
        if r["security_id"] == ID[22]:  # a delisting announced after the cut
            r.update(
                delisted_date=date(2020, 5, 15),
                delist_reason="bankruptcyliquidation",
                delist_event_date=date(2020, 5, 15),
            )
    src.replace("universe", pa.Table.from_pylist(uni, schema=src.table("universe").schema))

    # The indicator panel, in the four forms of ADR 0011, decision 14.
    perturb_all(src, CUT)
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
    # ... and the filing after the cut moved ESTU membership after it.
    late = pd.Timestamp("2020-05-29")
    sec30 = perturbed[(perturbed["security_id"] == ID[30]) & (perturbed["date"] >= late)]
    base30 = rows[(rows["security_id"] == ID[30]) & (rows["date"] >= late)]
    assert base30["in_estu"].all() and not sec30["in_estu"].any()


def test_the_fixture_has_no_session_the_nyse_was_closed() -> None:
    # fafnir's loader refuses a date that is not a session of the warehouse's calendar.
    # The fixture once treated every weekday as one (Good Friday 2020-04-10 and Memorial
    # Day 2020-05-25 included); its sessions now follow the NYSE rules fafnir uses.
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import nyse_sessions

    rates = pq.read_table(GOLDEN / "rates.parquet").column("date").to_pylist()
    prices = set(pq.read_table(GOLDEN / "prices.parquet").column("trade_date").to_pylist())
    expected = list(nyse_sessions.sessions(rates[0], rates[-1]))
    assert rates == expected
    assert prices <= set(rates)
    for closed in (date(2019, 4, 19), date(2020, 4, 10), date(2020, 5, 25)):
        assert closed not in prices and closed not in rates


# ---------------------------------------------------------------------------
# Point-in-time leakage of the indicator reads (ADR 0011, decision 14)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def indicator_results() -> dict[str, pd.DataFrame]:
    return results(golden_source())


@pytest.mark.parametrize("form", FORMS)
def test_an_indicator_perturbation_after_t_leaves_every_read_at_t_unchanged(
    form: str, indicator_results: dict[str, pd.DataFrame]
) -> None:
    """New observations, a revision of a pre-cut observation published after the cut, a
    value published on the cut date, and lag_rule values in their window before
    realtime_start: every read as of the cut is unchanged, bit for bit."""
    other = results(perturb(golden_source(), form))
    assert breaches(indicator_results, other) == []
    # The perturbation is real: results after the cut moved.
    assert moved_after(indicator_results, other)


def test_every_indicator_perturbation_at_once_leaves_every_read_at_t_unchanged(
    indicator_results: dict[str, pd.DataFrame],
) -> None:
    other = results(_perturbed())
    assert breaches(indicator_results, other) == []
    assert set(moved_after(indicator_results, other)) == set(indicator_results)


def test_including_lag_rule_values_moves_only_rows_it_marks(
    indicator_results: dict[str, pd.DataFrame],
) -> None:
    """The option is the one way a value not yet known at the cut reaches a read as of
    it, and every such row says so (dated_by_rule)."""
    other = results(perturb(golden_source(), "lag_rule_before_realtime_start"))
    for key in ("dated/real_time/session/level", "dated/as_of/level"):
        moved = moved_as_of(indicator_results, other, key)
        assert len(moved), key  # the option does read them
        assert moved["dated_by_rule_a"].all() and moved["dated_by_rule_b"].all(), key


def test_the_leakage_test_fails_if_the_next_session_rule_is_applied_a_session_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A value known on d used on d itself (ALFRED dates a daily spread on its own day)."""
    monkeypatch.setattr(fu.data, "_known_before", lambda av, before: before is None or av <= before)
    # fu's check on read refuses the answer ...
    with pytest.raises(InputError, match="known on or after their own session"):
        golden_source().indicators(
            CODES, mode="real_time", grid="session", start=CAL_START, end=CAL_END
        )
    # ... and, with that check disabled, the leakage test fails.
    monkeypatch.setattr(fu.data, "_validate_indicator_read", lambda *args: None)
    base = results(golden_source())
    other = results(perturb(golden_source(), "published_on_the_cut"))
    caught = breaches(base, other)
    assert "strict/real_time/session/level" in caught and "strict/as_of/level" in caught


def test_the_leakage_test_fails_if_a_transform_is_taken_across_vintages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A change whose base is read in a later vintage than its value (here, the latest)."""
    monkeypatch.setattr(
        fu.data._VintageBook,
        "base",
        lambda self, code, obs, before, strict: self.value(code, obs, None, strict),
    )
    with pytest.raises(InputError, match="known on or after"):
        golden_source().indicators(CODES, mode="as_of", as_of=CUT, transform="diff")
    monkeypatch.setattr(fu.data, "_validate_indicator_read", lambda *args: None)
    base = results(golden_source())
    other = results(perturb(golden_source(), "revised_after_the_cut"))
    caught = breaches(base, other)
    assert "strict/as_of/diff" in caught and "strict/real_time/session/diff" in caught
