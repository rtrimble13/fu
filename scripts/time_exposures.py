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


# ---------------------------------------------------------------------------
# A fixture shaped like the warehouse's reads (fu#45)
# ---------------------------------------------------------------------------
_REAL_ITEMS = {  # item: (statement, item_class), as ref.statement_line_item has them
    "revenue": ("income", "flow"),
    "gross_profit": ("income", "flow"),
    "net_income_common": ("income", "flow"),
    "weighted_average_shares": ("income", "share_count"),
    "total_assets": ("balance_sheet", "stock"),
    "total_debt": ("balance_sheet", "stock"),
    "total_equity_parent": ("balance_sheet", "stock"),
    "shares_outstanding": ("balance_sheet", "share_count"),
    "net_cash_operating": ("cash_flow", "flow"),
    "dividends_paid": ("cash_flow", "flow"),
}


def write_real_fixture(
    directory: Path,
    year: int,
    months: int = 12,
    *,
    covered: int = 4900,
    funds: int = 6900,
    other: int = 1200,
    turnover: int = 1200,
    dead: int = 4000,
    history_from: int = 1999,
    mean_years: float = 17.0,
    filings_per_year: int = 12,
    seed: int = 1,
) -> dict[str, int]:
    """A fixture shaped like the real reads, not just their schemas (fu#45).

    The uniform fixture above has one kind of security, every one covered, eight years
    of statements and one filing each. The host's first real month (2026-12-18) peaked
    at 3.8 GB against that fixture's 1.5 GB for a year, so this one has what the
    warehouse's reads have:

    - a **wide price read**: ``covered`` common stocks, ``funds`` ETFs, ``other``
      secondary classes and ADRs, and ``turnover`` securities that list or delist
      inside the lookback: every security with a bar in the range, as
      ``panel_prices`` returns them, with all of its columns (14,200 wide and 4.57
      million rows for a month's lookback, against the host's 4.77 million; about
      6,100 securities can be covered, as the host's frame);
    - a **deep statements read**: every version still open, back to ``history_from``,
      about ``mean_years`` of history per security (exponential), 8% restated, about
      12% of items missing, and ``dead`` delisted securities whose versions are still
      open (``known_to`` null) though they have no bar: about 6.9 million rows, 4.0
      million of them the frame's securities' (the host's read of the frame's 6,107
      securities was 4.33 million on 2026-12-18);
    - **every filing header**: a 10-K, three 10-Qs and 8-Ks, ``filings_per_year`` a
      year over each security's history;
    - every column of the universe read.

    Output covers ``months`` months from January of ``year``, after two years of
    bars. Returns the row counts.
    """
    rng = np.random.default_rng(seed)
    first = date(year - 2, 1, 1)
    last = date(year + (months - 1) // 12, (months - 1) % 12 + 1, 28)
    last = date(last.year + (last.month == 12), last.month % 12 + 1, 1) - timedelta(days=1)
    days = _sessions(first, last)
    t = len(days)
    dd = np.array(days, dtype="datetime64[D]")
    one_day = np.timedelta64(1, "D")
    live = covered + funds + other + turnover
    kind = np.array(
        ["covered"] * covered + ["fund"] * funds + ["other"] * other + ["turnover"] * turnover
    )
    rng.shuffle(kind)
    ids = np.arange(1, live + 1, dtype=np.int64)
    lo = np.zeros(live, int)
    hi = np.full(live, t, int)
    moving = kind == "turnover"
    lists = moving & (rng.random(live) < 0.5)
    lo[lists] = rng.integers(1, t - 30, lists.sum())
    hi[moving & ~lists] = rng.integers(30, t - 1, (moving & ~lists).sum())
    ret = np.round(
        rng.normal(0.0004, 0.01, (t, 1)) * rng.uniform(0.5, 1.5, live)
        + rng.normal(0, 0.02, (t, live)),
        6,
    )
    cap0 = np.exp(rng.normal(20.5, 1.8, live))
    level = np.cumprod(1 + ret, axis=0)
    alive = (np.arange(t)[:, None] >= lo[None]) & (np.arange(t)[:, None] < hi[None])
    r_i, c_i = np.nonzero(alive)
    del alive
    shares = np.round(cap0 / 30.0)
    total = ret[r_i, c_i]
    prev = np.full(len(r_i), np.datetime64("NaT", "D"))
    later = r_i > lo[c_i]
    prev[later] = dd[r_i[later] - 1]
    total[~later] = np.nan
    m = len(r_i)
    close = 30.0 * level[r_i, c_i]
    prices = pa.table(
        {
            "security_id": ids[c_i],
            "trade_date": pa.array(dd[r_i], pa.date32()),
            "close_raw": close,
            "close_adj": close,
            "price_factor": np.ones(m),
            "volume": (shares[c_i] * rng.uniform(0.002, 0.01, m)).astype(np.int64),
            "volume_factor": np.ones(m),
            "total_return": pa.array(total, pa.float64(), from_pandas=True),
            "prev_trade_date": pa.array(prev, pa.date32()),
            "sessions_spanned": pa.array(np.where(np.isnan(total), None, 1), pa.int32()),
            "currency": pa.array(np.where(kind[c_i] == "other", "CAD", "USD")),
            "shares_outstanding": shares[c_i].astype(float),
            "share_factor": np.ones(m),
            "market_cap": cap0[c_i] * level[r_i, c_i],
            "mcap_fiscal_date": pa.array(
                np.full(m, np.datetime64(f"{year - 3}-12-31")), pa.date32()
            ),
            "mcap_known_from": pa.array(
                np.full(m, np.datetime64(f"{year - 3}-01-01")), pa.date32()
            ),
        }
    )
    pq.write_table(prices, directory / "prices.parquet")
    del prices, close, total, prev, r_i, c_i, level, ret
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

    with_statements = ids[kind != "fund"]
    st_ids = np.concatenate([with_statements, np.arange(live + 1, live + dead + 1)])
    ns = len(st_ids)
    is_dead = np.zeros(ns, bool)
    is_dead[-dead:] = True
    end_year = np.where(is_dead, rng.integers(history_from + 3, year - 2, ns), last.year)
    span = rng.exponential(mean_years, ns).astype(int) + 2
    start_year = end_year - np.minimum(span, end_year - history_from)
    base = np.exp(rng.normal(18, 1.8, ns))
    cols: dict[str, list[np.ndarray]] = {
        k: [] for k in ("sid", "item", "period", "fiscal", "value", "version", "known", "to", "src")
    }

    def add(
        i: int,
        item: str,
        period: str,
        fiscal: np.ndarray,
        value: np.ndarray,
        version: int,
        known: np.ndarray,
        to: np.ndarray,
        src: np.ndarray,
    ) -> None:
        k = len(fiscal)
        cols["sid"].append(np.full(k, st_ids[i]))
        cols["item"].append(np.full(k, item))
        cols["period"].append(np.full(k, period))
        cols["fiscal"].append(fiscal)
        cols["value"].append(value)
        cols["version"].append(np.full(k, version, np.int32))
        cols["known"].append(known)
        cols["to"].append(to)
        cols["src"].append(src)

    quarter_ends = ((3, 31), (6, 30), (9, 30), (12, 31))
    for i in range(ns):
        fiscal = np.array(
            [
                date(y, mo, d)
                for y in range(int(start_year[i]), int(end_year[i]) + 1)
                for mo, d in quarter_ends
            ],
            dtype="datetime64[D]",
        )
        fiscal = fiscal[fiscal + 40 * one_day <= np.datetime64(last)]
        annual = fiscal[(fiscal.astype("datetime64[M]").astype(int) % 12) == 11]
        for period, dates, lag in (("quarter", fiscal, 40), ("annual", annual, 70)):
            for item in _REAL_ITEMS:
                f = dates[rng.random(len(dates)) < 0.88]
                if not len(f):
                    continue
                value = base[i] * rng.uniform(0.2, 1.2, len(f))
                known = f + lag * one_day
                restated = rng.random(len(f)) < 0.08
                to = np.full(len(f), np.datetime64("NaT", "D"))
                to[restated] = known[restated] + 90 * one_day
                src = np.where(rng.random(len(f)) < 0.03, "estimated", "filed")
                add(i, item, period, f, value, 1, known, to, src)
                if restated.any():
                    r = int(restated.sum())
                    add(
                        i,
                        item,
                        period,
                        f[restated],
                        value[restated] * 1.01,
                        2,
                        to[restated],
                        np.full(r, np.datetime64("NaT", "D")),
                        np.full(r, "filed"),
                    )
    c = {k: np.concatenate(v) for k, v in cols.items()}
    keep = c["known"] <= np.datetime64(last)
    c = {k: v[keep] for k, v in c.items()}
    n_st = len(c["item"])
    statement = np.array([_REAL_ITEMS[x][0] for x in _REAL_ITEMS])
    item_class = np.array([_REAL_ITEMS[x][1] for x in _REAL_ITEMS])
    code = {x: k for k, x in enumerate(_REAL_ITEMS)}
    item_code = np.array([code[x] for x in c["item"].tolist()])
    fd = c["fiscal"]
    month = fd.astype("datetime64[M]").astype(int) % 12
    pq.write_table(
        pa.table(
            {
                "security_id": c["sid"],
                "statement": statement[item_code],
                "item": c["item"],
                "item_class": item_class[item_code],
                "period_type": c["period"],
                "fiscal_date": pa.array(fd, pa.date32()),
                "fiscal_year": pa.array(fd.astype("datetime64[Y]").astype(int) + 1970, pa.int32()),
                "fiscal_period": np.where(
                    c["period"] == "annual", "FY", np.char.add("Q", (month // 3 + 1).astype(str))
                ),
                "value": c["value"],
                "version_no": pa.array(c["version"], pa.int32()),
                "known_from": pa.array(c["known"], pa.date32()),
                "known_to": pa.array(c["to"], pa.date32()),
                "knowledge_source": c["src"],
                "reported_currency": np.full(n_st, "USD"),
            }
        ),
        directory / "statements.parquet",
    )
    del c
    cols.clear()
    split_ids = rng.choice(st_ids[~is_dead], 300, replace=False)
    pq.write_table(
        pa.table(
            {
                "security_id": split_ids,
                "ex_date": pa.array(dd[rng.integers(0, t, 300)], pa.date32()),
                "split_ratio": np.full(300, 2.0),
            }
        ),
        directory / "splits.parquet",
    )

    every = np.concatenate([ids, st_ids[is_dead]])
    na = len(every)
    kinds = np.concatenate([kind, np.full(dead, "dead")])
    last_trade = np.full(na, np.datetime64("NaT", "D"))
    last_trade[:live] = dd[hi - 1]
    last_trade[live:] = np.datetime64(first) - 400 * one_day
    gone = np.ones(na, bool)
    gone[:live] = hi < t
    delisted = np.where(gone, last_trade + one_day, np.datetime64("NaT", "D"))
    category = np.where(
        kinds == "fund",
        "ETF",
        np.where(kinds == "other", "ADR Common Stock", "Domestic Common Stock"),
    )
    role = np.where((kinds == "other") & (rng.random(na) < 0.5), "secondary", "own")
    text = every.astype(str)
    pq.write_table(
        pa.table(
            {
                "security_id": every,
                "first_trade_date": pa.array(np.full(na, np.datetime64("1990-01-02")), pa.date32()),
                "last_trade_date": pa.array(last_trade, pa.date32()),
                "delisted_date": pa.array(delisted, pa.date32()),
                "delist_reason": pa.array(np.where(gone, "merger", None).tolist(), pa.string()),
                "delist_event_date": pa.array(delisted, pa.date32()),
                "acquirer_security_id": pa.nulls(na, pa.int64()),
                "survivorship_complete_from": pa.array(
                    np.full(na, np.datetime64("1998-01-01")), pa.date32()
                ),
                "share_class_role": role,
                "statements_security_id": every,
                "minted_by": np.full(na, "sharadar"),
                "symbol_current": np.char.add("S", text),
                "company_name_current": np.char.add("Company number ", text),
                "exchange_code_current": rng.choice(["NYSE", "NASDAQ", "AMEX"], na),
                "asset_type_current": np.where(kinds == "fund", "etf", "equity"),
                "is_etf_current": kinds == "fund",
                "is_fund_current": np.zeros(na, bool),
                "is_actively_trading_current": ~gone,
                "country_current": np.full(na, "US"),
                "trading_currency_current": np.full(na, "USD"),
                "reported_currency_current": np.full(na, "USD"),
                "vendor_category_current": category,
                "vendor_exchange_current": np.full(na, "NYSE"),
                "cik_current": np.char.zfill(text, 10),
            }
        ),
        directory / "universe.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "security_id": st_ids,
                "scheme": np.full(ns, "sic"),
                "code": (1000 + 1000 * (st_ids % 3)).astype(str),
                "valid_from": pa.array(np.full(ns, np.datetime64("1990-01-01")), pa.date32()),
                "knowledge_source": np.full(ns, "filed"),
            }
        ),
        directory / "classification.parquet",
    )
    forms = np.array(["10-K", "10-Q", "10-Q", "10-Q"] + ["8-K"] * max(filings_per_year - 4, 0))
    f_sid, f_day = [], []
    for i in range(ns):
        years = np.arange(int(start_year[i]), int(end_year[i]) + 1)
        jan1 = years.astype(str).astype("datetime64[Y]").astype("datetime64[D]")
        f_day.append((jan1[:, None] + rng.integers(0, 365, (len(years), len(forms)))).ravel())
        f_sid.append(np.full(len(years) * len(forms), st_ids[i]))
    f_ids, f_days = np.concatenate(f_sid), np.concatenate(f_day)
    f_forms = np.concatenate([np.tile(forms, len(d) // len(forms)) for d in f_day])
    keep = f_days <= np.datetime64(last)
    pq.write_table(
        pa.table(
            {
                "security_id": f_ids[keep],
                "cik": np.char.zfill(f_ids[keep].astype(str), 10),
                "filing_date": pa.array(f_days[keep], pa.date32()),
                "form_type": f_forms[keep],
            }
        ),
        directory / "filings.parquet",
    )
    (directory / "sic.txt").write_text(
        " 1 A x\n          1000-1999\n 2 B y\n          2000-2999\n 3 C z\n          3000-3999\n"
    )
    return {
        "price_rows": m,
        "price_width": live,
        "statement_rows": n_st,
        "filing_rows": int(keep.sum()),
    }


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
