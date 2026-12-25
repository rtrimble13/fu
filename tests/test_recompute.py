"""Recomputing sessions a backfill has already computed (fu#71; ADR 0006, amendment
2026-12-25).

The case: a backfill ran, then the warehouse's prices were repaired. The recompute must
give what a first backfill of the repaired data gives, change nothing already stored,
and leave every later run on the new chain and never on the one it replaced.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pytest

from fu import state as state_store
from fu.cli import main
from fu.data import FixtureSource, Read
from fu.errors import InputError
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1
from fu.reproduce import reproduce
from fu.run import RunResult, backfill, compute_run
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_source

CONFIG = replace(
    US_EQUITY_V1,
    start_date=OUTPUT_START.isoformat(),
    factor_cov_min_sessions=20,
    specific_min_obs=20,
)
KEY = "us_equity_v1.1"
SIC = GOLDEN / "siccodes_synthetic.txt"
IND = GOLDEN / "industry_map_synthetic.csv"
APRIL_END, MAY_END = date(2020, 4, 30), date(2020, 5, 29)
MAY_START = date(2020, 5, 1)


class _Repaired(FixtureSource):
    """The golden fixture after a repair of prices from ``since`` on, loaded later."""

    def __init__(self, since: date = OUTPUT_START, seen: bool = True) -> None:
        super().__init__(GOLDEN)
        self.seen = seen  # whether the reads' lineage shows the repair
        t = self.table("prices")
        late = pc.greater_equal(t["trade_date"], pa.scalar(since, pa.date32()))
        some = pc.equal(pc.bit_wise_and(t["security_id"], 3), 0)
        fixed = pc.if_else(
            pc.and_(late, some), pc.multiply(t["total_return"], 0.5), t["total_return"]
        )
        self.replace(
            "prices", t.set_column(t.schema.get_field_index("total_return"), "total_return", fixed)
        )

    def _lineage(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        block = super()._lineage(name, args)
        if name == "prices" and self.seen:
            loaded = {"max_ingestion_run_id": 9, "latest_loaded_at": "2026-12-24T16:58:02+00:00"}
            block["sources"] = [{"relation": "core.daily_price", **loaded}]
        return block


class _Stops(_Repaired):
    """A repaired source whose reads fail from a date on: a backfill killed there."""

    def __init__(self, at: date) -> None:
        super().__init__()
        self.at = at

    def prices(self, start: date, end: date, security_ids: Any = None) -> Read:
        if end >= self.at:
            raise RuntimeError("killed")
        return super().prices(start, end, security_ids)


def _backfill(
    tmp: Path,
    source: Any,
    start: date = OUTPUT_START,
    end: date = OUTPUT_END,
    config: Any = CONFIG,
    **kw: Any,
) -> list[dict[str, Any]]:
    return backfill(
        source,
        config,
        load_sic_map(SIC),
        load_industry_map(IND),
        start,
        end,
        tmp / "out",
        tmp / "state",
        chunk="month",
        **kw,
    )


def _compute(tmp: Path, source: Any, start: date, end: date) -> RunResult:
    return compute_run(
        source,
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        start,
        end,
        "daily",
        tmp / "out",
        tmp / "state",
    )


def _files(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _ids(report: list[dict[str, Any]]) -> list[str]:
    return [c["run_id"] for c in report]


def _status(report: list[dict[str, Any]]) -> list[tuple[str, int]]:
    return [(c["status"], c["generation"]) for c in report]


def _start_state(tmp: Path, run_id: str) -> str:
    manifest = json.loads((tmp / "out" / run_id / "manifest.json").read_text())
    block = next(b for b in manifest["inputs"] if b["read"] == "fu_state")
    relation: str = block["relations"][0]
    return relation


@pytest.fixture(scope="module")
def history(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[dict[str, Any]]]:
    """The history as first computed, before the repair."""
    tmp = tmp_path_factory.mktemp("history")
    return tmp, _backfill(tmp, golden_source())


@pytest.fixture(scope="module")
def fresh(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[dict[str, Any]]]:
    """What a first backfill of the repaired data gives: the answer to compare with."""
    tmp = tmp_path_factory.mktemp("fresh")
    return tmp, _backfill(tmp, _Repaired())


@pytest.fixture
def done(history: tuple[Path, list[dict[str, Any]]], tmp_path: Path) -> Path:
    shutil.copytree(history[0], tmp_path / "h")
    return tmp_path / "h"


def test_a_recompute_equals_a_first_backfill_of_the_repaired_data(
    done: Path, history: Any, fresh: Any
) -> None:
    before = _files(done)
    assert _status(history[1]) == [("computed", 1)] * 4
    # Without the flag the repaired years stay as they were computed.
    assert _status(_backfill(done, _Repaired())) == [("already_done", 1)] * 4

    report = _backfill(done, _Repaired(), recompute=True)
    assert _status(report) == [("computed", 2)] * 4
    # The run ids are the inputs' and the chain of states': the same as a fresh history's,
    # and none of the earlier runs'. The files are the same bytes but for the manifest's
    # times and the name of the state it started from.
    assert _ids(report) == _ids(fresh[1])
    assert not set(_ids(report)) & set(_ids(history[1]))
    for run_id in _ids(report):
        ours, theirs = _files(done / "out" / run_id), _files(fresh[0] / "out" / run_id)
        assert ours.pop("manifest.json") and theirs.pop("manifest.json")
        assert ours == theirs
    # Nothing stored before was changed or removed.
    after = _files(done)
    assert {k: after.get(k) for k in before} == before

    # A plain repeat is a no-op again, and reports the new chain.
    again = _backfill(done, _Repaired())
    assert _status(again) == [("already_done", 2)] * 4
    assert _ids(again) == _ids(report)
    assert [c["computed_at"] for c in again] == [c["computed_at"] for c in report]
    assert _files(done) == after


def test_an_interrupted_recompute_resumes_without_the_flag(done: Path, fresh: Any) -> None:
    with pytest.raises(RuntimeError, match="killed"):
        _backfill(done, _Stops(MAY_START), recompute=True)
    # The chunks not reached are stored in generation 1. A resume must compute them again,
    # not take them from there.
    report = _backfill(done, _Repaired())
    assert _status(report) == [("already_done", 2)] * 2 + [("computed", 2)] * 2
    assert _ids(report) == _ids(fresh[1])


def test_a_recompute_stopped_in_its_first_chunk_changes_nothing(done: Path, history: Any) -> None:
    with pytest.raises(RuntimeError, match="killed"):
        _backfill(done, _Stops(OUTPUT_START), recompute=True)
    assert [g.number for g in state_store.generations(done / "state", KEY)] == [1]
    assert _status(_backfill(done, golden_source())) == [("already_done", 1)] * 4
    # What a kill between staging and storing leaves is not a generation either.
    (done / "state" / KEY / "gen-2" / ".2020-03-31.partial").mkdir(parents=True)
    assert [g.number for g in state_store.generations(done / "state", KEY)] == [1]
    assert _status(_backfill(done, _Repaired(), recompute=True)) == [("computed", 2)] * 4


def test_a_recompute_from_a_later_year_keeps_the_chain_before_it(done: Path, history: Any) -> None:
    source = _Repaired(since=MAY_START)
    report = _backfill(done, source, start=MAY_START, recompute=True)
    assert _status(report) == [("computed", 2)] * 2
    # It starts from the first chain's April and continues on its own May.
    assert _start_state(done, report[0]["run_id"]) == f"fu-state:{KEY}/2020-04-30"
    assert _start_state(done, report[1]["run_id"]) == f"fu-state:{KEY}/gen-2/2020-05-29"
    whole = _backfill(done, source)
    assert _status(whole) == [("already_done", 1)] * 2 + [("already_done", 2)] * 2
    assert _ids(whole) == _ids(history[1])[:2] + _ids(report)
    # A second repair, earlier: generation 3 replaces both.
    third = _backfill(done, _Repaired(), recompute=True)
    assert _status(third) == [("computed", 3)] * 4
    assert _status(_backfill(done, _Repaired())) == [("already_done", 3)] * 4


def test_a_later_run_never_continues_the_replaced_chain(done: Path) -> None:
    """The nightly run after a recompute that stops short of the history's end."""
    _backfill(done, _Repaired(), end=APRIL_END, recompute=True)
    june = date(2020, 6, 1)
    assert (done / "state" / KEY / MAY_END.isoformat()).is_dir()  # generation 1 has its state
    with pytest.raises(InputError, match=r"Generation 2 .* has reached 2020-04-30") as refused:
        _compute(done, _Repaired(), june, june)
    assert "without --recompute" in str(refused.value)
    _backfill(done, _Repaired(), end=MAY_END)
    night = _compute(done, _Repaired(), june, june)
    assert _start_state(done, night.run_id) == f"fu-state:{KEY}/gen-2/2020-05-29"
    assert night.state_path == done / "state" / KEY / "gen-2" / "2020-06-01"


