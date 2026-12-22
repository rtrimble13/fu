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

The rest of the audit's minor findings, in 0.29.0 (the owner deferred them from 0.28.0):

- R2-2: a descriptor listed twice in a model file collapsed in the hashed document but
  counted twice in the exposure, so two configurations with different numbers had one
  ``config_hash`` and one run id; a model file with ``config_hash: null`` was not
  checked at all.
- R2-3: ``cumulative_return_year`` was compounded over the run's own sessions in each
  year and dated, so a monthly chunk or a nightly run wrote a value that was not the
  year's (ADR 0008, amendment 2026-12-03, decision 2).
- R2-4: the run-level ``winsor_hit_rate_mean`` averaged a style's descriptors, while the
  judged per-date ``winsor_hit_rate`` takes the highest.
- R2-7: a descriptor's ``definition_version`` never reached the model hash.
- R2-8: reproducing a later chunk with the wrong configuration exited 3 at the state's
  hash check, not 6 (a mismatch), as the runbook says.

Each of those tests failed on 0.28.0, except the ones marked as guarding what must not
change (version 4's hash, and the earlier diagnostics configurations' computations).
"""

from __future__ import annotations

import fcntl
import json
import subprocess
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import fu.descriptors as desc
from fu.artifacts.writer import ArtifactWriter
from fu.census import gate
from fu.cli import main
from fu.diagnostics.factor import DEFAULT_DIAGNOSTICS
from fu.errors import ExitCode, FuError, InputError, ReproductionMismatch
from fu.industries import load_industry_map, load_sic_map
from fu.library import (
    BUILTIN,
    ModelFile,
    check_model_hash,
    config_from_dict,
    config_to_dict,
    load_model_file,
    model_hash,
)
from fu.model import US_EQUITY_V1, Style
from fu.reproduce import reproduce
from fu.run import RunResult, backfill, code_version, compute_run, model_entry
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


# -- R2-2 --------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
V4 = ROOT / "models" / "us_equity_v1-4.json"
V4_HASH = "5f1f2e35bddaac39d0a578e57df772db3b5d85ae2a98387feaa24dacaa52c9a7"


def _repo_maps() -> tuple[Any, Any]:
    return (
        load_sic_map(ROOT / "maps" / "siccodes49.txt"),
        load_industry_map(ROOT / "maps" / "industry_map.csv"),
    )


def _edited_v4(tmp_path: Path, edit: Any) -> Path:
    doc = json.loads(V4.read_text(encoding="utf-8"))
    edit(doc)
    path = tmp_path / "us_equity_v1-4.json"
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


def test_a_model_file_listing_a_descriptor_twice_is_refused(tmp_path: Path) -> None:
    """The audit's reproduction: Earnings Yield as cash_flow_to_price 0.25,
    earnings_to_price 0.75, cash_flow_to_price 0.25 hashed as version 4 (5f1f2e35)."""

    def repeat(doc: dict[str, Any]) -> None:
        style = next(s for s in doc["config"]["styles"] if s["code"] == "earnings_yield")
        style["descriptors"] = [
            ["cash_flow_to_price", 0.25],
            ["earnings_to_price", 0.75],
            ["cash_flow_to_price", 0.25],
        ]

    with pytest.raises(InputError, match="cash_flow_to_price more than once"):
        load_model_file(_edited_v4(tmp_path, repeat))


def test_a_style_listing_a_descriptor_twice_is_refused_by_any_route() -> None:
    with pytest.raises(ValueError, match="more than once"):
        Style("leverage", (("market_leverage", 0.5), ("market_leverage", 0.5)))
    doc = config_to_dict(US_EQUITY_V1)
    style = next(s for s in doc["styles"] if s["code"] == "growth")
    style["descriptors"] = [["sales_growth", 0.5], ["sales_growth", 0.5]]
    with pytest.raises(InputError, match="sales_growth more than once"):
        config_from_dict(doc)


def test_a_model_file_with_no_config_hash_is_refused(tmp_path: Path) -> None:
    """The audit's reproduction: a changed setting with ``config_hash: null`` loaded
    without any check."""

    def unhashed(doc: dict[str, Any]) -> None:
        doc["config"]["winsor_mads"] = 4.0
        doc["config_hash"] = None

    with pytest.raises(InputError, match="no config_hash"):
        load_model_file(_edited_v4(tmp_path, unhashed))


def test_only_a_built_in_model_may_go_unhashed() -> None:
    sic, ind = _repo_maps()
    builtin = ModelFile(BUILTIN[("us_equity_v1", "1")], status="published")
    assert check_model_hash(builtin, sic, ind) == model_hash(builtin.config, sic, ind)
    edited = ModelFile(replace(US_EQUITY_V1, winsor_mads=4.0), status="published")
    with pytest.raises(InputError, match="no config_hash"):
        check_model_hash(edited, sic, ind)


# -- R2-7 --------------------------------------------------------------------------


def test_a_descriptors_definition_version_reaches_the_model_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bumping a descriptor's version, as fu.descriptors prescribes for a changed
    definition, left config_hash unchanged: a published version could change its
    numbers under its old hash."""
    sic, ind = _repo_maps()
    held = load_model_file(V4)
    before = model_hash(held.config, sic, ind)
    bumped = replace(desc.REGISTRY["book_to_price"], definition_version="2")
    monkeypatch.setitem(desc.REGISTRY, "book_to_price", bumped)
    after = model_hash(held.config, sic, ind)
    assert after != before
    from fu.estimation import model_factors
    from fu.run import bind_maps

    bound = bind_maps(held.config, sic, ind)
    entry = model_entry(bound, model_factors(bound, ind.industries))
    versions = {f["code"]: f["definition_version"] for f in entry["factors"]}
    assert versions["value"] == "book_to_price=2"
    assert {v for c, v in versions.items() if c != "value"} == {"1"}
    # and the published file is now refused as edited, which it is in effect
    with pytest.raises(InputError, match="the file was edited"):
        check_model_hash(held, sic, ind)


