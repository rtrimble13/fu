"""The guards from the audit before M9's full history (fu#67; 0.28.0).

Four findings of the audit of 0.27.0, each a way a long backfill on the host could
report or keep something it should refuse:

- R2-1: a resumed ``backfill`` reported another configuration's chunks as
  ``already_done``, because the skip test never compared ``config_hash``.
- R2-5: a chunk killed without its handlers (SIGKILL, an OOM kill under
  ``MemoryMax``) left ``.run-<uuid>.partial`` behind, about 300 MB for a year, and no
  later run removed it, because the name is random on every attempt.
- R2-6: ``--allow-dirty`` was accepted for ``daily`` and ``backfill`` runs (ADR 0006
  says research only), and ``FU_GIT_SHA`` skipped the dirty check altogether, so a
  published run could name a commit that does not describe the code that ran.
- R1-3: the M0b coverage gate passed a review date whose ESTU had no cap, because the
  share was NaN and ``NaN < share`` is false.

Each test failed on 0.27.0.
"""

from __future__ import annotations

import fcntl
import json
import subprocess
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from fu.artifacts.writer import ArtifactWriter
from fu.census import gate
from fu.cli import main
from fu.errors import ExitCode, FuError, InputError
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1
from fu.run import backfill, code_version, compute_run
from golden_support import GOLDEN, OUTPUT_START, golden_source

CONFIG = replace(
    US_EQUITY_V1,
    start_date=OUTPUT_START.isoformat(),
    factor_cov_min_sessions=20,
    specific_min_obs=20,
)
SIC = GOLDEN / "siccodes_synthetic.txt"
IND = GOLDEN / "industry_map_synthetic.csv"
TWO_MONTHS_END = date(2020, 4, 30)


def _backfill(config: Any, tmp: Path, **kw: Any) -> list[dict[str, Any]]:
    return backfill(
        golden_source(),
        config,
        load_sic_map(SIC),
        load_industry_map(IND),
        OUTPUT_START,
        TWO_MONTHS_END,
        tmp / "out",
        tmp / "state",
        chunk="month",
        **kw,
    )


# -- R2-1 --------------------------------------------------------------------------


def test_a_backfill_refuses_chunks_of_another_configuration(tmp_path: Path) -> None:
    first = _backfill(CONFIG, tmp_path)
    assert [c["status"] for c in first] == ["computed", "computed"]
    # the same name and version, another configuration: a resume must not report
    # configuration A's runs as B's history
    other = replace(CONFIG, winsor_mads=3.0)
    with pytest.raises(InputError, match="configuration"):
        _backfill(other, tmp_path)
    # the same configuration still resumes as a no-op
    again = _backfill(CONFIG, tmp_path)
    assert [c["status"] for c in again] == ["already_done", "already_done"]
    assert [c["run_id"] for c in again] == [c["run_id"] for c in first]


# -- R2-5 --------------------------------------------------------------------------


def test_a_writer_removes_partials_no_live_run_holds(tmp_path: Path) -> None:
    stale = tmp_path / ".run-11111111-1111-1111-1111-111111111111.partial"
    (stale / "_parts").mkdir(parents=True)
    (stale / "_parts" / "exposure-2020-000001.parquet").write_bytes(b"x" * 1000)
    # a partial a live run holds: its lock is taken
    live = tmp_path / ".run-22222222-2222-2222-2222-222222222222.partial"
    (live / "_parts").mkdir(parents=True)
    held = (tmp_path / f"{live.name}.lock").open("a")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # what is not fu's own partial stays, whatever it is
    published = tmp_path / "run-33333333"
    published.mkdir()
    (published / "manifest.json").write_text("{}")
    others = [tmp_path / ".notes.partial", tmp_path / ".run-x.partial.keep", tmp_path / "x.txt"]
    others[0].mkdir()
    others[1].mkdir()
    others[2].write_text("keep")
    try:
        writer = ArtifactWriter(tmp_path, "run-44444444", "m.1")
        assert not stale.exists()
        assert not (tmp_path / f"{stale.name}.lock").exists()
        assert live.exists()
        assert published.exists() and all(p.exists() for p in others)
        writer.abandon()
        assert not writer.partial.exists()
        assert not (tmp_path / f"{writer.partial.name}.lock").exists()
    finally:
        held.close()


def test_two_writers_in_one_directory_leave_each_other_alone(tmp_path: Path) -> None:
    a = ArtifactWriter(tmp_path, "run-aaaa", "m.1")
    b = ArtifactWriter(tmp_path, "run-bbbb", "m.1")
    assert a.partial.exists() and b.partial.exists()
    a.abandon()
    b.abandon()


