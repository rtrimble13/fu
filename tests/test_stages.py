"""Stage logging (fu#45): on only when asked, to stderr only, and the outputs unchanged."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fu import stages
from fu.cli import main
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1
from fu.run import RunResult, compute_run
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_source

CONFIG = replace(
    US_EQUITY_V1,
    start_date=OUTPUT_START.isoformat(),
    factor_cov_min_sessions=20,
    specific_min_obs=20,
)
SIC = GOLDEN / "siccodes_synthetic.txt"
IND = GOLDEN / "industry_map_synthetic.csv"


@pytest.fixture(autouse=True)
def _off_after() -> Iterator[None]:
    yield
    stages.disable()


def _run(tmp: Path) -> RunResult:
    return compute_run(
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        OUTPUT_START,
        OUTPUT_END,
        "research",
        tmp / "out",
        tmp / "state",
        allow_dirty=True,
    )


def _lines(text: str) -> list[dict[str, Any]]:
    return [
        json.loads(line.removeprefix(stages.PREFIX))
        for line in text.splitlines()
        if line.startswith(stages.PREFIX)
    ]


def test_logging_is_off_by_default_and_a_stage_is_then_a_no_op() -> None:
    assert not stages.enabled()
    with stages.stage("anything", n=1) as fields:
        fields["rows"] = 3
    assert fields == {"n": 1, "rows": 3}


def test_a_logged_run_publishes_the_same_bytes_and_names_its_stages(tmp_path: Path) -> None:
    quiet = _run(tmp_path / "quiet")
    log = io.StringIO()
    stages.enable(log)
    logged = _run(tmp_path / "logged")
    stages.disable()
    assert logged.run_id == quiet.run_id
    ours = {o["path"]: o["sha256"] for o in logged.manifest["outputs"]}
    theirs = {o["path"]: o["sha256"] for o in quiet.manifest["outputs"]}
    assert ours == theirs
    assert logged.state_sha256 is not None and logged.state_sha256 == quiet.state_sha256

    lines = _lines(log.getvalue())
    names = [line["stage"] for line in lines]
    assert names[-1] == "run"  # the outermost stage ends last
    for expected in (
        "run/chunk/read.prices",
        "run/chunk/read.statements",
        "run/chunk/fundamentals",
        "run/chunk/descriptors",
        "run/chunk/exposures",
        "run/estimation",
        "run/artifact.rows",
        "run/diagnostics",
        "run/state",
        "run/artifact.write",
    ):
        assert expected in names, expected
    for line in lines:
        assert line["seconds"] >= 0
        assert line["peak_rss_mb"] >= line["rss_mb"] > 0
        assert line["peak_rss_mb"] >= line["start_rss_mb"]
    prices = next(line for line in lines if line["stage"] == "run/chunk/read.prices")
    assert prices["rows"] > 0 and prices["table_mb"] > 0
    run = lines[-1]
    assert run["date_from"] == OUTPUT_START.isoformat() and run["run_type"] == "research"


def test_a_failed_stage_says_so_and_the_error_goes_on() -> None:
    log = io.StringIO()
    stages.enable(log)
    with pytest.raises(ValueError, match="boom"), stages.stage("outer"), stages.stage("inner"):
        raise ValueError("boom")
    inner, outer = _lines(log.getvalue())
    assert inner["stage"] == "outer/inner" and inner["failed"] is True
    assert outer["stage"] == "outer" and outer["failed"] is True


def test_the_cli_flag_logs_to_stderr_and_leaves_stdout_one_json_object(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"start_date": OUTPUT_START.isoformat()}), encoding="utf-8")
    code = main(
        [
            "--format",
            "json",
            "--log-stages",
            "compute",
            "--from",
            OUTPUT_START.isoformat(),
            "--to",
            OUTPUT_END.isoformat(),
            "--fixture",
            str(GOLDEN),
            "--sic-map",
            str(SIC),
            "--industry-map",
            str(IND),
            "--config",
            str(cfg),
            "--state-dir",
            str(tmp_path / "state"),
            "--out",
            str(tmp_path / "out"),
            "--allow-dirty",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["status"] == "ok"  # stdout: exactly the result
    assert "fu-stage" not in captured.out
    assert any(line["stage"] == "run" for line in _lines(captured.err))


def test_the_environment_variable_turns_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(stages.ENV, "0")
    stages.enable_from_environment()
    assert not stages.enabled()
    monkeypatch.setenv(stages.ENV, "1")
    stages.enable_from_environment()
    assert stages.enabled()