def test_a_multi_descriptor_style_names_every_descriptors_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fu.run import style_definition_version

    liquidity = US_EQUITY_V1.style("liquidity")
    assert style_definition_version(liquidity) == "1"
    monkeypatch.setitem(
        desc.REGISTRY, "stoq", replace(desc.REGISTRY["stoq"], definition_version="3")
    )
    assert style_definition_version(liquidity) == "stom=1,stoq=3,stoa=1"
    with pytest.raises(InputError, match="not registered"):
        style_definition_version(Style("x", (("no_such_descriptor", 1.0),)))


def test_definition_versions_at_1_keep_version_4s_hash_and_document() -> None:
    """Guards what must not change: with every descriptor at "1" the document is byte
    for byte the one version 4 was published with (it held the constant "1")."""
    sic, ind = _repo_maps()
    held = load_model_file(V4)
    assert {d.definition_version for d in desc.REGISTRY.values()} == {"1"}
    assert check_model_hash(held, sic, ind) == V4_HASH
    from fu.estimation import model_factors
    from fu.run import bind_maps

    bound = bind_maps(held.config, sic, ind)
    entry = model_entry(bound, model_factors(bound, ind.industries))
    assert {f["definition_version"] for f in entry["factors"]} == {"1"}
    registry = json.loads(
        (ROOT / "models" / "us_equity_v1-4.registry.json").read_text(encoding="utf-8")
    )
    assert registry["models"][0]["config_hash"] == V4_HASH
    assert [f["definition_version"] for f in registry["models"][0]["factors"]] == [
        f["definition_version"] for f in entry["factors"]
    ]


# -- R2-8 --------------------------------------------------------------------------


