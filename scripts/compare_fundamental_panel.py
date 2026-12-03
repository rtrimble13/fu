#!/usr/bin/env python3
"""Cross-check fu's fundamental descriptors against fafnir's screening panel (ADR 0005).

The warehouse computes its own fundamental ratios at each month-end in
``mart.fundamental_panel``, independently of fu. Where the two define the same quantity
they should agree; where they differ the reason must be stated (test strategy,
section 7; roadmap M4 exit criterion).

Inputs:

- ``--fu``: Parquet of fu's engine output (``security_id``, ``date``, ``d_*`` columns).
- ``--panel``: CSV or Parquet of the screening panel at month-ends, as
  ``duk sc --as-of DATE --columns all`` writes it (``security_id``, ``as_of_date`` and
  the ratio columns), one file for all the month-ends sampled.

For each mapped pair it reports the share of securities agreeing within the tolerance
(relative difference against ``max(|panel|, floor)``) and the largest differences, as
JSON on stdout. It exits 1 if a pair agrees on fewer than ``--min-share`` of rows.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

#: The screening panel's column, fu's descriptor, and what may legitimately differ.
PAIRS: tuple[tuple[str, str, str], ...] = (
    ("book_to_price", "d_book_to_price", "equity item and market-cap date"),
    ("earnings_yield", "d_earnings_to_price", "TTM construction when a quarter is missing"),
    ("cash_flow_to_price", "d_cash_flow_to_price", "TTM construction"),
    ("dividend_yield_ttm", "d_dividend_to_price", "fu uses cash-flow dividends paid"),
    ("asset_growth_1y", "d_asset_growth", "which fiscal date counts as a year ago"),
    ("net_share_issuance_1y", "d_share_issuance", "share terms and the year-ago date"),
)


def compare(
    fu_rows: pd.DataFrame,
    panel: pd.DataFrame,
    tolerance: float = 0.05,
    floor: float = 1e-3,
) -> dict[str, dict[str, object]]:
    """Per pair: rows compared, share within tolerance, and the five largest differences."""
    left = fu_rows.assign(date=pd.to_datetime(fu_rows["date"]))
    right = panel.assign(date=pd.to_datetime(panel["as_of_date"]))
    merged = left.merge(right, on=["security_id", "date"], how="inner")
    out: dict[str, dict[str, object]] = {}
    for theirs, ours, reason in PAIRS:
        if theirs not in merged or ours not in merged:
            continue
        both = merged[["security_id", "date", theirs, ours]].dropna()
        diff = (both[ours] - both[theirs]).abs() / np.maximum(both[theirs].abs(), floor)
        worst = both.assign(rel_diff=diff).nlargest(5, "rel_diff")
        out[ours] = {
            "panel_column": theirs,
            "rows": int(len(both)),
            "share_within": float((diff <= tolerance).mean()) if len(both) else None,
            "may_differ_because": reason,
            "largest": [
                {
                    "security_id": int(r.security_id),
                    "date": str(r.date.date()),
                    "fu": float(r[ours]),
                    "panel": float(r[theirs]),
                    "rel_diff": float(r.rel_diff),
                }
                for _, r in worst.iterrows()
            ],
        }
    return out


def _read(path: Path) -> pd.DataFrame:
    return pd.read_csv(path) if path.suffix == ".csv" else pd.read_parquet(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fu", type=Path, required=True)
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--tolerance", type=float, default=0.05)
    parser.add_argument("--min-share", type=float, default=0.90)
    args = parser.parse_args(argv)
    report = compare(_read(args.fu), _read(args.panel), args.tolerance)
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    failed = [
        k
        for k, v in report.items()
        if v["share_within"] is not None and v["share_within"] < args.min_share
    ]
    if failed:
        print(f"below {args.min_share:.0%} agreement: {', '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
