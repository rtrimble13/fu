"""A long synthetic fixture for the macro diagnostics (EI-7.5 and 7.6).

Everything here is synthetic and planted: the indicator vintages, the factor returns
and two run artifacts are built from known parameters, so a test can say what the
diagnostics must find. Nothing is a real series.

The indicators are in fafnir's read schemas, like the golden fixture's (and with the
same three codes, so :func:`indicator_support.perturb` applies to it unchanged), over a
weekday calendar from 2006 to mid-2020:

- ``SYN_PAYROLL`` (monthly level, revised at the next two releases, ``lag_rule`` rows
  before ALFRED's start), ``SYN_LATE`` (monthly, ALFRED from 2020-05-15, after the
  leakage cut) and ``SYN_SPREAD`` (daily, published on its own day): the golden
  fixture's three shapes.
- ``SYN_GROWTH`` and ``SYN_INFL``: monthly, independent standard normal draws, one
  print each at the month's release.
- ``SYN_REV``: monthly; its first print is an independent draw and the next release
  revises it to the truth, so only a revised (latest) read knows the truth.
- ``USREC``: a synthetic recession label (0 or 1).

The factor returns are planted on what the month-end grid serves (read back through
:class:`fu.data.FixtureSource`), so the planted parameter is exactly the one the
diagnostics estimate:

- ``F_A``: month m's return is ``0.001 + 0.010 g_m - 0.005 i_m + e`` (g, i the real-time
  month-end values of SYN_GROWTH and SYN_INFL), ``e ~ N(0, 0.004)``.
- ``F_B``: ``0.008 i_m - 0.02 USREC_m + e``.
- ``F_C``: ``e``, no sensitivity.
- ``F_PRED``: the log return over m+1 is ``0.003 + 0.006 g_m + e``, ``e ~ N(0, 0.01)``.
- ``F_REV``: the log return over m+1 is ``0.006 r_m + e``, r the latest value of
  SYN_REV at the end of m (the truth, which a real-time read does not have).

Each month's return is spread evenly over its sessions, ``(1 + R)^(1/n) - 1`` a day, so
compounding the days gives R back.

Two run artifacts of one model version split the calendar at 2014; their exposure files
hold 30 securities with ``total_return`` planted as ``beta_s g_m + e`` per month (spread
over the sessions the same way), ``beta_s`` known, in the ESTU with a market cap.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from fu.artifacts.writer import SMALL, ArtifactWriter
from fu.data import FixtureSource

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CAL_START, CAL_END = date(2006, 1, 2), date(2020, 6, 16)
CUT = date(2020, 4, 30)  # indicator_support.CUT
MODEL = {"name": "syn_macro", "version": "1", "config_hash": "ab" * 32}
MODEL_SPEC = "syn_macro@1"
PAYROLL_ALFRED_START = date(2007, 6, 7)
LATE_ALFRED_START = date(2020, 5, 15)
LAST_PUBLISHED = date(2020, 6, 12)
SPLIT = date(2014, 1, 1)
RUN_A = "0000000a-0000-4000-8000-00000000000a"
RUN_B = "0000000b-0000-4000-8000-00000000000b"
N_SECURITIES = 30
#: One imputed (delisting-style) return in the exposure files: security 5 on 2019-03-15.
IMPUTED = (5, date(2019, 3, 15))
#: Planted parameters (the module docstring).
BETA_A = {"SYN_GROWTH:level": 0.010, "SYN_INFL:level": -0.005}
BETA_B = {"SYN_GROWTH:level": 0.0, "SYN_INFL:level": 0.008}
RECESSION_B = -0.02
PRED_SLOPE = 0.006
REV_SLOPE = 0.006
RECESSIONS = ((date(2008, 1, 1), date(2009, 6, 1)), (date(2020, 3, 1), date(2020, 4, 1)))


def security_beta(security_id: int) -> float:
    """The planted sensitivity of a security's monthly return to SYN_GROWTH."""
    return 0.016 * (security_id - 1 - N_SECURITIES / 2) / N_SECURITIES


def weekdays(start: date = CAL_START, end: date = CAL_END) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def _month_end(d: date) -> date:
    return _add_months(d, 1) - timedelta(days=1)


def _release(obs: date) -> date:
    """The first Friday on or after the third day of the next month."""
    d = _add_months(obs, 1) + timedelta(days=2)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def _lineage(read: str, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "read": read,
        "relations": [f"fixture:{name}.parquet"],
        "sources": [],
        "read_at": "2020-06-30T22:00:00Z",
        "fafnir_version": "fixture",
        "args": {},
        **extra,
    }


