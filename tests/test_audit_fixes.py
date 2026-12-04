"""Regression tests for the independent audit before the backfill (ROADMAP, M9 gate).

Each test reproduces a defect the audit demonstrated on fu 0.6.0 and fails on that
code: C1 (imputed delisting returns that reached nothing), C2 (one fundamentals age
shared by every item of a kind), M1 (a condition number and a precision that depended on
which industry the constraint eliminated), minor 4 (no check independent of the
estimator's own algebra) and minor 5 (an attribution tolerance that was only reported).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from fu import descriptors as desc
from fu.analysis import ReconciliationError, performance_attribution
from fu.estimation import CrossSection, estimate_day, model_factors
from fu.fundamentals import fundamental_panel
from fu.industries import load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1
from fu.run import RunResult, compute_run
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_source

CONFIG = replace(
    US_EQUITY_V1,
    start_date=OUTPUT_START.isoformat(),
    factor_cov_min_sessions=20,
    specific_min_obs=20,
)


# -- C1: an imputed delisting return always reaches the regression ----------------------
def _run(tmp: Path, source: Any) -> RunResult:
    return compute_run(
        source,
        CONFIG,
        load_sic_map(GOLDEN / "siccodes_synthetic.txt"),
        load_industry_map(GOLDEN / "industry_map_synthetic.csv"),
        OUTPUT_START,
        OUTPUT_END,
        "research",
        tmp / "out",
        tmp / "state",
        allow_dirty=True,
    )


def _with_universe(**changes: dict[str, date]) -> Any:
    """The golden source with some securities' delisting dates moved."""
    src = golden_source()
    rows = src.table("universe").to_pylist()
    for r in rows:
        for key, value in changes.get(str(r["security_id"]), {}).items():
            r[key] = value
    src.replace("universe", pa.Table.from_pylist(rows, schema=src.table("universe").schema))
    return src


def _exposures(run: RunResult) -> pd.DataFrame:
    frames = [pq.read_table(p).to_pandas() for p in run.artifact.glob("exposure/*/*/*.parquet")]
    ex = pd.concat(frames, ignore_index=True)
    ex["imputed"] = ex["imputed"].fillna(0).astype(np.int64)
    return ex


def _imputed_rows(run: RunResult) -> pd.DataFrame:
    frames = [pq.read_table(p).to_pandas() for p in run.artifact.glob("exposure/*/*/*.parquet")]
    ex = pd.concat(frames, ignore_index=True)
    return ex[ex["return_imputed"]].set_index("security_id")


def _unplaced(run: RunResult) -> float:
    d = pq.read_table(run.artifact / "diagnostic.parquet").to_pandas()
    hit = d[d["name"] == "delisting_returns_unplaced"]
    return float(hit["value"].sum()) if len(hit) else 0.0


def _assert_placed(row: pd.Series, expected: float, *, in_regression: bool = True) -> None:
    """The return is stored with a specific return; a regression row iff its carried
    row was an ESTU member (its last review decides, ADR 0003)."""
    assert row["total_return"] == pytest.approx(expected)
    assert np.isfinite(row["specific_return"]), "the imputed return has a specific return"
    assert np.isfinite(row["regression_weight"]) == in_regression


def test_c1_the_golden_merger_return_is_placed(tmp_path: Path) -> None:
    # 1007: delisted 2020-05-08, its merger event recorded 2020-05-12. The return lands
    # on 2020-05-12, after coverage ended; on 0.6.0 it reached nothing.
    run = _run(tmp_path, golden_source())
    rows = _imputed_rows(run)
    assert 1007 in rows.index, "the merger's imputed return was dropped"
    _assert_placed(rows.loc[1007], 0.0)
    assert 1006 in rows.index
    assert _unplaced(run) == 0.0


def test_c1_a_terminal_event_recorded_after_the_delisting_date(tmp_path: Path) -> None:
    run = _run(tmp_path, _with_universe(**{"1006": {"delist_event_date": date(2020, 5, 5)}}))
    rows = _imputed_rows(run)
    assert 1006 in rows.index, "the -55% bankruptcy return was dropped"
    _assert_placed(rows.loc[1006], -0.55)


