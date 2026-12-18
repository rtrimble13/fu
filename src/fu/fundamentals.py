"""Fundamental values as known on each date (ADR 0003, knowledge-date rule; ADR 0005).

The statements read returns every version of every period, each with the date it
became known (``known_from``). For a date ``d`` the values in force are, for each item,
period type and fiscal date, the version with the latest ``known_from <= d`` (the
highest ``version_no`` on a tie). ``known_to`` is never consulted: when a version
stopped being current is a later fact. A period's end date is never an availability
date.

From the values in force this module derives, per security and date:

- **TTM flows**: the sum of the four most recent fiscal quarters, when they are
  contiguous (each 60 to 120 days after the one before) and all present; otherwise the
  latest fiscal year, if its fiscal date is later. A missing quarter is never filled.
- **Latest stocks**: the most recent balance-sheet value, quarter or year.

Every field carries its own age: the days from the fiscal date of the value it holds
(for a derived field, its newest constituent) to the session. A descriptor masks a field
by that age alone, so a stale item is never passed as current because another item of
its kind was reported recently.
- **Year-ago stocks**: the value at the fiscal date 330 to 400 days before the latest,
  for growth in assets, average equity and share issuance.
- **Growth**: the slope of the last five fiscal years (at least three, consecutive) of
  sales and earnings per share on time, divided by their mean absolute value.

Share counts are in the share terms of their own ``known_from`` (fafnir ADR 0019).
They are put in common terms with the read's share splits before any ratio is taken.

Values derived from statements not reported in USD are marked; the descriptors that
divide them by a USD market cap leave them missing.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

FLOW_ITEMS = (
    "revenue",
    "gross_profit",
    "net_income_common",
    "net_cash_operating",
    "dividends_paid",
)
STOCK_ITEMS = ("total_assets", "total_debt", "total_equity_parent", "shares_outstanding")
ANNUAL_ITEMS = ("revenue", "net_income_common", "weighted_average_shares")

#: The fields :func:`fundamental_panel` returns, each a (sessions x securities) array.
FIELDS = (
    "ttm_revenue",
    "ttm_gross_profit",
    "ttm_net_income",
    "ttm_cfo",
    "ttm_dividends",
    "total_assets",
    "total_debt",
    "equity",
    "equity_avg",
    "asset_growth",
    "share_issuance",
    "sales_growth",
    "earnings_growth",
)

_QUARTER_GAP = (60, 120)
_YEAR_AGO = (330, 400)
_ANNUAL_GAP = (330, 400)
_GROWTH_YEARS = 5
_GROWTH_MIN_YEARS = 3


@dataclass
class FundamentalPanel:
    """Fundamental fields as known on each session, aligned with a price frame.

    The derived arrays (``fields``, ``ages``, ``knowledge_date``, ``estimated`` and
    ``usd``) hold the frame's rows from ``first_row`` on, the rows something reads (a
    chunk's output rows and its ESTU reviews): a chunk's lookback, about 315 of its 335
    rows, is never derived, and holding it as NaN cost most of the panel's memory
    (fu#45). Index them with :meth:`at`, which maps frame rows to their rows and refuses
    one before ``first_row`` rather than answer it. ``has_statement`` holds every row.
    """

    fields: dict[str, np.ndarray]
    #: Per field: days from the fiscal date of the value that field holds to the session
    #: (float32, NaN where the field is missing). Each field is aged by its own value,
    #: never by another item of its kind (the audit before M9, finding C2).
    ages: dict[str, np.ndarray]
    knowledge_date: np.ndarray  # datetime64[D]: latest known_from used; NaT if nothing known
    has_statement: np.ndarray  # bool: some statement version is known by the session
    estimated: np.ndarray  # bool: some value used rests on an estimated knowledge date
    usd: np.ndarray  # bool: every value used is reported in USD
    #: The frame row the derived arrays start at.
    first_row: int = 0

    def at(self, rows: Any) -> Any:
        """Frame rows (an int or an int array) as rows of the derived arrays."""
        lowest = int(np.min(rows)) if np.ndim(rows) else int(rows)
        if lowest < self.first_row:
            raise IndexError(
                f"frame row {lowest} is before the first row fundamentals were derived "
                f"for ({self.first_row})"
            )
        return rows - self.first_row


def _days(values: list[object]) -> np.ndarray:
    return np.asarray(values, dtype="datetime64[D]").astype(np.int64)


class _Row:
    __slots__ = ("fiscal", "known", "version", "value", "estimated", "usd")

    def __init__(
        self, fiscal: int, known: int, version: int, value: float, estimated: bool, usd: bool
    ) -> None:
        self.fiscal = fiscal
        self.known = known
        self.version = version
        self.value = value
        self.estimated = estimated
        self.usd = usd


def _split_index(splits: pa.Table) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """Per security: split ex-dates (days) and the cumulative product of ratios through each."""
    out: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    if splits.num_rows == 0:
        return out
    sid = splits["security_id"].to_numpy(zero_copy_only=False)
    ex = _days(splits["ex_date"].to_pylist())
    ratio = splits["split_ratio"].to_numpy(zero_copy_only=False).astype(float)
    order = np.lexsort((ex, sid))
    sid, ex, ratio = sid[order], ex[order], ratio[order]
    for s in np.unique(sid):
        m = sid == s
        out[int(s)] = (ex[m], np.cumprod(ratio[m]))
    return out


def _split_product(index: tuple[np.ndarray, np.ndarray] | None, day: int) -> float:
    """The product of the security's split ratios with ex-date on or before ``day``."""
    if index is None:
        return 1.0
    ex, cum = index
    i = int(np.searchsorted(ex, day, side="right"))
    return 1.0 if i == 0 else float(cum[i - 1])


def _in_force(rows: list[_Row], day: int) -> dict[int, _Row]:
    """Per fiscal date, the version with the latest known_from <= day."""
    out: dict[int, _Row] = {}
    for r in rows:
        if r.known > day:
            continue
        cur = out.get(r.fiscal)
        if cur is None or (r.known, r.version) > (cur.known, cur.version):
            out[r.fiscal] = r
    return out


class _Used:
    """What a derived value rested on: latest knowledge date, estimated, currency."""

    def __init__(self) -> None:
        self.known = -(10**9)
        self.estimated = False
        self.usd = True

    def add(self, r: _Row) -> None:
        self.known = max(self.known, r.known)
        self.estimated = self.estimated or r.estimated
        self.usd = self.usd and r.usd


def _ttm(
    quarters: dict[int, _Row], annual: dict[int, _Row], used: _Used
) -> tuple[float, int] | None:
    best: tuple[float, int, list[_Row]] | None = None
    qs = sorted(quarters.values(), key=lambda r: r.fiscal)[-4:]
    if len(qs) == 4 and all(np.isfinite(r.value) for r in qs):
        gaps = [b.fiscal - a.fiscal for a, b in zip(qs, qs[1:], strict=False)]
        if all(_QUARTER_GAP[0] <= g <= _QUARTER_GAP[1] for g in gaps):
            best = (float(sum(r.value for r in qs)), qs[-1].fiscal, qs)
    ann = sorted(annual.values(), key=lambda r: r.fiscal)
    if ann and np.isfinite(ann[-1].value) and (best is None or ann[-1].fiscal > best[1]):
        best = (ann[-1].value, ann[-1].fiscal, [ann[-1]])
    if best is None:
        return None
    for r in best[2]:
        used.add(r)
    return best[0], best[1]


def _latest(rows: dict[int, _Row], used: _Used) -> _Row | None:
    present = [r for r in rows.values() if np.isfinite(r.value)]
    if not present:
        return None
    r = max(present, key=lambda r: r.fiscal)
    used.add(r)
    return r


def _year_ago(rows: dict[int, _Row], latest: _Row, used: _Used) -> _Row | None:
    target = latest.fiscal - 365
    candidates = [
        r
        for r in rows.values()
        if np.isfinite(r.value) and _YEAR_AGO[0] <= latest.fiscal - r.fiscal <= _YEAR_AGO[1]
    ]
    if not candidates:
        return None
    r = min(candidates, key=lambda r: (abs(r.fiscal - target), -r.fiscal))
    used.add(r)
    return r


def _trend(values: list[float]) -> float:
    """Slope of the values on 0..k-1, over the mean absolute value; NaN if that is 0."""
    y = np.asarray(values, dtype=float)
    scale = float(np.mean(np.abs(y)))
    if scale == 0.0 or not np.all(np.isfinite(y)):
        return float("nan")
    x = np.arange(len(y), dtype=float)
    x -= x.mean()
    return float(np.dot(x, y - y.mean()) / np.dot(x, x) / scale)


def _merge(quarter: dict[int, _Row], annual: dict[int, _Row]) -> dict[int, _Row]:
    both = dict(annual)
    both.update(quarter)  # on the same fiscal date the quarter's version is used
    return both


def _derive(
    items: dict[str, dict[str, list[_Row]]],
    day: int,
    splits: tuple[np.ndarray, np.ndarray] | None,
) -> tuple[dict[str, float], dict[str, int], _Used]:
    used = _Used()
    vals: dict[str, float] = dict.fromkeys(FIELDS, float("nan"))
    fiscal: dict[str, int] = {}  # per field: the fiscal date of the value it holds

    def force(item: str, period: str) -> dict[int, _Row]:
        return _in_force(items.get(item, {}).get(period, []), day)

    names = {
        "revenue": "ttm_revenue",
        "gross_profit": "ttm_gross_profit",
        "net_income_common": "ttm_net_income",
        "net_cash_operating": "ttm_cfo",
        "dividends_paid": "ttm_dividends",
    }
    for item, name in names.items():
        got = _ttm(force(item, "quarter"), force(item, "annual"), used)
        if got is not None:
            value, fd = got
            # dividends_paid is a cash outflow: negative when dividends were paid.
            vals[name] = -value if item == "dividends_paid" else value
            fiscal[name] = fd
    if np.isfinite(vals["ttm_dividends"]) and vals["ttm_dividends"] < 0:
        vals["ttm_dividends"] = float("nan")

    stock: dict[str, dict[int, _Row]] = {
        i: _merge(force(i, "quarter"), force(i, "annual")) for i in STOCK_ITEMS
    }
    latest = {i: _latest(stock[i], used) for i in STOCK_ITEMS}
    for item, name in (
        ("total_assets", "total_assets"),
        ("total_debt", "total_debt"),
        ("total_equity_parent", "equity"),
    ):
        r = latest[item]
        if r is not None:
            vals[name] = r.value
            fiscal[name] = r.fiscal

    assets = latest["total_assets"]
    if assets is not None:
        prior = _year_ago(stock["total_assets"], assets, used)
        if prior is not None and prior.value > 0:
            vals["asset_growth"] = assets.value / prior.value - 1.0
            fiscal["asset_growth"] = assets.fiscal
    equity = latest["total_equity_parent"]
    if equity is not None:
        prior = _year_ago(stock["total_equity_parent"], equity, used)
        if prior is not None:
            vals["equity_avg"] = 0.5 * (equity.value + prior.value)
            fiscal["equity_avg"] = equity.fiscal
    shares = latest["shares_outstanding"]
    if shares is not None and shares.value > 0:
        prior = _year_ago(stock["shares_outstanding"], shares, used)
        if prior is not None and prior.value > 0:
            # Both counts in the share terms of ``day`` before they are compared.
            now = shares.value * _split_product(splits, day) / _split_product(splits, shares.known)
            then = prior.value * _split_product(splits, day) / _split_product(splits, prior.known)
            vals["share_issuance"] = now / then - 1.0
            fiscal["share_issuance"] = shares.fiscal

    annual = {i: force(i, "annual") for i in ANNUAL_ITEMS}
    years = sorted(
        set(annual["revenue"])
        & set(annual["net_income_common"])
        & set(annual["weighted_average_shares"])
    )
    run: list[int] = []
    for fd in reversed(years):  # newest first, consecutive years only
        if run and not (_ANNUAL_GAP[0] <= run[-1] - fd <= _ANNUAL_GAP[1]):
            break
        rs = [annual[i][fd] for i in ANNUAL_ITEMS]
        if not all(np.isfinite(r.value) for r in rs) or rs[2].value <= 0:
            break
        run.append(fd)
        if len(run) == _GROWTH_YEARS:
            break
    if len(run) >= _GROWTH_MIN_YEARS:
        run.reverse()
        sales, eps = [], []
        for fd in run:
            rev, ni, ws = (annual[i][fd] for i in ANNUAL_ITEMS)
            for r in (rev, ni, ws):
                used.add(r)
            restated = ws.value * _split_product(splits, day) / _split_product(splits, ws.known)
            sales.append(rev.value / restated)
            eps.append(ni.value / restated)
        vals["sales_growth"] = _trend(sales)
        vals["earnings_growth"] = _trend(eps)
        fiscal["sales_growth"] = fiscal["earnings_growth"] = run[-1]
    return vals, fiscal, used


def fundamental_panel(
    statements: pa.Table,
    splits: pa.Table,
    sessions: np.ndarray,
    ids: np.ndarray,
    from_row: int = 0,
) -> FundamentalPanel:
    """The fields of :data:`FIELDS` as known on each session, for each security.

    Fields are derived for rows ``from_row`` onward and held for those rows only
    (:attr:`FundamentalPanel.first_row`); nothing reads a chunk's lookback rows.
    ``has_statement`` is filled on every row.
    """
    t, n = len(sessions), len(ids)
    from_row = min(max(from_row, 0), t)
    held = t - from_row
    day_of = sessions.astype("datetime64[D]").astype(np.int64)
    fields = {f: np.full((held, n), np.nan) for f in FIELDS}
    ages = {f: np.full((held, n), np.nan, dtype=np.float32) for f in FIELDS}
    known = np.full((held, n), np.datetime64("NaT", "D"), dtype="datetime64[D]")
    estimated = np.zeros((held, n), bool)
    usd = np.ones((held, n), bool)
    has = np.zeros((t, n), bool)
    if statements.num_rows == 0 or t == 0:
        return FundamentalPanel(fields, ages, known, has, estimated, usd, from_row)

    # Columns as arrays, rows grouped by security; a security's rows become objects
    # only while it is being derived, so memory follows one security, not the read.
    # The text columns may come dictionary-encoded (fu.data.ReadAhead) or as text; the
    # integers are held at their read's width (dates as days and versions fit 32 bits),
    # and Python ints, floats and bools come out of .tolist() the same either way.
    def codes(name: str) -> tuple[np.ndarray, list[str]]:
        enc = pc.dictionary_encode(statements[name]).combine_chunks()
        return np.asarray(enc.indices.to_numpy(zero_copy_only=False)), enc.dictionary.to_pylist()

    def flag(name: str, wanted: str) -> np.ndarray:
        enc = pc.dictionary_encode(statements[name]).combine_chunks()
        hit = pc.fill_null(pc.equal(enc.dictionary, wanted), False).to_pylist()
        index = pc.fill_null(enc.indices, -1).to_numpy(zero_copy_only=False)
        hits = np.append(np.asarray(hit, dtype=bool), False)  # index -1: null, never a hit
        return np.asarray(hits[index], dtype=bool)

    sid_all = np.asarray(statements["security_id"].to_numpy(zero_copy_only=False), np.int64)
    order = np.argsort(sid_all, kind="stable")
    unique_sid, starts = np.unique(sid_all[order], return_index=True)
    del sid_all
    item_idx, item_names = codes("item")
    period_idx, period_names = codes("period_type")
    version_all = np.asarray(
        pc.fill_null(statements["version_no"].cast(pa.int32()), 0).to_numpy(zero_copy_only=False),
        np.int32,
    )
    value_all = np.asarray(
        pc.fill_null(statements["value"].cast(pa.float64()), float("nan")).to_numpy(
            zero_copy_only=False
        ),
        dtype=float,
    )
    fiscal_all = np.asarray(
        statements["fiscal_date"].cast(pa.int32()).to_numpy(zero_copy_only=False), np.int32
    )
    known_all = np.asarray(
        statements["known_from"].cast(pa.int32()).to_numpy(zero_copy_only=False), np.int32
    )
    estimated_all = flag("knowledge_source", "estimated")
    usd_all = flag("reported_currency", "USD")
    bounds = list(zip(starts.tolist(), [*starts[1:].tolist(), len(order)], strict=True))

    def rows_of(k: int) -> dict[str, dict[str, list[_Row]]]:
        items: dict[str, dict[str, list[_Row]]] = defaultdict(lambda: defaultdict(list))
        lo, hi = bounds[k]
        rows = order[lo:hi]
        # The security's columns as Python lists at once (the same ints, floats and
        # bools as element by element, about five times faster; fu#45).
        for item, period, fiscal, known_from, version, value, est, in_usd in zip(
            item_idx[rows].tolist(),
            period_idx[rows].tolist(),
            fiscal_all[rows].tolist(),
            known_all[rows].tolist(),
            version_all[rows].tolist(),
            value_all[rows].tolist(),
            estimated_all[rows].tolist(),
            usd_all[rows].tolist(),
            strict=True,
        ):
            items[item_names[item]][period_names[period]].append(
                _Row(fiscal, known_from, version, value, est, in_usd)
            )
        return items

    split_index = _split_index(splits)
    column_of = {int(s): j for j, s in enumerate(ids.tolist())}
    if from_row == t:
        first = last = None
    else:
        first, last = int(day_of[from_row]), int(day_of[-1])

    for k, sid in enumerate(unique_sid.tolist()):
        j = column_of.get(int(sid))
        if j is None:
            continue
        lo_k, hi_k = bounds[k]
        dates = sorted(set(known_all[order[lo_k:hi_k]].tolist()))
        has[:, j] = day_of >= dates[0]
        if first is None or last is None:
            continue
        before = [d for d in dates if d <= first]
        events = ([before[-1]] if before else []) + [d for d in dates if first < d <= last]
        items = rows_of(k)
        for e, event in enumerate(events):
            vals, fiscal, used = _derive(items, event, split_index.get(int(sid)))
            lo = from_row if event <= first else int(np.searchsorted(day_of, event, side="left"))
            hi = (
                int(np.searchsorted(day_of, events[e + 1], side="left"))
                if e + 1 < len(events)
                else t
            )
            if lo >= hi:
                continue
            rows = slice(lo - from_row, hi - from_row)  # rows of the held arrays
            for f in FIELDS:
                fields[f][rows, j] = vals[f]
            for f, fd in fiscal.items():
                if np.isfinite(vals[f]):
                    ages[f][rows, j] = day_of[lo:hi] - fd
            if used.known > -(10**9):
                known[rows, j] = np.datetime64(int(used.known), "D")
            estimated[rows, j] = used.estimated
            usd[rows, j] = used.usd
    return FundamentalPanel(fields, ages, known, has, estimated, usd, from_row)
