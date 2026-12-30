"""``fu regime evaluate``: the regime model's review report (ADR 0012, decision 15; EI-14.4).

What could silently mislead the owner's review: a smoothed probability shown as if it
had been known in real time, or unlabelled; a forecast in any output (EI-R15); genuine
and pseudo real time mixed; a turning point found by a run that could not have known
it, or one counted from the wrong month; a false signal that overlapped a recession; a
score that hides a certain wrong answer; a report built from runs of another version,
or a smoothed path over other data than the run's. The measures are tested as pure
functions with values worked by hand; the command end to end on the synthetic
composite, with runs from ``fu regime backfill`` and one research run on a
``lag_rule`` value (pseudo real time).
"""

from __future__ import annotations

import copy
import json
import math
import shutil
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

import regime_support as rs
from fu.cli import main
from fu.data import FixtureSource
from fu.errors import InputError, UsageError
from fu.regime import evaluate as ev
from fu.regime.model import FIRST_DRAFT, RegimeModelFile
from fu.regime.run import backfill_regime, compute_regime


def _run(as_of: date, ref: date, p: float, basis: str = "genuine", **kw: Any) -> ev.Run:
    return ev.Run(
        run_id=kw.get("run_id", f"r-{as_of}"),
        run_type=kw.get("run_type", "backfill"),
        as_of=as_of,
        reference_month=ref,
        p_contraction=p,
        basis=basis,
        parameters={},
        standard_errors={},
        input={"months": 100},
        path=Path("."),
    )


def _labels(ones: list[date], first: date, last: date) -> pd.Series:
    months = pd.date_range(first, last, freq="MS").date
    return pd.Series([1.0 if m in ones else 0.0 for m in months], index=list(months))


D = date


# --------------------------------------------------------------------------------------
# The measures


def test_a_peak_is_the_month_before_the_first_recession_month_and_a_trough_the_last() -> None:
    labels = _labels([D(2020, 3, 1), D(2020, 4, 1)], D(2019, 12, 1), D(2020, 8, 1))
    assert ev.turning_points(labels) == [
        {"turn": "peak", "month": D(2020, 2, 1)},
        {"turn": "trough", "month": D(2020, 4, 1)},
    ]


def test_detection_takes_the_first_run_after_the_turn_that_crossed_the_level() -> None:
    turns = [{"turn": "peak", "month": D(2020, 2, 1)}, {"turn": "trough", "month": D(2020, 4, 1)}]
    runs = [
        # Crossed, but its reference month is the peak itself: not after the turn.
        _run(D(2020, 4, 10), D(2020, 2, 1), 0.9),
        _run(D(2020, 5, 10), D(2020, 3, 1), 0.4),
        _run(D(2020, 6, 10), D(2020, 4, 1), 0.7),  # the peak's detection
        _run(D(2020, 7, 10), D(2020, 5, 1), 0.6),  # not yet out
        _run(D(2020, 8, 10), D(2020, 6, 1), 0.2),  # the trough's detection
    ]
    announced = {("peak", D(2020, 2, 1)): D(2020, 6, 8)}
    peak, trough = ev.detections(turns, runs, 0.5, announced)
    assert (peak["as_of"], peak["reference_month"]) == (D(2020, 6, 10), D(2020, 4, 1))
    assert peak["months_from_turn"] == 4
    assert peak["months_from_announcement"] == 0  # the same month as NBER's
    assert peak["note"] is None and peak["runs_after_turn"] == 2
    assert trough["as_of"] == D(2020, 8, 10) and trough["months_from_turn"] == 4
    assert trough["months_from_announcement"] is None
    assert trough["note"] == "NBER's announcement date was not served"


def test_a_crossing_after_the_next_turn_is_not_the_turns_detection() -> None:
    turns = [{"turn": "peak", "month": D(2020, 2, 1)}, {"turn": "trough", "month": D(2020, 3, 1)}]
    runs = [_run(D(2020, 6, 10), D(2020, 4, 1), 0.9)]
    peak, trough = ev.detections(turns, runs, 0.5, {})
    assert not peak["detected"] and peak["runs_after_turn"] == 0
    assert "no run reports a month after the turn" in peak["note"]
    assert not trough["detected"] and trough["runs_after_turn"] == 1


def test_at_one_date_the_path_takes_daily_before_backfill_before_research() -> None:
    day = D(2020, 6, 10)
    runs = [
        _run(day, D(2020, 4, 1), 0.1, run_type="research", run_id="c"),
        _run(day, D(2020, 4, 1), 0.2, run_type="backfill", run_id="b"),
        _run(day, D(2020, 4, 1), 0.3, run_type="daily", run_id="a"),
    ]
    runs.sort(key=lambda r: (r.as_of, ev.RUN_TYPE_ORDER.index(r.run_type), r.run_id))
    assert [r.run_id for r in ev.path_runs(runs)] == ["a"]
    # A month is the first run's to report it: a later run does not rewrite it.
    later = [*runs, _run(D(2020, 7, 10), D(2020, 4, 1), 0.9)]
    path = ev.realtime_path(later)
    assert path["p_contraction"].tolist() == [0.3]


