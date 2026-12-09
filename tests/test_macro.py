"""The ``fu macro`` commands on the long synthetic fixture (``tests/macro_support.py``).

Interface tests for the four commands (the JSON envelope, the files, exit codes 0, 2, 3
and the planned stub's 1), the acceptance criteria that need the reads (the read mode
and shares every result states, NBER concordance labelled ex post, a planted revision
look-ahead found by ``--compare-revised``), determinism, the factor-return read, and the
leakage test extended to the macro outputs (test strategy, section 3).

Every reference value is planted: the fixture builds its factor returns from known
parameters on the values the month-end grid serves.
"""

from __future__ import annotations

import json
import shutil
import sys
import types
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pytest

import macro_support as ms
from fu import macro
from fu.cli import main
from fu.data import DukSource, FixtureSource
from fu.diagnostics import macro as mm
from fu.errors import ExitCode, InputError
from indicator_support import FORMS, perturb

FROM, TO = "2006-01-02", "2020-06-16"
BOOT = ["--seed", "3", "--block-length", "4", "--n-boot", "99"]


@pytest.fixture(scope="module")
def fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("macro-fixture")
    ms.build(root)
    return root


def _runs(fixture: Path) -> list[str]:
    return sorted(str(p) for p in (fixture / "runs").iterdir())


def _cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    code = main(["--format", "json", "macro", *args])
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else {}


def _read(out: Path, name: str) -> pd.DataFrame:
    return pd.read_parquet(out / f"{name}.parquet")


STAMP = ("read_mode", "lag_rule_included", "sample")
SHARES = ("indicator_observations", "vintage_source_share", "lag_rule_share", "dated_by_rule_share")


def _stated(frame: pd.DataFrame, shares: bool = True) -> None:
    for col in STAMP + (SHARES if shares else ()):
        assert col in frame.columns, col
        assert frame[col].notna().all(), col


