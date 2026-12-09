#!/usr/bin/env python3
"""Generate the frozen golden fixture (test strategy, section 4) from fixed seeds.

Synthetic data only, in the schemas of fafnir's bulk reads, small enough to review by
eye: 48 securities over the NYSE sessions from 2019-01-02 to 2020-06-16 (367), of
which the exposure engine outputs those from 2020-03-25 (58), drawn on a grid of 380
weekdays whose closed days are then removed. It plants the cases the
tests need: a split, a halt, a bankruptcy on NASDAQ, a merger recorded two days after
the last trade, a restated quarter, an estimated knowledge date, a SIC change, a
carried-back code, an unclassified security, an unmapped SIC code, a non-USD
reporter, a secondary share class, an ETF, an ADR, negative equity, and SEC filer
histories (a filer turning foreign, one turning
domestic, an amendment, a late first filing, a same-day disagreement). Beside them, a
synthetic indicator panel in the schemas of fafnir's indicator reads (``indicators()``
below): vintages with revisions, a ``lag_rule`` stretch before ALFRED's coverage, one
after the leakage test's cut, a same-day release and a withdrawn value.

    python scripts/make_golden_fixture.py            # inputs only
    python scripts/make_golden_fixture.py --expected # also the expected exposures

Regenerating the expected file is a change of model output: it needs a reason in the
commit message and, once a model version is published, a new model version.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import nyse_sessions  # noqa: E402, I001

OUT = ROOT / "tests" / "fixtures" / "golden"
N_SEC = 48
FIRST = date(2019, 1, 2)
GRID_DAYS = 380
#: The data are drawn on a grid of 380 weekdays (2019-01-02 to 2020-06-16), and the
#: fixture keeps only the grid's NYSE sessions (367), as fafnir's calendar generator
#: makes them (scripts/nyse_sessions.py), so its dates are those the warehouse's rates
#: read returns. Every weekday used to be a session, Good Friday and Memorial Day
#: included, and fafnir's loader refused those dates. Drawing on the same grid keeps
#: every random draw, price level and planted case where it was; a closed day's price
#: move folds into the next session's return.


def grid() -> list[date]:
    out, d = [], FIRST
    while len(out) < GRID_DAYS:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def sessions() -> list[date]:
    """The NYSE sessions on the grid."""
    g = grid()
    return list(nyse_sessions.sessions(g[0], g[-1]))


def write(name: str, table: pa.Table, read: str | None = None) -> None:
    pq.write_table(table, OUT / f"{name}.parquet", compression="zstd")
    lineage = {
        "read": read or f"panel_{name}",
        "relations": [f"fixture:{name}.parquet"],
        "sources": [],
        "read_at": "2020-06-30T22:00:00Z",
        "fafnir_version": "fixture",
        "args": {},
    }
    (OUT / f"{name}.lineage.json").write_text(json.dumps(lineage, indent=1) + "\n")


# ---- the indicator panel (fu ADR 0011, decision 14; fafnir ADRs 0032 and 0033) -------
#: ALFRED's first vintage of SYN_PAYROLL: its back history is dated by the lag rule
#: before it, and is ordinary as of every session after it.
PAYROLL_ALFRED_START = date(2019, 6, 7)
#: SYN_LATE's: after the leakage test's cut (2020-04-30), so its lag_rule values are in
#: their window before realtime_start at the cut.
LATE_ALFRED_START = date(2020, 5, 15)
#: The last day a vintage is published in the fixture (its last session is 2020-06-16).
LAST_PUBLISHED = date(2020, 6, 12)


def _friday_on_or_after(d: date) -> date:
    return d + timedelta(days=(4 - d.weekday()) % 7)


def _add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def _month_end(d: date) -> date:
    return _add_months(d, 1) - timedelta(days=1)


def _release(obs: date) -> date:
    """A monthly release: the first Friday on or after the third day of the next month."""
    return _friday_on_or_after(_add_months(obs, 1) + timedelta(days=2))


def indicators(days: list[date]) -> None:
    """Three synthetic series, every vintage, in fafnir's read schemas.

    - SYN_PAYROLL, monthly, a level: first prints revised at the next two releases;
      observations before ALFRED's coverage (2019-06-07) are ``lag_rule`` rows, dated
      ``period_end`` plus 56 days with ``realtime_start`` 2019-06-07, then benchmarked
      on 2020-02-07.
    - SYN_LATE, monthly, in percent: ALFRED's coverage starts on 2020-05-15, after the
      cut, so everything before 2020-03 is a ``lag_rule`` row in its window at the cut.
    - SYN_SPREAD, daily, in percent: published on its own day (ALFRED's same-day
      release), so usable from the next session; one value withdrawn two days later.
    """
    rng = np.random.default_rng(20261209)  # its own seed: the other files do not move
    rows: list[dict] = []

    def vintage(code, obs, period_end, realtime_start, available_on, text, source):
        rows.append(
            dict(
                code=code,
                obs_date=obs,
                period_end=period_end,
                realtime_start=realtime_start,
                value_text=text,
                vintage_source=source,
                available_on=available_on,
            )
        )

    def monthly(code, first, last, start, lag, level, step, fmt, noise, benchmark=None):
        obs, x = first, level
        while obs <= last:
            x += float(rng.normal(*step))
            truth = x
            pe = _month_end(obs)
            if pe + timedelta(days=lag) < start:
                vintage(code, obs, pe, start, pe + timedelta(days=lag), fmt(truth), "lag_rule")
                if benchmark and benchmark[1] <= obs:
                    v = truth + float(rng.normal(0, noise))
                    vintage(code, obs, pe, benchmark[0], benchmark[0], fmt(v), "alfred")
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
                    v = truth + (float(rng.normal(0, noise / (k + 1))) if k < 2 else 0.0)
                    vintage(code, obs, pe, d, d, fmt(v), "alfred")
            obs = _add_months(obs, 1)

    monthly(
        "SYN_PAYROLL",
        date(2017, 1, 1),
        date(2020, 5, 1),
        PAYROLL_ALFRED_START,
        56,
        145000.0,
        (180.0, 90.0),
        lambda v: str(int(round(v))),
        60.0,
        benchmark=(date(2020, 2, 7), date(2018, 1, 1)),
    )
    monthly(
        "SYN_LATE",
        date(2018, 1, 1),
        date(2020, 5, 1),
        LATE_ALFRED_START,
        49,
        3.8,
        (0.0, 0.08),
        lambda v: f"{v:.1f}",
        0.1,
    )
    y = 1.20
    for d in days:  # the fixture's NYSE sessions
        y += float(rng.normal(0.0, 0.03))
        vintage("SYN_SPREAD", d, d, d, d, f"{y:.2f}", "alfred")
        if d == date(2020, 2, 3):  # withdrawn two days later: a vintage with no value
            vintage("SYN_SPREAD", d, d, date(2020, 2, 5), date(2020, 2, 5), ".", "alfred")

    rows.sort(key=lambda r: (r["code"], r["obs_date"], r["realtime_start"]))
    for i, r in enumerate(rows):
        r["vintage_id"] = i + 1
        r["value_exact"] = None if r["value_text"] == "." else r["value_text"]
        r["value"] = None if r["value_exact"] is None else float(r["value_exact"])
        r["available_at"] = None  # the fixture records no release times
        r["dated_by_rule"] = False  # every vintage, read latest
    for i, r in enumerate(rows):  # realtime_end: the next vintage's start, read latest
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        same = nxt and (nxt["code"], nxt["obs_date"]) == (r["code"], r["obs_date"])
        r["realtime_end"] = nxt["realtime_start"] if same else None
    vintages = pa.Table.from_pylist(
        rows,
        schema=pa.schema(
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
        ),
    )
    write("indicator_vintages", vintages, read="panel_indicator_vintages")
    series = pa.table(
        {
            "code": ["SYN_LATE", "SYN_PAYROLL", "SYN_SPREAD"],
            "title": [
                "Synthetic rate, ALFRED coverage from 2020-05-15 (not a real series)",
                "Synthetic payrolls (not a real series)",
                "Synthetic daily spread (not a real series)",
            ],
            "source": ["fred", "fred", "fred"],
            "units": ["Percent", "Thousands of Persons", "Percent"],
            "frequency": ["M", "M", "D"],
            "panel": ["lagging", "coincident", "leading"],
            "state": ["active", "active", "active"],
            "derivation": pa.array([None, None, None], pa.string()),
            "derivation_version": pa.array([None, None, None], pa.int32()),
            "lag_rule_days": pa.array([49, 56, 7], pa.int32()),
        }
    )
    write("indicator_series", series, read="indicator_series")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261203)
    days = grid()
    t = len(days)
    open_days = set(sessions())
    is_session = np.array([d in open_days for d in days])
    session_ordinal = np.cumsum(is_session) - 1  # a grid row's session number
    ids = np.arange(1001, 1001 + N_SEC)

    # ---- returns: a market factor, three industries, noise ------------------------
    sic_choices = np.array([1500, 2500, 3500])
    sic = sic_choices[rng.integers(0, 3, N_SEC)]
    market = rng.normal(0.0004, 0.010, t)
    ind_ret = rng.normal(0.0, 0.006, (t, 3))
    beta = rng.uniform(0.6, 1.5, N_SEC)
    vol = rng.uniform(0.010, 0.030, N_SEC)
    ind_index = (sic // 1000) - 1
    ret = market[:, None] * beta + ind_ret[:, ind_index] + rng.normal(0, 1, (t, N_SEC)) * vol
    ret = np.round(ret, 6)
    ret[0] = np.nan  # no previous bar
    cap0 = np.exp(rng.normal(21.5, 1.4, N_SEC))
    price0 = rng.uniform(5, 120, N_SEC)
    price0[7] = 0.8  # a penny stock: out of the ESTU on price
    shares0 = np.round(cap0 / price0)
    has_bar = np.ones((t, N_SEC), bool)

    # a halt: security 3 has no bars on grid days 330-332 (2020-04-08 to 04-10, the
    # 10th Good Friday): two sessions
    has_bar[330:333, 3] = False
    # bankruptcy on NASDAQ: security 5 last trades on session 345
    has_bar[346:, 5] = False
    # merger: security 6 last trades on session 352, event recorded two days later
    has_bar[353:, 6] = False

    close = np.empty((t, N_SEC))
    shares = np.tile(shares0, (t, 1))
    split_day = 300  # security 2 splits 2-for-1 on session 300
    for j in range(N_SEC):
        level = price0[j]
        for i in range(t):
            if i > 0 and has_bar[i, j]:
                level *= 1.0 + ret[i, j]
                if j == 2 and i == split_day:
                    level /= 2.0
            close[i, j] = level
    shares[split_day:, 2] *= 2

    rows = []
    for j, sid in enumerate(ids):
        prev = None
        for i, d in enumerate(days):
            if not has_bar[i, j]:
                continue
            if not is_session[i]:
                # a closed day: no bar, but the draw stays so later volumes are unchanged
                rng.uniform(0.002, 0.012)
                continue
            gap = None if prev is None else i - prev
            span = None if prev is None else int(session_ordinal[i] - session_ordinal[prev])
            if prev is None:
                total = None
            elif gap == 1:
                total = float(ret[i, j])
            else:  # over a halt or a closed day: compound the grid days since the last bar
                total = float(np.prod(1.0 + ret[prev + 1 : i + 1, j]) - 1.0)
            cap = float(close[i, j] * shares[i, j])
            rows.append(
                {
                    "security_id": int(sid),
                    "trade_date": d,
                    "close_raw": round(float(close[i, j]), 6),
                    "close_adj": round(float(close[i, j]), 6),
                    "volume": int(shares[i, j] * rng.uniform(0.002, 0.012)),
                    "total_return": None if total is None else round(total, 8),
                    "prev_trade_date": None if prev is None else days[prev],
                    "sessions_spanned": span,
                    "currency": "USD",
                    "shares_outstanding": float(shares[i, j]),
                    "market_cap": round(cap, 2),
                    "mcap_known_from": date(2018, 11, 1),
                }
            )
            prev = i
    prices = pa.Table.from_pylist(
        rows,
        schema=pa.schema(
            [
                ("security_id", pa.int64()),
                ("trade_date", pa.date32()),
                ("close_raw", pa.float64()),
                ("close_adj", pa.float64()),
                ("volume", pa.int64()),
                ("total_return", pa.float64()),
                ("prev_trade_date", pa.date32()),
                ("sessions_spanned", pa.int32()),
                ("currency", pa.string()),
                ("shares_outstanding", pa.float64()),
                ("market_cap", pa.float64()),
                ("mcap_known_from", pa.date32()),
            ]
        ),
    )
    write("prices", prices)

    # ---- rates ---------------------------------------------------------------------
    open_rows = np.flatnonzero(is_session)
    rates = pa.table(
        {
            "date": pa.array([days[i] for i in open_rows], pa.date32()),
            "rf_return": pa.array([0.0001] * len(open_rows), pa.float64()),
            "rate_carried": pa.array([int(i) == 200 for i in open_rows], pa.bool_()),
            "vintage_source": pa.array(["estimated"] * len(open_rows), pa.string()),
        }
    )
    write("rates", rates)

    # ---- statements: quarters and fiscal years, 2012 to 2020 ---------------------
    statement_of = {
        "revenue": "income",
        "gross_profit": "income",
        "net_income_common": "income",
        "weighted_average_shares": "income",
        "total_assets": "balance_sheet",
        "total_debt": "balance_sheet",
        "total_equity_parent": "balance_sheet",
        "shares_outstanding": "balance_sheet",
        "net_cash_operating": "cash_flow",
        "dividends_paid": "cash_flow",
    }
    item_class = {
        "revenue": "flow",
        "gross_profit": "flow",
        "net_income_common": "flow",
        "weighted_average_shares": "share_count",
        "total_assets": "stock",
        "total_debt": "stock",
        "total_equity_parent": "stock",
        "shares_outstanding": "share_count",
        "net_cash_operating": "flow",
        "dividends_paid": "flow",
    }
    srows = []
    quarter_ends = [
        date(y, m, d) for y in range(2012, 2021) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))
    ]
    quarter_ends = [q for q in quarter_ends if q <= date(2020, 3, 31)]
    for j, sid in enumerate(ids):
        growth = rng.normal(0.02, 0.03)
        scale = cap0[j] * rng.uniform(0.1, 0.6) / 4
        margin = rng.uniform(0.02, 0.20)
        for k, fd in enumerate(quarter_ends):
            level = scale * (1 + growth) ** k
            sh = float(shares0[j] * (1 + 0.005 * k))
            if j == 2:  # reported in the shares of each filing: the split doubles them
                sh = sh * (2 if fd > days[split_day] else 1)
            values = {
                "revenue": level,
                "gross_profit": level * rng.uniform(0.3, 0.5),
                "net_income_common": level * margin * rng.uniform(0.5, 1.5),
                "weighted_average_shares": sh,
                "total_assets": level * 6,
                "total_debt": level * rng.uniform(0.5, 2.0),
                "total_equity_parent": level * 2 * (-1 if j == 9 else 1),
                "shares_outstanding": sh,
                "net_cash_operating": level * margin * 1.2,
                "dividends_paid": -level * margin * 0.3 if j % 3 == 0 else 0.0,
            }
            known = fd + timedelta(days=35)
            source = "estimated" if (j == 4 and k % 4 == 1) else "filed"
            currency = "EUR" if j == 8 else "USD"
            for item, value in values.items():
                srows.append(
                    dict(
                        security_id=int(sid),
                        statement=statement_of[item],
                        item=item,
                        item_class=item_class[item],
                        period_type="quarter",
                        fiscal_date=fd,
                        value=round(float(value), 2),
                        version_no=1,
                        known_from=known,
                        known_to=None,
                        knowledge_source=source,
                        reported_currency=currency,
                    )
                )
                if fd.month == 12:  # the fiscal year: flows are four quarters' worth
                    annual = value * 4 if item_class[item] == "flow" else value
                    srows.append(
                        dict(
                            security_id=int(sid),
                            statement=statement_of[item],
                            item=item,
                            item_class=item_class[item],
                            period_type="annual",
                            fiscal_date=fd,
                            value=round(float(annual), 2),
                            version_no=1,
                            known_from=fd + timedelta(days=60),
                            known_to=None,
                            knowledge_source=source,
                            reported_currency=currency,
                        )
                    )
    # a restatement of security 0's Q3 2019 net income, known in 2020
    for r in srows:
        if (
            r["security_id"] == ids[0]
            and r["fiscal_date"] == date(2019, 9, 30)
            and r["item"] == "net_income_common"
            and r["period_type"] == "quarter"
        ):
            r["known_to"] = date(2020, 2, 10)
            restated = dict(
                r,
                value=round(r["value"] * 0.5, 2),
                version_no=2,
                known_from=date(2020, 2, 10),
                known_to=None,
            )
            srows.append(restated)
            break
    statements = pa.Table.from_pylist(
        srows,
        schema=pa.schema(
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
        ),
    )
    write("statements", statements)
    splits = pa.table(
        {
            "security_id": pa.array([int(ids[2])], pa.int64()),
            "ex_date": pa.array([days[split_day]], pa.date32()),
            "split_ratio": pa.array([2.0], pa.float64()),
        }
    )
    write("splits", splits)

    # ---- universe ------------------------------------------------------------------
    urows = []
    for j, sid in enumerate(ids):
        bars = np.flatnonzero(has_bar[:, j] & is_session)
        urows.append(
            dict(
                security_id=int(sid),
                first_trade_date=days[bars[0]],
                last_trade_date=days[bars[-1]],
                delisted_date=None,
                delist_reason=None,
                delist_event_date=None,
                share_class_role="secondary" if j == 10 else "own",
                exchange_code_current="NASDAQ" if j % 2 else "NYSE",
                asset_type_current="etf" if j == 11 else "equity",
                is_etf_current=j == 11,
                is_fund_current=False,
                trading_currency_current="USD",
                vendor_category_current=(
                    "ADR Common Stock"
                    if j == 12
                    else "Canadian Common Stock"
                    if j == 24
                    else "Domestic Common Stock"
                ),
            )
        )
    urows[5].update(
        delisted_date=days[345],
        delist_reason="bankruptcyliquidation",
        delist_event_date=days[345],
        exchange_code_current="NASDAQ",
    )
    urows[6].update(
        delisted_date=days[352], delist_reason="acquisitionby", delist_event_date=days[354]
    )
    universe = pa.Table.from_pylist(
        urows,
        schema=pa.schema(
            [
                ("security_id", pa.int64()),
                ("first_trade_date", pa.date32()),
                ("last_trade_date", pa.date32()),
                ("delisted_date", pa.date32()),
                ("delist_reason", pa.string()),
                ("delist_event_date", pa.date32()),
                ("share_class_role", pa.string()),
                ("exchange_code_current", pa.string()),
                ("asset_type_current", pa.string()),
                ("is_etf_current", pa.bool_()),
                ("is_fund_current", pa.bool_()),
                ("trading_currency_current", pa.string()),
                ("vendor_category_current", pa.string()),
            ]
        ),
    )
    write("universe", universe)

    # ---- classification ----------------------------------------------------------
    crows = []
    for j, sid in enumerate(ids):
        if j == 13:
            continue  # no SEC filer match: unclassified
        code = "9999" if j == 14 else str(int(sic[j]))
        source = "carried_back" if j == 15 else "filed"
        crows.append(
            dict(
                security_id=int(sid),
                scheme="sic",
                code=code,
                valid_from=date(2010, 1, 4),
                knowledge_source=source,
            )
        )
        if j == 15:
            crows.append(
                dict(
                    security_id=int(sid),
                    scheme="sic",
                    code=code,
                    valid_from=date(2019, 5, 1),
                    knowledge_source="filed",
                )
            )
    # security 16 changes industry in the output window
    crows.append(
        dict(
            security_id=int(ids[16]),
            scheme="sic",
            code="1500",
            valid_from=days[340],
            knowledge_source="filed",
        )
    )
    classification = pa.Table.from_pylist(
        crows,
        schema=pa.schema(
            [
                ("security_id", pa.int64()),
                ("scheme", pa.string()),
                ("code", pa.string()),
                ("valid_from", pa.date32()),
                ("knowledge_source", pa.string()),
            ]
        ),
    )
    write("classification", classification)

    # ---- filings (EDGAR form types, one landed per quarter, as fafnir's M0b) -------
    # Every classified security files a 10-K in each first quarter and a 10-Q in the
    # others. Planted: 12 (the ADR) files 20-F and 6-K; 13 (no SEC filer match) none;
    # 17 turns foreign (a 20-F) inside the output window; 26 was foreign until a 10-K
    # inside it; 27's latest report, before the window, is an amendment (10-K/A) after
    # a 6-K; 23 files nothing until a 10-Q inside the window; 24 is a domestic filer
    # the vendor calls Canadian today; 28 files a 10-Q and a 6-K on one day, which
    # changes nothing.
    # No random numbers: the other files are untouched.
    def quarterly(j: int, first: date, last: date) -> list[tuple[date, str]]:
        out, year = [], first.year
        while date(year, 1, 1) <= last:
            for month, form in ((2, "10-K"), (5, "10-Q"), (8, "10-Q"), (11, "10-Q")):
                d = date(year, month, 10 + j % 10)
                if first <= d <= last:
                    out.append((d, form))
            year += 1
        return out

    start, end = date(2017, 1, 1), days[-1]
    frows: list[tuple[int, date, str]] = []
    for j in range(N_SEC):
        if j in (12, 13, 23, 26, 27):
            continue
        frows += [(j, d, f) for d, f in quarterly(j, start, end)]
    frows += [(12, d, "6-K" if f == "10-Q" else "20-F") for d, f in quarterly(12, start, end)]
    frows = [r for r in frows if not (r[0] == 17 and r[1] >= date(2020, 5, 1))]
    frows += [(17, date(2020, 5, 14), "20-F")]
    frows += [(26, d, "6-K" if f == "10-Q" else "20-F") for d, f in quarterly(26, start, end)]
    frows = [r for r in frows if not (r[0] == 26 and r[1] >= date(2020, 4, 1))]
    frows += [(26, date(2020, 4, 15), "10-K")]
    frows += [(27, d, f) for d, f in quarterly(27, start, date(2019, 12, 31))]
    frows += [(27, date(2020, 1, 15), "6-K"), (27, date(2020, 2, 18), "10-K/A")]
    frows += [(23, date(2020, 4, 14), "10-Q")]
    frows += [(28, date(2020, 5, 18), "6-K")]  # the same day as its 10-Q
    frows.sort(key=lambda r: (r[0], r[1], r[2]))
    filings = pa.table(
        {
            "security_id": pa.array([int(ids[j]) for j, _, _ in frows], pa.int64()),
            "cik": pa.array([f"{9000000 + j:010d}" for j, _, _ in frows], pa.string()),
            "filing_date": pa.array([d for _, d, _ in frows], pa.date32()),
            "form_type": pa.array([f for _, _, f in frows], pa.string()),
        }
    )
    write("filings", filings)

    # ---- the indicator panel ---------------------------------------------------------
    indicators([days[i] for i in open_rows])

    # ---- the synthetic industry maps (not French's) --------------------------------
    (OUT / "siccodes_synthetic.txt").write_text(
        " 1 Alpha  Synthetic industry one\n          1000-1999 synthetic\n"
        " 2 Beta   Synthetic industry two\n          2000-2999 synthetic\n"
        " 3 Gamma  Synthetic industry three\n          3000-3999 synthetic\n"
    )
    (OUT / "industry_map_synthetic.csv").write_text(
        "ff_code,model_industry\n0,Alpha\n1,Alpha\n2,Beta\n3,Beta\n"
    )
    print(f"wrote {OUT}", file=sys.stderr)

    if args.expected:
        sys.path.insert(0, str(ROOT / "src"))
        sys.path.insert(0, str(ROOT / "tests"))
        from golden_support import golden_rows

        golden_rows().to_parquet(OUT / "expected_exposures.parquet", compression="zstd")
        print("wrote expected_exposures.parquet", file=sys.stderr)


if __name__ == "__main__":
    main()