def test_reproducing_a_later_chunk_with_another_configuration_is_a_mismatch(
    tmp_path: Path,
) -> None:
    chunks = _backfill(CONFIG, tmp_path)
    other = replace(CONFIG, winsor_mads=3.0)
    for chunk in chunks:  # the first starts the model; the second reads stored state
        manifest = tmp_path / "out" / chunk["run_id"] / "manifest.json"
        with pytest.raises(ReproductionMismatch) as err:
            reproduce(
                manifest,
                golden_source(),
                other,
                load_sic_map(SIC),
                load_industry_map(IND),
                tmp_path / "state",
            )
        assert err.value.exit_code == ExitCode.REPRODUCTION_MISMATCH == 6
        assert any("configuration hashes to" in p for p in err.value.context["problems"])
    # the right configuration still reproduces the later chunk
    report = reproduce(
        tmp_path / "out" / chunks[1]["run_id"] / "manifest.json",
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        tmp_path / "state",
    )
    assert report["same_run_id"]


# -- R2-3 and R2-4: the diagnostics (configuration version 4) -------------------------

#: A model that starts in 2019, so a run can hold a whole year and cross into the next.
YEAR_START = date(2019, 11, 1)
YEAR_END = date(2020, 1, 31)
YEAR_CONFIG = replace(CONFIG, start_date=YEAR_START.isoformat())


def _diag(artifact: Path) -> pd.DataFrame:
    return pd.read_parquet(artifact / "diagnostic.parquet")


def _year_rows(frames: list[pd.DataFrame]) -> pd.DataFrame:
    rows = pd.concat(frames, ignore_index=True)
    rows = rows[rows["name"] == "cumulative_return_year"]
    keep = ["date", "factor_code", "value"]
    return rows[keep].sort_values(["date", "factor_code"]).reset_index(drop=True)


def _run_whole(tmp: Path, diagnostics: Any = DEFAULT_DIAGNOSTICS) -> RunResult:
    return compute_run(
        golden_source(),
        YEAR_CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        YEAR_START,
        YEAR_END,
        "backfill",
        tmp / "out",
        tmp / "state",
        diagnostics=diagnostics,
    )


@pytest.fixture(scope="module")
def whole(tmp_path_factory: pytest.TempPathFactory) -> RunResult:
    return _run_whole(tmp_path_factory.mktemp("whole"))


def test_cumulative_return_year_is_written_only_for_a_whole_year(
    whole: RunResult, tmp_path: Path
) -> None:
    """One run, yearly chunks and monthly chunks over 2019-11-01 (the model's first
    session) to 2020-01-31 write the same rows: 2019's, which every run that holds the
    whole year writes with one value; no row for 2020, which no run holds whole. On
    0.28.0 the monthly chunks wrote one row per month, each labelled as the year's."""
    one = _year_rows([_diag(whole.artifact)])
    assert set(pd.to_datetime(one["date"]).dt.year) == {2019}
    assert len(one) == len(YEAR_CONFIG.styles) + 1 + len(load_industry_map(IND).industries)

    fr = pd.read_parquet(whole.artifact / "factor_return.parquet")
    market = fr[(fr["factor_code"] == "market") & (pd.to_datetime(fr["date"]).dt.year == 2019)]
    expected = float((1.0 + market["factor_return"]).prod() - 1.0)
    got = one[one["factor_code"] == "market"]["value"].item()
    assert got == pytest.approx(expected, rel=1e-12)

    for chunk in ("year", "month"):
        report = backfill(
            golden_source(),
            YEAR_CONFIG,
            load_sic_map(SIC),
            load_industry_map(IND),
            YEAR_START,
            YEAR_END,
            tmp_path / chunk / "out",
            tmp_path / chunk / "state",
            chunk=chunk,
        )
        rows = _year_rows([_diag(tmp_path / chunk / "out" / c["run_id"]) for c in report])
        if chunk == "year":
            pd.testing.assert_frame_equal(
                rows[["date", "factor_code"]], one[["date", "factor_code"]]
            )
            np.testing.assert_allclose(rows["value"], one["value"], rtol=1e-9)
        else:
            assert rows.empty, rows  # no month holds a whole year

    # a nightly run writes none: one session is never a whole year
    daily = compute_run(
        golden_source(),
        YEAR_CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        date(2020, 2, 3),
        date(2020, 2, 3),
        "daily",
        tmp_path / "month" / "out",
        tmp_path / "month" / "state",
    )
    assert _year_rows([_diag(daily.artifact)]).empty


