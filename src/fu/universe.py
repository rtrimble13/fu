"""The coverage universe, the estimation universe (ESTU) and delisting returns (ADR 0003).

**Coverage** on session ``t``: a primary-share-class security that is not a fund or an
ETF, has a market cap from a bar at most ``max_stale_sessions`` old, has some statement
known by ``t``, and has not delisted before ``t``.

**ESTU**: reviewed on the last session of each month with data known that day, then
fixed until the next review; a security leaves on the session after its delisting date. The
size rule has hysteresis, so membership carries from one review to the next in an
:class:`EstuState`. A run with no stored state seeds the rule at the first review whose
frame holds a full trading window before it.

**Delisting returns**: one imputed return per delisted security, by the vendor's
terminal event, on the first session after its last trade on which the delisting (and
its reason) is known. Flagged.

**Domestic filer**, point in time: a security's SEC filer status on a date is the family
of its latest filing of either family on or before that date (a 10-K or 10-Q form:
domestic; a 20-F, 40-F or 6-K: a foreign private issuer). No such filing yet: unknown,
and not domestic. :func:`filer_status_panel` builds it from fafnir's ``panel_filings``
(ADR 0003, amendment 2026-12-03 M4b).

Venue, fund or ETF status, trading currency and the vendor's instrument category are
still read from the security's *current* attributes: fafnir holds no history of them.
That is a stated limitation (methodology, section 11); the filer rule replaced the
category's domicile part.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from fu.frames import PriceFrame, carry_forward, rolling_sum, session_month_ends
from fu.fundamentals import FundamentalPanel
from fu.industries import IndustryPanel
from fu.model import DelistingRule, EstuRule


@dataclass
class Universe:
    """The universe read, aligned with a frame's security columns."""

    present: np.ndarray  # bool: the read has a row for the security
    own_class: np.ndarray
    fund: np.ndarray
    exchange: np.ndarray  # object (str or None)
    category: np.ndarray
    trading_usd: np.ndarray
    last_trade: np.ndarray  # datetime64[D], NaT if none
    delisted: np.ndarray
    delist_event: np.ndarray
    delist_reason: np.ndarray


def align_universe(table: pa.Table, ids: np.ndarray) -> Universe:
    n = len(ids)
    column_of = {int(s): j for j, s in enumerate(ids.tolist())}

    def empty(dtype: str | type, fill: object) -> np.ndarray:
        return np.full(n, fill, dtype=dtype)

    u = Universe(
        present=empty(bool, False),
        own_class=empty(bool, False),
        fund=empty(bool, False),
        exchange=empty(object, None),
        category=empty(object, None),
        trading_usd=empty(bool, False),
        last_trade=empty("datetime64[D]", np.datetime64("NaT", "D")),
        delisted=empty("datetime64[D]", np.datetime64("NaT", "D")),
        delist_event=empty("datetime64[D]", np.datetime64("NaT", "D")),
        delist_reason=empty(object, None),
    )
    rows = table.to_pylist()
    for r in rows:
        j = column_of.get(int(r["security_id"]))
        if j is None:
            continue
        u.present[j] = True
        u.own_class[j] = r["share_class_role"] == "own"
        u.fund[j] = bool(r["is_etf_current"]) or bool(r["is_fund_current"])
        u.exchange[j] = r["exchange_code_current"]
        u.category[j] = r["vendor_category_current"]
        u.trading_usd[j] = r["trading_currency_current"] == "USD"
        for name, target in (
            ("last_trade_date", u.last_trade),
            ("delisted_date", u.delisted),
            ("delist_event_date", u.delist_event),
        ):
            if r[name] is not None:
                target[j] = np.datetime64(r[name], "D")
        u.delist_reason[j] = r["delist_reason"]
    return u


def impute_delisting_returns(frame: PriceFrame, universe: Universe, rule: DelistingRule) -> None:
    """Place one imputed final return per delisted security in ``frame`` (ADR 0003).

    The return goes on the first session after the last trade on which both the
    delisting date and the terminal event are known; the return there covers every
    session since the last trade (``sessions_spanned``). A security whose last trade
    or imputation session is outside the frame is left alone.
    """
    sessions = frame.sessions
    for j in np.flatnonzero(~np.isnat(universe.delisted)):
        last = universe.last_trade[j]
        if np.isnat(last):
            continue
        after_last = int(np.searchsorted(sessions, last, side="right"))
        known = universe.delisted[j]
        if not np.isnat(universe.delist_event[j]):
            known = max(known, universe.delist_event[j])
        row = max(after_last, int(np.searchsorted(sessions, known, side="left")))
        last_row = int(np.searchsorted(sessions, last, side="left"))
        if row >= len(sessions) or last_row >= len(sessions) or sessions[last_row] != last:
            continue
        if frame.has_bar[row, j]:
            continue  # it traded again: not a delisting this frame can impute
        frame.total_return[row, j] = delisting_return(
            universe.delist_reason[j], universe.exchange[j], rule
        )
        frame.sessions_spanned[row, j] = row - last_row
        frame.imputed_return[row, j] = True


