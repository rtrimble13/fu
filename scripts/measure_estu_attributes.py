#!/usr/bin/env python3
"""Measure what the ESTU's current-state attributes change (the M9 pilot gate, M4b).

fafnir holds a security's exchange, vendor category, fund/ETF flags and trading
currency only as of today, so the ESTU read them as of today for every date: a
look-ahead in membership (ADR 0003, amendment 2026-12-03 M4b). M4b moved the domicile
part to a point-in-time rule, the security's SEC filer status from its EDGAR form
types. This script measures, over one run's range:

1. **Filer rule against the category rule.** The run as the model defines it (the
   filer rule) against the same run under the rule it replaced (domicile from today's
   vendor category: ``Domestic Common Stock`` and its classes, filings ignored). It
   counts the ESTU security-dates each rule admits that the other does not, the
   securities behind them, and the difference in every factor's daily return.
2. **Today's attributes against fafnir's snapshot** (``--snapshot``), once fafnir's
   nightly snapshot exists: per security, whether the attributes it held on each
   snapshot date in the range differ from today's (``*_current``), and how many ESTU
   security-dates those securities carry. A Parquet file of the snapshot, one row per
   security and snapshot date, with columns ``security_id`` (int64),
   ``snapshot_date`` (date32), ``exchange_code``, ``vendor_category``,
   ``trading_currency`` (string), ``is_etf``, ``is_fund`` (bool).

The M9 pilot runs this on its year and the result is reviewed before the full
backfill: if either difference is material, the backfill waits for a decision.

    python scripts/measure_estu_attributes.py --fixture tests/fixtures/golden \\
        --sic-map tests/fixtures/golden/siccodes_synthetic.txt \\
        --industry-map tests/fixtures/golden/industry_map_synthetic.csv \\
        --from 2020-03-25 --to 2020-06-16
    python scripts/measure_estu_attributes.py --dsn DSN --sic-map F --industry-map F \\
        --from D --to D [--model-file FILE] [--snapshot snapshot.parquet]

``--model-file`` names the model version measured: a built-in ``NAME@VERSION`` or a
model file from ``fu model new`` (checked against its recorded hash with these maps).
The default is ``us_equity_v1@1``.

Writes one JSON object to stdout. The two research runs each start the model on
``--from`` (no stored state is read or written), in a scratch directory that is then
discarded; nothing is published.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fu.data import CONTRACT, DukSource, FixtureSource, Read, Source  # noqa: E402
from fu.industries import load_industry_map, load_sic_map  # noqa: E402
from fu.library import check_model_hash, resolve_model  # noqa: E402
from fu.model import ModelConfig  # noqa: E402
from fu.run import compute_run  # noqa: E402

#: The rule M4b replaced: domicile from today's vendor category.
CATEGORY_RULE_CATEGORIES = (
    "Domestic Common Stock",
    "Domestic Common Stock Primary Class",
    "Domestic Common Stock Secondary Class",
)
ATTRIBUTES = (
    ("exchange_code", "exchange_code_current"),
    ("vendor_category", "vendor_category_current"),
    ("trading_currency", "trading_currency_current"),
    ("is_etf", "is_etf_current"),
    ("is_fund", "is_fund_current"),
)


class NoFilings:
    """A source that reports no filings, so every security's filer status is unknown."""

    def __init__(self, inner: Source) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def filings(self, start: date, end: date) -> Read:
        read = self._inner.filings(start, end)
        empty = pa.schema(list(CONTRACT["filings"].items())).empty_table()
        return Read(empty, read.lineage)


def category_rule(config: ModelConfig) -> ModelConfig:
    estu = replace(
        config.estu,
        common_stock_categories=CATEGORY_RULE_CATEGORIES,
        unknown_filer_is_domestic=True,
    )
    return replace(config, estu=estu)


def _run(source: Any, config: ModelConfig, args: argparse.Namespace, tmp: Path, tag: str) -> Path:
    result = compute_run(
        source,
        config,
        load_sic_map(args.sic_map),
        load_industry_map(args.industry_map),
        args.date_from,
        args.date_to,
        "research",
        tmp / tag / "out",
        tmp / tag / "state",
        allow_dirty=True,
        write_state=False,
    )
    return result.artifact


def _estu(artifact: Path) -> pd.DataFrame:
    frames = [
        pq.read_table(p, columns=["security_id", "date", "in_estu"]).to_pandas()
        for p in sorted(artifact.glob("exposure/*/*/*.parquet"))
    ]
    rows = pd.concat(frames, ignore_index=True)
    return rows[rows["in_estu"]][["security_id", "date"]]


