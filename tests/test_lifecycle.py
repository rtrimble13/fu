"""The factor lifecycle (M10; ADR 0009, amendment): add, retire, new model, index rebuild.

What can silently produce a wrong number here: a research factor that changes a
published model's hash, an existing style's exposure moved by adding a style, a
research descriptor that looks ahead, a predecessor version rewritten, a factor
retired out of the production model, an index level that no longer follows its
factor returns. Each has a test; so do the refusals and the CLI's JSON and exit codes.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from jsonschema import Draft202012Validator

from fu import descriptors as desc
from fu.artifacts.registry import registry_schema
from fu.cli import main
from fu.errors import ExitCode
from fu.industries import load_industry_map, load_sic_map
from fu.library import (
    FactorDefinition,
    factor_history,
    load_descriptor_module,
    model_hash,
)
from fu.model import US_EQUITY_V1, Style
from fu.run import registry_json
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_rows, golden_source

SIC = GOLDEN / "siccodes_synthetic.txt"
IND = GOLDEN / "industry_map_synthetic.csv"
MAPS = ["--sic-map", str(SIC), "--industry-map", str(IND)]
MODULE = Path(__file__).resolve().parent / "fixtures" / "research" / "medium_term_trend.py"
CODE = "medium_term_trend"
#: The settings the golden window needs for a run (as tests/test_run.py's CONFIG).
#: The library's descriptors, as registered by fu.descriptors itself (captured before any
#: research module registers more).
LIBRARY = frozenset(
    code for code, d in desc.REGISTRY.items() if d.compute.__module__ == "fu.descriptors"
)
RUN_SETS = [
    "--set",
    f"start_date={OUTPUT_START.isoformat()}",
    "--set",
    "factor_cov_min_sessions=20",
    "--set",
    "specific_min_obs=20",
]


def fu(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    """Run ``fu --format json ARGS``: (exit status, the one JSON object printed)."""
    status = main(["--format", "json", *args])
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1, out  # exactly one object on stdout
    payload: dict[str, Any] = json.loads(lines[0])
    assert payload["status"] == ("ok" if status == 0 else "error")
    return status, payload


def maps() -> tuple[Any, Any]:
    return load_sic_map(SIC), load_industry_map(IND)


def v1_hash() -> str:
    doc = json.loads(registry_json(US_EQUITY_V1, *maps()))
    return str(doc["models"][0]["config_hash"])


def research_factor() -> FactorDefinition:
    name, sha, _ = load_descriptor_module(MODULE)
    return FactorDefinition(
        code=CODE,
        name="Medium Term Trend",
        factor_family="style",
        descriptors=((CODE, 1.0),),
        module=(name, sha),
    )


@pytest.fixture
def added(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    """``fu factor add`` of the research factor, its history computed on the fixture."""
    out = tmp_path / "factor"
    status, payload = fu(
        capsys,
        "factor",
        "add",
        CODE,
        "--descriptor",
        CODE,
        "--from-module",
        str(MODULE),
        "--out",
        str(out),
        "--from",
        "2020-04-01",
        "--to",
        "2020-04-30",
        "--fixture",
        str(GOLDEN),
        *MAPS,
    )
    assert status == ExitCode.OK, payload
    return out


# ---------------------------------------------------------------------------
# fu factor add
# ---------------------------------------------------------------------------
def test_add_exports_the_research_factor_and_leaves_the_production_hash(
    added: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = v1_hash()
    doc = json.loads((added / "registry.json").read_text())
    assert not list(Draft202012Validator(registry_schema()).iter_errors(doc))
    assert doc["models"] == []  # a factors-only file: a sync changes no model version
    (row,) = doc["factors"]
    assert row["code"] == CODE and row["status"] == "research"
    assert row["inputs"]["fields"] == ["prices.total_return"]
    assert row["lookback_sessions"] == 84
    assert row["first_observed_date"] is None  # measured over the full history only
    # The production model: unchanged in code, in hash, and in its registry export.
    assert CODE not in {s.code for s in US_EQUITY_V1.styles}
    assert v1_hash() == before
    status, exported = fu(capsys, "registry", "export", *MAPS)
    assert status == 0 and exported["config_hash"] == before
    assert {p.name for p in added.iterdir()} == {
        "factor.json",
        "registry.json",
        "descriptors.parquet",
        "candidate.parquet",
        MODULE.name,
    }
    candidate = pq.read_table(added / "candidate.parquet").to_pandas()
    assert list(candidate.columns) == ["date", "security_id", "value"]
    assert candidate["value"].notna().all() and len(candidate) > 0


def test_add_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "factor"
    status, payload = fu(
        capsys,
        "factor", "add", CODE, "--descriptor", CODE,
        "--from-module", str(MODULE), "--out", str(out), "--dry-run",
    )  # fmt: skip
    assert status == 0 and payload["dry_run"] is True and payload["files"] == []
    assert not out.exists()


def test_add_refuses_an_input_fu_does_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = tmp_path / "vwap_gap.py"
    module.write_text(
        "import numpy as np\n"
        "from fu.descriptors import descriptor\n"
        "@descriptor('vwap_gap_test', ('prices.vwap',), 0)\n"
        "def f(ctx):\n"
        "    return np.zeros((len(ctx.out_rows), ctx.frame.shape[1]))\n"
    )
    status, payload = fu(
        capsys,
        "factor", "add", "vwap_gap_test", "--descriptor", "vwap_gap_test",
        "--from-module", str(module), "--out", str(tmp_path / "out"),
    )  # fmt: skip
    assert status == ExitCode.INPUT
    assert "prices.vwap" in payload["error"]["message"]
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "args,code",
    [
        (["size", "--descriptor", "log_cap"], ExitCode.INPUT),  # already a style of v1
        (["Bad-Code", "--descriptor", "log_cap"], ExitCode.USAGE),
        (["ind_tech", "--descriptor", "log_cap"], ExitCode.USAGE),
        (["two", "--descriptor", "log_cap:0.5", "--descriptor", "stom:0.4"], ExitCode.USAGE),
        (["nope", "--descriptor", "no_such_descriptor"], ExitCode.INPUT),
        (["early", "--descriptor", "log_cap", "--from", "2020-04-01"], ExitCode.USAGE),
    ],
)
def test_add_refusals(
    args: list[str], code: ExitCode, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, _ = fu(capsys, "factor", "add", *args, "--out", str(tmp_path / "o"), *MAPS)
    assert status == code
    assert not (tmp_path / "o").exists()


def test_a_library_descriptor_makes_a_library_factor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, payload = fu(
        capsys,
        "factor", "add", "turnover_blend", "--descriptor", "stom:0.25",
        "--descriptor", "stoa:0.75", "--family", "technical", "--out", str(tmp_path / "o"),
    )  # fmt: skip
    assert status == 0
    assert payload["definition_ref"] == "fu.descriptors.stom+stoa"
    row = json.loads((tmp_path / "o" / "registry.json").read_text())["factors"][0]
    assert row["factor_family"] == "technical" and row["lookback_sessions"] == 252


def test_adding_a_style_moves_no_other_style() -> None:
    """The research path's premise: the candidate is what it would be in a new version."""
    factor = research_factor()
    research = replace(
        US_EQUITY_V1,
        styles=US_EQUITY_V1.styles + (factor.style(),),
        descriptor_modules=(factor.module,),  # type: ignore[arg-type]
    )
    base = golden_rows()
    with_it = golden_rows(config=research)
    for style in US_EQUITY_V1.styles:
        for prefix in ("t_", "x_"):
            col = prefix + style.code
            pd.testing.assert_series_equal(with_it[col], base[col], check_exact=True)
    low = (1 << len(US_EQUITY_V1.styles)) - 1
    assert (with_it["imputed_mask"] & low).equals(base["imputed_mask"])
    history = factor_history(
        factor,
        US_EQUITY_V1,
        source=golden_source(),
        sic_map=load_sic_map(SIC),
        industry_map=load_industry_map(IND),
        start=OUTPUT_START,
        end=OUTPUT_END,
    )
    expected = with_it[["date", "security_id", f"t_{CODE}"]].dropna()
    got = history["candidate"]
    np.testing.assert_array_equal(got["value"].to_numpy(), expected[f"t_{CODE}"].to_numpy())


