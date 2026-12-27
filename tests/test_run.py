"""A run end to end on the golden fixture (test strategy, sections 2, 3, 5, 6 and 8).

The model starts on the fixture's first output session so a run needs no stored state,
and its risk minimums are shortened to 20 sessions so the 60-session fixture produces a
covariance and own-history specific risk to check.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
from jsonschema import Draft202012Validator

from fu.artifacts import registry_schema, validate_manifest
from fu.cli import main
from fu.errors import InputError, ReproductionMismatch
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1, V1_STYLES
from fu.reproduce import reproduce
from fu.risk import decay, unpack_upper
from fu.run import RunResult, backfill, compute_run, registry_json
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_source

CONFIG = replace(
    US_EQUITY_V1,
    start_date=OUTPUT_START.isoformat(),
    factor_cov_min_sessions=20,
    specific_min_obs=20,
)
SIC = GOLDEN / "siccodes_synthetic.txt"
IND = GOLDEN / "industry_map_synthetic.csv"


def _run(
    tmp: Path,
    source: Any = None,
    start: date = OUTPUT_START,
    end: date = OUTPUT_END,
    config: Any = CONFIG,
    state: str = "state",
) -> RunResult:
    return compute_run(
        source or golden_source(),
        config,
        load_sic_map(SIC),
        load_industry_map(IND),
        start,
        end,
        "research",
        tmp / "out",
        tmp / state,
        allow_dirty=True,
    )


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> RunResult:
    return _run(tmp_path_factory.mktemp("golden-run"))


def _table(run: RunResult, name: str) -> pd.DataFrame:
    return pq.read_table(run.artifact / f"{name}.parquet").to_pandas()


def _exposures(run: RunResult) -> pd.DataFrame:
    frames = [
        pq.read_table(p).to_pandas() for p in sorted(run.artifact.glob("exposure/*/*/*.parquet"))
    ]
    return pd.concat(frames, ignore_index=True).sort_values(["date", "security_id"])


# -- the artifact contract (section 5) -----------------------------------------------
def test_the_artifact_matches_its_manifest_and_the_contract(run: RunResult) -> None:
    manifest = json.loads((run.artifact / "manifest.json").read_text(encoding="utf-8"))
    validate_manifest(manifest)
    assert run.artifact.name == manifest["run_id"]
    for out in manifest["outputs"]:
        path = run.artifact / out["path"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == out["sha256"]
        meta = pq.read_metadata(path)
        assert meta.num_rows == out["row_count"]
        assert [c["name"] for c in out["columns"]] == pq.read_schema(path).names
    datasets = sorted({o["dataset"] for o in manifest["outputs"]})
    assert datasets == sorted(
        [
            "descriptor",
            "exposure",
            "factor_return",
            "regression_stat",
            "factor_covariance",
            "index_level",
            "diagnostic",
        ]
    )
    reads = {b["read"] for b in manifest["inputs"]}
    assert {
        "panel_prices",
        "panel_statements",
        "panel_universe",
        "panel_classification",
        "panel_filings",
        "panel_rates",
    } <= reads
    ex = _exposures(run)
    assert manifest["summary"]["security_dates"] == len(ex)
    assert manifest["summary"]["estu_security_dates"] == int(ex["in_estu"].sum())
    assert set(ex["run_id"]) == {manifest["run_id"]}
    sorted_ok = ex.sort_values(["security_id", "date"])
    on_disk = pd.concat(
        pq.read_table(p).to_pandas() for p in sorted(run.artifact.glob("exposure/*/*/*.parquet"))
    )
    assert (
        on_disk[["security_id", "date"]]
        .reset_index(drop=True)
        .equals(sorted_ok[["security_id", "date"]].reset_index(drop=True))
    )


def test_contract_v2_every_estu_row_carries_the_cap_it_was_standardized_with(
    run: RunResult,
) -> None:
    """Contract v2 (fafnir ADR 0026, amendment): ``market_cap`` on every ESTU row, and
    the cap-weighted mean of each style over the ESTU, computed from the file alone with
    that cap, is 0 (1e-6 here, tighter than the loader's 1e-4)."""
    manifest = json.loads((run.artifact / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["contract_version"] == 2
    for out in manifest["outputs"]:
        if out["dataset"] == "exposure":
            assert {"name": "market_cap", "type": "double"} in out["columns"]
    ex = _exposures(run)
    estu = ex[ex["in_estu"].fillna(False).astype(bool)]
    assert len(estu) and estu["market_cap"].notna().all()
    assert (estu["market_cap"] > 0).all()
    worst = 0.0
    for _, day in estu.groupby("date"):
        cap = day["market_cap"].to_numpy(float)
        for style in [s.code for s in CONFIG.styles]:
            x = day[style].to_numpy(float)
            ok = np.isfinite(x)
            if ok.sum() < 2:
                continue
            worst = max(worst, abs(float(np.dot(cap[ok], x[ok]) / cap[ok].sum())))
    assert worst < 1e-6, worst


def test_imputed_bit_i_is_the_ith_style_in_position_order(run: RunResult) -> None:
    """Contract v2 states the bit order. A non-anchor style is imputed exactly where all
    of its stored descriptors are missing for a covered security, so each bit is checked
    against the descriptor file."""
    ex = _exposures(run)
    ex = ex[ex["covered"].fillna(False).astype(bool)]
    desc = pd.concat(
        pq.read_table(p).to_pandas() for p in sorted(run.artifact.glob("descriptor/*/*.parquet"))
    )
    both = ex.merge(desc, on=["security_id", "date"], how="left", suffixes=("", "_d"))
    checked = 0
    for bit, style in enumerate(s.code for s in CONFIG.styles):
        spec = next(s for s in CONFIG.styles if s.code == style)
        stored = [d for d, _ in spec.descriptors if d in desc.columns]
        if bit == 0 or not stored:
            continue  # size is the anchor; a derived style has no stored descriptor
        live = both[np.isfinite(both[style].to_numpy(float))]
        flagged = ((live["imputed"].to_numpy(np.int64) >> bit) & 1) == 1
        missing = live[stored].isna().all(axis=1).to_numpy()
        assert np.array_equal(flagged, missing), style
        checked += int(flagged.sum())
    assert checked > 0  # the fixture plants missing descriptors


# -- invariants (section 2) -----------------------------------------------------------
def _factor_wide(run: RunResult) -> pd.DataFrame:
    return _table(run, "factor_return").pivot(
        index="date", columns="factor_code", values="factor_return"
    )


def _check_identity(run: RunResult, lag: int) -> float:
    """Largest |return - fitted - specific| pairing day d's returns with day d-lag's exposures."""
    ex = _exposures(run)
    f = _factor_wide(run)
    days = sorted(ex["date"].unique())
    worst = 0.0
    for prev, day in zip(days[: len(days) - lag], days[lag:], strict=True):
        if pd.Timestamp(day).date() not in set(pd.to_datetime(f.index).date):
            continue
        fd = f.loc[f.index == pd.Timestamp(day).date()].iloc[0]
        x = ex[ex["date"] == prev].set_index("security_id")
        y = ex[(ex["date"] == day) & ex["specific_return"].notna()].set_index("security_id")
        y = y[y.index.isin(x.index)]
        xs = x.loc[y.index]
        fitted = fd["market"] + xs["industry_code"].map(fd).to_numpy()
        fitted = fitted + sum(xs[s].to_numpy(float) * fd[s] for s in V1_STYLES)
        gap = np.abs(y["total_return"].to_numpy() - fitted - y["specific_return"].to_numpy())
        worst = max(worst, float(np.max(gap)))
    return worst


def test_returns_are_explained_by_the_previous_sessions_exposures(run: RunResult) -> None:
    """Return identity, and the timing: exposures of d-1 explain returns over d.

    Exposures are stored as float32, so the identity holds to about 1e-6 on the stored
    values. Pairing the same returns with the same day's exposures (a one-day
    misalignment) breaks it by orders of magnitude, so the test detects one.
    """
    assert _check_identity(run, lag=1) < 2e-6
    ex = _exposures(run)
    f = _factor_wide(run)
    worst = 0.0
    for day in sorted(ex["date"].unique())[1:]:
        fd = f.loc[f.index == pd.Timestamp(day).date()].iloc[0]
        y = ex[(ex["date"] == day) & ex["specific_return"].notna()]
        fitted = fd["market"] + y["industry_code"].map(fd).to_numpy()
        fitted = fitted + sum(y[s].to_numpy(float) * fd[s] for s in V1_STYLES)
        worst = max(worst, float(np.max(np.abs(y["total_return"] - fitted - y["specific_return"]))))
    assert worst > 1e-3


def test_cap_weighted_industry_returns_sum_to_zero(run: RunResult) -> None:
    ex = _exposures(run)
    f = _factor_wide(run)
    for day, rows in ex[ex["regression_weight"].notna()].groupby("date"):
        fd = f.loc[f.index == pd.Timestamp(day).date()].iloc[0]
        # regression_weight is sqrt(cap) normalized, so cap is proportional to its square.
        # Each row's industry is from its regressor row: the previous session's, or for a
        # delisting return carried past coverage, its last covered session's (finding C1).
        before = ex[(ex["date"] < day) & ex["covered"]].sort_values("date")
        ind = before.groupby("security_id")["industry_code"].last()
        cap = rows.set_index("security_id")["regression_weight"] ** 2
        shares = cap.groupby(ind.loc[cap.index]).sum() / cap.sum()
        assert float((shares * fd[shares.index]).sum()) == pytest.approx(0.0, abs=1e-14)


def test_index_levels_compound_the_factor_returns(run: RunResult) -> None:
    idx = _table(run, "index_level").sort_values(["factor_code", "date"])
    f = _table(run, "factor_return").set_index(["factor_code", "date"])["factor_return"]
    for code, rows in idx.groupby("factor_code"):
        levels = rows["level"].to_numpy()
        assert levels[0] == CONFIG.index_base_level
        assert np.isnan(rows["index_return"].to_numpy()[0])
        for prev, (_, row) in zip(levels[:-1], rows.iloc[1:].iterrows(), strict=True):
            assert row["level"] == pytest.approx(prev * (1 + f[(code, row["date"])]), rel=1e-14)


def test_the_covariance_is_the_ewma_of_the_stored_factor_returns(run: RunResult) -> None:
    cov = _table(run, "factor_covariance")
    assert len(cov) > 0
    f = _factor_wide(run)
    codes = json.loads(registry_json(CONFIG, load_sic_map(SIC), load_industry_map(IND)))
    order = [x["code"] for x in codes["models"][0]["factors"]]
    lam = decay(CONFIG.factor_cov_half_life)
    for _, row in cov.iterrows():
        hist = f.loc[f.index <= row["date"], order].to_numpy()
        w = lam ** np.arange(len(hist) - 1, -1, -1)
        want = (hist * w[:, None]).T @ hist / w.sum()
        got = unpack_upper(row["packed_upper"], row["n_factors"])
        np.testing.assert_allclose(got, want, rtol=1e-10, atol=1e-18)
        assert np.linalg.eigvalsh(got).min() >= -1e-15


def test_own_specific_risk_is_the_ewma_of_the_stored_specific_returns(run: RunResult) -> None:
    ex = _exposures(run)
    lam = decay(CONFIG.specific_half_life)
    days = sorted(ex["date"].unique())
    own = ex[ex["specific_risk"].notna() & ~ex["specific_risk_structural"]]
    assert len(own) > 0
    sid, last = own.iloc[-1]["security_id"], own.iloc[-1]["date"]
    series = ex[ex["security_id"] == sid].set_index("date")["specific_return"]
    s = w = 0.0
    for day in days[1:]:  # the first session has no regression
        if day > last:
            break
        s, w = lam * s, lam * w
        u = series.get(day, np.nan)
        if np.isfinite(u):
            s, w = s + u * u, w + 1.0
    assert own.iloc[-1]["specific_risk"] == pytest.approx(np.sqrt(s / w), rel=1e-12)


def test_an_absent_transformed_column_is_recovered_by_the_stated_rule(run: RunResult) -> None:
    """ADR 0006 amendment, item 4: what a reader assumes where no column is stored.

    Orthogonalized styles carry ``<style>__transformed``. Size's transformed exposure is
    its final one. Every other style's is ``final * scale + shift`` on rows whose imputed
    bit is clear (null where it is set), with the date's step-7 constants from
    ``diagnostic.parquet``. Checked against the engine's own transformed values.
    """
    from golden_support import golden_rows

    engine = golden_rows(config=CONFIG).set_index(["date", "security_id"])
    ex = _exposures(run)
    ex = ex[ex["covered"]].copy()
    ex["day"] = ex["date"]
    ex["date"] = pd.to_datetime(ex["date"])
    ex = ex.set_index(["date", "security_id"])
    stored = {c.removesuffix("__transformed") for c in ex.columns if c.endswith("__transformed")}
    assert stored == set(CONFIG.transformed_stored) == {"nonlinear_size", "residual_volatility"}
    diag = _table(run, "diagnostic")
    const = diag[diag["scope"] == "exposure"].pivot_table(
        index=["date", "factor_code"], columns="name", values="value"
    )
    bits = {s: i for i, s in enumerate(V1_STYLES)}
    for style in V1_STYLES:
        want = engine.loc[ex.index, f"t_{style}"].to_numpy()
        final = ex[style].to_numpy(float)
        if style in stored:
            got = ex[f"{style}__transformed"].to_numpy(float)
        elif style == "size":
            got = final
        else:
            keys = list(zip(ex["day"], [style] * len(ex), strict=True))
            c = const.loc[keys]
            got = final * c["restandardize_scale"].to_numpy() + c["restandardize_shift"].to_numpy()
            imputed = (ex["imputed"].to_numpy() >> bits[style]) & 1
            got = np.where(imputed == 1, np.nan, got)
        np.testing.assert_allclose(got, want, rtol=0, atol=2e-6, equal_nan=True, err_msg=style)


# -- chunking, determinism, state (sections 2 and 6) ------------------------------------
class _RefusesEmptyRanges:
    """The golden source, refusing a range that ends before it starts as duk does
    (``DataSourceError: end date ... precedes start date ...``)."""

    def __init__(self) -> None:
        self._source = golden_source()

    def __getattr__(self, name: str) -> Any:
        read = getattr(self._source, name)

        def guarded(start: date, end: date, *args: Any, **kwargs: Any) -> Any:
            if end < start:
                raise AssertionError(f"{name}: end date {end} precedes start date {start}")
            return read(start, end, *args, **kwargs)

        return guarded if name in ("rates", "prices", "universe", "filings") else read


def test_a_run_from_the_models_first_date_asks_for_no_empty_range(
    run: RunResult, tmp_path: Path
) -> None:
    """A run that starts on the model's first date has nothing before it. It must not
    ask the warehouse for the empty range before it: duk refuses one (the host's first
    timing run, 2026-12-18, stopped there)."""
    first = _run(tmp_path, source=_RefusesEmptyRanges())
    assert first.sessions == run.sessions
    pd.testing.assert_frame_equal(_table(first, "factor_return"), _table(run, "factor_return"))


def test_a_monthly_backfill_equals_one_run(run: RunResult, tmp_path: Path) -> None:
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
    assert [c["status"] for c in report] == ["computed"] * 4
    again = backfill(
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
    assert [c["status"] for c in again] == ["already_done"] * 4
    for name in ("factor_return", "regression_stat", "factor_covariance", "index_level"):
        chunks = pd.concat(
            pq.read_table(tmp_path / "out" / c["run_id"] / f"{name}.parquet").to_pandas()
            for c in report
        ).reset_index(drop=True)
        pd.testing.assert_frame_equal(chunks, _table(run, name), check_exact=True)
    chunk_ex = (
        pd.concat(
            pq.read_table(p).to_pandas()
            for c in report
            for p in sorted((tmp_path / "out" / c["run_id"]).glob("exposure/*/*/*.parquet"))
        )
        .drop(columns="run_id")
        .sort_values(["date", "security_id"])
        .reset_index(drop=True)
    )
    one = _exposures(run).drop(columns="run_id").reset_index(drop=True)
    pd.testing.assert_frame_equal(chunk_ex, one, check_exact=True)


def test_daily_runs_across_a_month_end_equal_one_run(run: RunResult, tmp_path: Path) -> None:
    """Production computes one session at a time; it must agree with the backfill.

    The ESTU is reviewed on a month's last session (2020-05-29 here, a review that
    changes membership), which a run ending on that session knows only from the exchange
    calendar (``fu.run._engine_end``): without that, membership from 2020-05-29 differs
    and so does every factor return after it.
    """
    first = _run(tmp_path, end=date(2020, 5, 22))
    # 2020-05-25 is Memorial Day: not a session.
    days = [date(2020, 5, d) for d in (26, 27, 28, 29)] + [date(2020, 6, d) for d in (1, 2, 3)]
    run_ids = [first.run_id]
    for day in days:
        run_ids.append(_run(tmp_path, start=day, end=day).run_id)
    for name in ("factor_return", "regression_stat", "factor_covariance", "index_level"):
        daily = pd.concat(
            pq.read_table(tmp_path / "out" / rid / f"{name}.parquet").to_pandas() for rid in run_ids
        ).reset_index(drop=True)
        whole = _table(run, name)
        whole = whole[whole["date"] <= days[-1]].reset_index(drop=True)
        # Equal within the reproduction tolerance (ADR 0006), not bit for bit: the
        # engine's rolling windows are differences of cumulative sums, so a frame read
        # from a different first date rounds differently (measured: up to 1e-12 relative).
        pd.testing.assert_frame_equal(daily, whole, check_exact=False, rtol=1e-9, atol=1e-15)


def test_the_same_run_writes_the_same_bytes_and_publishes_once(
    run: RunResult, tmp_path: Path
) -> None:
    again = _run(tmp_path)
    assert again.run_id == run.run_id
    ours = {o["path"]: o["sha256"] for o in again.manifest["outputs"]}
    theirs = {o["path"]: o["sha256"] for o in run.manifest["outputs"]}
    assert ours == theirs
    third = compute_run(
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        OUTPUT_START,
        OUTPUT_END,
        "research",
        tmp_path / "out",
        tmp_path / "state2",
        allow_dirty=True,
    )
    assert not third.new and third.run_id == run.run_id


def test_a_run_needs_the_state_the_run_before_it_left(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="no stored state"):
        _run(tmp_path, start=date(2020, 4, 1))


def test_the_declared_transformed_rule_names_every_style_and_matches_the_files(
    run: RunResult,
) -> None:
    rule = CONFIG.transformed_rule
    assert set(rule) == {s.code for s in CONFIG.styles}, "every style is declared"
    assert CONFIG.as_config()["artifact"]["transformed_rule"] == rule
    ex = _exposures(run)
    carried = {c.removesuffix("__transformed") for c in ex.columns if c.endswith("__transformed")}
    assert carried == {c for c, r in rule.items() if r == "stored"}
    diag = _table(run, "diagnostic")
    restd = diag[(diag["scope"] == "exposure") & (diag["name"] == "restandardize_shift")]
    with_constants = set(restd["factor_code"])
    # A style with constants is one the pipeline re-standardized after imputing: the
    # declared "recovered" styles plus the stored (orthogonalized) ones, never "equal".
    assert {c for c, r in rule.items() if r == "recovered"} <= with_constants
    assert not {c for c, r in rule.items() if r == "equal"} & with_constants


def test_every_diagnostic_row_says_whether_it_breached(run: RunResult) -> None:
    # fafnir's factor.diagnostic.breached is NOT NULL: a row with no threshold is not
    # breached, and says so as false rather than null.
    diag = _table(run, "diagnostic")
    assert len(diag) > 0
    assert diag["breached"].notna().all()
    unthresholded = diag[diag["threshold"].isna()]
    assert (~unthresholded["breached"].astype(bool)).all()


def test_a_run_refused_on_its_state_publishes_nothing(tmp_path: Path) -> None:
    # Before the fix, a run whose end-date state differed from the one stored published
    # its artifact and only then failed on the state. The state is now staged and
    # checked before anything is published.
    first = _run(tmp_path)
    assert first.state_path is not None
    doc_path = first.state_path / "state.json"
    doc = json.loads(doc_path.read_text(encoding="utf-8"))
    doc["produced_by"] = "a-different-run"
    doc_path.write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
    fresh_out = tmp_path / "out-second"
    with pytest.raises(InputError, match="different state is already stored"):
        compute_run(
            golden_source(),
            CONFIG,
            load_sic_map(SIC),
            load_industry_map(IND),
            OUTPUT_START,
            OUTPUT_END,
            "research",
            fresh_out,
            tmp_path / "state",
            allow_dirty=True,
        )
    left = sorted(p.name for p in fresh_out.rglob("*")) if fresh_out.exists() else []
    assert left == [], f"a refused run left files behind: {left}"
    staged = sorted(p.name for p in first.state_path.parent.iterdir() if p.name.startswith("."))
    assert staged == [], f"a refused run left a staged state behind: {staged}"


# -- point-in-time leakage, end to end (section 3) -------------------------------------
def test_changing_inputs_after_t_leaves_every_output_at_t_unchanged(
    run: RunResult, tmp_path: Path
) -> None:
    from test_golden import CUT, _perturbed

    changed = _run(tmp_path, source=_perturbed())
    cut = CUT
    for name in (
        "factor_return",
        "regression_stat",
        "factor_covariance",
        "index_level",
        "diagnostic",
    ):
        a, b = _table(run, name), _table(changed, name)
        pd.testing.assert_frame_equal(
            b[b["date"] <= cut].reset_index(drop=True),
            a[a["date"] <= cut].reset_index(drop=True),
            check_exact=True,
        )
        assert name == "diagnostic" or not b[b["date"] > cut].equals(a[a["date"] > cut]), name
    ex_a = _exposures(run).drop(columns="run_id")
    ex_b = _exposures(changed).drop(columns="run_id")
    cut_ts = pd.Timestamp(cut)
    pd.testing.assert_frame_equal(
        ex_b[pd.to_datetime(ex_b["date"]) <= cut_ts].reset_index(drop=True),
        ex_a[pd.to_datetime(ex_a["date"]) <= cut_ts].reset_index(drop=True),
        check_exact=True,
    )


# -- reproduction (section 6) -----------------------------------------------------------
def test_reproduce_matches_and_a_changed_output_is_a_mismatch(
    run: RunResult, tmp_path: Path
) -> None:
    report = reproduce(
        run.artifact / "manifest.json",
        golden_source(),
        CONFIG,
        load_sic_map(SIC),
        load_industry_map(IND),
        run.state_path.parent if run.state_path else tmp_path,
        allow_dirty=True,
    )
    assert report["same_run_id"] and report["files_compared"] == 7
    copy = tmp_path / run.run_id
    import shutil

    shutil.copytree(run.artifact, copy)
    fr = pq.read_table(copy / "factor_return.parquet").to_pandas()
    fr.loc[3, "factor_return"] *= 1 + 1e-7
    pq.write_table(
        pq.read_table(copy / "factor_return.parquet").from_pandas(fr, preserve_index=False),
        copy / "factor_return.parquet",
    )
    with pytest.raises(ReproductionMismatch) as err:
        reproduce(
            copy / "manifest.json",
            golden_source(),
            CONFIG,
            load_sic_map(SIC),
            load_industry_map(IND),
            tmp_path,
            allow_dirty=True,
        )
    assert any("factor_return.parquet.factor_return" in p for p in err.value.context["problems"])


# -- the registry file and the commands (section 8) ------------------------------------
def test_the_registry_export_is_valid_and_names_the_runs_model(run: RunResult) -> None:
    doc = json.loads(registry_json(CONFIG, load_sic_map(SIC), load_industry_map(IND)))
    assert not list(Draft202012Validator(registry_schema()).iter_errors(doc))
    model = doc["models"][0]
    assert model["config_hash"] == run.manifest["model"]["config_hash"]
    assert [f["code"] for f in model["factors"]][:3] == ["market", "ind_alpha", "ind_beta"]


def test_first_observed_dates_are_measured_from_the_models_own_runs(tmp_path: Path) -> None:
    """ADR 0005: at least 90% of ESTU cap observed, measured from consecutive runs that
    start on the model's first session; a date from anything less could be too late."""
    from fu.exposures import build_exposures
    from fu.library import measure_first_observed

    sic, ind = load_sic_map(SIC), load_industry_map(IND)
    ends = [date(2020, 4, 30), date(2020, 5, 29), OUTPUT_END]
    starts = [OUTPUT_START, date(2020, 5, 1), date(2020, 6, 1)]
    source = golden_source()
    runs = [_run(tmp_path, source, a, b) for a, b in zip(starts, ends, strict=True)]
    paths = [r.artifact for r in runs]
    want = runs[0].manifest["model"]["config_hash"]
    chunks = build_exposures(golden_source(), CONFIG, sic, ind, OUTPUT_START, OUTPUT_END)
    rows = pd.concat([c.rows for c in chunks], ignore_index=True)
    # The definition, computed here from the engine's rows.
    rows = rows[rows["in_estu"]]
    expected: dict[str, str | None] = {}
    for bit, style in enumerate(V1_STYLES):
        seen = rows[f"x_{style}"].notna() & ((rows["imputed_mask"].to_numpy() >> bit) & 1 == 0)
        share = (rows["cap"] * seen).groupby(rows["date"]).sum() / rows.groupby("date")["cap"].sum()
        hit = share[share >= 0.9]
        expected[style] = str(pd.Timestamp(hit.index[0]).date()) if len(hit) else None

    measured = measure_first_observed(paths[::-1], CONFIG, want)  # any order given
    assert measured["first_observed"] == expected
    assert measured["date_from"] == OUTPUT_START.isoformat()
    doc = json.loads(registry_json(CONFIG, sic, ind, first_observed=measured["first_observed"]))
    held = {f["code"]: f["first_observed_date"] for f in doc["factors"]}
    assert {s: held[s] for s in V1_STYLES} == expected and held["market"] is None
    assert doc["models"][0]["config_hash"] == want  # never part of the hash

    with pytest.raises(InputError, match="after the model's start"):
        measure_first_observed(paths[1:], CONFIG, want)
    with pytest.raises(InputError, match="must follow one another"):
        measure_first_observed([paths[0], paths[2]], CONFIG, want)
    with pytest.raises(InputError, match="must follow one another"):
        measure_first_observed([paths[0], paths[0]], CONFIG, want)
    with pytest.raises(InputError, match="was computed by configuration"):
        measure_first_observed(paths, CONFIG, "0" * 64)


def _cli(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = main(["--format", "json", *args])
    return code, json.loads(capsys.readouterr().out)


def test_compute_and_reproduce_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"start_date": OUTPUT_START.isoformat()}), encoding="utf-8")
    common = [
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
    ]
    code, out = _cli(
        [
            "compute",
            "--from",
            "2020-03-25",
            "--to",
            "2020-04-30",
            "--out",
            str(tmp_path / "out"),
            *common,
        ],
        capsys,
    )
    assert code == 0 and out["status"] == "ok" and out["new"] is True
    maps = ["--sic-map", str(SIC), "--industry-map", str(IND), "--config", str(cfg)]
    export = ["registry", "export", *maps, "--out", str(tmp_path / "registry.json")]
    code, reg = _cli([*export, "--runs", out["artifact"]], capsys)
    held = json.loads((tmp_path / "registry.json").read_text(encoding="utf-8"))
    size = next(f for f in held["factors"] if f["code"] == "size")
    assert code == 0 and reg["measured"]["run_ids"] == [out["run_id"]]
    assert size["first_observed_date"] == reg["measured"]["first_observed"]["size"] == "2020-03-25"
    assert {"run_id", "artifact", "summary", "state", "sessions"} <= set(out)
    code, rep = _cli(
        ["run", "reproduce", str(Path(out["artifact"]) / "manifest.json"), *common], capsys
    )
    assert code == 0 and rep["same_run_id"] is True
    code, err = _cli(
        [
            "compute",
            "--from",
            "2020-03-25",
            "--to",
            "2020-04-30",
            "--out",
            str(tmp_path / "out"),
            "--sic-map",
            str(SIC),
            "--industry-map",
            str(IND),
            "--state-dir",
            str(tmp_path / "s"),
        ],
        capsys,
    )
    assert code == 2 and err["error"]["code"] == "usage"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"styles": []}), encoding="utf-8")
    code, err = _cli(
        [
            "compute",
            "--from",
            "2020-03-25",
            "--to",
            "2020-04-30",
            "--out",
            str(tmp_path / "o2"),
            *common[:6],
            "--config",
            str(bad),
            "--state-dir",
            str(tmp_path / "s2"),
        ],
        capsys,
    )
    assert code == 3 and "not a scalar model setting" in err["error"]["message"]