def test_whole_years_from_the_calendar() -> None:
    from fu.run import _whole_years

    d = date
    # starts the model, and the next session is in the next year: the year is whole
    assert _whole_years(d(2019, 11, 1), d(2019, 12, 31), None, d(2020, 1, 2)) == (2019,)
    # the calendar is not known past the last session: the year is not known to close
    assert _whole_years(d(2019, 1, 2), d(2019, 12, 31), d(2018, 12, 31), None) == ()
    # Dec 31 is the last session, the next is in January
    assert _whole_years(d(2020, 1, 2), d(2020, 12, 31), d(2019, 12, 31), d(2021, 1, 4)) == (2020,)
    # interior years are whole; a partial first and last year are not
    assert _whole_years(d(2019, 6, 3), d(2022, 3, 1), d(2019, 5, 31), d(2022, 3, 2)) == (
        2020,
        2021,
    )
    # a nightly run on a year's last session closes nothing it did not open
    assert _whole_years(d(2020, 12, 31), d(2020, 12, 31), d(2020, 12, 30), d(2021, 1, 4)) == ()


def test_winsor_hit_rate_mean_is_the_run_mean_of_the_judged_row(whole: RunResult) -> None:
    """For a style of several descriptors the run-level row averaged them (x2 to x3 below
    the judged row's mean on the golden fixture); it is now the mean of the row the
    thresholds judge, the style's highest descriptor (ADR 0008, amendment 2026-12-21)."""
    d = _diag(whole.artifact)
    daily = d[d["name"] == "winsor_hit_rate"].groupby("factor_code")["value"].mean()
    run = d[(d["name"] == "winsor_hit_rate_mean")].set_index("factor_code")["value"]
    multi = [s.code for s in YEAR_CONFIG.styles if len(s.descriptors) > 1]
    assert multi and set(daily.index) <= set(run.index)
    for code in daily.index:
        assert run[code] == pytest.approx(daily[code], rel=1e-12), code
    assert any(daily[c] > 0 for c in multi)


def test_an_earlier_diagnostics_configuration_keeps_its_computations(
    whole: RunResult, tmp_path: Path
) -> None:
    """Guards what must not change: an artifact recorded under configuration version 3
    (version 4's 1999 pilot, the nightly runs so far) reproduces with the rows it had.
    Version 3 still averages a style's descriptors and writes the partial year."""
    v3 = replace(DEFAULT_DIAGNOSTICS, version="3")
    old = _diag(_run_whole(tmp_path, v3).artifact)
    new = _diag(whole.artifact)
    assert set(pd.to_datetime(_year_rows([old])["date"]).dt.year) == {2019, 2020}
    mean = "winsor_hit_rate_mean"
    o = old[old["name"] == mean].set_index("factor_code")["value"]
    n = new[new["name"] == mean].set_index("factor_code")["value"]
    for style in YEAR_CONFIG.styles:
        if style.code not in o.index or pd.isna(o[style.code]):
            continue
        if len(style.descriptors) == 1:
            assert o[style.code] == pytest.approx(n[style.code], rel=1e-12), style.code
        else:
            assert o[style.code] <= n[style.code] + 1e-15, style.code
    rest = ~old["name"].isin([mean, "cumulative_return_year"])
    keep = ["date", "scope", "name", "factor_code"]
    a = old[rest].sort_values(keep, na_position="first").reset_index(drop=True)
    rest_n = ~new["name"].isin([mean, "cumulative_return_year"])
    b = new[rest_n].sort_values(keep, na_position="first").reset_index(drop=True)
    pd.testing.assert_frame_equal(a[keep], b[keep])
    np.testing.assert_allclose(a["value"].to_numpy(float), b["value"].to_numpy(float), rtol=1e-12)
