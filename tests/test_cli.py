"""The CLI's interface: version, JSON output, and the exit-code table (ADR 0010)."""

from __future__ import annotations

import json
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

import fu
from fu.cli import build_parser, main
from fu.errors import ExitCode

FIXTURE = Path(__file__).parent / "fixtures" / "factor-manifest.example.json"


def test_exit_code_table_is_the_documented_one() -> None:
    assert {c.name: int(c) for c in ExitCode} == {
        "OK": 0,
        "ERROR": 1,
        "USAGE": 2,
        "INPUT": 3,
        "OUTPUT_INVALID": 4,
        "THRESHOLD": 5,
        "REPRODUCTION_MISMATCH": 6,
    }


def test_source_metadata_and_installed_command_agree_on_the_version() -> None:
    assert metadata.version("fu") == fu.__version__
    out = subprocess.run(
        [sys.executable, "-m", "fu.cli", "--version"], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == fu.__version__


def test_json_mode_prints_one_object_on_success(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--format", "json", "manifest", "validate", str(FIXTURE)]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "ok"
    assert payload["command"] == "manifest validate"
    assert payload["fu_version"] == fu.__version__
    assert payload["rows"] == 10677
    assert captured.err == ""


def test_invalid_input_exits_3_and_lists_the_problems(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = json.loads(FIXTURE.read_text())
    manifest["run_type"] = "weekly"
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    assert main(["--format", "json", "manifest", "validate", str(path)]) == ExitCode.INPUT
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "manifest_invalid"
    assert any("run_type" in p for p in payload["error"]["problems"])


def test_usage_error_exits_2() -> None:
    with pytest.raises(SystemExit) as caught:
        main(["no-such-command"])
    assert caught.value.code == ExitCode.USAGE


#: Every command ADR 0010 fixes; all built since M10.
COMMANDS = (
    ("manifest", "validate"),
    ("compute",),
    ("backfill",),
    ("run", "reproduce"),
    ("registry", "export"),
    ("diagnose",),
    ("factor", "evaluate"),
    ("factor", "add"),
    ("factor", "retire"),
    ("model", "new"),
    ("model", "publish"),
    ("index", "rebuild"),
    ("macro", "series"),
    ("macro", "betas"),
    ("macro", "predict"),
    ("macro", "premia"),
)


@pytest.mark.parametrize("path", COMMANDS)
def test_every_fixed_command_is_built_and_refuses_unknown_arguments(
    path: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    help_text = build_parser().format_help()
    assert "not built" not in help_text
    with pytest.raises(SystemExit) as caught:
        main(["--format", "json", *path, "--no-such-option"])
    assert caught.value.code == ExitCode.USAGE