def test_a_replaced_run_still_reproduces(done: Path, history: Any) -> None:
    _backfill(done, _Repaired(), recompute=True)
    report = reproduce(
        done / "out" / _ids(history[1])[1] / "manifest.json",
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        done / "state",
    )
    assert report["same_run_id"] is True


def test_a_recompute_is_refused_where_it_would_replace_nothing_or_another_model(
    done: Path, tmp_path: Path
) -> None:
    before = _files(done)
    with pytest.raises(InputError, match="nothing to recompute"):
        _backfill(tmp_path / "empty", _Repaired(), recompute=True)
    with pytest.raises(InputError, match="configuration"):
        _backfill(done, _Repaired(), config=replace(CONFIG, winsor_mads=3.0), recompute=True)
    assert _files(done) == before


def test_a_change_the_lineage_does_not_show_is_refused(done: Path) -> None:
    """The run id would be the earlier run's, whose artifact holds the old numbers:
    reporting it as this run's result would hide the repair."""
    before = _files(done)
    with pytest.raises(InputError, match="lineage does not show it"):
        _backfill(done, _Repaired(seen=False), recompute=True)
    assert _files(done) == before


def test_the_command(done: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = done / "config.json"
    config.write_text(
        json.dumps(
            {
                "start_date": OUTPUT_START.isoformat(),
                "factor_cov_min_sessions": 20,
                "specific_min_obs": 20,
            }
        )
    )
    args = ["--format", "json", "backfill", "--from", "2020-03-25", "--to", "2020-04-30"]
    args += ["--chunk", "month", "--fixture", str(GOLDEN), "--sic-map", str(SIC)]
    args += ["--industry-map", str(IND), "--config", str(config)]
    args += ["--state-dir", str(done / "state"), "--out", str(done / "out")]
    assert main([*args, "--recompute"]) == 0
    # Nothing was repaired, so the runs are the published ones, on a chain of their own.
    assert _status(json.loads(capsys.readouterr().out)["chunks"]) == [("already_published", 2)] * 2
    assert main(args) == 0
    assert _status(json.loads(capsys.readouterr().out)["chunks"]) == [("already_done", 2)] * 2
