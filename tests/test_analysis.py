"""The analysis library: reconciliation invariants and the research path (ADR 0008).

Attribution and risk decomposition are checked to add up (test strategy: what can
silently produce a wrong number); candidate evaluation is checked to find a planted
signal and to find nothing in noise.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from fu.analysis import (
    ATTRIBUTION_TOLERANCE,
    carino_coefficients,
    evaluate_candidate,
    performance_attribution,
    risk_decomposition,
)
from fu.artifacts.reader import RunArtifact
from fu.cli import main
from fu.estimation import model_factors
from fu.industries import load_industry_map
from fu.risk import unpack_upper
from fu.run import RunResult, bind_maps
from test_run import CONFIG, IND, _run

STYLES = tuple(s.code for s in CONFIG.styles)


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> RunResult:
    return _run(tmp_path_factory.mktemp("analysis-run"))


@pytest.fixture(scope="module")
def artifact(run: RunResult) -> RunArtifact:
    return RunArtifact.open(run.artifact)


@pytest.fixture(scope="module")
def industry_codes() -> tuple[str, ...]:
    industry_map = load_industry_map(IND)
    factors = model_factors(CONFIG, industry_map.industries)
    return tuple(f.code for f in factors if f.role == "industry")


# -- linking ---------------------------------------------------------------------------
def test_carino_links_daily_contributions_to_the_compounded_return() -> None:
    rng = np.random.default_rng(1)
    r = rng.normal(0.0005, 0.02, size=250)
    parts = rng.dirichlet(np.ones(4), size=250) * r[:, None]  # rows sum to r
    scale, total = carino_coefficients(r)
    assert total == pytest.approx(np.prod(1 + r) - 1, rel=1e-14)
    assert float(np.sum(scale[:, None] * parts)) == pytest.approx(total, abs=1e-14)


def test_carino_links_active_contributions_to_the_active_return() -> None:
    rng = np.random.default_rng(2)
    rp = rng.normal(0.0006, 0.02, size=120)
    rb = rp - rng.normal(0.0001, 0.003, size=120)
    rb[5] = rp[5]  # an equal day takes the limit coefficient
    scale, active = carino_coefficients(rp, rb)
    assert active == pytest.approx((np.prod(1 + rp) - 1) - (np.prod(1 + rb) - 1), rel=1e-12)
    assert float(np.dot(scale, rp - rb)) == pytest.approx(active, abs=1e-14)


# -- attribution -----------------------------------------------------------------------
def _equal_weight(frame: pd.DataFrame, mask: pd.Series) -> pd.DataFrame:
    held = frame[mask][["date", "security_id"]].copy()
    held["weight"] = 1.0 / held.groupby("date")["security_id"].transform("size")
    return held


def test_attribution_adds_up_daily_and_over_the_period(
    artifact: RunArtifact, industry_codes: tuple[str, ...]
) -> None:
    ex = artifact.exposures()
    holdings = _equal_weight(ex, ex["in_estu"].fillna(False))
    result = performance_attribution(
        holdings,
        ex,
        artifact.small("factor_return"),
        STYLES,
        industry_codes,
        context=artifact.context(),
    )
    rec = result.reconciliation
    days = len(result.daily)
    assert rec["daily_max_abs_error"] < ATTRIBUTION_TOLERANCE
    # Over the period: exact linking, plus the daily float32 rounding, linked.
    assert abs(rec["linking_error"]) < 1e-14
    assert abs(rec["linked_error"]) < days * ATTRIBUTION_TOLERANCE
    assert sum(result.groups.values()) == pytest.approx(result.total_return, abs=1e-8)
    # The total is the holdings' compounded return, computed here independently.
    by_date = {d: g.set_index("security_id") for d, g in ex.groupby("date")}
    sessions = sorted(by_date)
    daily = []
    for d, t in zip(sessions, sessions[1:], strict=False):
        w = holdings[holdings["date"] == d].set_index("security_id")["weight"]
        r = by_date[t]["total_return"].reindex(w.index).fillna(0.0)
        daily.append(float((w * r).sum()))
    assert result.portfolio_return == pytest.approx(np.prod(1 + np.array(daily)) - 1, abs=1e-14)
    assert result.context["run_ids"] == [artifact.run_id]
    assert any("first fully observed" in x for x in result.limitations)


def test_active_attribution_adds_up_to_the_active_return(
    artifact: RunArtifact, industry_codes: tuple[str, ...]
) -> None:
    ex = artifact.exposures()
    estu = ex["in_estu"].fillna(False)
    portfolio = _equal_weight(ex, estu & (ex["security_id"] % 2 == 0))
    benchmark = _equal_weight(ex, estu)
    result = performance_attribution(
        portfolio,
        ex,
        artifact.small("factor_return"),
        STYLES,
        industry_codes,
        benchmark=benchmark,
    )
    assert result.benchmark_return is not None
    assert result.total_return == pytest.approx(
        result.portfolio_return - result.benchmark_return, abs=1e-14
    )
    rec = result.reconciliation
    assert rec["daily_max_abs_error"] < ATTRIBUTION_TOLERANCE
    assert abs(rec["linking_error"]) < 1e-14
    assert abs(rec["linked_error"]) < len(result.daily) * ATTRIBUTION_TOLERANCE
    # The benchmark held against itself has no active return and nothing to explain.
    same = performance_attribution(
        benchmark,
        ex,
        artifact.small("factor_return"),
        STYLES,
        industry_codes,
        benchmark=benchmark,
    )
    assert same.total_return == 0.0
    assert all(abs(v) < 1e-15 for v in same.contributions.values())
    assert all(abs(v) < 1e-15 for v in same.groups.values())


# -- risk decomposition ----------------------------------------------------------------
def test_risk_decomposition_adds_up_and_matches_the_quadratic_form(
    artifact: RunArtifact, industry_codes: tuple[str, ...]
) -> None:
    ex = artifact.exposures()
    cov = artifact.small("factor_covariance")
    last = cov["date"].max()
    k = int(cov.loc[cov["date"] == last, "n_factors"].iloc[0])
    f = unpack_upper(cov.loc[cov["date"] == last, "packed_upper"].iloc[0], k)
    at = ex[(ex["date"] == last) & ex["covered"]]
    usable = at[at["in_estu"].fillna(False) & at["specific_risk"].notna()]
    holdings = pd.Series(1.0 / len(usable), index=usable["security_id"].to_numpy())
    result = risk_decomposition(holdings, at, f, STYLES, industry_codes)
    assert abs(result.reconciliation["factor_sum_error"]) < 1e-15
    assert abs(result.reconciliation["security_sum_error"]) < 1e-15
    # Independently: h'(X F X' + diag s^2) h, annualized.
    rows = usable.set_index("security_id").loc[holdings.index]
    x = np.zeros((len(rows), k))
    x[:, 0] = 1.0
    for i, code in enumerate(rows["industry_code"]):
        x[i, 1 + industry_codes.index(code)] = 1.0
    x[:, 1 + len(industry_codes) :] = rows[list(STYLES)].to_numpy(float)
    h = holdings.to_numpy()
    s = rows["specific_risk"].to_numpy(float)
    direct = (h @ x @ f @ x.T @ h + np.sum(h**2 * s**2)) * 252
    assert result.total_variance == pytest.approx(direct, rel=1e-12)
    assert result.factors["share_of_variance"].sum() + result.specific_variance / (
        result.total_variance
    ) == pytest.approx(1.0, abs=1e-12)


def test_active_risk_of_the_benchmark_itself_is_zero(
    artifact: RunArtifact, industry_codes: tuple[str, ...]
) -> None:
    ex = artifact.exposures()
    cov = artifact.small("factor_covariance")
    last = cov["date"].max()
    k = int(cov.loc[cov["date"] == last, "n_factors"].iloc[0])
    f = unpack_upper(cov.loc[cov["date"] == last, "packed_upper"].iloc[0], k)
    at = ex[(ex["date"] == last) & ex["covered"]]
    names = at.loc[at["specific_risk"].notna(), "security_id"].to_numpy()
    w = pd.Series(1.0 / len(names), index=names)
    result = risk_decomposition(w, at, f, STYLES, industry_codes, benchmark=w)
    assert result.total_variance == pytest.approx(0.0, abs=1e-18)


# -- candidate evaluation --------------------------------------------------------------
def _synthetic(signal_strength: float, seed: int = 3) -> tuple[pd.DataFrame, pd.DataFrame]:
    """300 names x 160 sessions: two styles, three industries, specific returns that
    load on the residual of a candidate the styles partly explain."""
    rng = np.random.default_rng(seed)
    n, t = 300, 160
    days = pd.bdate_range("2021-01-04", periods=t).date
    ids = np.arange(1, n + 1)
    industry = np.array(["ind_a", "ind_b", "ind_c"])[ids % 3]
    s1 = rng.normal(size=n)
    s2 = rng.normal(size=n)
    signal = rng.normal(size=n)
    rows, cand = [], []
    for i, d in enumerate(days):
        s1 = 0.98 * s1 + 0.2 * rng.normal(size=n)
        signal_now = 0.9 * signal + math.sqrt(1 - 0.81) * rng.normal(size=n)
        u = signal_strength * signal + 0.02 * rng.normal(size=n) if i else np.full(n, np.nan)
        signal = signal_now
        cand.append(pd.DataFrame({"date": d, "security_id": ids, "value": signal + 0.8 * s1}))
        rows.append(
            pd.DataFrame(
                {
                    "security_id": ids,
                    "date": d,
                    "style_one": s1,
                    "style_two": s2,
                    "industry_code": industry,
                    "in_estu": True,
                    "covered": True,
                    "regression_weight": np.full(n, 1.0 / n) if i else np.nan,
                    "specific_return": u,
                    "total_return": u + 0.01 * s1 if i else np.nan,
                }
            )
        )
    return pd.concat(cand, ignore_index=True), pd.concat(rows, ignore_index=True)


def test_a_planted_signal_is_found_net_of_the_model() -> None:
    cand, ex = _synthetic(0.004)
    out = evaluate_candidate(cand, ex, ("style_one", "style_two"), horizons=(1, 5))
    ic1 = out["ic_by_horizon"]["1"]
    assert ic1["ic"]["mean"] > 0.1 and ic1["ic"]["t_stat"] > 10
    assert ic1["rank_ic"]["mean"] > 0.1
    assert out["return_net_of_model"]["mean"] > 0
    assert out["return_net_of_model"]["t_stat"] > 10
    assert out["quantile_spread"]["mean"] > 0
    assert out["incremental_r2_mean"] > 0.01
    # The candidate loads on style_one, and the evaluation says so.
    assert out["correlation_with_styles"]["style_one"] > 0.3
    assert out["vif_mean"] > 1.2
    # The signal is persistent, so the exposure is too, and IC decays with horizon.
    assert out["exposure_autocorrelation_mean"] > 0.5
    assert out["ic_by_horizon"]["5"]["ic"]["mean"] > 0


def test_noise_is_not_found() -> None:
    cand, ex = _synthetic(0.0, seed=4)
    out = evaluate_candidate(cand, ex, ("style_one", "style_two"), horizons=(1,))
    ic1 = out["ic_by_horizon"]["1"]["ic"]
    assert abs(ic1["t_stat"]) < 3
    assert abs(out["return_net_of_model"]["t_stat"]) < 3


def test_factor_evaluate_command(
    run: RunResult, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ex = RunArtifact.open(run.artifact).exposures(columns=["date", "security_id"])
    rng = np.random.default_rng(5)
    cand = ex.assign(value=rng.normal(size=len(ex)))
    path = tmp_path / "candidate.csv"
    cand.to_csv(path, index=False)
    report = tmp_path / "eval.md"
    code = main(
        [
            "--format",
            "json",
            "factor",
            "evaluate",
            "--candidate",
            str(path),
            "--artifact",
            str(run.artifact),
            "--horizons",
            "1,5",
            "--report",
            str(report),
        ]
    )
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert code == 0, out
    evaluation = out["evaluation"]
    assert evaluation["context"]["run_ids"] == [run.run_id]
    assert set(evaluation["ic_by_horizon"]) == {"1", "5"}
    assert "Candidate factor" in report.read_text()


def test_bind_maps_is_available_for_callers() -> None:
    # The analysis tests build the factor list the run used; guard the helper they rely on.
    assert callable(bind_maps)