def test_c1_a_delisting_dated_long_after_the_last_trade(tmp_path: Path) -> None:
    # 26 sessions after the last trade: the carried cap has lapsed before the return.
    later = {"delisted_date": date(2020, 6, 5), "delist_event_date": date(2020, 6, 5)}
    run = _run(tmp_path, _with_universe(**{"1006": later}))
    rows = _imputed_rows(run)
    assert 1006 in rows.index, "the return was dropped once the carried cap lapsed"
    # Its last covered row is the 2020-05-29 review's, which dropped it from the ESTU
    # (no trading in the window): a specific return, but not a regression row.
    _assert_placed(rows.loc[1006], -0.55, in_regression=False)
    assert _unplaced(run) == 0.0


# -- C2: each fundamental field is aged by its own fiscal date --------------------------
def _statement_rows() -> pa.Table:
    rows: list[dict[str, Any]] = []

    def add(item: str, fiscal: date, known: date, value: float, period: str = "quarter") -> None:
        rows.append(
            {
                "security_id": 1,
                "statement": "x",
                "item": item,
                "item_class": "x",
                "period_type": period,
                "fiscal_date": fiscal,
                "value": value,
                "version_no": 1,
                "known_from": known,
                "known_to": None,
                "knowledge_source": "filed",
                "reported_currency": "USD",
            }
        )

    for y in (2019, 2020):
        for m, d in ((3, 31), (6, 30), (9, 30), (12, 31)):
            f = date(y, m, d)
            if f > date(2020, 3, 31):
                continue
            k = date(f.year + (f.month == 12), f.month % 12 + 1, 15)
            add("total_assets", f, k, 1000.0)
            add("total_equity_parent", f, k, 500.0)
            add("net_income_common", f, k, 10.0)
            add("revenue", f, k, 100.0)
    # Last reported in fiscal 2014; nothing since.
    add("total_debt", date(2014, 12, 31), date(2015, 2, 15), 900.0)
    add("dividends_paid", date(2014, 12, 31), date(2015, 2, 15), -40.0, period="annual")
    schema = pa.schema(
        [
            ("security_id", pa.int64()),
            ("statement", pa.string()),
            ("item", pa.string()),
            ("item_class", pa.string()),
            ("period_type", pa.string()),
            ("fiscal_date", pa.date32()),
            ("value", pa.float64()),
            ("version_no", pa.int32()),
            ("known_from", pa.date32()),
            ("known_to", pa.date32()),
            ("knowledge_source", pa.string()),
            ("reported_currency", pa.string()),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _no_splits() -> pa.Table:
    return pa.table(
        {
            "security_id": pa.array([], pa.int64()),
            "ex_date": pa.array([], pa.date32()),
            "split_ratio": pa.array([], pa.float64()),
        }
    )


def test_c2_a_stale_item_is_not_used_because_another_is_current() -> None:
    sessions = np.array(["2020-06-01"], dtype="datetime64[D]")
    panel = fundamental_panel(_statement_rows(), _no_splits(), sessions, np.array([1]))
    stale_days = int((np.datetime64("2020-06-01") - np.datetime64("2014-12-31")).astype(int))
    # Each field carries the age of the value it holds, not its kind's newest.
    assert panel.ages["total_debt"][0, 0] == stale_days
    assert panel.ages["total_assets"][0, 0] == 62
    assert panel.ages["ttm_dividends"][0, 0] == stale_days
    assert panel.ages["ttm_revenue"][0, 0] == 62
    ctx = SimpleNamespace(
        fundamentals=panel,
        out_rows=np.array([0]),
        max_statement_age_days=450,
        max_annual_age_days=550,
    )
    assert np.isnan(desc.Context.fundamental(ctx, "total_debt", "stock")[0, 0])  # type: ignore[arg-type]
    assert np.isnan(desc.Context.fundamental(ctx, "ttm_dividends", "flow")[0, 0])  # type: ignore[arg-type]
    assert desc.Context.fundamental(ctx, "total_assets", "stock")[0, 0] == 1000.0  # type: ignore[arg-type]
    assert desc.Context.fundamental(ctx, "ttm_revenue", "flow")[0, 0] == 400.0  # type: ignore[arg-type]


# -- M1 and minor 4: the estimator against an independent constrained solve -------------
def _random_day(seed: int, n: int = 400, n_ind: int = 6) -> tuple[Any, ...]:
    rng = np.random.default_rng(seed)
    cfg = US_EQUITY_V1
    factors = model_factors(cfg, tuple(f"I{i}" for i in range(n_ind)))
    k_s = len(cfg.styles)
    x = rng.standard_normal((n, k_s))
    industry = rng.integers(0, n_ind, n)
    industry[:5] = n_ind - 2  # small but present
    cap = np.exp(rng.normal(22, 1.5, n))
    estu = rng.random(n) < 0.8
    industry[estu & (industry == n_ind - 1)] = 2  # the last industry has no ESTU member
    x[3, 4] = np.nan
    r = rng.normal(0, 0.02, n)
    one = np.ones(n, bool)
    one[7] = False  # a return spanning a halt
    return cfg, factors, x, industry, cap, estu, r, one


def _kkt(x, industry, cap, estu, r, one, n_ind, k_s):  # type: ignore[no-untyped-def]
    """Constrained WLS solved as a KKT system, written from the model's definition."""
    rows = estu & one & np.all(np.isfinite(x), axis=1) & (industry >= 0)
    idx = np.flatnonzero(rows)
    present = sorted(set(industry[idx].tolist()))
    m = len(present)
    d = np.zeros((len(idx), 1 + m + k_s))
    d[:, 0] = 1.0
    for j, i in enumerate(industry[idx]):
        d[j, 1 + present.index(i)] = 1.0
    d[:, 1 + m :] = x[idx]
    w = np.sqrt(cap[idx])  # the regression weight: square root of cap
    shares = np.array([cap[idx][industry[idx] == i].sum() for i in present]) / cap[idx].sum()
    a = np.zeros((1, d.shape[1]))
    a[0, 1 : 1 + m] = shares  # cap-weighted industry returns sum to zero
    wn = w / w.mean()
    kkt = np.block([[d.T @ (d * wn[:, None]), a.T], [a, np.zeros((1, 1))]])
    sol = np.linalg.solve(kkt, np.concatenate([d.T @ (wn * r[idx]), [0.0]]))[:-1]
    resid = r[idx] - d @ sol
    dof = len(idx) - (d.shape[1] - 1)
    s2 = float(wn @ resid**2 / dof)
    se = np.sqrt(s2 * np.diag(np.linalg.inv(kkt))[:-1])
    ybar = float(w @ r[idx] / w.sum())
    r2 = 1.0 - float(w @ resid**2) / float(w @ (r[idx] - ybar) ** 2)
    slot = [0] + [1 + i for i in present] + list(range(1 + n_ind, 1 + n_ind + k_s))
    return slot, sol, se, r2


def test_minor4_the_estimator_matches_an_independent_kkt_solve() -> None:
    cfg, factors, x, industry, cap, estu, r, one = _random_day(7)
    xs = CrossSection(np.arange(len(r), dtype=np.int64), x, industry, estu, cap)
    res = estimate_day(xs, r, one, factors, cfg)
    slot, f, se, r2 = _kkt(x, industry, cap, estu, r, one, 6, len(cfg.styles))
    np.testing.assert_allclose(res.factor_return[slot], f, rtol=0, atol=1e-12)
    np.testing.assert_allclose(res.std_error[slot], se, rtol=1e-9)
    np.testing.assert_allclose(res.t_stat[slot], f / se, rtol=1e-8)
    assert res.r2 == pytest.approx(r2, abs=1e-12)
    assert "ind_i5" in res.absent  # no ESTU member: absent, never zero
    assert np.isnan(res.factor_return[6])


def test_m1_relabelling_industries_changes_neither_returns_nor_condition() -> None:
    rng = np.random.default_rng(3)
    cfg = US_EQUITY_V1
    n, n_ind = 3000, 30
    factors = model_factors(cfg, tuple(f"I{i}" for i in range(n_ind)))
    x = rng.standard_normal((n, len(cfg.styles)))
    industry = rng.integers(0, n_ind - 1, n)
    cap = np.exp(rng.normal(22, 1.5, n))
    industry[:3] = n_ind - 1  # the map's last industry: three micro names
    cap[:3] = 1e6
    r = rng.normal(0, 0.02, n)
    ones = np.ones(n, bool)
    res = estimate_day(
        CrossSection(np.arange(n, dtype=np.int64), x, industry, ones, cap), r, ones, factors, cfg
    )
    swapped = industry.copy()
    swapped[industry == n_ind - 1] = 0
    swapped[industry == 0] = n_ind - 1
    res2 = estimate_day(
        CrossSection(np.arange(n, dtype=np.int64), x, swapped, ones, cap), r, ones, factors, cfg
    )
    f2 = res2.factor_return.copy()
    f2[[1, n_ind]] = f2[[n_ind, 1]]
    np.testing.assert_allclose(res.factor_return, f2, rtol=0, atol=1e-12)
    assert res2.condition_number == pytest.approx(res.condition_number, rel=1e-9)
    assert res.condition_number < 1e6, "a well-posed day must not breach the threshold"


# -- minor 5: attribution reconciliation is enforced -----------------------------------
def test_minor5_a_reconciliation_break_is_refused_not_reported() -> None:
    # Exposures that do not explain the stored specific return: the parts cannot add up.
    days = [pd.Timestamp("2020-06-01"), pd.Timestamp("2020-06-02")]
    exposures = pd.DataFrame(
        {
            "date": [days[0], days[1]],
            "security_id": [1, 1],
            "covered": [True, True],
            "industry_code": ["ind_a", "ind_a"],
            "size": [1.0, 1.0],
            "imputed": [0, 0],
            "total_return": [np.nan, 0.01],
            "specific_return": [np.nan, 0.05],  # inconsistent with r - x f
        }
    )
    factor_returns = pd.DataFrame(
        {
            "factor_code": ["market", "ind_a", "size"],
            "date": [days[1]] * 3,
            "factor_return": [0.001, 0.0, 0.002],
        }
    )
    holdings = pd.DataFrame({"date": [days[0]], "security_id": [1], "weight": [1.0]})
    with pytest.raises(ReconciliationError):
        performance_attribution(holdings, exposures, factor_returns, ("size",), ("ind_a",))


def test_minor5_float32_exposures_reconcile_within_their_own_rounding() -> None:
    # A crisis-sized day: large exposures and factor returns, exposures stored as float32.
    rng = np.random.default_rng(11)
    n = 200
    days = [pd.Timestamp("2020-03-13"), pd.Timestamp("2020-03-16")]
    styles = tuple(f"s{i}" for i in range(14))
    x64 = rng.standard_normal((n, len(styles))) * 3.0
    x64[:, 1] = x64[:, 0] ** 3  # a nonlinear-size-like column, magnitudes near 30
    f = np.concatenate([[-0.12, 0.0], rng.normal(0, 0.03, len(styles))])
    u = rng.normal(0, 0.05, n)
    r = f[0] + x64 @ f[2:] + u
    x32 = x64.astype(np.float32).astype(np.float64)
    base = {"security_id": np.arange(n), "covered": True, "industry_code": "ind_a", "imputed": 0}
    d0 = pd.DataFrame({**base, "date": days[0], **{s: x32[:, j] for j, s in enumerate(styles)}})
    d0["total_return"], d0["specific_return"] = np.nan, np.nan
    d1 = d0.copy()
    d1["date"] = days[1]
    d1["total_return"], d1["specific_return"] = r, u
    codes = ("market", "ind_a", *styles)
    fr = pd.DataFrame({"factor_code": codes, "date": days[1], "factor_return": f})
    holdings = pd.DataFrame({"date": days[0], "security_id": np.arange(n), "weight": 1.0 / n})
    res = performance_attribution(
        holdings, pd.concat([d0, d1], ignore_index=True), fr, styles, ("ind_a",)
    )
    rec = res.reconciliation
    assert abs(rec["daily_max_abs_error"]) <= rec["daily_rounding_bound"]
    assert abs(rec["linking_error"]) < 1e-12


# -- minor 1 (its plain bug): an imputation that cannot fit leaves no half-filled style --
def test_minor1_an_unfittable_imputation_marks_the_style_absent() -> None:
    from fu.exposures import exposures_on
    from fu.model import Style

    rng = np.random.default_rng(5)
    n = 60
    cfg = replace(
        US_EQUITY_V1,
        styles=(Style("size", (("d_size", 1.0),)), Style("value", (("d_value", 1.0),))),
        min_style_observations=30,
    )
    cap = np.exp(rng.normal(22, 1.0, n))
    value = rng.normal(size=n)
    value[40:] = np.nan  # 40 observed (above the floor of 30), 20 to impute
    industry = np.full(n, -1)
    industry[0] = 0  # one classified name: far too few rows to fit size + industry
    raw = {"d_size": np.log(cap), "d_value": value}
    cs = exposures_on(raw, cap, np.ones(n, bool), np.ones(n, bool), industry, cfg)
    assert "value" in cs.absent, "the style was left half filled"
    assert np.isnan(cs.final["value"]).all()
    assert not cs.imputed["value"].any()


# -- minor 1 (the owner's decision): ten observations per imputation parameter ---------
def _thin_fit(observed: int, n_industries: int = 3, ratio: int | None = None) -> Any:
    """A date with ``observed`` ESTU values of a style over ``n_industries`` industries,
    and 20 ESTU names (in those industries) missing it."""
    from fu.exposures import exposures_on
    from fu.model import Style

    rng = np.random.default_rng(11)
    n = observed + 20
    extra = {} if ratio is None else {"min_obs_per_imputation_parameter": ratio}
    cfg = replace(
        US_EQUITY_V1,
        styles=(Style("size", (("d_size", 1.0),)), Style("value", (("d_value", 1.0),))),
        min_style_observations=20,
        **extra,
    )
    cap = np.exp(rng.normal(22, 1.0, n))
    value = rng.normal(size=n)
    value[observed:] = np.nan
    industry = np.arange(n) % n_industries
    raw = {"d_size": np.log(cap), "d_value": value}
    return exposures_on(raw, cap, np.ones(n, bool), np.ones(n, bool), industry, cfg)


def test_minor1_a_thin_imputation_fit_makes_the_style_absent() -> None:
    # 25 observed over 3 industries: 4 parameters (Size + 3 levels), floor 40. Above
    # min_style_observations (20), so before the owner's rule it was imputed.
    cs = _thin_fit(25)
    assert "value" in cs.absent, "a thin fit (25 < 40) was used to impute"
    assert np.isnan(cs.final["value"]).all()
    assert not cs.imputed["value"].any()


def test_minor1_a_fit_above_the_floor_imputes() -> None:
    cs = _thin_fit(45)  # floor 40
    assert "value" not in cs.absent
    assert cs.imputed["value"].sum() == 20
    assert np.isfinite(cs.final["value"]).all()
    # The floor is inclusive: exactly ten per parameter imputes, one fewer does not.
    assert "value" not in _thin_fit(40).absent
    assert "value" in _thin_fit(39).absent


def test_minor1_the_floor_counts_industries_among_fitted_rows_only() -> None:
    # 35 observed in 2 industries (floor 30), and 20 missing names spread over 3: the
    # third industry has no observed name, takes the average term, and is no parameter.
    from fu.exposures import impute

    rng = np.random.default_rng(3)
    n = 55
    cap = np.exp(rng.normal(22, 1.0, n))
    size = rng.normal(size=n)
    y = rng.normal(size=n)
    y[35:] = np.nan
    industry = np.r_[np.arange(35) % 2, np.arange(20) % 3]
    ones = np.ones(n, bool)
    assert impute(y, size, industry, cap, ones, ones, 10) is not None
    assert impute(y, size, industry, cap, ones, ones, 12) is None  # floor 36 > 35


def test_minor1_the_ratio_is_part_of_the_model_hash() -> None:
    from fu.artifacts.registry import config_hash

    def doc(cfg: Any) -> dict[str, Any]:
        return {
            "model_family": cfg.model_family,
            "start_date": cfg.start_date,
            "config": cfg.as_config(),
            "factors": [],
        }

    assert US_EQUITY_V1.min_obs_per_imputation_parameter == 10
    assert US_EQUITY_V1.as_config()["min_obs_per_imputation_parameter"] == 10
    thin = replace(US_EQUITY_V1, min_obs_per_imputation_parameter=5)
    assert config_hash(doc(thin)) != config_hash(doc(US_EQUITY_V1))


def test_minor1_a_thin_fit_absence_reaches_the_artifact(tmp_path: Path) -> None:
    # The golden fixture's ESTU is small. With a ratio high enough that no date can fit,
    # every style that needs imputing is absent: in the exposure file (all null that
    # date), the diagnostics (style_absent) and never flagged imputed.
    cfg = replace(CONFIG, min_obs_per_imputation_parameter=1000)
    run = compute_run(
        golden_source(),
        cfg,
        load_sic_map(GOLDEN / "siccodes_synthetic.txt"),
        load_industry_map(GOLDEN / "industry_map_synthetic.csv"),
        OUTPUT_START,
        OUTPUT_END,
        "research",
        tmp_path / "out",
        tmp_path / "state",
        allow_dirty=True,
    )
    base = _run(tmp_path / "base", golden_source())
    ex = _exposures(run)
    ex0 = _exposures(base)
    d = pq.read_table(run.artifact / "diagnostic.parquet").to_pandas()
    absent = d[d["name"] == "style_absent"][["date", "factor_code"]]
    imputed0 = ex0[ex0["imputed"] != 0]
    assert not imputed0.empty, "the fixture imputes nothing: the test proves nothing"
    assert (ex["imputed"] == 0).all()
    styles = [s.code for s in cfg.styles]
    for (day, _sid), row in imputed0.set_index(["date", "security_id"]).iterrows():
        bits = int(row["imputed"])
        for k, code in enumerate(styles):
            if bits >> k & 1:
                assert ((absent["date"] == day) & (absent["factor_code"] == code)).any()
                assert ex.loc[ex["date"] == day, code].isna().all(), (day, code)


# -- minor 2 (the owner's decision): failures stay in the bias test portfolios ---------
def _bias_z(run: RunResult) -> pd.Series:
    d = pq.read_table(run.artifact / "diagnostic.parquet").to_pandas()
    z = d[d["name"] == "bias_z_cap_weighted_estu"]
    return z.set_index("date")["value"]


def test_minor2_a_failure_moves_the_test_portfolio_return(tmp_path: Path) -> None:
    # 1006 is an ESTU member whose imputed -55% lands on 2020-04-30. Recorded as a merger
    # instead (0%), only that day's realized test-portfolio return can differ: the
    # forecast is made at the previous close. On 0.6.0 the failure was left out of the
    # portfolio, so the two were identical.
    base = _run(tmp_path / "a", golden_source())
    merger = _run(tmp_path / "b", _with_universe(**{"1006": {"delist_reason": "acquisitionby"}}))
    a, b = _bias_z(base), _bias_z(merger)
    day = date(2020, 4, 30)
    assert day in a.index, "no test-portfolio return on the failure's day"
    assert a.loc[day] < b.loc[day], "the -55% did not lower the test portfolio's return"
    before = [d for d in a.index if d < day]
    pd.testing.assert_series_equal(a.loc[before], b.loc[before])