def _write(out: Path, name: str, table: pa.Table, read: str, **extra: Any) -> None:
    pq.write_table(table, out / f"{name}.parquet", compression="zstd")
    (out / f"{name}.lineage.json").write_text(
        json.dumps(_lineage(read, name, **extra), indent=1) + "\n"
    )


VINTAGE_SCHEMA = pa.schema(
    [
        ("code", pa.string()),
        ("obs_date", pa.date32()),
        ("period_end", pa.date32()),
        ("realtime_start", pa.date32()),
        ("realtime_end", pa.date32()),
        ("value", pa.float64()),
        ("value_exact", pa.string()),
        ("value_text", pa.string()),
        ("vintage_source", pa.string()),
        ("available_on", pa.date32()),
        ("available_at", pa.timestamp("us", tz="UTC")),
        ("dated_by_rule", pa.bool_()),
        ("vintage_id", pa.int64()),
    ]
)


def _indicators(out: Path, days: list[date], rng: np.random.Generator) -> None:
    rows: list[dict[str, Any]] = []

    def vintage(code: str, obs: date, pe: date, start: date, avail: date, text: str, src: str):
        rows.append(
            dict(
                code=code,
                obs_date=obs,
                period_end=pe,
                realtime_start=start,
                value_text=text,
                vintage_source=src,
                available_on=avail,
            )
        )

    def monthly(code, first, last, start, lag, level, step, fmt, noise):
        obs, x = first, level
        while obs <= last:
            x += float(rng.normal(*step))
            pe = _month_end(obs)
            if pe + timedelta(days=lag) < start:
                vintage(code, obs, pe, start, pe + timedelta(days=lag), fmt(x), "lag_rule")
            else:
                first_print = max(_release(obs), start)
                dates = [first_print] + [
                    d
                    for d in (_release(_add_months(obs, 1)), _release(_add_months(obs, 2)))
                    if d > first_print
                ]
                for k, d in enumerate(dates):
                    if d > LAST_PUBLISHED:
                        break
                    v = x + (float(rng.normal(0, noise / (k + 1))) if k < 2 else 0.0)
                    vintage(code, obs, pe, d, d, fmt(v), "alfred")
            obs = _add_months(obs, 1)

    monthly(
        "SYN_PAYROLL",
        date(2006, 1, 1),
        date(2020, 5, 1),
        PAYROLL_ALFRED_START,
        56,
        145000.0,
        (180.0, 90.0),
        lambda v: str(int(round(v))),
        60.0,
    )
    monthly(
        "SYN_LATE",
        date(2006, 1, 1),
        date(2020, 5, 1),
        LATE_ALFRED_START,
        49,
        3.8,
        (0.0, 0.08),
        lambda v: f"{v:.1f}",
        0.1,
    )
    y = 1.20
    for d in days:
        y += float(rng.normal(0.0, 0.03))
        vintage("SYN_SPREAD", d, d, d, d, f"{y:.2f}", "alfred")
    obs = date(2006, 1, 1)
    while obs <= date(2020, 5, 1):
        pe, rel = _month_end(obs), _release(obs)
        for code in ("SYN_GROWTH", "SYN_INFL"):
            v = float(rng.normal())
            if rel <= LAST_PUBLISHED:
                vintage(code, obs, pe, rel, rel, f"{v:.4f}", "alfred")
        first, truth = float(rng.normal()), float(rng.normal())
        if rel <= LAST_PUBLISHED:
            vintage("SYN_REV", obs, pe, rel, rel, f"{first:.4f}", "alfred")
        rev = _release(_add_months(obs, 1))
        if rev <= LAST_PUBLISHED:
            vintage("SYN_REV", obs, pe, rev, rev, f"{truth:.4f}", "alfred")
        in_rec = any(a <= obs <= b for a, b in RECESSIONS)
        vintage("USREC", obs, pe, rel, rel, "1" if in_rec else "0", "alfred")
        obs = _add_months(obs, 1)

    rows.sort(key=lambda r: (r["code"], r["obs_date"], r["realtime_start"]))
    for i, r in enumerate(rows):
        r["vintage_id"] = i + 1
        r["value_exact"] = None if r["value_text"] == "." else r["value_text"]
        r["value"] = None if r["value_exact"] is None else float(r["value_exact"])
        r["available_at"] = None
        r["dated_by_rule"] = False
    for i, r in enumerate(rows):
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        same = nxt and (nxt["code"], nxt["obs_date"]) == (r["code"], r["obs_date"])
        r["realtime_end"] = nxt["realtime_start"] if same else None
    _write(
        out,
        "indicator_vintages",
        pa.Table.from_pylist(rows, schema=VINTAGE_SCHEMA),
        "panel_indicator_vintages",
    )
    codes = ["SYN_GROWTH", "SYN_INFL", "SYN_LATE", "SYN_PAYROLL", "SYN_REV", "SYN_SPREAD", "USREC"]
    series = pa.table(
        {
            "code": codes,
            "title": [f"Synthetic {c} (not a real series)" for c in codes],
            "source": ["fred"] * len(codes),
            "units": ["Index", "Index", "Percent", "Thousands", "Index", "Percent", "0 or 1"],
            "frequency": ["M", "M", "M", "M", "M", "D", "M"],
            "panel": ["leading", "leading", "lagging", "coincident", "leading", "leading", "none"],
            "state": ["active"] * len(codes),
            "derivation": pa.array([None] * len(codes), pa.string()),
            "derivation_version": pa.array([None] * len(codes), pa.int32()),
            "lag_rule_days": pa.array([35, 35, 49, 56, 35, 7, 35], pa.int32()),
        }
    )
    _write(out, "indicator_series", series, "indicator_series")


