"""Regime runs and their artifacts (ADR 0012, decision 22; EI-14.3).

Each test is written to fail on the defect it names:

- **Leakage**: a run as of ``T`` that changes when anything known on or after ``T``
  changes (four perturbations, including ``lag_rule`` values in their window before
  ``realtime_start``), or that differs from a run on the inputs truncated at ``T``. Each
  perturbation is shown to move a later run, or it tested nothing.
- **lag_rule inputs**: a month that rests on a ``lag_rule`` value not yet published at
  ``T`` read without being refused, or read on request without marking the run.
- **Labels**: an artifact that changes when ``USREC`` does.
- **Output**: an artifact that holds a smoothed probability, an in-sample path, a
  projected probability or a row dated after its reference month (EI-R15).
- **Contract**: a manifest outside fafnir's vendored regime contract.
- **Reproduction and determinism**: a rerun that gives other bytes, another run id or a
  reproduction that does not match (and one that matches a changed artifact).
- **Refusal**: a refused estimate that leaves an artifact behind.
"""

from __future__ import annotations

import copy
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from jsonschema import Draft202012Validator, FormatChecker

import regime_support as rs
from fu.artifacts import regime_manifest_schema
from fu.cli import main
from fu.data import FixtureSource
from fu.errors import ExitCode, InputError, OutputInvariantError, ReproductionMismatch, UsageError
from fu.regime.model import FIRST_DRAFT, RegimeModelFile, switching_options
from fu.regime.run import backfill_regime, compute_regime, read_input, reproduce_regime
from fu.regime.switching import fit_markov_switching, limit_outliers

T = date(2015, 6, 1)
LATER = date(2016, 6, 1)
FORMS = (
    "new_observations",
    "revised_after_the_cut",
    "published_on_the_cut",
    "lag_rule_before_realtime_start",
)


def _model(status: str = "published", **changes: Any) -> RegimeModelFile:
    document = copy.deepcopy(FIRST_DRAFT)
    document["window"]["start_month"] = "1985-01-01"
    for path, value in changes.items():
        section, key = path.split("__")
        document[section][key] = value
    return RegimeModelFile("us_cycle_v1", "1", document, status=status)


@pytest.fixture(scope="module")
def fixture_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return rs.build(tmp_path_factory.mktemp("regime-fixture"))


def _run(source: FixtureSource, out: Path, as_of: date = T, **kw: Any) -> Any:
    kw.setdefault("allow_dirty", True)
    model, run_type = kw.pop("model", _model()), kw.pop("run_type", "daily")
    return compute_regime(source, model, as_of, run_type, out, **kw)


def _bytes(artifact: Path) -> dict[str, bytes]:
    return {n: (artifact / n).read_bytes() for n in ("probability.parquet", "parameter.parquet")}


# --------------------------------------------------------------------------------------
# Leakage


@pytest.mark.parametrize("form", FORMS)
def test_a_run_as_of_t_ignores_what_was_known_on_or_after_t(
    fixture_dir: Path, tmp_path: Path, form: str
) -> None:
    base = _run(FixtureSource(fixture_dir), tmp_path / "a")
    base_later = _run(FixtureSource(fixture_dir), tmp_path / "a", LATER)
    perturbed = rs.perturb(FixtureSource(fixture_dir), form, T)
    again = _run(perturbed, tmp_path / "b")
    assert _bytes(again.artifact) == _bytes(base.artifact), form
    assert again.manifest["input"] == base.manifest["input"]
    assert again.run_id == base.run_id
    # ... and the perturbation is real: a later run moves.
    later = _run(perturbed, tmp_path / "b", LATER)
    assert later.manifest["input"]["values_sha256"] != base_later.manifest["input"]["values_sha256"]
    assert _bytes(later.artifact) != _bytes(base_later.artifact), form


def test_a_run_equals_a_run_on_inputs_truncated_at_t(fixture_dir: Path, tmp_path: Path) -> None:
    full = _run(FixtureSource(fixture_dir), tmp_path / "a")
    cut = _run(rs.truncate(FixtureSource(fixture_dir), T), tmp_path / "b")
    assert _bytes(cut.artifact) == _bytes(full.artifact)
    assert cut.run_id == full.run_id