def delisting_return(reason: str | None, exchange: str | None, rule: DelistingRule) -> float:
    """ADR 0003's table: distressed by venue, merger zero, anything else unknown."""
    if reason in rule.merger_reasons:
        return rule.merger
    if reason in rule.distressed_reasons:
        return rule.distressed_nasdaq if exchange == "NASDAQ" else rule.distressed_nyse_amex
    return rule.unknown


def carried_cap(frame: PriceFrame, max_stale: int) -> np.ndarray:
    """Market cap from the last bar at most ``max_stale`` sessions old."""
    return carry_forward(frame.market_cap, max_stale)


def coverable_ids(universe: pa.Table) -> pa.Array:
    """The securities of a universe read that coverage can ever hold: a primary share
    class (``own``) that is neither a fund nor an ETF, as :func:`coverage_mask` reads
    :func:`align_universe`'s columns. A null counts as no, as it does there.

    These attributes are the security's current ones (fafnir holds no history of them),
    so they are the same on every session of a chunk: a security outside this set is
    outside the coverage universe, the ESTU and the market return on every one of them.
    No step reads its column for a covered security's value, so the engine builds its
    panels for these securities only (fu#45); outputs are the same to the byte.
    """
    own = pc.fill_null(pc.equal(universe["share_class_role"], "own"), False)
    etf = pc.fill_null(universe["is_etf_current"], False)
    fund = pc.fill_null(universe["is_fund_current"], False)
    keep = pc.and_(own, pc.invert(pc.or_(etf, fund)))
    return pc.unique(universe["security_id"].filter(keep))


def coverage_mask(
    frame: PriceFrame,
    universe: Universe,
    fundamentals: FundamentalPanel,
    cap: np.ndarray,
) -> np.ndarray:
    """ADR 0003's coverage universe on each session of the frame."""
    base = universe.present & universe.own_class & ~universe.fund
    ok = np.isfinite(cap) & (cap > 0) & fundamentals.has_statement
    sessions = frame.sessions[:, None]
    alive = np.isnat(universe.delisted)[None, :] | (sessions <= universe.delisted[None, :])
    return np.asarray(base[None, :] & ok & alive)


#: Filer status codes in :func:`filer_status_panel`.
FILER_UNKNOWN, FILER_FOREIGN, FILER_DOMESTIC = -1, 0, 1


def _form_family(form: str | None, rule: EstuRule) -> int | None:
    """The family of an EDGAR form type; an amendment (``/A``) counts as its form."""
    if form is None:
        return None
    base = form.strip().upper().removesuffix("/A")
    if base in rule.domestic_forms:
        return FILER_DOMESTIC
    if base in rule.foreign_forms:
        return FILER_FOREIGN
    return None  # any other form says nothing about filer status


def filer_status_panel(
    filings: pa.Table, sessions: np.ndarray, ids: np.ndarray, rule: EstuRule
) -> np.ndarray:
    """Each security's SEC filer status on each session (int8, ``FILER_*``).

    The status on session ``d`` is the family of the latest filing of either family with
    ``filing_date <= d``: the same knowledge cut as a statement's ``known_from`` or a
    SIC interval's start, so a filing dated after ``d`` never changes ``d``. Forms of
    neither family are ignored. A day whose filings disagree (a domestic and a foreign
    report on one date) changes nothing: the status before it stands.
    """
    t, n = len(sessions), len(ids)
    out = np.full((t, n), FILER_UNKNOWN, dtype=np.int8)
    if filings.num_rows == 0:
        return out
    column_of = {int(s): j for j, s in enumerate(ids.tolist())}
    # The frame's securities only, before any row becomes a Python object: the read
    # holds every filing of every security with a bar, back to EDGAR's start.
    filings = filings.filter(
        pc.is_in(filings["security_id"], value_set=pa.array(ids.tolist(), pa.int64()))
    )
    by_security: dict[int, dict[np.datetime64, set[int]]] = {}
    sids = filings["security_id"].to_pylist()
    days = np.asarray(filings["filing_date"].to_pylist(), dtype="datetime64[D]")
    for sid, day, form in zip(sids, days, filings["form_type"].to_pylist(), strict=True):
        family = _form_family(form, rule)
        if family is None or int(sid) not in column_of:
            continue
        by_security.setdefault(int(sid), {}).setdefault(day, set()).add(family)
    for sid, per_day in by_security.items():
        dates, states = [], []
        for day in sorted(per_day):
            families = per_day[day]
            if len(families) > 1:
                continue  # both families filed that day: ambiguous, nothing changes
            dates.append(day)
            states.append(next(iter(families)))
        if not dates:
            continue
        at = np.searchsorted(np.asarray(dates, dtype="datetime64[D]"), sessions, side="right")
        known = at > 0
        column = np.full(t, FILER_UNKNOWN, dtype=np.int8)
        column[known] = np.asarray(states, dtype=np.int8)[at[known] - 1]
        out[:, column_of[sid]] = column
    return out


@dataclass
class EstuState:
    """ESTU membership after the latest review, carried between chunks."""

    review_date: np.datetime64 | None = None
    members: frozenset[int] = field(default_factory=frozenset)


