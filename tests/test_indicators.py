"""The indicator read (ADR 0011, decisions 8 to 12; fafnir ADRs 0032 and 0033).

What can silently produce a wrong number here: a read in a mode nobody chose, a value
used on the session it was published, a lag_rule value served before its first real
vintage without a mark, a change taken across vintages, a series withheld without a
word, and a fafnir too old answering for a newer one. The leakage test proper is in
test_golden.py.
"""

from __future__ import annotations

import sys
import types
from datetime import date, timedelta
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pytest

from fu.data import (
    CONTRACT,
    INDICATOR_GRIDS,
    INDICATOR_TRANSFORMS,
    DukSource,
    check_indicator_read,
    indicator_request,
)
from fu.errors import ExitCode, InputError, UsageError
from golden_support import golden_source
from indicator_support import CAL_END, CAL_START, CODES, CUT

ALFRED_START = date(2019, 6, 7)  # SYN_PAYROLL's first ALFRED vintage


def _rows(read: Any, code: str | None = None) -> list[dict[str, Any]]:
    rows = read.table.to_pylist()
    return [r for r in rows if code is None or r["code"] == code]


def _session(**kw: Any) -> Any:
    return golden_source().indicators(
        CODES, mode="real_time", grid="session", start=CAL_START, end=CAL_END, **kw
    )


# -- the fixture -----------------------------------------------------------------------
def test_the_fixture_panel_plants_what_the_leakage_test_needs() -> None:
    v = golden_source().table("indicator_vintages").to_pylist()
    assert all(r["code"].startswith("SYN_") for r in v)  # synthetic, never a real series
    per_obs: dict[tuple[str, date], int] = {}
    for r in v:
        per_obs[(r["code"], r["obs_date"])] = per_obs.get((r["code"], r["obs_date"]), 0) + 1
    assert max(per_obs.values()) >= 3  # revisions
    window = [
        r
        for r in v
        if r["vintage_source"] == "lag_rule" and r["available_on"] < CUT <= r["realtime_start"]
    ]
    assert window  # lag_rule values in their window at the cut
    assert any(r["vintage_source"] == "lag_rule" and r["realtime_start"] < CUT for r in v)
    same_day = [r for r in v if r["obs_date"] == r["realtime_start"] == r["available_on"]]
    assert any(r["available_on"] == CUT for r in same_day)  # a same-day release on the cut
    assert any(r["value_exact"] is None for r in v)  # a withdrawn value


# -- the mode is stated --------------------------------------------------------------
@pytest.mark.parametrize(
    "kwargs",
    [
        {},  # no mode
        {"mode": "realtime"},
        {"mode": "real_time"},  # no grid
        {"mode": "real_time", "grid": "native", "start": CAL_START, "end": CAL_END},
        {"mode": "real_time", "grid": "session", "start": CAL_START},
        {"mode": "real_time", "grid": "session", "start": CAL_START, "end": CAL_END, "as_of": CUT},
        {"mode": "as_of"},
        {"mode": "as_of", "as_of": CUT, "grid": "session", "start": CAL_START, "end": CUT},
        {"mode": "latest", "as_of": CUT},
        {"mode": "latest", "include_lag_rule": True},
        {"mode": "latest", "grid": "month_end"},
        {"mode": "as_of", "as_of": CUT, "transform": "zscore"},
        {"mode": "as_of", "as_of": CUT, "start": CUT, "end": CAL_START},
    ],
)
def test_a_read_without_a_stated_mode_or_that_does_not_fit_is_refused(
    kwargs: dict[str, Any],
) -> None:
    with pytest.raises(UsageError) as err:
        golden_source().indicators(CODES, **kwargs)
    assert err.value.exit_code == ExitCode.USAGE


def test_codes_are_a_list() -> None:
    with pytest.raises(UsageError):
        golden_source().indicators("SYN_PAYROLL", mode="latest")


def test_an_unknown_series_is_refused() -> None:
    with pytest.raises(InputError, match="SYN_NOPE"):
        golden_source().indicators(["SYN_NOPE"], mode="latest")


def test_each_mode_is_labelled() -> None:
    src = golden_source()
    assert _session().summary["label"] == "real time"
    assert src.indicators(CODES, mode="as_of", as_of=CUT).summary["label"] == f"as of {CUT}"
    latest = src.indicators(CODES, mode="latest")
    assert latest.summary["label"] == "latest (revised)"
    assert (
        latest.lineage["read_basis"] == "latest (revised)" and latest.summary["real_time"] is None
    )