def test_false_signals_are_episodes_above_the_level_with_no_recession_month() -> None:
    months = pd.date_range("2019-01-01", "2019-09-01", freq="MS").date
    p = [0.1, 0.6, 0.7, 0.2, 0.8, 0.1, 0.9, 0.9, 0.1]
    path = pd.DataFrame(
        {
            "reference_month": list(months),
            "as_of": [m.replace(day=20) for m in months],
            "basis": ["genuine"] * 6 + ["pseudo"] * 3,
            "p_contraction": p,
        }
    )
    labels = _labels([D(2019, 5, 1)], D(2019, 1, 1), D(2019, 9, 1))
    false = ev.false_signals(path, labels, 0.5)
    # Feb-Mar is one false signal; May overlaps the recession month; Jul-Aug is pseudo.
    assert [(f["first_month"], f["months"], f["bases"]) for f in false] == [
        (D(2019, 2, 1), 2, ["genuine"]),
        (D(2019, 7, 1), 2, ["pseudo"]),
    ]


def test_the_state_is_confirmed_by_consecutive_months_and_ends_at_once() -> None:
    months = [D(2019, m, 1) for m in (1, 2, 3, 4, 5, 7, 8)]  # June is missing
    p = [0.8, 0.9, 0.79, 0.9, 0.9, 0.9, 0.9]
    assert ev.contraction_state(months, p, 0.8) == [True, True, False, True, True, True, True]
    assert ev.contraction_state(months, p, 0.8, 2) == [
        False,
        True,  # the second month at or above the level
        False,  # one month below ends it
        False,
        True,
        False,  # the missing month starts the count again
        True,
    ]


def test_detection_waits_for_the_confirming_month() -> None:
    turns = [{"turn": "peak", "month": D(2020, 2, 1)}, {"turn": "trough", "month": D(2020, 5, 1)}]
    runs = [
        _run(D(2020, 5, 10), D(2020, 3, 1), 0.9),
        _run(D(2020, 5, 24), D(2020, 3, 1), 0.95),  # the same month again confirms nothing
        _run(D(2020, 6, 10), D(2020, 4, 1), 0.9),
        _run(D(2020, 7, 10), D(2020, 5, 1), 0.9),
        _run(D(2020, 8, 10), D(2020, 6, 1), 0.2),
    ]
    peak, trough = ev.detections(turns, runs, 0.8, {}, 2)
    assert (peak["as_of"], peak["reference_month"]) == (D(2020, 6, 10), D(2020, 4, 1))
    assert trough["as_of"] == D(2020, 8, 10)
    assert ev.detections(turns, runs, 0.8, {})[0]["as_of"] == D(2020, 5, 10)


def test_an_unconfirmed_month_is_no_false_signal() -> None:
    months = [D(2019, m, 1) for m in range(1, 7)]
    path = pd.DataFrame(
        {
            "reference_month": months,
            "as_of": [m.replace(day=20) for m in months],
            "basis": ["genuine"] * 6,
            "p_contraction": [0.9, 0.1, 0.9, 0.9, 0.9, 0.1],
        }
    )
    labels = _labels([], months[0], months[-1])
    assert len(ev.false_signals(path, labels, 0.8)) == 2
    (only,) = ev.false_signals(path, labels, 0.8, 2)
    assert (only["first_month"], only["months"]) == (D(2019, 4, 1), 2)


def test_the_last_parameters_are_asked_about_every_past_recession() -> None:
    months = pd.date_range("2019-01-01", "2020-06-01", freq="MS").date
    first, second = [D(2019, 4, 1), D(2019, 5, 1)], [D(2020, 3, 1), D(2020, 4, 1)]
    p = [0.1] * 18
    p[3], p[4] = 0.9, 0.7  # one month above the level, then below it
    p[14], p[15] = 0.85, 0.95
    frame = pd.DataFrame({"month": months, "p_contraction_last_parameters": p})
    labels = _labels([*first, *second], D(2019, 1, 1), D(2020, 6, 1))
    a, b = ev.last_parameters(frame, labels, 0.8, 2)
    assert (a["peak"], a["trough"], a["months"]) == (D(2019, 3, 1), D(2019, 5, 1), 2)
    assert (a["recognised"], a["highest_p"]) == (False, 0.9)
    assert (b["recognised"], b["months_in_state"]) == (True, 1)
    assert ev.last_parameters(frame, labels, 0.8)[0]["recognised"]