def test_the_research_descriptor_does_not_look_ahead() -> None:
    """The leakage test (test strategy, section 3), extended to the research factor.

    ``tests/test_golden.py`` perturbs every input after the cut; the research factor's
    descriptors and candidate exposure up to the cut must not move. A new factor's
    input path joins this test in the change that adds it (CLAUDE.md, invariant 1).
    """
    from test_golden import CUT, _perturbed

    factor = research_factor()
    kw: dict[str, Any] = {
        "sic_map": load_sic_map(SIC),
        "industry_map": load_industry_map(IND),
        "start": OUTPUT_START,
        "end": OUTPUT_END,
    }
    base = factor_history(factor, US_EQUITY_V1, source=golden_source(), **kw)
    moved = factor_history(factor, US_EQUITY_V1, source=_perturbed(), **kw)
    cut = pd.Timestamp(CUT)
    for key in ("descriptors", "candidate"):
        a = base[key][base[key]["date"] <= cut].reset_index(drop=True)
        b = moved[key][moved[key]["date"] <= cut].reset_index(drop=True)
        pd.testing.assert_frame_equal(b, a, check_exact=True)
    late_a = base["descriptors"][base["descriptors"]["date"] > cut][CODE]
    late_b = moved["descriptors"][moved["descriptors"]["date"] > cut][CODE]
    assert not late_a.equals(late_b)  # the perturbation is real


