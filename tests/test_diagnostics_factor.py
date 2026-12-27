"""The factor diagnostics a run writes, and ``fu diagnose`` (ADR 0008; ADR 0007 bias)."""

from __future__ import annotations

import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from fu.cli import main
from fu.diagnostics.factor import (
    DEFAULT_DIAGNOSTICS,
    DiagnosticsConfig,
    RunDiagnostics,
    rejudge,
)
from fu.industries import load_industry_map, load_sic_map
from fu.run import RunResult, backfill
from golden_support import OUTPUT_END, OUTPUT_START, golden_source
from test_run import CONFIG, IND, SIC, _run

#: fafnir's factor.diagnostic: scope and name constraints (migration 0049).
SCOPES = {"exposure", "return", "risk", "research"}
NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> RunResult:
    return _run(tmp_path_factory.mktemp("diag-run"))


def _diag(path: Path) -> pd.DataFrame:
    return pq.read_table(path / "diagnostic.parquet").to_pandas()


def test_every_row_fits_fafnirs_table_and_its_key_is_unique(run: RunResult) -> None:
    d = _diag(run.artifact)
    assert set(d["scope"]) <= SCOPES
    assert all(NAME.match(n) for n in d["name"])
    assert d["breached"].notna().all()
    key = d[["date", "scope", "name", "factor_code"]].astype(str)
    assert not key.duplicated().any()
    codes = set(pq.read_table(run.artifact / "factor_return.parquet")["factor_code"].to_pylist())
    assert set(d["factor_code"].dropna()) <= codes


def test_rows_are_summaries_not_per_security(run: RunResult) -> None:
    d = _diag(run.artifact)
    per_date = d[d["date"].notna()].groupby("date").size()
    styles = len(CONFIG.styles)
    factors = pq.read_table(run.artifact / "factor_return.parquet")["factor_code"]
    n_factors = len(set(factors.to_pylist()))
    # Per date: model-wide rows, a few per style, at most one per factor; never per name.
    assert per_date.max() <= 20 + 3 * styles + 2 * n_factors
    # Per run: a fixed number of statistics per style and per factor.
    assert len(d[d["date"].isna()]) <= 8 * (styles + n_factors) + 20


def test_the_invariants_hold_and_are_not_breached(run: RunResult) -> None:
    d = _diag(run.artifact)

    def values(name: str) -> pd.Series:
        return d.loc[d["name"] == name, "value"]

    assert values("constraint_residual").abs().max() < 1e-12
    assert values("pure_factor_max_error").max() < 1e-10
    assert values("max_abs_estu_cap_mean").max() < 1e-12
    assert values("max_abs_estu_std_dev").max() < 1e-12
    assert values("index_consistency_max_error").max() < 1e-12
    invariants = {
        "constraint_residual",
        "pure_factor_max_error",
        "max_abs_estu_cap_mean",
        "max_abs_estu_std_dev",
        "index_consistency_max_error",
    }
    assert not d[d["name"].isin(invariants)]["breached"].any()


def test_the_run_records_its_diagnostics_configuration(run: RunResult) -> None:
    block = next(b for b in run.manifest["inputs"] if b["read"] == "fu_diagnostics")
    source = block["sources"][0]
    assert source["sha256"] == DEFAULT_DIAGNOSTICS.sha256()
    assert DiagnosticsConfig.from_dict(source["configuration"]) == DEFAULT_DIAGNOSTICS


def test_dated_rows_of_a_monthly_backfill_equal_one_run(run: RunResult, tmp_path: Path) -> None:
    """Per-date statistics compare a session with the one before; chunks must agree."""
    report = backfill(
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        OUTPUT_START,
        OUTPUT_END,
        tmp_path / "out",
        tmp_path / "state",
        chunk="month",
    )
    chunks = pd.concat(_diag(tmp_path / "out" / c["run_id"]) for c in report)
    whole = _diag(run.artifact)
    keep = ["date", "scope", "name", "factor_code"]

    def dated(frame: pd.DataFrame) -> pd.DataFrame:
        # cumulative_return_year included: from configuration version 4 it is written
        # only for a year a run holds whole, and neither run holds one (R2-3)
        frame = frame[frame["date"].notna()]
        return frame.sort_values(keep, na_position="first").reset_index(drop=True)

    a, b = dated(chunks), dated(whole)
    pd.testing.assert_frame_equal(a[keep], b[keep])
    np.testing.assert_allclose(
        a["value"].to_numpy(float), b["value"].to_numpy(float), rtol=1e-9, atol=1e-15
    )