# -- macro betas ----------------------------------------------------------------------------
def test_macro_betas_from_artifacts_with_securities(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "betas"
    code, doc = _cli(
        capsys,
        "betas",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level,SYN_INFL:level",
        "--from",
        FROM,
        "--to",
        TO,
        "--artifact",
        *_runs(fixture),
        "--lags",
        "3",
        *BOOT,
        "--window",
        "36",
        "--securities",
        "--out",
        str(out),
        "--report",
        str(tmp_path / "betas.md"),
    )
    assert code == ExitCode.OK and doc["status"] == "ok" and doc["command"] == "macro betas"
    assert set(doc) == {
        "command",
        "fu_version",
        "status",
        "out",
        "files",
        "report",
        "dry_run",
        "summary",
    }
    assert doc["dry_run"] is False
    assert set(doc["files"]) >= {
        "factor_betas.parquet",
        "factor_betas_rolling.parquet",
        "collinearity.parquet",
        "security_betas.parquet",
        "security_coverage.parquet",
        "summary.json",
        "provenance.json",
    }
    s = doc["summary"]
    assert s["read_mode"] == "real time" and s["lag_rule_included"] is False
    assert s["whole_sample"]["family_size"] == 10 and s["whole_sample"]["sample"] == mm.IN_SAMPLE
    assert "dated_by_rule_share" in s["whole_sample"] and "lag_rule_share" in s["whole_sample"]
    full = _read(out, "factor_betas").set_index(["factor_code", "indicator"])
    for k, planted in ms.BETA_A.items():
        row = full.loc[("F_A", k)]
        assert abs(row["raw_beta"] - planted) < 4 * row["std_error"]
    _stated(_read(out, "factor_betas"))
    _stated(_read(out, "factor_betas_rolling"))
    _stated(_read(out, "security_coverage"))
    cov = _read(out, "security_coverage")
    windows_with_it = cov["month"].between(date(2019, 3, 31), date(2022, 2, 28))
    assert (cov.loc[windows_with_it, "imputed_return_months"] == 1).all()
    assert (cov.loc[~windows_with_it, "imputed_return_months"] == 0).all()
    sec = _read(out, "security_betas")
    last = sec[
        (sec["month"] == sec["month"].max()) & (sec["indicator"] == "SYN_GROWTH:level")
    ].set_index("security_id")
    for sid in (1, 15, 30):  # planted security betas, recovered over the last window
        got = last.loc[sid]
        assert abs(got["raw_beta"] - ms.security_beta(sid)) < 4 * got["std_error"]
    prov = json.loads((out / "provenance.json").read_text())
    assert prov["parameters"]["bootstrap"] == {"seed": 3, "block_length": 4.0, "n_boot": 99}
    assert prov["reads"]["factor_returns"]["source"] == "run artifacts"
    assert prov["fu_version"] and len(prov["fu_git_sha"]) == 40
    assert (tmp_path / "betas.md").read_text().startswith("# Macro betas")


def test_factor_returns_from_artifacts_and_through_duk_agree(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    common = [
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level",
        "--from",
        FROM,
        "--to",
        TO,
        "--lags",
        "2",
        *BOOT,
        "--window",
        "24",
    ]
    a, b = tmp_path / "a", tmp_path / "b"
    assert _cli(capsys, "betas", *common, "--artifact", *_runs(fixture), "--out", str(a))[0] == 0
    assert _cli(capsys, "betas", *common, "--model", ms.MODEL_SPEC, "--out", str(b))[0] == 0
    for name in ("monthly_factor_returns", "factor_betas", "factor_betas_rolling"):
        assert (a / f"{name}.parquet").read_bytes() == (b / f"{name}.parquet").read_bytes()


def test_macro_betas_refusals(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = [
        "betas",
        "--fixture",
        str(fixture),
        "--from",
        FROM,
        "--to",
        TO,
        "--lags",
        "2",
        *BOOT,
        "--window",
        "24",
    ]
    model = ["--model", ms.MODEL_SPEC]

    def run(*extra: str) -> tuple[int, dict[str, Any]]:
        shutil.rmtree(tmp_path / "o", ignore_errors=True)
        return _cli(capsys, *base, *extra, "--out", str(tmp_path / "o"))

    # usage: exit 2, in the envelope
    for extra in (
        ["--indicators", "USREC:level", *model],  # a label is never a regressor
        ["--indicators", "SYN_GROWTH", *model],  # no transform: none is defaulted
        ["--indicators", "SYN_GROWTH:level", *model, "--artifact", *_runs(fixture)],
        ["--indicators", "SYN_GROWTH:level", *model, "--securities"],  # no exposure files
        ["--indicators", "SYN_GROWTH:level", "--model", "syn_macro"],  # not NAME@VERSION
    ):
        code, doc = run(*extra)
        assert code == ExitCode.USAGE and doc["error"]["code"] == "usage", extra
    # input: exit 3
    code, doc = run("--indicators", "SYN_LATE:level", *model)
    assert code == ExitCode.INPUT and "--include-lag-rule" in doc["error"]["message"]
    code, doc = run("--indicators", "SYN_GROWTH:level", "--model", "syn_macro@2")
    assert code == ExitCode.INPUT and "syn_macro@1" in doc["error"]["message"]
    assert not (tmp_path / "o").exists()  # nothing half-written
    # an argparse usage error: exit 2 without the bootstrap's seed
    with pytest.raises(SystemExit) as caught:
        main(
            [
                "--format",
                "json",
                "macro",
                "betas",
                "--fixture",
                str(fixture),
                "--indicators",
                "SYN_GROWTH:level",
                "--from",
                FROM,
                "--to",
                TO,
                "--lags",
                "2",
                "--block-length",
                "4",
                "--n-boot",
                "99",
                "--window",
                "24",
                *model,
                "--out",
                str(tmp_path / "o"),
            ]
        )
    assert caught.value.code == ExitCode.USAGE
    # an --out that holds something
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "x").write_text("x")
    code, doc = _cli(
        capsys, *base, "--indicators", "SYN_GROWTH:level", *model, "--out", str(tmp_path / "full")
    )
    assert code == ExitCode.USAGE


def test_artifacts_of_two_models_or_overlapping_ranges_are_refused(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_a, run_b = _runs(fixture)

    def copy(src: str, run_id: str, **changes: Any) -> str:
        dst = tmp_path / run_id
        shutil.copytree(src, dst)
        m = json.loads((dst / "manifest.json").read_text())
        m.update({"run_id": run_id, **changes})
        (dst / "manifest.json").write_text(json.dumps(m))
        return str(dst)

    other_model = copy(
        run_b,
        "0000000c-0000-4000-8000-00000000000c",
        model={**ms.MODEL, "version": "2", "model_family": "barra_xs"},
    )
    overlap = copy(run_b, "0000000d-0000-4000-8000-00000000000d", date_from="2013-06-03")
    base = [
        "betas",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level",
        "--from",
        FROM,
        "--to",
        TO,
        "--lags",
        "2",
        *BOOT,
        "--window",
        "24",
    ]
    code, doc = _cli(capsys, *base, "--artifact", run_a, other_model, "--out", str(tmp_path / "1"))
    assert code == ExitCode.INPUT and "more than one model version" in doc["error"]["message"]
    code, doc = _cli(capsys, *base, "--artifact", run_a, overlap, "--out", str(tmp_path / "2"))
    assert code == ExitCode.INPUT and "overlap" in doc["error"]["message"]


# -- macro predict --------------------------------------------------------------------------
def test_macro_predict_finds_the_planted_relation_and_the_revision_look_ahead(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "predict"
    code, doc = _cli(
        capsys,
        "predict",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level,SYN_REV:level",
        "--from",
        FROM,
        "--to",
        TO,
        "--model",
        ms.MODEL_SPEC,
        "--lags",
        "2",
        *BOOT,
        "--horizons",
        "1,3",
        "--se",
        "newey-west",
        "--min-window",
        "60",
        "--compare-revised",
        "--out",
        str(out),
    )
    assert code == ExitCode.OK
    s = doc["summary"]
    assert s["family_size"] == 5 * 2 * 2 and s["read_mode"] == "real time"
    assert s["compare_revised"]["latest"] == "latest (revised)"
    ins = _read(out, "predictive").set_index(["factor_code", "indicator", "horizon"])
    planted = ins.loc[("F_PRED", "SYN_GROWTH:level", 1)]
    assert abs(planted["slope"] - ms.PRED_SLOPE) < 4 * planted["std_error"]
    assert planted["rw_adjusted_p"] <= 0.05 and planted["bh_adjusted_p"] <= 0.05
    assert {"bh_adjusted_p", "rw_adjusted_p", "family_size"} <= set(ins.columns)
    oos = _read(out, "out_of_sample")
    assert (oos["sample"] == mm.OUT_OF_SAMPLE).all() and (ins["sample"] == mm.IN_SAMPLE).all()
    _stated(_read(out, "predictive"))
    _stated(oos)
    _stated(_read(out, "oos_forecasts"), shares=False)
    cmp = _read(out, "compare_revised").set_index(["factor_code", "indicator", "horizon"])
    # SYN_REV is revised to the truth F_REV is planted on: the revised read finds it
    look = cmp.loc[("F_REV", "SYN_REV:level", 1)]
    assert abs(look["slope_difference"] - ms.REV_SLOPE) < 0.003 and look["t_stat_difference"] > 4
    # SYN_GROWTH is never revised: real time and latest agree exactly
    growth = cmp.xs("SYN_GROWTH:level", level="indicator")
    assert (growth[["slope_difference", "t_stat_difference", "r2_oos_difference"]] == 0).all().all()
    latest = _read(out, "predictive_latest")
    assert (latest["read_mode"] == "latest (revised)").all()


def test_macro_predict_refusals(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = [
        "predict",
        "--fixture",
        str(fixture),
        "--model",
        ms.MODEL_SPEC,
        "--lags",
        "2",
        *BOOT,
        "--se",
        "newey-west",
    ]
    code, doc = _cli(
        capsys,
        *base,
        "--indicators",
        "USRECM:level",
        "--from",
        FROM,
        "--to",
        TO,
        "--horizons",
        "1",
        "--min-window",
        "36",
        "--out",
        str(tmp_path / "1"),
    )
    assert code == ExitCode.USAGE and "never as regressors" in doc["error"]["message"]
    code, doc = _cli(
        capsys,
        *base,
        "--indicators",
        "SYN_GROWTH:level",
        "--from",
        FROM,
        "--to",
        TO,
        "--horizons",
        "0,1",
        "--min-window",
        "36",
        "--out",
        str(tmp_path / "2"),
    )
    assert code == ExitCode.USAGE
    code, doc = _cli(
        capsys,
        *base,
        "--indicators",
        "SYN_GROWTH:level",
        "--from",
        "2019-01-02",
        "--to",
        TO,
        "--horizons",
        "1",
        "--min-window",
        "36",
        "--out",
        str(tmp_path / "3"),
    )
    assert code == ExitCode.INPUT and "too few" in doc["error"]["message"]
    with pytest.raises(SystemExit) as caught:  # --min-window is required
        main(
            [
                "--format",
                "json",
                "macro",
                *base,
                "--indicators",
                "SYN_GROWTH:level",
                "--from",
                FROM,
                "--to",
                TO,
                "--horizons",
                "1",
                "--out",
                str(tmp_path / "4"),
            ]
        )
    assert caught.value.code == ExitCode.USAGE


# -- macro series ---------------------------------------------------------------------------
def test_macro_series_labels_concordance_ex_post_and_breaks_robust_with_their_options(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "series"
    code, doc = _cli(
        capsys,
        "series",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level,SYN_SPREAD:diff",
        "--real-time",
        "--nber",
        "USREC",
        "--from",
        FROM,
        "--to",
        TO,
        "--out",
        str(out),
        "--report",
        str(tmp_path / "s.md"),
    )
    assert code == ExitCode.OK
    s = doc["summary"]
    assert s["concordance"]["label"] == mm.EX_POST == "ex post (NBER dates, known with hindsight)"
    # The breaks are the HAC-robust ones, with their options stated (#25); the
    # non-robust result is beside them, labelled secondary.
    breaks = s["breaks"]
    assert breaks["robust"] is True and breaks["label"] == mm.BREAKS_ROBUST
    assert breaks["options"] == mm.BREAKS_OPTIONS
    assert "#25" not in breaks["label"] and "act" not in breaks["label"]
    assert set(breaks["found"]) == {"SYN_GROWTH:level", "SYN_SPREAD:diff"}
    for b in breaks["by_indicator"].values():
        assert b["robust"] is True and b["options"] == mm.BREAKS_OPTIONS
        assert b["n_breaks"] == len(b["break_dates"])
        assert len(b["sequential_f"]) == len(b["sequential_critical"]) == b["max_breaks"]
    assert breaks["secondary"]["robust"] is False
    assert breaks["secondary"]["label"] == mm.BREAKS_SECONDARY
    assert set(breaks["secondary"]["by_indicator"]) == set(breaks["found"])
    assert s["specification"]["bai_perron"]["prewhiten"] is True
    assert s["specification"]["bai_perron_secondary"]["robust"] is False
    conc = _read(out, "concordance")
    assert (conc["label"] == mm.EX_POST).all()
    table = _read(out, "series")
    _stated(table)
    assert {"adf_p_value", "kpss_p_value", "ar1_rho", "half_life", "n_breaks"} <= set(table.columns)
    assert table["breaks_robust"].all() and not table["breaks_secondary_robust"].any()
    assert {"breaks_options", "n_breaks_secondary", "breaks_secondary_label"} <= set(table.columns)
    assert (table["breaks_label"] == mm.BREAKS_ROBUST).all()
    rows = _read(out, "breaks")
    assert list(rows.columns) == [
        "indicator",
        "result",
        "break_date",
        "n_breaks",
        "sup_f_1",
        "sup_f_1_critical",
        "robust",
        "label",
    ]
    assert set(rows["result"]) <= {"primary", "secondary"}
    assert (rows["robust"] == (rows["result"] == "primary")).all()
    report = (tmp_path / "s.md").read_text()
    assert mm.EX_POST in report and "HAC-robust" in report and "secondary, not robust" in report
    # as of a date: the native grid; every value as known then
    out2 = tmp_path / "series-as-of"
    code, doc = _cli(
        capsys,
        "series",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_PAYROLL:diff",
        "--as-of",
        "2015-06-30",
        "--from",
        FROM,
        "--to",
        "2015-06-30",
        "--out",
        str(out2),
    )
    assert code == ExitCode.OK and doc["summary"]["read_mode"] == "as of 2015-06-30"
    assert doc["summary"]["grid"] == "native"
    # refusals: a label, NBER against a native grid, no mode
    code, doc = _cli(
        capsys,
        "series",
        "--fixture",
        str(fixture),
        "--indicators",
        "USREC:level",
        "--latest",
        "--from",
        FROM,
        "--to",
        TO,
        "--out",
        str(tmp_path / "x"),
    )
    assert code == ExitCode.USAGE
    code, doc = _cli(
        capsys,
        "series",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level",
        "--as-of",
        TO,
        "--nber",
        "USREC",
        "--from",
        FROM,
        "--to",
        TO,
        "--out",
        str(tmp_path / "y"),
    )
    assert code == ExitCode.USAGE
    with pytest.raises(SystemExit) as caught:
        main(
            [
                "--format",
                "json",
                "macro",
                "series",
                "--fixture",
                str(fixture),
                "--indicators",
                "SYN_GROWTH:level",
                "--from",
                FROM,
                "--to",
                TO,
                "--out",
                str(tmp_path / "z"),
            ]
        )
    assert caught.value.code == ExitCode.USAGE
    code, doc = _cli(
        capsys,
        "series",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_PAYROLL:diff",
        "--real-time",
        "--from",
        FROM,
        "--to",
        TO,
        "--out",
        str(tmp_path / "w"),
    )
    assert code == ExitCode.INPUT and "strict_gap" in doc["error"]["message"]


# -- macro premia ---------------------------------------------------------------------------
def test_macro_premia_by_nber_and_by_a_rule(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = [
        "premia",
        "--fixture",
        str(fixture),
        "--from",
        FROM,
        "--to",
        TO,
        "--model",
        ms.MODEL_SPEC,
        "--lags",
        "3",
        *BOOT,
    ]
    out = tmp_path / "nber"
    code, doc = _cli(capsys, *base, "--nber", "USREC", "--out", str(out))
    assert code == ExitCode.OK
    assert mm.EX_POST in doc["summary"]["label_kind"] and mm.EX_POST in doc["summary"]["read_mode"]
    t = _read(out, "premia").set_index("factor_code")
    _stated(t)
    b = t.loc["F_B"]
    assert abs(b["difference"] - ms.RECESSION_B) < 4 * b["difference_std_error"]
    assert b["rw_adjusted_p"] <= 0.05 and set(t["family_size"]) == {5}
    rule = tmp_path / "rule.toml"
    rule.write_text(
        'name = "growth below zero"\ncode = "SYN_GROWTH"\ntransform = "level"\n'
        'comparison = "<"\nthreshold = 0.0\n'
    )
    code, doc = _cli(capsys, *base, "--label-rule", str(rule), "--out", str(tmp_path / "rule"))
    assert code == ExitCode.OK and doc["summary"]["read_mode"] == "real time"
    states = _read(tmp_path / "rule", "states").dropna()
    assert set(states["state"]) == {0.0, 1.0}
    # a rule on a recession label is refused: labels are --nber, ex post
    bad = tmp_path / "bad.toml"
    bad.write_text(rule.read_text().replace("SYN_GROWTH", "USREC"))
    code, doc = _cli(capsys, *base, "--label-rule", str(bad), "--out", str(tmp_path / "b1"))
    assert code == ExitCode.USAGE
    missing = tmp_path / "missing.toml"
    missing.write_text('name = "x"\ncode = "SYN_GROWTH"\ntransform = "level"\n')
    code, doc = _cli(capsys, *base, "--label-rule", str(missing), "--out", str(tmp_path / "b2"))
    assert code == ExitCode.INPUT and "missing comparison" in doc["error"]["message"]
    code, doc = _cli(capsys, *base, "--out", str(tmp_path / "b3"))
    assert code == ExitCode.USAGE  # no label at all
    # a dry run computes everything and writes nothing
    dry = tmp_path / "dry"
    code, doc = _cli(
        capsys,
        *base,
        "--nber",
        "USREC",
        "--out",
        str(dry),
        "--dry-run",
        "--report",
        str(tmp_path / "dry.md"),
    )
    assert code == ExitCode.OK and doc["dry_run"] is True and "premia.parquet" in doc["files"]
    assert doc["summary"] == json.loads((out / "summary.json").read_text())
    assert not dry.exists() and not (tmp_path / "dry.md").exists()
    assert not list(tmp_path.glob(".*.partial"))
    # the regime model's probabilities: planned, EI-14 (exit 1, not_implemented)
    code, doc = _cli(capsys, *base, "--regime-artifact", "RUN", "--out", str(tmp_path / "b4"))
    assert code == ExitCode.ERROR and doc["error"]["code"] == "not_implemented"
    assert "EI-14" in doc["error"]["message"]


# -- determinism ----------------------------------------------------------------------------
def test_the_same_inputs_and_seed_give_the_same_bytes(
    fixture: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(cmd: list[str], out: Path) -> dict[str, bytes]:
        assert _cli(capsys, *cmd, "--out", str(out))[0] == ExitCode.OK
        return {p.name: p.read_bytes() for p in sorted(out.iterdir())}

    betas = [
        "betas",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level",
        "--from",
        "2012-01-02",
        "--to",
        TO,
        "--artifact",
        *_runs(fixture),
        "--lags",
        "nw1994",
        *BOOT,
        "--window",
        "24",
        "--securities",
    ]
    predict = [
        "predict",
        "--fixture",
        str(fixture),
        "--indicators",
        "SYN_GROWTH:level",
        "--from",
        "2012-01-02",
        "--to",
        TO,
        "--model",
        ms.MODEL_SPEC,
        "--lags",
        "2",
        *BOOT,
        "--horizons",
        "1,2",
        "--se",
        "hodrick",
        "--min-window",
        "24",
    ]
    for cmd in (betas, predict):
        first = run(cmd, tmp_path / f"{cmd[0]}-1")
        assert first == run(cmd, tmp_path / f"{cmd[0]}-2")
    # another seed moves the Romano-Wolf p-values and nothing estimated
    other = [*predict]
    other[other.index("--seed") + 1] = "4"
    run(other, tmp_path / "seed-4")
    a = _read(tmp_path / "predict-1", "predictive")
    b = _read(tmp_path / "seed-4", "predictive")
    assert a["slope"].equals(b["slope"]) and not a["rw_adjusted_p"].equals(b["rw_adjusted_p"])


# -- the factor-return read through duk -----------------------------------------------------
def _fake_duk(
    monkeypatch: pytest.MonkeyPatch, version: str, fixture: Path, calls: list[dict[str, Any]]
) -> None:
    fafnir = types.ModuleType("fafnir")
    fafnir.__version__ = version  # type: ignore[attr-defined]
    modules = {
        n: types.ModuleType(n)
        for n in (
            "duk",
            "duk.datasource",
            "duk.datasource.panels",
            "duk.datasource.base",
            "duk.datasource.factors",
        )
    }

    class DataSourceError(Exception):
        pass

    def factor_returns(**kwargs: Any) -> Any:
        calls.append(kwargs)
        if kwargs["model"] != ms.MODEL_SPEC:
            raise DataSourceError(f"no model version {kwargs['model']}")
        read = FixtureSource(fixture).factor_returns(
            kwargs["model"], kwargs["start_date"], kwargs["end_date"]
        )
        return types.SimpleNamespace(table=read.table, lineage=read.lineage)

    modules["duk.datasource.base"].DataSourceError = DataSourceError  # type: ignore[attr-defined]
    modules["duk.datasource.factors"].factor_returns = factor_returns  # type: ignore[attr-defined]
    for name in ("panels", "base", "factors"):
        setattr(modules["duk.datasource"], name, modules[f"duk.datasource.{name}"])
    modules["duk"].datasource = modules["duk.datasource"]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fafnir", fafnir)
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)


def test_the_factor_return_read_is_gated_by_fafnir_version(
    fixture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    start, end = date(2019, 1, 2), date(2019, 12, 31)
    _fake_duk(monkeypatch, "3.22.1", fixture, calls)
    with pytest.raises(InputError, match="3.22.2 or later is required") as err:
        DukSource("postgresql:///fafnir").factor_returns(ms.MODEL_SPEC, start, end)
    assert err.value.exit_code == ExitCode.INPUT and calls == []
    _fake_duk(monkeypatch, "3.22.2", fixture, calls)
    read = DukSource("postgresql:///fafnir").factor_returns(ms.MODEL_SPEC, start, end)
    assert calls == [
        {
            "dsn": "postgresql:///fafnir",
            "start_date": start,
            "end_date": end,
            "model": ms.MODEL_SPEC,
        }
    ]
    assert read.table.equals(FixtureSource(fixture).factor_returns(ms.MODEL_SPEC, start, end).table)
    with pytest.raises(InputError, match="duk refused the factor-return read"):
        DukSource("postgresql:///fafnir").factor_returns("other@1", start, end)


def test_a_factor_return_read_that_is_not_the_one_asked_for_is_refused(fixture: Path) -> None:
    src = FixtureSource(fixture)
    t = src.table("factor_returns")
    doubled = pa.concat_tables([t, t.slice(0, 1)])
    src.replace("factor_returns", doubled)
    with pytest.raises(InputError, match="more than one row"):
        src.factor_returns(ms.MODEL_SPEC, date(2006, 1, 2), date(2006, 1, 31))


# -- the leakage test, extended to the macro outputs (test strategy, section 3) ---------------
CUT = ms.CUT
LEAK_FROM = date(2012, 1, 2)  # after SYN_PAYROLL's lag_rule months: strict reads


def _perturb_factor_returns(source: FixtureSource) -> FixtureSource:
    """Factor returns after the cut: tripled, and the last sessions gone."""
    t = source.table("factor_returns").to_pandas()
    after = t["trade_date"] > CUT
    t.loc[after, "factor_return"] *= 3.0
    t = t[t["trade_date"] <= date(2020, 6, 10)]
    source.replace(
        "factor_returns",
        pa.Table.from_pandas(t, schema=source.table("factor_returns").schema, preserve_index=False),
    )
    return source


def _macro_outputs(source: FixtureSource, end: date, tmp: Path) -> dict[str, dict[str, Any]]:
    """Every macro command the leakage test covers, to ``end``: each output table, the
    summary, and the provenance's parameters."""
    strict = macro.indicators("SYN_PAYROLL:diff,SYN_SPREAD:level")
    boot = macro.bootstrap(3, 4.0, 99)
    rule = tmp / "rule.toml"
    rule.write_text(
        'name = "slow payrolls"\ncode = "SYN_PAYROLL"\ntransform = "diff"\n'
        'comparison = "<"\nthreshold = 150\n'
    )
    fr = {
        "model": ms.MODEL_SPEC,
        "artifacts": None,
        "factors": ["F_A", "F_PRED"],
        "lags": 2,
        "boot": boot,
    }
    runs = {
        "series_real_time": lambda out: macro.series(
            source,
            strict,
            mode="real_time",
            as_of=None,
            start=LEAK_FROM,
            end=end,
            include_lag_rule=False,
            nber=None,
            out=out,
            report=None,
        ),
        "series_as_of": lambda out: macro.series(
            source,
            strict,
            mode="as_of",
            as_of=end,
            start=LEAK_FROM,
            end=end,
            include_lag_rule=False,
            nber=None,
            out=out,
            report=None,
        ),
        "betas": lambda out: macro.betas(
            source,
            strict,
            start=LEAK_FROM,
            end=end,
            window=24,
            securities=False,
            include_lag_rule=False,
            out=out,
            report=None,
            **fr,
        ),
        "betas_dated": lambda out: macro.betas(
            source,
            macro.indicators("SYN_LATE:level,SYN_PAYROLL:diff"),
            start=LEAK_FROM,
            end=end,
            window=24,
            securities=False,
            include_lag_rule=True,
            out=out,
            report=None,
            **fr,
        ),
        "predict": lambda out: macro.predict(
            source,
            strict,
            start=LEAK_FROM,
            end=end,
            horizons=[1, 3],
            se_method="newey-west",
            min_window=36,
            compare_revised=False,
            include_lag_rule=False,
            out=out,
            report=None,
            **fr,
        ),
        "premia_rule": lambda out: macro.premia(
            source,
            label_rule=str(rule),
            regime_artifacts=None,
            nber=None,
            start=LEAK_FROM,
            end=end,
            include_lag_rule=False,
            out=out,
            report=None,
            **fr,
        ),
    }
    results: dict[str, dict[str, Any]] = {}
    for name, fn in runs.items():
        out = tmp / f"{name}-{end}"
        shutil.rmtree(out, ignore_errors=True)
        fn(str(out))
        files = {p.stem: pd.read_parquet(p) for p in sorted(out.glob("*.parquet"))}
        files["summary"] = json.loads((out / "summary.json").read_text())
        results[name] = files
    return results


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, pd.DataFrame):
        try:
            pd.testing.assert_frame_equal(a, b, check_exact=True)
        except AssertionError:
            return False
        return True
    return bool(a == b)


@pytest.fixture(scope="module")
def leakage_base(fixture: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    tmp = tmp_path_factory.mktemp("leak-base")
    source = FixtureSource(fixture)
    return {
        "cut": _macro_outputs(source, CUT, tmp),
        "end": _macro_outputs(source, ms.CAL_END, tmp),
    }


@pytest.mark.parametrize("form", ["factor_returns_after_the_cut", *FORMS])
def test_macro_results_as_of_the_cut_ignore_what_comes_after_it(
    form: str, fixture: Path, leakage_base: dict[str, Any], tmp_path: Path
) -> None:
    """ADR 0011, decision 14, on the macro outputs; and factor returns changed after
    the cut. Results as of the cut are unchanged bit for bit, but for a dated read
    (``--include-lag-rule``) that may move only where it marks ``dated_by_rule``; the
    rolling estimates and out-of-sample forecasts dated on or before the cut are
    unchanged inside a run that goes past it; and something after the cut moves."""
    source = FixtureSource(fixture)
    if form == "factor_returns_after_the_cut":
        _perturb_factor_returns(source)
    else:
        perturb(source, form, CUT)
    cut = _macro_outputs(source, CUT, tmp_path)
    for name, files in leakage_base["cut"].items():
        for part, base in files.items():
            other = cut[name][part]
            if _equal(base, other):
                continue
            # only a dated read may move, and only on results built on dated values
            assert name == "betas_dated" and form == "lag_rule_before_realtime_start", (name, part)
            if isinstance(base, pd.DataFrame) and "dated_by_rule_share" in base.columns:
                moved = (base != other).any(axis=1)
                assert (base.loc[moved, "dated_by_rule_share"] > 0).all(), (name, part)
            assert cut[name]["summary"]["lag_rule_included"] is True
    full = _macro_outputs(source, ms.CAL_END, tmp_path)
    moved_after = []
    for name, files in leakage_base["end"].items():
        for part, base in files.items():
            if not _equal(base, full[name][part]):
                moved_after.append((name, part))
        if name in ("betas", "betas_dated"):
            a, b = files["factor_betas_rolling"], full[name]["factor_betas_rolling"]
            before = a["month"] <= CUT
            if not (name == "betas_dated" and form == "lag_rule_before_realtime_start"):
                assert _equal(
                    a[before].reset_index(drop=True), b[b["month"] <= CUT].reset_index(drop=True)
                ), (name, form)
        if name == "predict":
            # a forecast made at t, and its benchmark, use only what is known at t; the
            # outcome it is scored against is known once its months are over
            a, b = files["oos_forecasts"], full[name]["oos_forecasts"]
            made = ["factor_code", "indicator", "horizon", "month", "forecast", "benchmark"]
            assert _equal(
                a.loc[a["month"] <= CUT, made].reset_index(drop=True),
                b.loc[b["month"] <= CUT, made].reset_index(drop=True),
            ), form
            assert _equal(
                a[a["realized_month"] <= CUT].reset_index(drop=True),
                b[b["realized_month"] <= CUT].reset_index(drop=True),
            ), form
    assert moved_after, f"{form} moved nothing after the cut: it tested nothing"
