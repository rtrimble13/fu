"""A synthetic composite for the regime runs (ADR 0012, decision 22; EI-14.3).

``EI_COINCIDENT`` is a stored composite with fafnir's composite conventions: monthly
levels, each month's vintage ``derived``, known (``available_on``) ten days after the
following month ends and ordinary from the next day (``realtime_start``). Its log
changes are drawn from a two-state chain with known parameters, so a run has something
to classify. Every third month is revised two months after its first vintage. A month
near the end is planted as a ``lag_rule`` vintage whose real first vintage comes later.
``USREC`` is beside it, as NBER labels, which no run may read. All of it is synthetic.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from fu.data import FixtureSource

CODE = "EI_COINCIDENT"
FIRST = date(1985, 1, 1)
LAST = date(2020, 12, 1)
#: The planted lag_rule month: dated by the rule from LAG_KNOWN, ordinary from LAG_REAL.
LAG_MONTH = date(2020, 6, 1)
LAG_KNOWN = date(2020, 7, 20)
LAG_REAL = date(2020, 9, 15)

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


def next_month(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def month_end(d: date) -> date:
    return next_month(d) - timedelta(days=1)


def months(first: date = FIRST, last: date = LAST) -> list[date]:
    out, m = [], first
    while m <= last:
        out.append(m)
        m = next_month(m)
    return out


def vintage(
    code: str, obs: date, available: date, value: Decimal, source: str = "derived", **kw: Any
) -> dict[str, Any]:
    return {
        "code": code,
        "obs_date": obs,
        "period_end": month_end(obs),
        "realtime_start": kw.get("realtime_start", available + timedelta(days=1)),
        "realtime_end": None,
        "value": float(value),
        "value_exact": str(value),
        "value_text": str(value),
        "vintage_source": source,
        "available_on": available,
        "available_at": None,
        "dated_by_rule": False,
        "vintage_id": 0,
    }


def first_known(obs: date) -> date:
    """A month's first vintage: ten days after the following month ends."""
    return month_end(next_month(obs)) + timedelta(days=10)


def _write(out: Path, name: str, table: pa.Table, read: str) -> None:
    pq.write_table(table, out / f"{name}.parquet", compression="zstd")
    block = {
        "read": read,
        "relations": [f"fixture:{name}.parquet"],
        "sources": [
            {
                "relation": "core.indicator_vintage",
                "max_ingestion_run_id": 1,
                "latest_loaded_at": "2021-01-01T00:00:00Z",
            }
        ],
        "read_at": "2021-01-01T00:00:00Z",
        "fafnir_version": "3.41.0",
    }
    (out / f"{name}.lineage.json").write_text(json.dumps(block, indent=1) + "\n")


