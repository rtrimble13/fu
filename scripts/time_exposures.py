#!/usr/bin/env python3
"""Time one year of exposures on a synthetic universe (performance budgets, M4 row).

Writes a synthetic fixture of ``--securities`` names over one year plus the lookback
into a scratch directory, in the schemas of fafnir's bulk reads, then runs the exposure
engine month by month and reports wall time and peak resident memory as JSON. Not a
test; it is a measurement for the pull request that closes M4. Reading from the
warehouse is not included: on the host that is measured separately (fafnir's
``scripts/time_panel_reads.py``).

    python scripts/time_exposures.py --securities 5300 --year 2021
"""

from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fu.data import FixtureSource  # noqa: E402
from fu.exposures import build_exposures  # noqa: E402
from fu.industries import IndustryMap, load_sic_map  # noqa: E402
from fu.model import US_EQUITY_V1  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import nyse_sessions  # noqa: E402


def _sessions(start: date, end: date) -> list[date]:
    """NYSE sessions, as the warehouse's rates read returns them (not every weekday)."""
    return list(nyse_sessions.sessions(start, end))


def write_fixture(directory: Path, n: int, year: int, seed: int = 1) -> None:
    rng = np.random.default_rng(seed)
    days = _sessions(date(year - 2, 1, 1), date(year, 12, 31))
    t = len(days)
    ids = np.arange(1, n + 1, dtype=np.int64)
    ret = np.round(
        rng.normal(0.0004, 0.01, (t, 1)) * rng.uniform(0.5, 1.5, n) + rng.normal(0, 0.02, (t, n)), 6
    )
    cap0 = np.exp(rng.normal(20.5, 1.8, n))
    level = np.cumprod(1 + ret, axis=0)
    cap = cap0 * level
    shares = np.round(cap0 / 30.0)
    dd = np.repeat(np.array(days, dtype="datetime64[D]"), n)
    sid = np.tile(ids, t)
    total = ret.ravel().copy()
    total[:n] = np.nan
    prev = np.concatenate([np.full(n, np.datetime64("NaT", "D")), dd[:-n]])
    prices = pa.table(
        {
            "security_id": sid,
            "trade_date": pa.array(dd, pa.date32()),
            "close_raw": (30.0 * level).ravel(),
            "close_adj": (30.0 * level).ravel(),
            "volume": (np.tile(shares, t) * rng.uniform(0.002, 0.01, t * n)).astype(np.int64),
            "total_return": pa.array(total, pa.float64(), from_pandas=True),
            "prev_trade_date": pa.array(prev, pa.date32()),
            "sessions_spanned": pa.array(np.where(np.isnan(total), None, 1), pa.int32()),
            "currency": pa.array(["USD"] * (t * n)),
            "shares_outstanding": np.tile(shares, t).astype(float),
            "market_cap": cap.ravel(),
            "mcap_known_from": pa.array(
                np.full(t * n, np.datetime64(f"{year - 3}-01-01")), pa.date32()
            ),
        }
    )
    pq.write_table(prices, directory / "prices.parquet")
    pq.write_table(
        pa.table(
            {
                "date": pa.array(days, pa.date32()),
                "rf_return": np.full(t, 0.0001),
                "rate_carried": np.zeros(t, bool),
                "vintage_source": ["estimated"] * t,
            }
        ),
        directory / "rates.parquet",
    )

    quarters = [
        date(y, m, d)
        for y in range(year - 7, year + 1)
        for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))
    ]
    items = (
        "revenue",
        "gross_profit",
        "net_income_common",
        "weighted_average_shares",
        "total_assets",
        "total_debt",
        "total_equity_parent",
        "shares_outstanding",
        "net_cash_operating",
        "dividends_paid",
    )
    cols: dict[str, list[object]] = {
        k: []
        for k in (
            "security_id",
            "statement",
            "item",
            "item_class",
            "period_type",
            "fiscal_date",
            "value",
            "version_no",
            "known_from",
            "known_to",
            "knowledge_source",
            "reported_currency",
        )
    }
    base = cap0 / 20
    for k, fd in enumerate(quarters):
        for period in ("quarter", "annual") if fd.month == 12 else ("quarter",):
            for item in items:
                value = base * (1.01**k) * rng.uniform(0.2, 1.2, n)
                if item in ("weighted_average_shares", "shares_outstanding"):
                    value = shares * (1 + 0.003 * k)
                cols["security_id"].extend(ids.tolist())
                cols["statement"].extend(["income"] * n)
                cols["item"].extend([item] * n)
                cols["item_class"].extend(["flow"] * n)
                cols["period_type"].extend([period] * n)
                cols["fiscal_date"].extend([fd] * n)
                cols["value"].extend(value.tolist())
                cols["version_no"].extend([1] * n)
                cols["known_from"].extend([fd + timedelta(days=40)] * n)
                cols["known_to"].extend([None] * n)
                cols["knowledge_source"].extend(["filed"] * n)
                cols["reported_currency"].extend(["USD"] * n)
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
    pq.write_table(pa.table(cols, schema=schema), directory / "statements.parquet")
    pq.write_table(
        pa.table(
            {
                "security_id": pa.array([], pa.int64()),
                "ex_date": pa.array([], pa.date32()),
                "split_ratio": pa.array([], pa.float64()),
            }
        ),
        directory / "splits.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "security_id": ids,
                "first_trade_date": pa.array([days[0]] * n, pa.date32()),
                "last_trade_date": pa.array([days[-1]] * n, pa.date32()),
                "delisted_date": pa.array([None] * n, pa.date32()),
                "delist_reason": pa.array([None] * n, pa.string()),
                "delist_event_date": pa.array([None] * n, pa.date32()),
                "share_class_role": ["own"] * n,
                "exchange_code_current": ["NYSE"] * n,
                "asset_type_current": ["equity"] * n,
                "is_etf_current": np.zeros(n, bool),
                "is_fund_current": np.zeros(n, bool),
                "trading_currency_current": ["USD"] * n,
                "vendor_category_current": ["Domestic Common Stock"] * n,
            }
        ),
        directory / "universe.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "security_id": ids,
                "scheme": ["sic"] * n,
                "code": [str(1000 + 1000 * (i % 3)) for i in range(n)],
                "valid_from": pa.array([date(year - 10, 1, 1)] * n, pa.date32()),
                "knowledge_source": ["filed"] * n,
            }
        ),
        directory / "classification.parquet",
    )
    pq.write_table(  # every security a domestic filer from before the lookback
        pa.table(
            {
                "security_id": ids,
                "cik": [f"{i:010d}" for i in range(n)],
                "filing_date": pa.array([date(year - 10, 3, 1)] * n, pa.date32()),
                "form_type": ["10-K"] * n,
            }
        ),
        directory / "filings.parquet",
    )
    (directory / "sic.txt").write_text(
        " 1 A x\n          1000-1999\n 2 B y\n          2000-2999\n 3 C z\n          3000-3999\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--securities", type=int, default=5300)
    parser.add_argument("--year", type=int, default=2021)
    parser.add_argument("--generate", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.generate:  # the child process: write the fixture and exit
        write_fixture(args.generate, args.securities, args.year)
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        t0 = time.perf_counter()
        # Generated in a child process, so the peak memory reported is the engine's.
        subprocess.run(
            [
                sys.executable,
                __file__,
                "--securities",
                str(args.securities),
                "--year",
                str(args.year),
                "--generate",
                str(directory),
            ],
            check=True,
        )
        generated = time.perf_counter() - t0
        # Not cached: each chunk reads its own range, as the warehouse reads do.
        source = FixtureSource(directory, cache=False)
        imap = IndustryMap({0: "A", 1: "A", 2: "B", 3: "C"})
        t1 = time.perf_counter()
        rows = 0
        for chunk in build_exposures(
            source,
            US_EQUITY_V1,
            load_sic_map(directory / "sic.txt"),
            imap,
            date(args.year, 1, 1),
            date(args.year, 12, 31),
        ):
            rows += len(chunk.rows)
        elapsed = time.perf_counter() - t1
    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                "securities": args.securities,
                "year": args.year,
                "rows": rows,
                "fixture_seconds": round(generated, 1),
                "engine_seconds": round(elapsed, 1),
                "peak_rss_gb": round(peak_kb / 1024 / 1024, 2),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