def test_a_gap_in_the_months_splits_an_episode() -> None:
    path = pd.DataFrame(
        {
            "reference_month": [D(2019, 1, 1), D(2019, 3, 1)],
            "as_of": [D(2019, 2, 20), D(2019, 4, 20)],
            "basis": ["genuine", "genuine"],
            "p_contraction": [0.9, 0.9],
        }
    )
    labels = _labels([], D(2019, 1, 1), D(2019, 3, 1))
    assert len(ev.false_signals(path, labels, 0.5)) == 2


def test_the_scores_by_hand_and_a_certain_wrong_answer_is_not_clipped() -> None:
    s = ev.scores(np.array([0.2, 0.9]), np.array([0.0, 1.0]))
    assert s["qps"] == pytest.approx((0.2**2 + 0.1**2) / 2)
    assert s["log_score"] == pytest.approx(-(math.log(0.8) + math.log(0.9)) / 2)
    worst = ev.scores(np.array([0.0, 0.5]), np.array([1.0, 0.0]))
    assert worst["log_score"] == math.inf


def test_an_unchanging_state_has_no_concordance_rather_than_a_number() -> None:
    c = ev.concordance_of(np.zeros(4, dtype=bool), np.array([0, 1, 1, 0.0]))
    assert c["concordance"] is None and "never changes" in c["note"]


# --------------------------------------------------------------------------------------
# The command, on the synthetic composite


def _model(status: str = "published") -> RegimeModelFile:
    document = copy.deepcopy(FIRST_DRAFT)
    document["window"]["start_month"] = "1985-01-01"
    return RegimeModelFile("us_cycle_v1", "1", document, status=status)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Backfill runs across the fixture's 2016-12 to 2017-01 recession, and one research
    run as of a date the planted lag_rule month was dated by the rule only."""
    root = tmp_path_factory.mktemp("regime-evaluate")
    fixture = rs.build(root / "fixture")
    source, model, runs = FixtureSource(fixture), _model(), root / "runs"
    backfill_regime(
        source, model, D(2016, 9, 1), D(2017, 5, 31), "backfill", runs, allow_dirty=True
    )
    compute_regime(
        source, model, D(2020, 8, 1), "research", runs, include_lag_rule=True, allow_dirty=True
    )
    model_file = root / "us_cycle_v1-1.json"
    model_file.write_text(model.text())
    return {"root": root, "fixture": fixture, "runs": runs, "model_file": model_file}


def _evaluate(built: dict[str, Path], out: Path, runs: Path | None = None) -> dict[str, Any]:
    return ev.evaluate(
        FixtureSource(built["fixture"]),
        _model(),
        [str(runs or built["runs"])],
        nber="USREC",
        level=0.5,
        out=str(out),
        report=str(out.parent / f"{out.name}.md"),
    )


@pytest.fixture(scope="module")
def report(built: dict[str, Path]) -> dict[str, Any]:
    out = built["root"] / "eval"
    result = _evaluate(built, out)
    return {"result": result, "out": out, "md": (out.parent / "eval.md").read_text()}


def test_the_outputs_and_the_report(report: dict[str, Any]) -> None:
    assert report["result"]["files"] == [
        "parameters.parquet",
        "provenance.json",
        "realtime.parquet",
        "smoothed.parquet",
        "summary.json",
        "turns.parquet",
    ]
    s = report["result"]["summary"]
    assert s["realtime_label"] == "filtered probability; not a forecast"
    assert s["nber"]["label"].startswith("ex post")
    turns = {(t["turn"], t["month"]): t for t in s["turns"]}
    peak = turns[("peak", "2016-11-01")]
    assert peak["detected"] and peak["months_from_turn"] >= 1
    assert peak["note"] == "NBER's announcement date was not served"
    assert "## Turning points" in report["md"] and "## False signals" in report["md"]


def test_every_smoothed_value_is_labelled_and_only_in_its_own_file(report: dict[str, Any]) -> None:
    out = report["out"]
    smoothed = pq.read_table(out / "smoothed.parquet").to_pandas()
    assert set(smoothed["label"]) == {"smoothed (uses data after each month; evaluation only)"}
    for name in ("realtime", "turns", "parameters"):
        columns = pq.read_table(out / f"{name}.parquet").column_names
        assert not [c for c in columns if "smooth" in c], name
    realtime = pq.read_table(out / "realtime.parquet").to_pandas()
    assert set(realtime["label"]) == {"filtered probability; not a forecast"}


def test_the_report_says_which_past_recessions_still_register(report: dict[str, Any]) -> None:
    s = json.loads((report["out"] / "summary.json").read_text())["last_parameters"]
    assert "evaluation only" in s["label"]
    assert s["recessions"] == len(s["episodes"]) and "## Past recessions" in report["md"]


def test_no_output_holds_a_forecast(report: dict[str, Any]) -> None:
    """EI-R15: nothing dated after a run's reference month, and no forward quantity."""
    out = report["out"]
    words = ("forecast", "predict", "project", "next", "expected_duration", "ahead")
    for name in ("realtime", "smoothed", "turns", "parameters"):
        columns = pq.read_table(out / f"{name}.parquet").column_names
        assert not [c for c in columns for w in words if w in c], name
    summary = json.loads((out / "summary.json").read_text())

    def keys(value: Any) -> list[str]:
        if isinstance(value, dict):
            return [k for k, v in value.items() for k in [k, *keys(v)]]
        if isinstance(value, list):
            return [k for v in value for k in keys(v)]
        return []

    assert not [k for k in keys(summary) for w in words if w in k]
    realtime = pq.read_table(out / "realtime.parquet").to_pandas()
    assert (realtime["reference_month"] < realtime["as_of"]).all()
    smoothed = pq.read_table(out / "smoothed.parquet").to_pandas()
    last = summary["smoothed"]["as_of"]
    assert smoothed["month"].max() < date.fromisoformat(last)