def test_the_reference_month_is_the_last_known_at_t(fixture_dir: Path, tmp_path: Path) -> None:
    result = _run(FixtureSource(fixture_dir), tmp_path)
    m = result.manifest
    # March 2015 is first known on 10 May; April's on 10 June, after T.
    assert m["reference_month"] == "2015-03-01" == m["window"]["last_month"]
    assert m["reference_age_months"] == 3
    assert m["window"]["first_month"] == "1985-02-01"  # the first log change
    assert date.fromisoformat(m["input"]["last_realtime_start"]) < T


# --------------------------------------------------------------------------------------
# lag_rule inputs (decision 16)


def test_a_month_resting_on_a_lag_rule_value_is_refused_by_default(
    fixture_dir: Path, tmp_path: Path
) -> None:
    """June 2020 is dated by the rule from 20 July and ordinary from 15 September."""
    as_of = date(2020, 9, 1)
    with pytest.raises(InputError, match="lag_rule"):
        _run(FixtureSource(fixture_dir), tmp_path, as_of)
    assert not any(tmp_path.glob("*/manifest.json"))


def test_a_research_run_may_include_it_and_is_marked(fixture_dir: Path, tmp_path: Path) -> None:
    as_of = date(2020, 9, 1)
    result = _run(
        FixtureSource(fixture_dir),
        tmp_path,
        as_of,
        run_type="research",
        include_lag_rule=True,
    )
    record = result.manifest["input"]
    assert record["real_time"] == "dated" and record["dated_by_rule"] >= 1
    assert result.manifest["run_type"] == "research"
    # A production run type may not.
    with pytest.raises(UsageError, match="research"):
        _run(FixtureSource(fixture_dir), tmp_path, as_of, include_lag_rule=True)
    # From its realtime_start on, the value is ordinary and a strict run reads it.
    after = _run(FixtureSource(fixture_dir), tmp_path, date(2020, 9, 20))
    assert after.manifest["input"]["dated_by_rule"] == 0


# --------------------------------------------------------------------------------------
# Labels and output


def test_perturbing_usrec_changes_no_artifact_byte(fixture_dir: Path, tmp_path: Path) -> None:
    base = _run(FixtureSource(fixture_dir), tmp_path / "a")
    source = FixtureSource(fixture_dir)
    rows = source.table("indicator_vintages").to_pylist()
    for r in rows:
        if r["code"] == "USREC":
            flipped = 1 - int(float(r["value_exact"]))
            text = str(flipped)
            r["value"], r["value_exact"], r["value_text"] = float(flipped), text, text
    again = _run(rs.replace_vintages(source, rows), tmp_path / "b")
    assert _bytes(again.artifact) == _bytes(base.artifact)
    assert again.run_id == base.run_id
    reads = json.dumps(again.manifest["inputs"])
    assert "USREC" not in reads


def test_the_artifact_holds_the_reference_month_and_nothing_else(
    fixture_dir: Path, tmp_path: Path
) -> None:
    """EI-R15: no smoothed probability, no in-sample path, no projected probability."""
    result = _run(FixtureSource(fixture_dir), tmp_path)
    files = sorted(p.name for p in result.artifact.iterdir())
    assert files == ["manifest.json", "parameter.parquet", "probability.parquet"]
    prob = pq.read_table(result.artifact / "probability.parquet")
    assert prob.column_names == ["as_of", "reference_month", "state", "probability"]
    assert prob.num_rows == 2
    assert set(prob["reference_month"].to_pylist()) == {date(2015, 3, 1)}
    assert prob["state"].to_pylist() == ["contraction", "expansion"]
    assert sum(prob["probability"].to_pylist()) == pytest.approx(1.0, abs=1e-12)
    params = pq.read_table(result.artifact / "parameter.parquet")
    assert params["parameter"].to_pylist()[-2:] == ["p_contraction_stay", "p_expansion_stay"]
    text = (result.artifact / "manifest.json").read_text().lower()
    for word in ("smooth", "predict", "forecast", "projected"):
        assert word not in text, word