# -- the column contract ---------------------------------------------------------------
def test_the_column_contract_is_checked_on_read() -> None:
    src = golden_source()
    request = indicator_request(CODES, mode="as_of", as_of=CUT)
    table, lineage = src.panel_indicators(request)
    assert check_indicator_read(request, table, lineage).table.equals(table)
    for column in ("available_on", "vintage_source", "dated_by_rule", "session_date"):
        with pytest.raises(InputError, match=column) as err:
            check_indicator_read(request, table.drop_columns([column]), lineage)
        assert err.value.exit_code == ExitCode.INPUT
    wrong = table.set_column(
        table.schema.get_field_index("available_on"),
        "available_on",
        pc.cast(table["available_on"], pa.timestamp("s")),
    )
    with pytest.raises(InputError, match="available_on is timestamp"):
        check_indicator_read(request, wrong, lineage)
    # the fixture's own files are held to fafnir's schemas too
    with pytest.raises(InputError, match="vintage_source"):
        src.replace(
            "indicator_vintages", src.table("indicator_vintages").drop_columns(["vintage_source"])
        )


def test_the_contract_matches_fafnirs_read_where_duk_is_installed() -> None:
    """fu's contract against duk's own column list (fafnir 3.31.0); CI has no fafnir."""
    macro = pytest.importorskip("duk.datasource.macro")
    theirs = dict(macro._transform_columns())
    for column, kind in CONTRACT["indicators"].items():
        assert column in theirs and theirs[column].equals(kind), column
    vintages = dict(macro._vintage_columns())
    for column, kind in CONTRACT["indicator_vintages"].items():
        assert column in vintages and vintages[column].equals(kind), column
    assert tuple(macro.GRIDS) == INDICATOR_GRIDS
    assert tuple(macro.TRANSFORMS) == INDICATOR_TRANSFORMS
    assert tuple(macro.REAL_TIME) == ("strict", "dated")


# -- the next-session rule ---------------------------------------------------------------
def test_a_same_day_release_is_used_from_the_next_session() -> None:
    rows = _rows(_session(), "SYN_SPREAD")
    sessions = [r["session_date"] for r in rows]
    assert rows
    for prev, r in zip(sessions, rows[1:], strict=False):
        # published on its own day: the session reads the previous session's value
        assert r["obs_date"] == prev and r["available_on"] == prev < r["session_date"]
        assert r["age_days"] == (r["session_date"] - r["available_on"]).days


def test_an_as_of_read_uses_only_values_known_before_its_date() -> None:
    src = golden_source()
    at = {
        r["obs_date"] for r in _rows(src.indicators(CODES, mode="as_of", as_of=CUT), "SYN_SPREAD")
    }
    after = {
        r["obs_date"]
        for r in _rows(
            src.indicators(CODES, mode="as_of", as_of=CUT + timedelta(days=1)), "SYN_SPREAD"
        )
    }
    assert CUT not in at and CUT in after


# -- strict by default, and the lag_rule option ------------------------------------------
def test_reads_are_strict_by_default_one_session_past_realtime_start() -> None:
    """fafnir's as-built boundary (ADR 0032, amendment 2026-12-07): a lag_rule value is
    left out as of a date on or before its realtime_start, ordinary after it."""
    rows = {r["session_date"]: r for r in _rows(_session(), "SYN_PAYROLL")}
    for day in (date(2019, 6, 6), ALFRED_START):
        r = rows[day]
        assert r["strict_gap"] and r["value"] is None and r["vintage_source"] == "lag_rule"
    r = rows[date(2019, 6, 10)]
    assert not r["strict_gap"] and r["value"] is not None
    assert not any(r["dated_by_rule"] for r in rows.values())
    src = golden_source()
    on = _rows(src.indicators(["SYN_PAYROLL"], mode="as_of", as_of=ALFRED_START))
    after = _rows(src.indicators(["SYN_PAYROLL"], mode="as_of", as_of=date(2019, 6, 10)))
    march = date(2019, 3, 1)
    assert [r["strict_gap"] for r in on if r["obs_date"] == march] == [True]
    kept = [r for r in after if r["obs_date"] == march]
    assert (
        kept[0]["vintage_source"] == "lag_rule" and kept[0]["value"] is not None
    )  # back history kept


def test_including_lag_rule_values_is_explicit_and_marks_every_row_it_reaches() -> None:
    strict, dated = _session(), _session(include_lag_rule=True)
    s_rows, d_rows = _rows(strict), _rows(dated)
    assert len(s_rows) == len(d_rows)
    for s, d in zip(s_rows, d_rows, strict=True):
        if s["strict_gap"]:
            assert d["dated_by_rule"] and d["value"] is not None
        else:
            assert not d["dated_by_rule"] and d["value"] == s["value"]
    marked = sum(r["dated_by_rule"] for r in d_rows)
    assert dated.summary["include_lag_rule"] and "dated_by_rule" in dated.summary["label"]
    assert dated.summary["dated_by_rule"] == {
        "included": True,
        "observations": marked,
        "share": marked / dated.summary["observations"],
    }
    assert strict.summary["dated_by_rule"]["observations"] == 0
    assert strict.summary["strict_gaps"] == marked
    shares = dated.summary["vintage_source_share"]
    assert sum(shares.values()) == pytest.approx(1.0) and shares["lag_rule"] > 0