def test_the_research_descriptor_by_hand() -> None:
    """One value worked from the fixture's prices: 63 log returns ending 21 sessions back."""
    factor = research_factor()
    history = factor_history(
        factor,
        US_EQUITY_V1,
        source=golden_source(),
        sic_map=load_sic_map(SIC),
        industry_map=load_industry_map(IND),
        start=date(2020, 5, 1),
        end=date(2020, 5, 29),
    )
    raw = history["descriptors"]
    sec = int(raw["security_id"].iloc[0])
    day = pd.Timestamp("2020-05-29")
    got = float(raw[(raw["security_id"] == sec) & (raw["date"] == day)][CODE].iloc[0])
    sessions = pq.read_table(GOLDEN / "rates.parquet").column("date").to_pylist()
    i = sessions.index(day.date())
    window = sessions[i - 20 - 63 : i - 20]  # the 63 sessions ending 21 sessions back
    assert len(window) == 63 and window[-1] == sessions[i - 21]
    prices = pq.read_table(GOLDEN / "prices.parquet").to_pandas()
    mine = prices[prices["security_id"] == sec].set_index("trade_date")["total_return"]
    returns = [mine.get(d) for d in window]
    present = [r for r in returns if r is not None and np.isfinite(r)]
    assert len(present) >= 32
    assert got == pytest.approx(sum(np.log1p(r) for r in present), rel=1e-12)