def test_a_killed_runs_partial_is_gone_after_the_next_run(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    killed = out / ".run-55555555-5555-5555-5555-555555555555.partial"
    (killed / "_parts").mkdir(parents=True)
    compute_run(
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        OUTPUT_START,
        TWO_MONTHS_END,
        "backfill",
        out,
        tmp_path / "state",
    )
    assert not killed.exists()
    assert not list(out.glob(".run-*"))  # neither partials nor locks remain


# -- R2-6 --------------------------------------------------------------------------

SHA_A = "a" * 40
SHA_B = "b" * 40


def _fake_git(head: str, dirty: bool) -> Any:
    def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "rev-parse" in cmd:
            out = head + "\n"
        elif "status" in cmd:
            out = " M src/fu/estimation.py\n" if dirty else ""
        else:  # pragma: no cover - code_version runs only these two
            raise AssertionError(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    return run


@pytest.mark.real_checkout
def test_fu_git_sha_does_not_skip_the_dirty_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FU_GIT_SHA", SHA_A)
    monkeypatch.setattr("fu.run.subprocess.run", _fake_git(SHA_A, dirty=True))
    with pytest.raises(FuError, match="uncommitted"):
        code_version()
    # research may still run dirty, as before
    assert code_version(allow_dirty=True)[1] == SHA_A


@pytest.mark.real_checkout
def test_fu_git_sha_must_name_the_checkouts_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FU_GIT_SHA", SHA_B)
    monkeypatch.setattr("fu.run.subprocess.run", _fake_git(SHA_A, dirty=False))
    with pytest.raises(FuError, match="FU_GIT_SHA"):
        code_version()


@pytest.mark.real_checkout
def test_fu_git_sha_is_the_commit_where_there_is_no_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_git(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(128, cmd, stderr="not a git repository")

    monkeypatch.setenv("FU_GIT_SHA", SHA_B)
    monkeypatch.setattr("fu.run.subprocess.run", no_git)
    assert code_version()[1] == SHA_B


@pytest.mark.parametrize("run_type", ["daily", "backfill"])
def test_allow_dirty_is_refused_outside_research(run_type: str, tmp_path: Path) -> None:
    with pytest.raises(InputError, match="research"):
        compute_run(
            golden_source(),
            CONFIG,
            load_sic_map(SIC),
            load_industry_map(IND),
            OUTPUT_START,
            TWO_MONTHS_END,
            run_type,
            tmp_path / "out",
            tmp_path / "state",
            allow_dirty=True,
        )
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_a_backfill_with_allow_dirty_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="research"):
        _backfill(CONFIG, tmp_path, allow_dirty=True)


def test_the_cli_backfill_refuses_allow_dirty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "--format",
            "json",
            "backfill",
            "--from",
            OUTPUT_START.isoformat(),
            "--to",
            TWO_MONTHS_END.isoformat(),
            "--fixture",
            str(GOLDEN),
            "--sic-map",
            str(SIC),
            "--industry-map",
            str(IND),
            "--state-dir",
            str(tmp_path / "state"),
            "--out",
            str(tmp_path / "out"),
            "--allow-dirty",
        ]
    )
    assert code == ExitCode.INPUT
    error = json.loads(capsys.readouterr().out)["error"]
    assert "research" in error["message"]


# -- R1-3 --------------------------------------------------------------------------


def test_the_coverage_gate_fails_a_review_date_with_no_estu_cap() -> None:
    coverage = pd.DataFrame(
        {
            "date": ["2001-01-31", "2001-02-28", "2001-03-30"],
            "classified_cap_share": [0.999, None, 0.998],
            "carried_back_cap_share": [0.01, None, 0.01],
        }
    )
    result = gate(coverage, date(2001, 1, 1), share=0.95)
    assert result["passed"] is False
    assert [d["date"] for d in result["dates_below"]] == ["2001-02-28"]
    assert result["dates_below"][0]["classified_cap_share"] is None
    assert result["lowest"] == {"date": "2001-02-28", "classified_cap_share": None}


def test_the_coverage_gate_still_passes_when_every_date_has_cap() -> None:
    coverage = pd.DataFrame(
        {
            "date": ["2001-01-31", "2001-02-28"],
            "classified_cap_share": [0.999, 0.97],
            "carried_back_cap_share": [0.01, 0.02],
        }
    )
    result = gate(coverage, date(2001, 1, 1), share=0.95)
    assert result["passed"] is True and result["dates_below"] == []
    assert result["lowest"] == {"date": "2001-02-28", "classified_cap_share": 0.97}