def test_a_dated_by_rule_value_in_a_read_that_did_not_ask_is_refused() -> None:
    src = golden_source()
    dated = indicator_request(
        CODES, mode="real_time", grid="session", start=CAL_START, end=CAL_END, include_lag_rule=True
    )
    table, lineage = src.panel_indicators(dated)
    strict = indicator_request(
        CODES, mode="real_time", grid="session", start=CAL_START, end=CAL_END
    )
    lineage = dict(lineage, real_time="strict")
    with pytest.raises(InputError, match="dated_by_rule") as err:
        check_indicator_read(strict, table, lineage)
    assert err.value.exit_code == ExitCode.INPUT


# -- transforms within one vintage ---------------------------------------------------------
def test_a_change_is_taken_within_the_vintage_set_of_its_date() -> None:
    src = golden_source()
    for day in (date(2019, 12, 31), CUT):
        level = {
            r["obs_date"]: r["value"]
            for r in _rows(src.indicators(["SYN_PAYROLL"], mode="as_of", as_of=day))
        }
        for r in _rows(src.indicators(["SYN_PAYROLL"], mode="as_of", as_of=day, transform="diff")):
            if r["value"] is not None:
                assert r["value"] == level[r["obs_date"]] - level[r["base_obs_date"]]


def test_differencing_real_time_levels_is_not_the_real_time_change() -> None:
    """Why fu never differences a real-time series itself (ADR 0011, decision 11): the
    two ends come from different vintages, and after a revision the number differs."""
    src = golden_source()
    kw = {"mode": "real_time", "grid": "month_end", "start": CAL_START, "end": CAL_END}
    level = _rows(src.indicators(["SYN_PAYROLL"], **kw))
    diff = _rows(src.indicators(["SYN_PAYROLL"], transform="diff", **kw))
    naive = [
        (b["value"] - a["value"], d["value"])
        for a, b, d in zip(level, level[1:], diff[1:], strict=False)
        if None not in (a["value"], b["value"], d["value"])
        and d["obs_date"] == b["obs_date"]
        and d["base_obs_date"] == a["obs_date"]  # the same two observations
    ]
    assert naive and any(n != d for n, d in naive)


# -- the check on read ----------------------------------------------------------------------
def _session_answer() -> tuple[Any, pa.Table, dict[str, Any]]:
    request = indicator_request(
        CODES, mode="real_time", grid="session", start=CAL_START, end=CAL_END
    )
    table, lineage = golden_source().panel_indicators(request)
    return request, table, lineage


def test_a_value_used_on_the_session_it_was_known_is_refused() -> None:
    request, table, lineage = _session_answer()
    early = table.set_column(
        table.schema.get_field_index("available_on"), "available_on", table["session_date"]
    )
    with pytest.raises(InputError, match="known on or after their own session"):
        check_indicator_read(request, early, lineage)
    asof = indicator_request(CODES, mode="as_of", as_of=CUT)
    table, lineage = golden_source().panel_indicators(asof)
    late = table.set_column(
        table.schema.get_field_index("available_on"),
        "available_on",
        pa.array([CUT] * table.num_rows, pa.date32()),
    )
    with pytest.raises(InputError, match=f"known on or after {CUT}"):
        check_indicator_read(asof, late, lineage)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"as_of": "2020-06-15"}, "lineage as_of"),
        ({"real_time": "dated"}, "lineage real_time"),
        ({"read": "panel_indicator_vintages"}, "lineage read"),
        ({"withheld": [{"code": "SYN_SPREAD", "licence": "third_party"}]}, "withheld"),
    ],
)
def test_an_answer_that_is_not_the_read_asked_for_is_refused(
    change: dict[str, Any], message: str
) -> None:
    request, table, lineage = _session_answer()
    with pytest.raises(InputError, match=message):
        check_indicator_read(request, table, dict(lineage, **change))


def test_a_gap_with_a_value_and_a_duplicated_row_are_refused() -> None:
    request, table, lineage = _session_answer()
    gap = pc.fill_null(table["strict_gap"], False)
    filled = table.set_column(
        table.schema.get_field_index("value"), "value", pc.if_else(gap, 1.0, table["value"])
    )
    with pytest.raises(InputError, match="strict gap carrying a value"):
        check_indicator_read(request, filled, lineage)
    with pytest.raises(InputError, match="more than one row"):
        check_indicator_read(request, pa.concat_tables([table, table.slice(0, 1)]), lineage)