def _size_rule(
    cap: np.ndarray, eligible: np.ndarray, previous: np.ndarray, rule: EstuRule
) -> np.ndarray:
    """Top ``cap_entry_share`` of eligible cap to enter; ``cap_exit_share`` to stay."""
    out = np.zeros(len(cap), bool)
    idx = np.flatnonzero(eligible)
    if idx.size == 0:
        return out
    c = cap[idx]
    order = np.lexsort((idx, -c))  # largest first; security order breaks ties
    total = c.sum()
    before = (np.cumsum(c[order]) - c[order]) / total
    chosen = idx[order]
    enter = before < rule.cap_entry_share
    stay = previous[chosen] & (before < rule.cap_exit_share)
    out[chosen[enter | stay]] = True
    return out


def estimation_universe(
    frame: PriceFrame,
    universe: Universe,
    fundamentals: FundamentalPanel,
    industries: IndustryPanel,
    coverage: np.ndarray,
    cap: np.ndarray,
    rule: EstuRule,
    state: EstuState,
    complete_through: np.datetime64,
    filer: np.ndarray,
    *,
    require_industry: bool = True,
) -> tuple[np.ndarray, EstuState]:
    """ESTU membership on every session from the first one a review covers.

    Rows before the first review the frame can make (and with no state) are all
    False and are not valid output dates; :func:`estu_valid_from` says where
    membership starts.

    ``require_industry=False`` drops the one condition on classification (ADR 0004,
    decision 7). The model never runs that way: it is the universe the M0b review
    measures classification coverage on (:mod:`fu.census`), since the model's own
    ESTU is classified by definition.
    """
    t, n = frame.shape
    mask = np.zeros((t, n), bool)
    reviews = session_month_ends(frame.sessions, complete_through)
    # The history and trading windows over every row, from the frame's bars.
    history_count = np.cumsum(frame.has_bar, axis=0)
    traded, _ = rolling_sum(np.where(frame.has_bar, 1.0, 0.0), rule.trading_window)
    close = np.where(frame.has_bar, frame.close_raw, np.nan)
    usd_bar = carry_forward(np.where(frame.has_bar, frame.currency_usd.astype(float), np.nan), t)

    static = (
        np.isin(universe.exchange.astype(str), rule.exchanges)
        & np.isin(universe.category.astype(str), rule.common_stock_categories)
        & universe.trading_usd
    )
    domestic = (filer == FILER_DOMESTIC) | (
        (filer == FILER_UNKNOWN) & rule.unknown_filer_is_domestic
    )
    id_list = frame.ids.tolist()
    members = np.array([s in state.members for s in id_list], dtype=bool)
    have_state = state.review_date is not None
    last_review = state.review_date
    applied_from = 0 if have_state else t
    for m in reviews:
        if last_review is not None and frame.sessions[m] <= last_review:
            continue
        if not have_state and m + 1 < rule.trading_window:
            continue  # no full trading window before it: cannot seed the rule here
        lo = max(0, m - rule.price_window + 1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # a column with no bar: NaN
            median_price = np.nanmedian(close[lo : m + 1], axis=0)
        eligible = (
            coverage[m]
            & static
            & domestic[m]
            & (usd_bar[m] == 1.0)
            & fundamentals.usd[fundamentals.at(m)]
            & (np.nan_to_num(median_price, nan=0.0) >= rule.min_median_price)
            & (history_count[m] >= rule.min_history_sessions)
            & (traded[m] >= rule.min_traded_share * rule.trading_window - 1e-9)
            & ((industries.code[m] >= 0) | (not require_industry))
        )
        # Members from the previous review apply up to this review's session.
        if have_state:
            mask[applied_from:m] = members[None, :]
        members = _size_rule(cap[m], eligible, members, rule)
        have_state = True
        applied_from = m
        last_review = frame.sessions[m]
    if have_state:
        mask[applied_from:] = members[None, :]
    alive = np.isnat(universe.delisted)[None, :] | (
        frame.sessions[:, None] <= universe.delisted[None, :]
    )
    mask &= alive
    new_state = EstuState(
        review_date=last_review,
        members=frozenset(int(s) for s, keep in zip(id_list, members, strict=True) if keep),
    )
    return mask, new_state


def first_review_row(
    frame: PriceFrame, state: EstuState, rule: EstuRule, complete_through: np.datetime64
) -> int:
    """The first row :func:`estimation_universe` will review (the frame's length if none)."""
    for m in session_month_ends(frame.sessions, complete_through):
        if state.review_date is not None:
            if frame.sessions[m] > state.review_date:
                return int(m)
        elif m + 1 >= rule.trading_window:
            return int(m)
    return len(frame.sessions)


def estu_valid_from(
    frame: PriceFrame, state: EstuState, rule: EstuRule, complete_through: np.datetime64
) -> int:
    """The first row whose ESTU membership a review has decided."""
    if state.review_date is not None:
        return 0
    for m in session_month_ends(frame.sessions, complete_through):
        if m + 1 >= rule.trading_window:
            return int(m)
    return len(frame.sessions)