def test_genuine_and_pseudo_real_time_are_reported_apart(report: dict[str, Any]) -> None:
    s = report["result"]["summary"]
    assert s["months"]["pseudo"] == 1 and s["months"]["genuine"] >= 8
    m = s["measures"]
    assert m["pseudo"]["scores"]["n_months"] == 1
    assert (
        m["genuine"]["scores"]["n_months"] + m["pseudo"]["scores"]["n_months"]
        == m["all"]["scores"]["n_months"]
    )
    assert m["genuine"]["label"].startswith("genuine real time")
    assert m["pseudo"]["label"].startswith("pseudo real time")
    realtime = pq.read_table(report["out"] / "realtime.parquet").to_pandas()
    pseudo = realtime[realtime["basis"] == "pseudo"]
    assert pseudo["reference_month"].tolist() == [D(2020, 6, 1)]


def test_the_same_runs_give_the_same_outputs(
    built: dict[str, Path], report: dict[str, Any]
) -> None:
    again = built["root"] / "again"
    _evaluate(built, again)
    for name in ("realtime.parquet", "smoothed.parquet", "turns.parquet", "summary.json"):
        assert (again / name).read_bytes() == (report["out"] / name).read_bytes(), name


def test_a_run_of_another_version_is_refused(built: dict[str, Path]) -> None:
    other = built["root"] / "mixed"
    shutil.copytree(built["runs"], other)
    first = sorted(other.glob("*/manifest.json"))[0]
    manifest = json.loads(first.read_text())
    manifest["model"]["version"] = "2"
    first.write_text(json.dumps(manifest))
    with pytest.raises(InputError, match="a report is of one version"):
        _evaluate(built, built["root"] / "mixed-out", runs=other)


def test_a_smoothed_path_over_other_data_is_refused(built: dict[str, Path]) -> None:
    other = built["root"] / "edited"
    shutil.copytree(built["runs"], other)
    for path in other.glob("*/manifest.json"):
        manifest = json.loads(path.read_text())
        if manifest["as_of"] == "2020-08-01":
            manifest["input"]["values_sha256"] = "0" * 64
            path.write_text(json.dumps(manifest))
    with pytest.raises(InputError, match="not the one run"):
        _evaluate(built, built["root"] / "edited-out", runs=other)


def test_the_cli_writes_the_report_and_refuses_a_bad_level(
    built: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [
        "--format",
        "json",
        "regime",
        "evaluate",
        "--runs",
        str(built["runs"]),
        "--model-file",
        str(built["model_file"]),
        "--fixture",
        str(built["fixture"]),
        "--nber",
        "USREC",
        "--out",
        str(tmp_path / "out"),
    ]
    assert main([*args, "--level", "0.5"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["summary"]["level"] == 0.5
    assert main([*args, "--level", "1.5"]) == 2  # and --out is not empty either
    assert out["summary"]["confirm_months"] == 1
    two = [*args[:-1], str(tmp_path / "two"), "--level", "0.5"]
    assert main([*two, "--confirm-months", "0"]) == 2
    capsys.readouterr()
    assert main([*two, "--confirm-months", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["confirm_months"] == 2
    with pytest.raises(UsageError):
        ev.evaluate(
            FixtureSource(built["fixture"]),
            _model(),
            [str(built["runs"])],
            nber="USREC",
            level=0.0,
            out=str(tmp_path / "zero"),
            report=None,
        )