def test_the_manifest_meets_fafnirs_contract(fixture_dir: Path, tmp_path: Path) -> None:
    result = _run(FixtureSource(fixture_dir), tmp_path)
    validator = Draft202012Validator(regime_manifest_schema(), format_checker=FormatChecker())
    assert [e.message for e in validator.iter_errors(result.manifest)] == []
    on_disk = json.loads((result.artifact / "manifest.json").read_text())
    assert on_disk == result.manifest
    for output in on_disk["outputs"]:
        assert pq.read_table(result.artifact / output["path"]).num_rows == output["row_count"]


# --------------------------------------------------------------------------------------
# Determinism, reproduction, refusal, status


def test_a_rerun_writes_nothing_new_and_the_same_bytes(fixture_dir: Path, tmp_path: Path) -> None:
    first = _run(FixtureSource(fixture_dir), tmp_path / "a")
    again = _run(FixtureSource(fixture_dir), tmp_path / "a")
    assert again.run_id == first.run_id and again.new is False
    elsewhere = _run(FixtureSource(fixture_dir), tmp_path / "b")
    assert elsewhere.new and _bytes(elsewhere.artifact) == _bytes(first.artifact)


def test_a_model_with_an_outlier_limit_estimates_on_limited_values(
    fixture_dir: Path, tmp_path: Path
) -> None:
    """The limit is taken over the window at T, changes only what is estimated on, and
    makes the run contract version 2; a model without it stays version 1."""
    limited = _model()
    limited.document["outliers"] = {"rule": "limit_to_median_mad", "max_robust_sd": 4}
    # One extreme month: its fall and the recovery after it are the two values limited.
    source = FixtureSource(fixture_dir)
    rows = source.table("indicator_vintages").to_pylist()
    for r in rows:
        if r["code"] == rs.CODE and r["obs_date"] == date(2010, 5, 1):
            rs._scale(r, "0.90")
    source = rs.replace_vintages(source, rows)
    plain, result = _run(source, tmp_path), _run(source, tmp_path, model=limited)
    assert plain.manifest["contract_version"] == 1
    assert result.manifest["contract_version"] == 2 and result.run_id != plain.run_id
    validator = Draft202012Validator(regime_manifest_schema(), format_checker=FormatChecker())
    assert [e.message for e in validator.iter_errors(result.manifest)] == []
    # The input is recorded as read, before the limit.
    assert result.manifest["input"] == plain.manifest["input"]
    values = read_input(source, limited.document, T, include_lag_rule=False).values
    fit = fit_markov_switching(limit_outliers(values, 4), switching_options(limited.document))
    held = pq.read_table(result.artifact / "parameter.parquet")["estimate"].to_pylist()
    assert held == list(fit.params.as_tuple())
    assert held != pq.read_table(plain.artifact / "parameter.parquet")["estimate"].to_pylist()
    report = reproduce_regime(result.artifact / "manifest.json", source, allow_dirty=True)
    assert report["same_run_id"]


def test_a_reproduced_run_matches_and_a_changed_one_does_not(
    fixture_dir: Path, tmp_path: Path
) -> None:
    result = _run(FixtureSource(fixture_dir), tmp_path)
    report = reproduce_regime(
        result.artifact / "manifest.json", FixtureSource(fixture_dir), allow_dirty=True
    )
    assert report["same_run_id"] and report["files_compared"] == 2
    # A data change before T makes the reproduction differ: exit 6.
    source = FixtureSource(fixture_dir)
    rows = source.table("indicator_vintages").to_pylist()
    for r in rows:
        if r["code"] == rs.CODE and r["obs_date"] == date(2010, 5, 1):
            rs._scale(r, "1.01")
    with pytest.raises(ReproductionMismatch):
        reproduce_regime(
            result.artifact / "manifest.json", rs.replace_vintages(source, rows), allow_dirty=True
        )