def _rates(out: Path, days: list[date]) -> None:
    table = pa.table(
        {
            "date": pa.array(days, pa.date32()),
            "rf_return": pa.array([0.0001] * len(days), pa.float64()),
            "rate_carried": pa.array([False] * len(days), pa.bool_()),
            "vintage_source": pa.array(["alfred"] * len(days), pa.string()),
        }
    )
    _write(out, "rates", table, "panel_rates")


def by_month(days: list[date]) -> dict[date, list[date]]:
    out: dict[date, list[date]] = {}
    for d in days:
        out.setdefault(_month_end(d), []).append(d)
    return out


def _spread(monthly: dict[date, float], months: dict[date, list[date]]) -> dict[date, float]:
    daily: dict[date, float] = {}
    for m, r in monthly.items():
        n = len(months[m])
        for d in months[m]:
            daily[d] = (1.0 + r) ** (1.0 / n) - 1.0
    return daily


@dataclass
class Planted:
    """What the fixture planted, month by month (month-ends as the index)."""

    growth: pd.Series  # SYN_GROWTH, real time at each month's end
    infl: pd.Series
    rev_latest: pd.Series
    usrec: pd.Series
    monthly: pd.DataFrame  # the factors' monthly simple returns
    security_beta: dict[int, float]
    market_cap: dict[int, float]


def month_end_values(source: FixtureSource, code: str, mode: str) -> pd.Series:
    read = source.indicators(
        [code], mode=mode, grid="month_end", start=CAL_START, end=CAL_END, transform="level"
    )
    t = read.table.to_pandas()
    return pd.Series(t["value"].to_numpy(dtype=float), index=list(t["grid_date"]))


def build(out: Path) -> Planted:
    """Write the fixture to ``out`` (an empty directory) and two artifacts to
    ``out / 'runs'``; return what it planted."""
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261209)
    days = weekdays()
    _rates(out, days)
    _indicators(out, days, rng)
    source = FixtureSource(out)
    growth = month_end_values(source, "SYN_GROWTH", "real_time")
    infl = month_end_values(source, "SYN_INFL", "real_time")
    rev = month_end_values(source, "SYN_REV", "latest")
    usrec = month_end_values(source, "USREC", "latest")
    months = by_month(days)
    complete = [m for m in sorted(months) if m <= _month_end(CAL_END) and m < date(2020, 6, 1)]
    noise = np.random.default_rng(7)
    monthly: dict[str, dict[date, float]] = {
        k: {} for k in ("F_A", "F_B", "F_C", "F_PRED", "F_REV")
    }
    prev: date | None = None
    for m in complete:
        g, i = growth.get(m, math.nan), infl.get(m, math.nan)
        g = 0.0 if math.isnan(g) else g
        i = 0.0 if math.isnan(i) else i
        rec = usrec.get(m, 0.0)
        monthly["F_A"][m] = (
            0.001
            + BETA_A["SYN_GROWTH:level"] * g
            + BETA_A["SYN_INFL:level"] * i
            + float(noise.normal(0, 0.004))
        )
        monthly["F_B"][m] = (
            BETA_B["SYN_INFL:level"] * i + RECESSION_B * rec + float(noise.normal(0, 0.004))
        )
        monthly["F_C"][m] = float(noise.normal(0, 0.004))
        gp = 0.0 if prev is None or math.isnan(growth.get(prev, math.nan)) else growth[prev]
        rp = 0.0 if prev is None or math.isnan(rev.get(prev, math.nan)) else rev[prev]
        monthly["F_PRED"][m] = math.expm1(0.003 + PRED_SLOPE * gp + float(noise.normal(0, 0.01)))
        monthly["F_REV"][m] = math.expm1(REV_SLOPE * rp + float(noise.normal(0, 0.01)))
        prev = m
    rows = []
    for pos, (code, series) in enumerate(sorted(monthly.items())):
        for d, r in sorted(_spread(series, months).items()):
            rows.append(
                {
                    "trade_date": d,
                    "factor_code": code,
                    "position": pos,
                    "role": "style",
                    "factor_return": r,
                    "std_error": 0.001,
                    "t_stat": r / 0.001,
                    "run_id": RUN_A if d < SPLIT else RUN_B,
                }
            )
    fr = pd.DataFrame(rows)
    table = pa.table(
        {
            "trade_date": pa.array(fr["trade_date"], pa.date32()),
            "factor_code": pa.array(fr["factor_code"], pa.string()),
            "position": pa.array(fr["position"], pa.int32()),
            "role": pa.array(fr["role"], pa.string()),
            "factor_return": pa.array(fr["factor_return"], pa.float64()),
            "std_error": pa.array(fr["std_error"], pa.float64()),
            "t_stat": pa.array(fr["t_stat"], pa.float64()),
            "run_id": pa.array(fr["run_id"], pa.string()),
        }
    )
    _write(out, "factor_returns", table, "factor_returns", model=dict(MODEL))
    betas = {s: security_beta(s + 1) for s in range(N_SECURITIES)}
    caps = {s: float(1e9 * (1 + s)) for s in range(N_SECURITIES)}
    planted = Planted(
        growth=growth,
        infl=infl,
        rev_latest=rev,
        usrec=usrec,
        monthly=pd.DataFrame(monthly),
        security_beta=betas,
        market_cap=caps,
    )
    _artifacts(out / "runs", days, months, complete, fr, planted, np.random.default_rng(11))
    return planted