# -- bias statistics (ADR 0007) --------------------------------------------------------
def _bias(forecast_scale: float, sessions: int = 500) -> tuple[float, bool, float | None]:
    rng = np.random.default_rng(11)
    codes = ("market", "ind_a", "size")
    diag = RunDiagnostics(DEFAULT_DIAGNOSTICS, codes, ("size",), ("ind_a",), {"size": ()})
    for _ in range(sessions):
        vol = rng.uniform(0.005, 0.02, size=3)
        returns = rng.normal(size=3) * vol
        diag.factor_bias(returns, np.diag((forecast_scale * vol) ** 2))
    empty: dict[str, list[Any]] = {
        "factor_code": [],
        "date": [],
        "factor_return": [],
        "t_stat": [],
        "level": [],
    }
    rows = diag.rows(empty, {"date": [], "r2": [], "adj_r2": [], "condition_number": []}, empty)
    row = next(r for r in rows if r["name"] == "bias_statistic" and r["factor_code"] == "size")
    return row["value"], row["breached"], row["threshold"]


def test_a_correct_forecast_has_a_bias_statistic_near_one() -> None:
    value, breached, threshold = _bias(1.0)
    assert abs(value - 1.0) < 3 * math.sqrt(1 / (2 * 500))
    assert not breached
    assert threshold == pytest.approx(2.0 * math.sqrt(2 / 500))


def test_a_forecast_half_too_small_is_breached() -> None:
    value, breached, _ = _bias(0.5)
    assert value == pytest.approx(2.0, rel=0.1)
    assert breached


def test_too_few_observations_are_never_judged() -> None:
    value, breached, threshold = _bias(0.5, sessions=30)
    assert value > 1.5 and not breached and threshold is None