# -- DukSource, through a stand-in for duk ----------------------------------------------------
def _fake_duk(monkeypatch: pytest.MonkeyPatch, version: str, calls: list[dict[str, Any]]) -> type:
    """Install a stand-in fafnir whose ``panel_indicators`` answers from the fixture."""
    fafnir = types.ModuleType("fafnir")
    fafnir.__version__ = version  # type: ignore[attr-defined]
    duk = types.ModuleType("duk")
    datasource = types.ModuleType("duk.datasource")
    panels = types.ModuleType("duk.datasource.panels")
    base = types.ModuleType("duk.datasource.base")
    macro = types.ModuleType("duk.datasource.macro")

    class DataSourceError(Exception):
        pass

    def panel_indicators(**kwargs: Any) -> Any:
        calls.append(kwargs)
        if kwargs["codes"] == ["SYN_REFUSED"]:
            raise DataSourceError("no indicator series SYN_REFUSED")
        latest = kwargs["latest"]
        mode = "latest" if latest else ("as_of" if kwargs["grid"] == "native" else "real_time")
        request = indicator_request(
            kwargs["codes"],
            mode=mode,
            as_of=kwargs["as_of"] if mode == "as_of" else None,
            start=kwargs["start_date"],
            end=kwargs["end_date"],
            grid=kwargs["grid"],
            transform=kwargs["transform"],
            include_lag_rule=kwargs["real_time"] == "dated",
        )
        table, lineage = golden_source().panel_indicators(request)
        return types.SimpleNamespace(table=table, lineage=lineage)

    base.DataSourceError = DataSourceError  # type: ignore[attr-defined]
    macro.panel_indicators = panel_indicators  # type: ignore[attr-defined]
    datasource.panels = panels  # type: ignore[attr-defined]
    datasource.base = base  # type: ignore[attr-defined]
    datasource.macro = macro  # type: ignore[attr-defined]
    duk.datasource = datasource  # type: ignore[attr-defined]
    for name, module in {
        "fafnir": fafnir,
        "duk": duk,
        "duk.datasource": datasource,
        "duk.datasource.panels": panels,
        "duk.datasource.base": base,
        "duk.datasource.macro": macro,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return DataSourceError


def test_the_factor_pipeline_runs_on_a_fafnir_without_the_indicator_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    _fake_duk(monkeypatch, "3.20.0", calls)
    source = DukSource("postgresql:///fafnir")  # the factor pipeline's reads: accepted
    with pytest.raises(InputError, match="3.31.0 or later is required for this read") as err:
        source.indicators(CODES, mode="as_of", as_of=CUT)
    assert err.value.exit_code == ExitCode.INPUT and calls == []


def test_duk_source_asks_fafnir_for_the_mode_stated(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    _fake_duk(monkeypatch, "3.31.0", calls)
    source, fixture = DukSource("postgresql:///fafnir"), golden_source()
    cases = [
        (
            {
                "mode": "real_time",
                "grid": "month_end",
                "start": CAL_START,
                "end": CUT,
                "transform": "yoy",
            },
            {
                "as_of": CUT,
                "latest": False,
                "real_time": "strict",
                "grid": "month_end",
                "transform": "yoy",
                "start_date": CAL_START,
                "end_date": CUT,
            },
        ),
        (
            {"mode": "as_of", "as_of": CUT, "include_lag_rule": True},
            {
                "as_of": CUT,
                "latest": False,
                "real_time": "dated",
                "grid": "native",
                "transform": "level",
                "start_date": None,
                "end_date": None,
            },
        ),
        (
            {"mode": "latest", "grid": "session", "start": CAL_START, "end": CAL_END},
            {
                "as_of": None,
                "latest": True,
                "real_time": None,
                "grid": "session",
                "transform": "level",
                "start_date": CAL_START,
                "end_date": CAL_END,
            },
        ),
    ]
    for kwargs, expected in cases:
        read = source.indicators(list(CODES), **kwargs)
        assert calls[-1] == {"dsn": "postgresql:///fafnir", "codes": list(CODES), **expected}
        assert read.table.equals(fixture.indicators(CODES, **kwargs).table)
        assert read.summary == fixture.indicators(CODES, **kwargs).summary
    # a read without a mode never reaches duk
    n = len(calls)
    with pytest.raises(UsageError):
        source.indicators(CODES)
    assert len(calls) == n


def test_a_refusal_by_duk_is_an_input_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_duk(monkeypatch, "3.31.0", [])
    with pytest.raises(InputError, match="duk refused the indicator read") as err:
        DukSource("postgresql:///fafnir").indicators(["SYN_REFUSED"], mode="latest")
    assert err.value.exit_code == ExitCode.INPUT