def _returns(artifact: Path) -> pd.DataFrame:
    t = pq.read_table(artifact / "factor_return.parquet").to_pandas()
    return t.pivot(index="date", columns="factor_code", values="factor_return")


def compare_rules(
    source: Source, config: ModelConfig, args: argparse.Namespace
) -> tuple[dict[str, Any], pd.DataFrame]:
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        filer = _run(source, config, args, tmp, "filer")
        category = _run(NoFilings(source), category_rule(config), args, tmp, "category")
        a, b = _estu(filer), _estu(category)
        ra, rb = _returns(filer), _returns(category)
    key = ["security_id", "date"]
    both = a.merge(b, on=key, how="outer", indicator=True)
    only_filer = both[both["_merge"] == "left_only"]
    only_category = both[both["_merge"] == "right_only"]
    common = ra.columns.intersection(rb.columns)
    days = ra.index.intersection(rb.index)
    diff = (ra.loc[days, common] - rb.loc[days, common]).abs()
    per_factor = {
        code: {
            "max_abs_bp": round(float(np.nanmax(diff[code])) * 1e4, 4),
            "mean_abs_bp": round(float(np.nanmean(diff[code])) * 1e4, 4),
        }
        for code in common
        if diff[code].notna().any()
    }
    largest = max(per_factor.items(), key=lambda kv: kv[1]["max_abs_bp"], default=(None, {}))
    result = {
        "estu_security_dates": {"filer_rule": len(a), "category_rule": len(b)},
        "only_in_filer_rule": len(only_filer),
        "only_in_category_rule": len(only_category),
        "securities_affected": sorted(
            int(s) for s in set(only_filer["security_id"]) | set(only_category["security_id"])
        ),
        "share_of_estu_security_dates_changed": round(
            (len(only_filer) + len(only_category)) / max(len(a), 1), 6
        ),
        "factor_return_difference": {
            "sessions": len(days),
            "largest": {"factor": largest[0], **largest[1]},
            "per_factor": per_factor,
        },
    }
    return result, a


def compare_snapshot(
    source: Source, estu: pd.DataFrame | None, args: argparse.Namespace
) -> dict[str, Any]:
    snap = pq.read_table(args.snapshot).to_pandas()
    snap = snap[
        (snap["snapshot_date"] >= pd.Timestamp(args.date_from).date())
        & (snap["snapshot_date"] <= pd.Timestamp(args.date_to).date())
    ]
    current = source.universe(args.date_from, args.date_to).table.to_pandas()
    merged = snap.merge(current, on="security_id", how="inner")
    differs = np.zeros(len(merged), bool)
    by_attribute = {}
    for held, now in ATTRIBUTES:
        d = (merged[held].astype(str) != merged[now].astype(str)).to_numpy()
        by_attribute[held] = int(len(set(merged.loc[d, "security_id"])))
        differs |= d
    changed = set(int(s) for s in merged.loc[differs, "security_id"])
    out: dict[str, Any] = {
        "snapshot_dates": int(snap["snapshot_date"].nunique()),
        "securities_compared": int(merged["security_id"].nunique()),
        "securities_whose_attributes_changed": len(changed),
        "by_attribute": by_attribute,
    }
    if estu is not None:
        affected = estu["security_id"].isin(changed)
        out["estu_security_dates_of_those_securities"] = int(affected.sum())
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--fixture", type=Path)
    src.add_argument("--dsn")
    parser.add_argument("--sic-map", type=Path, required=True)
    parser.add_argument("--industry-map", type=Path, required=True)
    parser.add_argument("--from", dest="date_from", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="date_to", type=date.fromisoformat, required=True)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument(
        "--model-file",
        default="us_equity_v1@1",
        help="the model version measured: NAME@VERSION of a built-in, or a model file",
    )
    args = parser.parse_args(argv)
    held = resolve_model(args.model_file)
    if held.config_hash is not None:
        check_model_hash(held, load_sic_map(args.sic_map), load_industry_map(args.industry_map))
    source: Source = FixtureSource(args.fixture) if args.fixture else DukSource(args.dsn)
    # Two self-contained research runs: each starts the model on --from, as the pilot's
    # first year does, so neither needs stored state.
    config = replace(held.config, start_date=args.date_from.isoformat())
    rules, estu = compare_rules(source, config, args)
    out: dict[str, Any] = {
        "range": [args.date_from.isoformat(), args.date_to.isoformat()],
        "model": f"{config.name}.{config.version}",
        "filer_rule_against_category_rule": rules,
    }
    if args.snapshot:
        out["current_attributes_against_snapshot"] = compare_snapshot(source, estu, args)
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