# -- fu diagnose -----------------------------------------------------------------------
def _diagnose(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    code = main(["--format", "json", "diagnose", *args])
    return code, json.loads(capsys.readouterr().out)


def test_diagnose_lists_breaches_and_exits_5(
    run: RunResult, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    report = tmp_path / "report.md"
    code, out = _diagnose(capsys, str(run.artifact), "--report", str(report))
    stored = _diag(run.artifact)
    expected = int(stored["breached"].sum())
    if expected:
        assert code == 5
        error = out["error"]
        assert error["code"] == "threshold_breached"
        assert error["breach_count"] == expected == len(error["breaches"])
        assert error["thresholds"] == "recorded"
        assert {b["name"] for b in error["breaches"]} == set(stored.loc[stored["breached"], "name"])
    else:
        assert code == 0
    text = report.read_text()
    assert f"run {run.run_id}" in text and "Run-level return statistics" in text


def test_a_planted_breach_exits_5_and_relaxed_thresholds_exit_0(
    run: RunResult, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    relaxed = DiagnosticsConfig(
        rules=tuple(r.__class__(r.scope, r.name, r.kind, 1e12) for r in DEFAULT_DIAGNOSTICS.rules),
        bias_min_observations=10**9,
    )
    path = tmp_path / "relaxed.json"
    path.write_text(json.dumps(relaxed.as_dict()))
    code, out = _diagnose(capsys, str(run.artifact), "--diagnostics", str(path))
    assert code == 0 and out["breach_count"] == 0 and out["thresholds"] == "given"

    planted = relaxed.as_dict()
    planted["rules"].append(
        {"scope": "exposure", "name": "estu_count", "kind": "below", "threshold": 1e9}
    )
    path.write_text(json.dumps(planted))
    code, out = _diagnose(capsys, str(run.artifact), "--diagnostics", str(path))
    assert code == 5
    breaches = out["error"]["breaches"]
    assert breaches and {b["name"] for b in breaches} == {"estu_count"}
    assert len(breaches) == run.sessions
    assert all(b["threshold"] == 1e9 for b in breaches)


def test_rejudging_with_the_recorded_configuration_changes_nothing(run: RunResult) -> None:
    rows = pq.read_table(run.artifact / "diagnostic.parquet").to_pylist()
    again = rejudge(rows, DEFAULT_DIAGNOSTICS)
    assert [r["breached"] for r in again] == [r["breached"] for r in rows]
    assert [r["threshold"] for r in again] == [r["threshold"] for r in rows]


def test_a_different_threshold_is_a_different_run_but_the_same_model(tmp_path: Path) -> None:
    from dataclasses import replace

    first = _run(tmp_path, start=OUTPUT_START, end=date(2020, 4, 30))
    other = DiagnosticsConfig(rules=DEFAULT_DIAGNOSTICS.rules[1:])
    from fu.run import compute_run

    second = compute_run(
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        OUTPUT_START,
        date(2020, 4, 30),
        "research",
        tmp_path / "out2",
        tmp_path / "state2",
        allow_dirty=True,
        diagnostics=other,
    )
    assert second.run_id != first.run_id
    assert second.manifest["model"]["config_hash"] == first.manifest["model"]["config_hash"]
    assert replace(other) == other


def test_the_winsor_hit_rate_is_judged_per_style(run: RunResult) -> None:
    """ADR 0008, amendments 2026-12-20 and 2026-12-21: each style's hit rate (its
    descriptors' highest) is a row, judged by the style's own rule where there is one
    and by the general rule otherwise; the model-wide highest is still reported, and no
    longer judged. From configuration version 5 every v1 style has its own rule, set on
    the full history (ADR 0008, amendment 2026-12-27)."""
    d = _diag(run.artifact)
    per = d[d["name"] == "winsor_hit_rate"]
    assert set(per["factor_code"]) == {s.code for s in CONFIG.styles}
    assert DEFAULT_DIAGNOSTICS.version == "5"
    own = {
        "beta": 0.07, "dividend_yield": 0.04, "earnings_yield": 0.34, "growth": 0.18,
        "investment": 0.29, "leverage": 0.23, "liquidity": 0.15, "momentum": 0.17,
        "nonlinear_size": 0.51, "profitability": 0.23, "residual_volatility": 0.29,
        "short_term_reversal": 0.15, "size": 0.16, "value": 0.17,
    }  # fmt: skip
    assert set(own) == {s.code for s in CONFIG.styles}
    for code, thr in per.groupby("factor_code")["threshold"].unique().items():
        assert list(thr) == [own[str(code)]], code
    assert (per["breached"] == (per["value"] > per["threshold"])).all()
    top = d[d["name"] == "max_winsor_hit_rate"].set_index("date")
    assert top["threshold"].isna().all() and not top["breached"].any()
    assert np.allclose(per.groupby("date")["value"].max().loc[top.index], top["value"])


def test_one_security_dominating_a_day_is_judged(run: RunResult) -> None:
    """``max_cooks_distance`` has a limit from configuration version 5: Symantec's cap,
    54 times too large, went unseen because it had none (ADR 0008, amendment 2026-12-27)."""
    from fu.diagnostics.factor import rejudge

    rows = [r for r in _diag(run.artifact).to_dict("records") if r["name"] == "max_cooks_distance"]
    assert rows
    rows[0]["value"], rows[1]["value"] = 3.0, 3.01
    judged = rejudge(rows, DEFAULT_DIAGNOSTICS)
    assert [r["threshold"] for r in judged[:2]] == [3.0, 3.0]
    assert [bool(r["breached"]) for r in judged[:2]] == [False, True]


def test_a_factor_rule_round_trips_and_a_recorded_configuration_keeps_its_hash() -> None:
    """A rule naming a factor is written with its ``factor_code`` and read back; a rule
    with none is written as before, so a configuration recorded by an earlier fu (the
    1999 pilot's) reads back to the same document and hash, and is judged as it was."""
    doc = DEFAULT_DIAGNOSTICS.as_dict()
    assert DiagnosticsConfig.from_dict(doc) == DEFAULT_DIAGNOSTICS
    assert all("factor_code" not in r for r in doc["rules"] if r["name"] != "winsor_hit_rate")
    old = dict(doc, version="1")
    old["rules"] = [r for r in doc["rules"] if r["name"] != "winsor_hit_rate"] + [
        {"scope": "exposure", "name": "max_winsor_hit_rate", "kind": "above", "threshold": 0.1}
    ]
    recorded = DiagnosticsConfig.from_dict(old)
    assert recorded.as_dict() == old
    assert recorded.rule("exposure", "max_winsor_hit_rate").threshold == 0.1  # type: ignore[union-attr]
    assert not recorded.has_rule("exposure", "winsor_hit_rate")
    rule = DEFAULT_DIAGNOSTICS.rule
    assert rule("exposure", "winsor_hit_rate", "a_new_style").threshold == 0.1  # type: ignore[union-attr]
    assert rule("exposure", "winsor_hit_rate", "dividend_yield").threshold == 0.04  # type: ignore[union-attr]
    bad = dict(doc, rules=[{**doc["rules"][0], "factor": "x"}])
    with pytest.raises(ValueError, match="unknown key"):
        DiagnosticsConfig.from_dict(bad)


def test_a_run_under_a_configuration_without_per_style_rules_writes_none(tmp_path: Path) -> None:
    """So an artifact from before them reproduces with its recorded configuration."""
    from dataclasses import replace

    from fu.diagnostics.factor import Rule
    from fu.run import compute_run

    rules = tuple(r for r in DEFAULT_DIAGNOSTICS.rules if r.name != "winsor_hit_rate") + (
        Rule("exposure", "max_winsor_hit_rate", "above", 0.10),
    )
    old = replace(DEFAULT_DIAGNOSTICS, version="1", rules=rules)
    result = compute_run(
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        OUTPUT_START,
        date(2020, 4, 30),
        "research",
        tmp_path / "out",
        tmp_path / "state",
        allow_dirty=True,
        diagnostics=old,
    )
    d = _diag(result.artifact)
    assert "winsor_hit_rate" not in set(d["name"])
    top = d[d["name"] == "max_winsor_hit_rate"]
    assert (top["threshold"] == 0.10).all()