def test_reproduce_through_the_cli_exits_6_on_a_mismatch(
    fixture_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _run(FixtureSource(fixture_dir), tmp_path / "runs")
    manifest = result.artifact / "manifest.json"
    argv = ["--format", "json", "run", "reproduce", str(manifest), "--fixture", str(fixture_dir)]
    assert main([*argv, "--allow-dirty"]) == 0
    capsys.readouterr()
    table = pq.read_table(result.artifact / "probability.parquet")
    swapped = pa.array(list(reversed(table["probability"].to_pylist())))
    flipped = table.set_column(3, "probability", swapped)
    pq.write_table(flipped, result.artifact / "probability.parquet")
    assert main([*argv, "--allow-dirty"]) == 6


def test_a_refused_estimate_exits_4_and_leaves_no_artifact(
    fixture_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = _model(estimation__max_iter=2)
    with pytest.raises(OutputInvariantError) as caught:
        _run(FixtureSource(fixture_dir), tmp_path, model=model)
    assert caught.value.context["reason"] == "optimizer_failed"
    assert len(caught.value.context["starts"]) == 10
    assert list(tmp_path.iterdir()) == [] or not any(tmp_path.glob("*/manifest.json"))
    assert not any(p.name.startswith(".") for p in tmp_path.iterdir())


def test_a_draft_runs_only_as_research(fixture_dir: Path, tmp_path: Path) -> None:
    draft = _model(status="draft")
    with pytest.raises(UsageError, match="draft"):
        _run(FixtureSource(fixture_dir), tmp_path, model=draft)
    assert _run(FixtureSource(fixture_dir), tmp_path, model=draft, run_type="research").new


def test_a_window_shorter_than_the_minimum_is_refused(fixture_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(InputError, match="minimum"):
        _run(FixtureSource(fixture_dir), tmp_path, date(1990, 1, 1))


# --------------------------------------------------------------------------------------
# Backfill


def test_backfill_runs_each_vintage_change_and_resumes(fixture_dir: Path, tmp_path: Path) -> None:
    source = FixtureSource(fixture_dir)
    model = _model(window__min_months=60)
    lo, hi = date(1989, 11, 1), date(1990, 9, 30)
    report = backfill_regime(source, model, lo, hi, "backfill", tmp_path, allow_dirty=True)
    known = sorted(
        {
            r["available_on"] + timedelta(days=1)
            for r in source.table("indicator_vintages").to_pylist()
            if r["code"] == rs.CODE
        }
    )
    expected = [d for d in known if lo <= d <= hi]
    assert report["dates"] == len(expected) > 5
    assert report["run"] + report["skipped"] == len(expected) and report["skipped"] >= 1
    manifests = [json.loads(p.read_text()) for p in tmp_path.glob("*/manifest.json")]
    assert sorted(m["as_of"] for m in manifests) == sorted(
        d.isoformat() for d in expected if d.isoformat() in {m["as_of"] for m in manifests}
    )
    assert all(m["run_type"] == "backfill" for m in manifests)
    again = backfill_regime(source, model, lo, hi, "backfill", tmp_path, allow_dirty=True)
    assert again["resumed"] == len(expected) and again["run"] == 0


def test_a_backfill_with_refusals_exits_4_with_its_report(
    fixture_dir: Path, tmp_path: Path
) -> None:
    """The count and the dates are both in the report: one name each, or raising fails."""
    source = FixtureSource(fixture_dir)
    model = _model(window__min_months=60, estimation__max_iter=2)
    lo, hi = date(1989, 11, 1), date(1990, 9, 30)
    with pytest.raises(OutputInvariantError) as caught:
        backfill_regime(source, model, lo, hi, "backfill", tmp_path, allow_dirty=True)
    assert caught.value.exit_code == ExitCode.OUTPUT_INVALID == 4
    report = caught.value.context
    assert report["refused"] == len(report["refused_dates"]) >= 1
    assert report["refused"] + report["skipped"] == report["dates"] and report["run"] == 0
    progress = json.loads(Path(report["progress"]).read_text())["dates"]
    refused = sorted(k for k, v in progress.items() if v["outcome"] == "refused")
    assert report["refused_dates"] == refused


def test_the_cli_computes_a_run(
    fixture_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model_path = tmp_path / "m.json"
    model_path.write_text(_model().text())
    code = main(
        [
            "--format",
            "json",
            "regime",
            "compute",
            "--as-of",
            T.isoformat(),
            "--model-file",
            str(model_path),
            "--fixture",
            str(fixture_dir),
            "--run-type",
            "daily",
            "--out",
            str(tmp_path / "runs"),
            "--allow-dirty",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert out["label"] == "filtered probability; not a forecast"
    assert set(out["filtered_probability"]) == {"contraction", "expansion"}
    assert out["reference_month"] == "2015-03-01"