# ---------------------------------------------------------------------------
# fu model new / fu model publish
# ---------------------------------------------------------------------------
def test_model_new_hashes_anew_and_leaves_the_predecessor(
    added: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = v1_hash()
    v2 = tmp_path / "models" / "v2.json"
    status, made = fu(
        capsys,
        "model", "new", "--from", "us_equity_v1@1", "--version", "2",
        "--add", str(added / "factor.json"), *MAPS, "--out", str(v2),
    )  # fmt: skip
    assert status == 0, made
    assert made["predecessor"] == {"name": "us_equity_v1", "version": "1", "config_hash": before}
    assert made["config_hash"] != before and v1_hash() == before
    assert made["styles"][-1] == CODE and made["model_status"] == "draft"
    assert (v2.parent / MODULE.name).read_bytes() == MODULE.read_bytes()  # moves with it
    doc = json.loads((tmp_path / "models" / "v2.registry.json").read_text())
    assert not list(Draft202012Validator(registry_schema()).iter_errors(doc))
    (model,) = doc["models"]
    assert model["status"] == "draft" and model["config_hash"] == made["config_hash"]
    status_of = {f["code"]: f["status"] for f in doc["factors"]}
    assert status_of[CODE] == "candidate" and status_of["growth"] == "active"
    research = next(f for f in doc["factors"] if f["code"] == CODE)
    assert research["definition_ref"].startswith("research:")

    # A version made from a model file leaves that file byte for byte.
    held = v2.read_bytes()
    v3 = tmp_path / "models" / "v3.json"
    status, again = fu(
        capsys,
        "model", "new", "--from", str(v2), "--version", "3", "--remove", "growth",
        *MAPS, "--out", str(v3),
    )  # fmt: skip
    assert status == 0, again
    assert v2.read_bytes() == held
    assert again["config_hash"] not in (before, made["config_hash"])
    assert "growth" not in again["styles"] and CODE in again["styles"]
    # The file reloads to the hash it was written with.
    from fu.library import load_model_file

    assert model_hash(load_model_file(v3).config, *maps()) == again["config_hash"]


def test_a_published_version_is_never_edited(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v2 = tmp_path / "v2.json"
    args = ["model", "new", "--from", "us_equity_v1@1", *MAPS]
    assert fu(capsys, *args, "--version", "2", "--remove", "growth", "--out", str(v2))[0] == 0
    # Redrafting a draft is allowed; publishing needs --yes; then the file is frozen.
    assert fu(capsys, *args, "--version", "2", "--remove", "leverage", "--out", str(v2))[0] == 0
    assert fu(capsys, "model", "publish", str(v2))[0] == ExitCode.USAGE
    status, dry = fu(capsys, "model", "publish", str(v2), "--dry-run")
    assert status == 0 and json.loads(v2.read_text())["status"] == "draft"
    status, done = fu(capsys, "model", "publish", str(v2), "--yes")
    assert status == 0 and done["model_status"] == "published"
    held = v2.read_bytes()
    status, payload = fu(capsys, *args, "--version", "2", "--remove", "growth", "--out", str(v2))
    assert status == ExitCode.INPUT and "published" in payload["error"]["message"]
    status, payload = fu(
        capsys, "model", "new", "--from", str(v2), "--version", "2", *MAPS,
        "--set", "winsor_mads=4.0", "--out", str(tmp_path / "x.json"),
    )  # fmt: skip
    assert status == ExitCode.INPUT and "never edited" in payload["error"]["message"]
    assert fu(capsys, "model", "publish", str(v2), "--yes")[0] == ExitCode.INPUT
    # A published model file runs as itself: --config cannot override it.
    status, payload = fu(
        capsys, "registry", "export", *MAPS, "--model-file", str(v2), "--config", str(v2)
    )
    assert status == ExitCode.USAGE
    status, exported = fu(capsys, "registry", "export", *MAPS, "--model-file", str(v2))
    assert status == 0 and exported["registry"]["models"][0]["status"] == "published"
    assert v2.read_bytes() == held


@pytest.mark.parametrize(
    "extra,code",
    [
        ([], ExitCode.INPUT),  # the same configuration is the same model version
        (["--remove", "size"], ExitCode.INPUT),  # the imputation anchor
        (["--remove", "beta"], ExitCode.INPUT),  # residual volatility is orthogonal to it
        (["--remove", "no_such"], ExitCode.INPUT),
        (["--set", "no_such=1"], ExitCode.USAGE),
        (["--set", "winsor_mads=wide"], ExitCode.USAGE),
        (["--set", "styles=1"], ExitCode.USAGE),
    ],
)
def test_model_new_refusals(
    extra: list[str], code: ExitCode, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "m.json"
    status, _ = fu(
        capsys,
        "model", "new", "--from", "us_equity_v1@1", "--version", "9", *MAPS,
        "--out", str(out), *extra,
    )  # fmt: skip
    assert status == code
    assert not out.exists()


def test_a_changed_research_module_is_refused(
    added: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v2 = tmp_path / "v2.json"
    args = ["--from", "us_equity_v1@1", "--version", "2", *MAPS]
    assert fu(capsys, "model", "new", *args, "--add", str(added / "factor.json"),
              "--out", str(v2))[0] == 0  # fmt: skip
    module = added / MODULE.name  # under the model file's directory: referenced, not copied
    module.write_text(module.read_text() + "\n# edited\n")
    status, payload = fu(capsys, "registry", "export", *MAPS, "--model-file", str(v2))
    assert status == ExitCode.INPUT and "has changed" in payload["error"]["message"]


# ---------------------------------------------------------------------------
# fu factor retire
# ---------------------------------------------------------------------------
def test_retire_refuses_a_factor_of_the_production_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(registry_json(US_EQUITY_V1, *maps()))
    base = ["factor", "retire", "growth", "--registry", str(registry)]
    prod = ["--production-model", "us_equity_v1@1"]
    status, payload = fu(capsys, *base, "--status", "retired", *prod)
    assert status == ExitCode.INPUT and "production model" in payload["error"]["message"]

    # With a version made without it: deprecated now, retired once that is production.
    v2 = tmp_path / "v2.json"
    assert fu(capsys, "model", "new", "--from", "us_equity_v1@1", "--version", "2",
              "--remove", "growth", *MAPS, "--out", str(v2))[0] == 0  # fmt: skip
    with_v2 = [*prod, "--replacement-model", str(v2)]
    assert fu(capsys, *base, "--status", "retired", *with_v2)[0] == ExitCode.INPUT
    out = tmp_path / "retire.json"
    status, done = fu(capsys, *base, "--status", "deprecated", *with_v2, "--out", str(out))
    assert status == 0 and done["factor_status"] == "deprecated"
    doc = json.loads(out.read_text())
    assert doc["models"] == [] and [f["status"] for f in doc["factors"]] == ["deprecated"]
    assert not list(Draft202012Validator(registry_schema()).iter_errors(doc))
    # Once v2 is production, growth is no longer in it, and retires.
    status, done = fu(
        capsys, "factor", "retire", "growth", "--registry", str(out), "--status", "retired",
        "--production-model", str(v2), "--dry-run", "--out", str(tmp_path / "r2.json"),
    )  # fmt: skip
    assert status == 0 and done["factor_status_was"] == "deprecated"
    assert not (tmp_path / "r2.json").exists()

    # A replacement that still has the factor, or was not made from production: refused.
    v3 = tmp_path / "v3.json"
    assert fu(capsys, "model", "new", "--from", "us_equity_v1@1", "--version", "3",
              "--remove", "leverage", *MAPS, "--out", str(v3))[0] == 0  # fmt: skip
    status, _ = fu(capsys, *base, "--status", "deprecated", *prod, "--replacement-model", str(v3))
    assert status == ExitCode.INPUT


def test_retire_a_research_factor_and_never_purge(
    added: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["factor", "retire", CODE, "--registry", str(added / "registry.json")]
    prod = ["--production-model", "us_equity_v1@1"]
    status, done = fu(capsys, *base, "--status", "retired", *prod)
    assert status == 0 and done["factor_status_was"] == "research"
    assert done["registry"]["factors"][0]["status"] == "retired"
    assert "fafnir factor purge" in done["hard_purge"]
    status, payload = fu(capsys, *base, "--status", "retired", *prod, "--purge")
    assert status == ExitCode.USAGE
    assert any("fafnir factor purge" in p for p in payload["error"]["problems"])


# ---------------------------------------------------------------------------
# fu index rebuild
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    """Two contiguous runs of the golden window (the second from the first's state)."""
    from fu.model import US_EQUITY_V1 as V1
    from fu.run import compute_run

    tmp = tmp_path_factory.mktemp("runs")
    config = replace(
        V1,
        start_date=OUTPUT_START.isoformat(),
        factor_cov_min_sessions=20,
        specific_min_obs=20,
    )
    sic_map, industry_map = maps()
    out: list[Path] = []
    for start, end in ((OUTPUT_START, date(2020, 4, 30)), (date(2020, 5, 1), OUTPUT_END)):
        result = compute_run(
            golden_source(),
            config,
            sic_map,
            industry_map,
            start,
            end,
            "research",
            tmp / "out",
            tmp / "state",
            allow_dirty=True,
        )
        out.append(result.artifact)
    return out


def test_index_rebuild_reproduces_the_runs_levels_exactly(
    runs: list[Path], capsys: pytest.CaptureFixture[str]
) -> None:
    status, payload = fu(capsys, "index", "rebuild", *map(str, runs))
    assert status == 0, payload
    assert payload["mismatches"] == 0
    levels = pd.concat([pq.read_table(r / "index_level.parquet").to_pandas() for r in runs])
    assert payload["levels_checked"] == len(levels) - payload["factors"]
    assert payload["factors"] == levels["factor_code"].nunique()
    # The order given does not matter; the second run alone chains from its first level.
    assert fu(capsys, "index", "rebuild", *map(str, reversed(runs)))[0] == 0
    assert fu(capsys, "index", "rebuild", str(runs[1]))[0] == 0


def test_index_rebuild_finds_a_level_that_does_not_follow(
    runs: list[Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / runs[1].name
    shutil.copytree(runs[1], copy)
    table = pq.read_table(copy / "index_level.parquet").to_pandas()
    table.loc[len(table) // 2, "level"] *= 1 + 1e-12
    schema = pq.read_schema(runs[1] / "index_level.parquet")
    pq.write_table(
        pa.Table.from_pandas(table, schema=schema, preserve_index=False),
        copy / "index_level.parquet",
    )
    status, payload = fu(capsys, "index", "rebuild", str(runs[0]), str(copy))
    assert status == ExitCode.OUTPUT_INVALID
    (found,) = payload["error"]["mismatches"]
    assert found["rebuilt_level"] != found["stored_level"]
    # The same run twice overlaps: refused, not compared.
    assert fu(capsys, "index", "rebuild", str(runs[0]), str(runs[0]))[0] == ExitCode.INPUT


def test_runs_with_a_model_file_rebuild_too(
    added: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A research model version runs from its file, end to end, and its indices check."""
    v2 = tmp_path / "v2.json"
    status, made = fu(
        capsys,
        "model", "new", "--from", "us_equity_v1@1", "--version", "2",
        "--add", str(added / "factor.json"), *RUN_SETS, *MAPS, "--out", str(v2),
    )  # fmt: skip
    assert status == 0, made
    status, run = fu(
        capsys,
        "compute", "--from", OUTPUT_START.isoformat(), "--to", "2020-04-15",
        "--run-type", "research", "--fixture", str(GOLDEN), *MAPS,
        "--model-file", str(v2), "--state-dir", str(tmp_path / "state"),
        "--out", str(tmp_path / "out"), "--allow-dirty",
    )  # fmt: skip
    assert status == 0, run
    manifest = json.loads((Path(run["artifact"]) / "manifest.json").read_text())
    assert manifest["model"]["config_hash"] == made["config_hash"]
    status, checked = fu(capsys, "index", "rebuild", run["artifact"])
    assert status == 0 and checked["config_hash"] == made["config_hash"]
    exposures = pq.read_schema(next((Path(run["artifact"]) / "exposure").rglob("*.parquet")))
    assert CODE in exposures.names


def test_styles_survive_a_round_trip_through_a_model_file(tmp_path: Path) -> None:
    from fu.library import ModelFile, load_model_file, model_hash

    config = replace(
        US_EQUITY_V1,
        version="7",
        styles=US_EQUITY_V1.styles[:3] + (Style("value", (("book_to_price", 1.0),)),),
    )
    path = tmp_path / "m.json"
    # a model file records its hash: one without is refused (the audit before M9, R2-2)
    ModelFile(config, config_hash=model_hash(config, *maps())).write(path)
    assert load_model_file(path).config == config


def test_a_model_file_edited_by_hand_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v2 = tmp_path / "v2.json"
    assert fu(capsys, "model", "new", "--from", "us_equity_v1@1", "--version", "2",
              "--remove", "growth", *MAPS, "--out", str(v2))[0] == 0  # fmt: skip
    doc = json.loads(v2.read_text())
    doc["config"]["winsor_mads"] = 4.0
    v2.write_text(json.dumps(doc))
    status, payload = fu(capsys, "registry", "export", *MAPS, "--model-file", str(v2))
    assert status == ExitCode.INPUT and "edited" in payload["error"]["message"]
    # Other industry maps than the version was made with: refused as well.
    other = tmp_path / "industry_map.csv"
    other.write_text(IND.read_text().replace("1,Alpha", "1,Beta"))
    doc["config"]["winsor_mads"] = US_EQUITY_V1.winsor_mads
    v2.write_text(json.dumps(doc))
    assert fu(capsys, "registry", "export", *MAPS, "--model-file", str(v2))[0] == 0
    status, _ = fu(
        capsys, "registry", "export", "--sic-map", str(SIC), "--industry-map", str(other),
        "--model-file", str(v2),
    )  # fmt: skip
    assert status == ExitCode.INPUT


def test_publish_refuses_a_version_with_research_modules(
    added: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v2 = tmp_path / "v2.json"
    assert fu(capsys, "model", "new", "--from", "us_equity_v1@1", "--version", "2",
              "--add", str(added / "factor.json"), *MAPS, "--out", str(v2))[0] == 0  # fmt: skip
    status, payload = fu(capsys, "model", "publish", str(v2), "--yes")
    assert status == ExitCode.INPUT and "fu.descriptors" in payload["error"]["message"]
    assert json.loads(v2.read_text())["status"] == "draft"


def test_every_library_descriptor_is_held_to_the_leakage_test() -> None:
    """A descriptor added to fu.descriptors joins the leakage test with no further edit.

    Each library descriptor no v1 style uses is appended as a one-descriptor style; every
    descriptor's raw value and every style's exposure up to the cut must not move when
    the inputs after it do (test strategy, section 3; CLAUDE.md, invariant 1).
    """
    from test_golden import CUT, _perturbed

    extra = sorted(LIBRARY - set(US_EQUITY_V1.descriptor_codes))
    config = replace(
        US_EQUITY_V1,
        styles=US_EQUITY_V1.styles + tuple(Style(f"lib_{c}", ((c, 1.0),)) for c in extra),
    )
    assert set(config.descriptor_codes) >= LIBRARY
    if not extra:
        return  # every library descriptor is v1's: tests/test_golden.py holds them all
    cut = pd.Timestamp(CUT)
    base = golden_rows(config=config)
    moved = golden_rows(_perturbed(), config=config)
    cols = [f"d_{c}" for c in extra] + [f"t_lib_{c}" for c in extra]
    pd.testing.assert_frame_equal(
        moved[moved["date"] <= cut][cols].reset_index(drop=True),
        base[base["date"] <= cut][cols].reset_index(drop=True),
        check_exact=True,
    )


def test_a_built_in_version_exports_published_by_name(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """ADR 0009, amendment of 2026-12-19: ``--model-file NAME@VERSION`` names a built-in
    version, which is published, so its registry file publishes it in fafnir (whose
    loader refuses a backfill run of a draft). Without ``--model-file`` the export of
    the same configuration stays ``draft``, with the same hash."""
    status, plain = fu(capsys, "registry", "export", *MAPS)
    assert status == 0
    status, named = fu(capsys, "registry", "export", *MAPS, "--model-file", "us_equity_v1@1")
    assert status == 0
    (p,) = plain["registry"]["models"]
    (n,) = named["registry"]["models"]
    assert p["status"] == "draft" and n["status"] == "published"
    assert n["config_hash"] == p["config_hash"] == v1_hash()
    assert named["model"] == "us_equity_v1.1"
    assert {k: v for k, v in n.items() if k != "status"} == {
        k: v for k, v in p.items() if k != "status"
    }
    Draft202012Validator(registry_schema()).validate(named["registry"])
    # Written to a file, it is what fafnir factor registry sync reads.
    out = tmp_path / "registry.json"
    fu(capsys, "registry", "export", *MAPS, "--model-file", "us_equity_v1@1", "--out", str(out))
    assert json.loads(out.read_text())["models"][0]["status"] == "published"


def test_a_built_in_version_by_name_takes_no_settings(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A published version runs as itself: a timing run's start_date cannot ride into
    the file that publishes it."""
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"start_date": "2025-01-02"}))
    status, payload = fu(
        capsys, "registry", "export", *MAPS,
        "--model-file", "us_equity_v1@1", "--config", str(config),
    )  # fmt: skip
    assert status == ExitCode.USAGE
    status, payload = fu(capsys, "registry", "export", *MAPS, "--model-file", "us_equity_v1@9")
    assert status == ExitCode.INPUT
    assert "no built-in model us_equity_v1@9" in payload["error"]["message"]


def test_a_run_of_a_built_in_version_by_name_is_the_default_run() -> None:
    """``--model-file us_equity_v1@1`` on a run command computes the configuration the
    default does: the same model, the same settings."""
    import argparse

    from fu.cli import _config

    base = dict(sic_map=str(SIC), industry_map=str(IND), config=None)
    named = _config(argparse.Namespace(model_file="us_equity_v1@1", **base))
    default = _config(argparse.Namespace(model_file=None, **base))
    assert named == default == US_EQUITY_V1


def test_a_list_setting_is_set_whole_or_appended(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """``--set estu.domestic_forms=A,B`` replaces the list; ``+=A,B`` appends to the
    source's, in order. An empty, repeated or already present item is refused, and so
    is ``+=`` on a scalar."""
    base = list(US_EQUITY_V1.estu.domestic_forms)
    out = tmp_path / "m.json"
    args = ["model", "new", "--from", "us_equity_v1@1", "--version", "2", *MAPS, "--dry-run"]
    status, payload = fu(
        capsys, *args, "--out", str(out), "--set", "estu.domestic_forms+=10KSB, 8-K"
    )
    assert status == 0, payload
    assert payload["set"]["estu.domestic_forms"] == [*base, "10KSB", "8-K"]
    status, payload = fu(capsys, *args, "--out", str(out), "--set", "estu.domestic_forms=10-K,10-Q")
    assert status == 0, payload
    assert payload["set"]["estu.domestic_forms"] == ["10-K", "10-Q"]
    for bad, why in (
        ("estu.domestic_forms+=10-K", "listed twice"),
        ("estu.domestic_forms=10-K,,10-Q", "empty item"),
        ("estu.domestic_forms=8-K,8-K", "listed twice"),
        ("estu.min_median_price+=2", "only a list setting"),
    ):
        status, payload = fu(capsys, *args, "--out", str(out), "--set", bad)
        assert status == ExitCode.USAGE, bad
        assert why in payload["error"]["message"], payload


def test_a_style_takes_new_descriptors_in_place(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """``--style CODE=D:W,...`` gives a style of the source new descriptors: its code,
    place and orthogonalization stay. An unknown style, an unregistered descriptor,
    weights not summing to 1, the source's own descriptors and a repeat are refused."""
    out = tmp_path / "m.json"
    args = ["model", "new", "--from", "us_equity_v1@1", "--version", "2", *MAPS, "--out", str(out)]
    liquidity = "liquidity=stom_adj:0.35,stoq_adj:0.35,stoa_adj:0.30"
    status, payload = fu(capsys, *args, "--style", liquidity)
    assert status == 0, payload
    assert payload["restyled"] == {
        "liquidity": [["stom_adj", 0.35], ["stoq_adj", 0.35], ["stoa_adj", 0.3]]
    }
    assert payload["styles"] == [s.code for s in US_EQUITY_V1.styles]
    from fu.library import load_model_file

    made = load_model_file(out).config
    for old, new in zip(US_EQUITY_V1.styles, made.styles, strict=True):
        assert (new.code, new.orthogonalize_against) == (old.code, old.orthogonalize_against)
        if old.code != "liquidity":
            assert new == old
    for bad, status_wanted, why in (
        ("turnover=stom_adj:1", ExitCode.INPUT, "not a style"),
        ("liquidity=nope:1", ExitCode.INPUT, "not registered"),
        ("liquidity=stom_adj:0.5,stoa_adj:0.4", ExitCode.USAGE, "sum to"),
        ("liquidity=stom:0.35,stoq:0.35,stoa:0.30", ExitCode.INPUT, "the source's"),
        ("liquidity", ExitCode.USAGE, "expected CODE="),
    ):
        status, payload = fu(capsys, *args, "--dry-run", "--style", bad)
        assert status == status_wanted, (bad, payload)
        assert why in payload["error"]["message"], payload
    status, payload = fu(capsys, *args, "--dry-run", "--style", liquidity, "--style", liquidity)
    assert status == ExitCode.USAGE and "given twice" in payload["error"]["message"], payload


def test_the_v2_model_file_is_v1_with_the_domestic_forms_and_liquidity_changed() -> None:
    """``models/us_equity_v1-2.json``: made from the published version 1 by ``fu model
    new`` with the repository's maps, it differs from it in two settings only.
    ``estu.domestic_forms`` keeps version 1's list and adds EDGAR's hyphenless
    small-business spellings and the forms only a domestic issuer files (ADR 0003,
    amendment 2026-12-20). Liquidity reads turnover with NASDAQ's pre-2004 volume
    restated, at version 1's weights (ADR 0005, amendment 2026-12-20). Version 1
    itself is unchanged: its forms, its Liquidity, and its hash with the same maps."""
    from fu.library import check_model_hash, config_to_dict, load_model_file

    root = Path(__file__).resolve().parents[1]
    sic, ind = (
        load_sic_map(root / "maps" / "siccodes49.txt"),
        load_industry_map(root / "maps" / "industry_map.csv"),
    )
    held = load_model_file(root / "models" / "us_equity_v1-2.json")
    assert held.status == "published"  # by the owner, 2026-12-20
    assert check_model_hash(held, sic, ind) == held.config_hash
    v1 = json.loads(registry_json(US_EQUITY_V1, sic, ind))["models"][0]["config_hash"]
    assert v1 == "bbc3719b97328800201bef867f56288053fb472a17dcc520dae59abfb284d15a"
    assert held.predecessor == {"name": "us_equity_v1", "version": "1", "config_hash": v1}
    assert US_EQUITY_V1.estu.domestic_forms == (
        "10-K", "10-K405", "10-KSB", "10-KSB40", "10-KT", "10-Q", "10-QSB", "10-QT",
    )  # fmt: skip
    new, old = config_to_dict(held.config), config_to_dict(US_EQUITY_V1)
    assert tuple(new["estu"].pop("domestic_forms")[:8]) == US_EQUITY_V1.estu.domestic_forms
    old["estu"].pop("domestic_forms")
    # Besides the label, a model file binds the maps it was made with (their sha256).
    assert (new.pop("version"), old.pop("version")) == ("2", "1")
    for key in ("sic_map_sha256", "industry_map_sha256"):
        assert new.pop(key) and old.pop(key) == ""
    liquidity = {"stom_adj": 0.35, "stoq_adj": 0.35, "stoa_adj": 0.30}
    assert dict(held.config.style("liquidity").descriptors) == liquidity
    assert dict(US_EQUITY_V1.style("liquidity").descriptors) == {
        "stom": 0.35, "stoq": 0.35, "stoa": 0.30,
    }  # fmt: skip
    for doc in (new, old):
        doc["styles"] = [s for s in doc["styles"] if s["code"] != "liquidity"]
    assert new == old
    assert held.config.estu.foreign_forms == US_EQUITY_V1.estu.foreign_forms


def test_the_v3_model_file_is_v2_with_the_dividend_yield_capped() -> None:
    """``models/us_equity_v1-3.json``: made from the published version 2 by ``fu model
    new`` with the repository's maps, it differs from it in Dividend Yield's descriptor
    only: ``dividend_to_price_capped`` in place of ``dividend_to_price``, weight 1.0
    (ADR 0005, amendment 2026-12-21). Version 2 itself is unchanged."""
    from fu.library import check_model_hash, config_to_dict, load_model_file

    root = Path(__file__).resolve().parents[1]
    sic, ind = (
        load_sic_map(root / "maps" / "siccodes49.txt"),
        load_industry_map(root / "maps" / "industry_map.csv"),
    )
    held = load_model_file(root / "models" / "us_equity_v1-3.json")
    v2 = load_model_file(root / "models" / "us_equity_v1-2.json")
    assert held.status == "published"  # by the owner, 2026-12-21
    assert check_model_hash(held, sic, ind) == held.config_hash
    assert held.config_hash == "bb81d205a12a59c725b977513c18c44ae9b95c27da645081ded7cf64783d5326"
    assert held.predecessor == {
        "name": "us_equity_v1", "version": "2", "config_hash": v2.config_hash,
    }  # fmt: skip
    assert dict(held.config.style("dividend_yield").descriptors) == {
        "dividend_to_price_capped": 1.0
    }
    assert dict(v2.config.style("dividend_yield").descriptors) == {"dividend_to_price": 1.0}
    new, old = config_to_dict(held.config), config_to_dict(v2.config)
    assert (new.pop("version"), old.pop("version")) == ("3", "2")
    for doc in (new, old):
        doc["styles"] = [s for s in doc["styles"] if s["code"] != "dividend_yield"]
    assert new == old


def test_the_v4_model_file_is_v3_with_dividend_yield_winsorized_among_payers() -> None:
    """``models/us_equity_v1-4.json``: made from the published version 3 by ``fu model
    new`` with the repository's maps, it differs from it in one setting only,
    ``winsor_among_nonzero`` naming Dividend Yield's descriptor (ADR 0008, amendment
    2026-12-21). Version 3 is unchanged, and so is its hash: the empty setting is left
    out of the hashed configuration."""
    from fu.library import check_model_hash, config_to_dict, load_model_file

    root = Path(__file__).resolve().parents[1]
    sic, ind = (
        load_sic_map(root / "maps" / "siccodes49.txt"),
        load_industry_map(root / "maps" / "industry_map.csv"),
    )
    held = load_model_file(root / "models" / "us_equity_v1-4.json")
    v3 = load_model_file(root / "models" / "us_equity_v1-3.json")
    assert held.status == "published"  # through fu-host on the owner's authorization, 2026-12-21
    assert check_model_hash(held, sic, ind) == held.config_hash
    assert held.config_hash == "5f1f2e35bddaac39d0a578e57df772db3b5d85ae2a98387feaa24dacaa52c9a7"
    assert check_model_hash(v3, sic, ind) == v3.config_hash
    assert v3.config_hash == "bb81d205a12a59c725b977513c18c44ae9b95c27da645081ded7cf64783d5326"
    assert held.predecessor == {
        "name": "us_equity_v1", "version": "3", "config_hash": v3.config_hash,
    }  # fmt: skip
    assert held.config.winsor_among_nonzero == ("dividend_to_price_capped",)
    assert v3.config.winsor_among_nonzero == ()
    new, old = config_to_dict(held.config), config_to_dict(v3.config)
    assert (new.pop("version"), old.pop("version")) == ("4", "3")
    assert (new.pop("winsor_among_nonzero"), old.pop("winsor_among_nonzero")) == (
        ("dividend_to_price_capped",), (),
    )  # fmt: skip
    assert new == old