def build(out: Path, seed: int = 20261214) -> Path:
    """Write the fixture into ``out`` and return it."""
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    grid = months()
    state, level = 1, Decimal("100")
    rows: list[dict[str, Any]] = []
    recession: list[int] = []
    for m in grid:
        stay = 0.85 if state == 0 else 0.97
        state = state if rng.uniform() < stay else 1 - state
        mu, sd = (-0.006, 0.006) if state == 0 else (0.0025, 0.003)
        change = mu + sd * rng.standard_normal()
        level = (level * Decimal(str(round(float(np.exp(change)), 12)))).quantize(
            Decimal("0.000001")
        )
        recession.append(1 - state)
        if m == LAG_MONTH:
            # Dated by the rule from LAG_KNOWN; its real first vintage, which revises
            # it, comes at LAG_REAL.
            rows.append(
                vintage(
                    CODE,
                    m,
                    LAG_KNOWN,
                    level * Decimal("0.999"),
                    "lag_rule",
                    realtime_start=LAG_REAL,
                )
            )
            rows.append(vintage(CODE, m, LAG_REAL - timedelta(days=1), level))
            continue
        rows.append(vintage(CODE, m, first_known(m), level))
        if m.month % 3 == 0:
            revised = (level * Decimal("1.0004")).quantize(Decimal("0.000001"))
            rows.append(vintage(CODE, m, first_known(m) + timedelta(days=61), revised))
    for i, (m, r) in enumerate(zip(grid, recession, strict=True)):
        rows.append(vintage("USREC", m, first_known(m) + timedelta(days=i % 200), Decimal(r)))
    rows.sort(key=lambda r: (r["available_on"], r["code"], r["obs_date"]))
    for i, r in enumerate(rows):
        r["vintage_id"] = i + 1
    _write(
        out,
        "indicator_vintages",
        pa.Table.from_pylist(rows, schema=VINTAGE_SCHEMA),
        "panel_indicator_vintages",
    )
    series = pa.table(
        {
            "code": [CODE, "USREC"],
            "source": ["derived", "fred"],
            "units": ["Index", "0 or 1"],
            "frequency": ["M", "M"],
            "derivation_version": pa.array([1, None], pa.int32()),
        }
    )
    _write(out, "indicator_series", series, "indicator_series")
    days = [date(2021, 1, 4)]
    rates = pa.table(
        {
            "date": pa.array(days, pa.date32()),
            "rf_return": pa.array([0.0], pa.float64()),
            "rate_carried": pa.array([False], pa.bool_()),
            "vintage_source": pa.array(["alfred"], pa.string()),
        }
    )
    _write(out, "rates", rates, "panel_rates")
    return out


def replace_vintages(source: FixtureSource, rows: list[dict[str, Any]]) -> FixtureSource:
    """``source`` with its vintages replaced, ids renumbered in availability order."""
    rows = sorted(rows, key=lambda r: (r["available_on"], r["code"], r["obs_date"]))
    for i, r in enumerate(rows):
        r["vintage_id"] = i + 1
    source.replace("indicator_vintages", pa.Table.from_pylist(rows, schema=VINTAGE_SCHEMA))
    return source


def perturb(source: FixtureSource, form: str, cut: date) -> FixtureSource:
    """Change what is known on or after ``cut``, in one of ADR 0012's four forms."""
    rows = source.table("indicator_vintages").to_pylist()
    code_rows = [r for r in rows if r["code"] == CODE]
    known = sorted((r for r in code_rows if r["available_on"] < cut), key=lambda r: r["obs_date"])
    earlier = known[-30]["obs_date"]  # a month well inside the window at the cut
    if form == "new_observations":
        for r in rows:
            if r["code"] == CODE and r["available_on"] >= cut:
                _scale(r, "1.03")
    elif form == "revised_after_the_cut":
        rows.append(vintage(CODE, earlier, cut + timedelta(days=5), Decimal("123.456")))
    elif form == "published_on_the_cut":
        rows.append(vintage(CODE, earlier, cut, Decimal("98.765")))
    elif form == "lag_rule_before_realtime_start":
        # A lag_rule revision of a known month, dated before the cut but ordinary only
        # after it: a strict read as of the cut does not serve it.
        rows.append(
            vintage(
                CODE,
                earlier,
                cut - timedelta(days=20),
                Decimal("87.654"),
                "lag_rule",
                realtime_start=cut + timedelta(days=10),
            )
        )
    else:  # pragma: no cover - a test's typo
        raise ValueError(form)
    return replace_vintages(source, rows)


def truncate(source: FixtureSource, cut: date) -> FixtureSource:
    """Only what was known before ``cut``."""
    rows = [r for r in source.table("indicator_vintages").to_pylist() if r["available_on"] < cut]
    return replace_vintages(source, rows)


def _scale(row: dict[str, Any], factor: str) -> None:
    value = (Decimal(row["value_exact"]) * Decimal(factor)).quantize(Decimal("0.000001"))
    row["value"], row["value_exact"], row["value_text"] = float(value), str(value), str(value)