def _artifacts(
    root: Path,
    days: list[date],
    months: dict[date, list[date]],
    complete: list[date],
    fr: pd.DataFrame,
    planted: Planted,
    rng: np.random.Generator,
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    sec_monthly: dict[int, dict[date, float]] = {s: {} for s in range(N_SECURITIES)}
    for m in complete:
        g = planted.growth.get(m, math.nan)
        g = 0.0 if math.isnan(g) else g
        for s in range(N_SECURITIES):
            sec_monthly[s][m] = planted.security_beta[s] * g + float(rng.normal(0, 0.01))
    sec_daily = {s: _spread(sec_monthly[s], months) for s in range(N_SECURITIES)}
    size = {s: float(np.log(planted.market_cap[s])) for s in range(N_SECURITIES)}
    mu = np.mean(list(size.values()))
    sd = np.std(list(size.values()))
    template = json.loads((FIXTURES / "factor-manifest.example.json").read_text())
    for run_id, lo, hi in ((RUN_A, days[0], SPLIT - timedelta(days=1)), (RUN_B, SPLIT, days[-1])):
        span = [d for d in days if lo <= d <= hi]
        w = ArtifactWriter(root, run_id, f"{MODEL['name']}.{MODEL['version']}")
        n = len(span)
        for s in range(N_SECURITIES):
            w.add_rows(
                "exposure",
                pa.table(
                    {
                        "security_id": pa.array([s + 1] * n, pa.int64()),
                        "date": pa.array(span, pa.date32()),
                        "size": pa.array([(size[s] - mu) / sd] * n, pa.float32()),
                        "momentum": pa.array(rng.normal(size=n), pa.float32()),
                        "industry_code": pa.array(["IND1"] * n, pa.string()),
                        "in_estu": pa.array([True] * n, pa.bool_()),
                        "market_cap": pa.array([planted.market_cap[s]] * n, pa.float64()),
                        "total_return": pa.array(
                            [sec_daily[s].get(d, 0.0) for d in span], pa.float64()
                        ),
                        "return_imputed": pa.array(
                            [s + 1 == IMPUTED[0] and d == IMPUTED[1] for d in span], pa.bool_()
                        ),
                    }
                ),
            )
        f = fr[(fr["trade_date"] >= lo) & (fr["trade_date"] <= hi)]
        small = {name: pa.table({"date": pa.array([], pa.date32())}) for name in SMALL}
        small["factor_return"] = pa.table(
            {
                "factor_code": pa.array(f["factor_code"], pa.string()),
                "date": pa.array(f["trade_date"], pa.date32()),
                "factor_return": pa.array(f["factor_return"], pa.float64()),
                "std_error": pa.array(f["std_error"], pa.float64()),
                "t_stat": pa.array(f["t_stat"], pa.float64()),
            }
        )
        manifest = {
            **template,
            "run_id": run_id,
            "run_type": "backfill",
            "date_from": span[0].isoformat(),
            "date_to": span[-1].isoformat(),
            "model": {**MODEL, "model_family": "barra_xs"},
        }
        w.finish(small, manifest, span[0].isoformat(), span[-1].isoformat())


def security_ids() -> list[int]:
    return [s + 1 for s in range(N_SECURITIES)]
