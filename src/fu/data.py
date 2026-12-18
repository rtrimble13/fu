"""Reads from the fafnir warehouse, through duk's bulk point-in-time panel reads only (ADR 0006).

The one module that may import duk. No SQL and no database driver anywhere in fu. Every
read returns its lineage block, which the run manifest records.

Two sources implement :class:`Source`:

- :class:`DukSource` calls fafnir's bulk reads (``duk.datasource.panels``, fafnir
  ADR 0025) over a database connection. duk ships inside the ``fafnir`` distribution,
  which fu does not declare as a dependency: it is installed beside fu on the host
  (ADR 0006, amendment of 2026-12-03). :data:`MIN_FAFNIR` is the oldest release with
  the bulk reads.
- :class:`FixtureSource` reads the same tables from Parquet files in the same
  schemas. Every test uses it; no test touches a database or the network.

The column contracts below are fafnir's M3 reads as built. A change on either side is a
coordinated change (ADR 0006, decision 10).

The economic indicators are read by :meth:`DukSource.indicators`, through fafnir's
library read ``duk.datasource.macro.panel_indicators`` (fafnir ADRs 0032 and 0033;
fu ADR 0011, decisions 8 to 12), never a vendor mode. It is the one read that needs
:data:`MIN_FAFNIR_INDICATORS`, and it checks that version itself, so the factor
pipeline keeps running on an older fafnir. A read states its mode (real time, as of a
date, or latest), is strict unless it asks to include ``lag_rule`` values before their
``realtime_start``, and is checked on arrival (:func:`check_indicator_read`).
:class:`FixtureSource` computes the same read from a Parquet file of vintages by
fafnir's rules, for the tests.

The factor returns fafnir stored from fu's runs are read by
:meth:`DukSource.factor_returns`, through ``duk.datasource.factors.factor_returns``
(fafnir ADRs 0024 and 0026; fu ADR 0011, amendment EI-7.5 and 7.6), for the macro
diagnostics. It names one model version (``NAME@VERSION``, never "the production
one"), needs :data:`MIN_FAFNIR_FACTOR_RETURNS` and checks that version itself, and is
checked on arrival (:func:`check_factor_returns_read`). :class:`FixtureSource` serves
``factor_returns.parquet`` with its provenance block, ``factor_returns.lineage.json``.
"""

from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from fu.errors import InputError, UsageError

#: The oldest fafnir release whose duk has every read fu makes. The bulk panel reads
#: arrived in 3.18.0 (migration 0053); ``panel_filings`` (fu ADR 0003, amendment
#: 2026-12-03 M4b) is planned for the fafnir minor after M6's 3.19.0. Confirm this
#: number when that release ships.
MIN_FAFNIR = (3, 20, 0)

#: The oldest fafnir release with the indicator reads fu makes: ``duk.datasource.macro``
#: (EI-4, 3.26.0, migration 0058) as served from EI-6 (3.31.0, migration 0061). Checked
#: by :meth:`DukSource.indicators` only, never at construction (ADR 0011, decision 8).
MIN_FAFNIR_INDICATORS = (3, 31, 0)

#: The oldest fafnir release whose ``duk.datasource.factors.factor_returns`` fu can
#: import: the read shipped in 3.21.0 (fafnir #320, migration 0055), but until 3.22.2
#: (fafnir #326) importing ``duk.datasource.panels`` first, as this module does, failed
#: with a circular import. Checked by :meth:`DukSource.factor_returns` only.
MIN_FAFNIR_FACTOR_RETURNS = (3, 22, 2)

#: An indicator read's modes (ADR 0011, decision 9). A read names one; none is a default.
INDICATOR_MODES = ("real_time", "as_of", "latest")
#: fafnir's grids and transforms (``duk.datasource.macro.GRIDS`` and ``TRANSFORMS``).
INDICATOR_GRIDS = ("native", "session", "month_end")
INDICATOR_TRANSFORMS = ("level", "diff", "pct", "log_diff", "yoy")

#: Columns fu requires of each read, with their Arrow types (fafnir ADR 0025, M3).
CONTRACT: dict[str, dict[str, pa.DataType]] = {
    "prices": {
        "security_id": pa.int64(),
        "trade_date": pa.date32(),
        "close_raw": pa.float64(),
        "close_adj": pa.float64(),
        "volume": pa.int64(),
        "total_return": pa.float64(),
        "prev_trade_date": pa.date32(),
        "sessions_spanned": pa.int32(),
        "currency": pa.string(),
        "shares_outstanding": pa.float64(),
        "market_cap": pa.float64(),
        "mcap_known_from": pa.date32(),
    },
    "statements": {
        "security_id": pa.int64(),
        "statement": pa.string(),
        "item": pa.string(),
        "item_class": pa.string(),
        "period_type": pa.string(),
        "fiscal_date": pa.date32(),
        "value": pa.float64(),
        "version_no": pa.int32(),
        "known_from": pa.date32(),
        "known_to": pa.date32(),
        "knowledge_source": pa.string(),
        "reported_currency": pa.string(),
    },
    "splits": {
        "security_id": pa.int64(),
        "ex_date": pa.date32(),
        "split_ratio": pa.float64(),
    },
    "universe": {
        "security_id": pa.int64(),
        "first_trade_date": pa.date32(),
        "last_trade_date": pa.date32(),
        "delisted_date": pa.date32(),
        "delist_reason": pa.string(),
        "delist_event_date": pa.date32(),
        "share_class_role": pa.string(),
        "exchange_code_current": pa.string(),
        "asset_type_current": pa.string(),
        "is_etf_current": pa.bool_(),
        "is_fund_current": pa.bool_(),
        "trading_currency_current": pa.string(),
        "vendor_category_current": pa.string(),
    },
    "classification": {
        "security_id": pa.int64(),
        "scheme": pa.string(),
        "code": pa.string(),
        "valid_from": pa.date32(),
        "knowledge_source": pa.string(),
    },
    "filings": {
        "security_id": pa.int64(),
        "cik": pa.string(),
        "filing_date": pa.date32(),
        "form_type": pa.string(),
    },
    "rates": {
        "date": pa.date32(),
        "rf_return": pa.float64(),
        "rate_carried": pa.bool_(),
        "vintage_source": pa.string(),
    },
    # fafnir's ``panel_indicators`` (3.31.0): the columns fu reads. fafnir also sends
    # ``value_exact``, ``level_exact`` and ``base_exact``, decimal text for a consumer
    # without floats; fu computes in floats and does not require them. There is no
    # "first usable session" column: ``available_on`` is the date a value was known,
    # usable on sessions strictly after it (fafnir ADR 0032 section 3), and on the session
    # and month-end grids ``session_date`` is the session whose knowledge the row is.
    "indicators": {
        "code": pa.string(),
        "grid_date": pa.date32(),
        "session_date": pa.date32(),
        "obs_date": pa.date32(),
        "period_end": pa.date32(),
        "transform": pa.string(),
        "value": pa.float64(),
        "base_obs_date": pa.date32(),
        "age_days": pa.int32(),
        "vintage_source": pa.string(),
        "realtime_start": pa.date32(),
        "available_on": pa.date32(),
        "dated_by_rule": pa.bool_(),
        "strict_gap": pa.bool_(),
        "hindsight": pa.bool_(),
        "label_basis": pa.string(),
        "derivation_version": pa.int32(),
    },
    # The fixture's indicator files, from which FixtureSource computes ``indicators``:
    # fafnir's ``panel_indicator_vintages(latest=True)`` (every vintage) and its
    # registry read ``indicator_series``, in their schemas. fu never reads them from
    # fafnir: the warehouse applies its rules itself.
    "indicator_vintages": {
        "code": pa.string(),
        "obs_date": pa.date32(),
        "period_end": pa.date32(),
        "realtime_start": pa.date32(),
        "value": pa.float64(),
        "value_exact": pa.string(),
        "vintage_source": pa.string(),
        "available_on": pa.date32(),
        "vintage_id": pa.int64(),
    },
    "indicator_series": {
        "code": pa.string(),
        "source": pa.string(),
        "units": pa.string(),
        "frequency": pa.string(),
        "derivation_version": pa.int32(),
    },
    # fafnir's ``factor_returns`` (3.21.0): only each session's current run, one row per
    # session and factor, in the model's position order. ``cumulative`` is never asked.
    "factor_returns": {
        "trade_date": pa.date32(),
        "factor_code": pa.string(),
        "position": pa.int32(),
        "role": pa.string(),
        "factor_return": pa.float64(),
        "std_error": pa.float64(),
        "t_stat": pa.float64(),
        "run_id": pa.string(),
    },
}

#: The statement line items the v1 descriptors read (fafnir ``ref.statement_line_item``).
V1_ITEMS: tuple[str, ...] = (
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


@dataclass
class Read:
    """One read's answer: an Arrow table, its lineage block, and supporting tables.

    ``more_lineage`` holds the blocks of further reads the answer was made from, each as
    duk returned it (:class:`CarriedPrices`); a run's manifest records them all."""

    table: pa.Table
    lineage: dict[str, Any]
    extras: dict[str, pa.Table] = field(default_factory=dict)
    more_lineage: list[dict[str, Any]] = field(default_factory=list)


class Source(Protocol):
    """What the exposure engine reads, and nothing else."""

    def prices(self, start: date, end: date, security_ids: Sequence[int] | None = None) -> Read: ...

    def statements(
        self,
        items: tuple[str, ...],
        start: date,
        end: date,
        security_ids: Sequence[int] | None = None,
    ) -> Read: ...

    def universe(self, start: date, end: date) -> Read: ...

    def classification(self) -> Read: ...

    def filings(self, start: date, end: date) -> Read: ...

    def rates(self, start: date, end: date) -> Read: ...


def check_contract(name: str, table: pa.Table) -> pa.Table:
    """Refuse a table that lacks a required column or carries it in another type."""
    expected = CONTRACT[name]
    problems = []
    for column, kind in expected.items():
        if column not in table.column_names:
            problems.append(f"missing column {column}")
        elif not table.schema.field(column).type.equals(kind):
            problems.append(f"{column} is {table.schema.field(column).type}, expected {kind}")
    if problems:
        raise InputError(f"the {name} read does not match fu's contract: " + "; ".join(problems))
    return table


# ---------------------------------------------------------------------------
# Economic indicators (ADR 0011, decisions 8 to 12; fafnir ADRs 0032 and 0033)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class IndicatorRequest:
    """One indicator read, checked: what fu asks fafnir for, in fu's terms.

    ``mode`` is ``real_time`` (each row as known on its own session: fafnir's session
    or month-end grid, the real-time diagonal), ``as_of`` (every value as known at
    one date: the native grid, one vintage set) or ``latest`` (the revised history).
    """

    codes: tuple[str, ...]
    mode: str
    grid: str
    transform: str
    as_of: date | None
    start: date | None
    end: date | None
    include_lag_rule: bool

    @property
    def latest(self) -> bool:
        return self.mode == "latest"

    @property
    def real_time(self) -> str | None:
        """fafnir's real-time mode: ``strict`` unless ``lag_rule`` values are asked for."""
        if self.latest:
            return None
        return "dated" if self.include_lag_rule else "strict"

    @property
    def duk_as_of(self) -> date | None:
        """fafnir's ``as_of``: the date for an as-of read, the range's last day for a
        real-time one (fafnir requires the grid to end on or before it), none for latest."""
        if self.mode == "as_of":
            return self.as_of
        if self.mode == "real_time":
            return self.end
        return None

    @property
    def label(self) -> str:
        if self.latest:
            return "latest (revised)"
        base = "real time" if self.mode == "real_time" else f"as of {self.as_of}"
        if self.include_lag_rule:
            base += ", lag_rule values included before their realtime_start (dated_by_rule)"
        return base

    def duk_kwargs(self) -> dict[str, Any]:
        """The arguments of ``duk.datasource.macro.panel_indicators``."""
        return {
            "codes": list(self.codes),
            "as_of": self.duk_as_of,
            "latest": self.latest,
            "real_time": self.real_time,
            "grid": self.grid,
            "transform": self.transform,
            "start_date": self.start,
            "end_date": self.end,
        }

    def lineage_args(self) -> dict[str, Any]:
        """The ``args`` fafnir's lineage block echoes for this request."""
        when = self.duk_as_of
        return {
            "as_of": "latest" if self.latest else (when.isoformat() if when else None),
            "codes": list(self.codes),
            "panel": None,
            "real_time": self.real_time,
            "grid": self.grid,
            "transform": self.transform,
            "start_date": self.start.isoformat() if self.start else None,
            "end_date": self.end.isoformat() if self.end else None,
        }


def indicator_request(
    codes: Sequence[str],
    *,
    mode: str | None,
    as_of: date | None = None,
    start: date | None = None,
    end: date | None = None,
    grid: str | None = None,
    transform: str = "level",
    include_lag_rule: bool = False,
) -> IndicatorRequest:
    """Check an indicator read's arguments, before anything is read.

    Refused (:class:`~fu.errors.UsageError`): no mode, or an unknown one (a read is
    never defaulted to a mode, ADR 0011 decision 9); a real-time read without a
    session or month-end grid and its range; an as-of read without its date, or on
    another grid than native (an as-of grid would be the real-time diagonal, not one
    vintage set); ``include_lag_rule`` on a latest read (fafnir has no real-time mode
    there); a range that ends before it starts; codes given as one string, or none.
    """
    if mode is None:
        raise UsageError(
            "an indicator read states its mode: real_time, as_of or latest "
            "(ADR 0011, decision 9); none is a default"
        )
    if mode not in INDICATOR_MODES:
        raise UsageError(
            f"indicator read mode is one of {', '.join(INDICATOR_MODES)}, not {mode!r}"
        )
    if isinstance(codes, str) or not codes:
        raise UsageError("an indicator read names its series: a list of codes, not one string")
    if transform not in INDICATOR_TRANSFORMS:
        raise UsageError(
            f"transform is one of {', '.join(INDICATOR_TRANSFORMS)}, not {transform!r}"
        )
    if grid is not None and grid not in INDICATOR_GRIDS:
        raise UsageError(f"grid is one of {', '.join(INDICATOR_GRIDS)}, not {grid!r}")
    if start is not None and end is not None and end < start:
        raise UsageError(f"end date {end} precedes start date {start}")
    if mode == "real_time":
        if grid not in ("session", "month_end"):
            raise UsageError(
                "a real-time read is on the session or month-end grid, each row as known on "
                "its own session; say which"
            )
        if start is None or end is None:
            raise UsageError("a real-time read needs its range: start and end")
        if as_of is not None:
            raise UsageError(
                "a real-time read is as known on each session of its range and takes no "
                "as-of date; an as-of read is mode as_of"
            )
    elif mode == "as_of":
        if as_of is None:
            raise UsageError("an as-of read needs its date")
        grid = grid or "native"
        if grid != "native":
            raise UsageError(
                "an as-of read is one vintage set, on the native grid; the session and "
                "month-end grids are the real-time read (mode real_time)"
            )
    else:
        if as_of is not None:
            raise UsageError("a latest read takes no as-of date")
        if include_lag_rule:
            raise UsageError(
                "a latest read has no real-time mode: it is the revised history, "
                "latest (revised), and include_lag_rule does not apply"
            )
        grid = grid or "native"
        if grid != "native" and (start is None or end is None):
            raise UsageError(f"the {grid} grid needs its range: start and end")
    assert grid is not None
    return IndicatorRequest(
        codes=tuple(sorted({str(c) for c in codes})),
        mode=mode,
        grid=grid,
        transform=transform,
        as_of=as_of,
        start=start,
        end=end,
        include_lag_rule=bool(include_lag_rule),
    )


@dataclass
class IndicatorRead(Read):
    """An indicator read's answer: the table and lineage block as fafnir sent them,
    the request, and ``summary``, the provenance every result built on it reports
    (ADR 0011, decision 12): the mode and its label, whether ``lag_rule`` values were
    included before their ``realtime_start``, and the share of observations by
    ``vintage_source`` and ``dated_by_rule``."""

    request: IndicatorRequest | None = None
    summary: dict[str, Any] = field(default_factory=dict)


def _count(mask: pa.ChunkedArray | pa.Array) -> int:
    """Rows where ``mask`` is true (a null is not)."""
    return int(pc.sum(pc.cast(pc.fill_null(mask, False), pa.int64())).as_py() or 0)


def _validate_indicator_read(
    request: IndicatorRequest, table: pa.Table, lineage: dict[str, Any]
) -> None:
    """Refuse an answer that is not the read asked for, or that could look ahead.

    fafnir applies the availability rule and the transforms; fu does not re-derive
    either (ADR 0011, decisions 10 and 11). It checks that what arrived keeps them:
    the column contract; the lineage block's ``read``, ``as_of``, ``real_time``,
    grid and transform against the request, and nothing ``withheld``; on an as-of
    read, every value known before the date; on a real-time read, every value known
    before its own session; a ``dated_by_rule`` value only when the read asked for
    one; a gap carrying no value; one row per series and date.
    """
    check_contract("indicators", table)
    problems: list[str] = []
    want_as_of = "latest" if request.latest else str(request.duk_as_of)
    if lineage.get("read") != "panel_indicators":
        problems.append(f"lineage read is {lineage.get('read')!r}, not 'panel_indicators'")
    if lineage.get("as_of") != want_as_of:
        problems.append(f"lineage as_of is {lineage.get('as_of')!r}, asked {want_as_of!r}")
    if lineage.get("real_time") != request.real_time:
        problems.append(
            f"lineage real_time is {lineage.get('real_time')!r}, asked {request.real_time!r}"
        )
    args = lineage.get("args") or {}
    for key in ("grid", "transform"):
        if args.get(key) != getattr(request, key):
            problems.append(f"lineage {key} is {args.get(key)!r}, asked {getattr(request, key)!r}")
    if lineage.get("withheld"):
        names = sorted(str(w.get("code", w)) for w in lineage["withheld"])
        problems.append("series withheld from this reader: " + ", ".join(names))
    if problems:
        raise InputError(
            "the indicator read is not the read asked for: " + "; ".join(problems),
            problems=problems,
        )

    n = table.num_rows
    if not n:
        return
    if _count(pc.not_equal(table["transform"], request.transform)):
        problems.append(f"rows of another transform than {request.transform}")
    unknown = sorted(set(table["code"].to_pylist()) - set(request.codes))
    if unknown:
        problems.append("series not asked for: " + ", ".join(unknown))
    keys = pa.table({"c": table["code"], "g": table["grid_date"]})
    if keys.group_by(["c", "g"]).aggregate([]).num_rows != n:
        problems.append("more than one row for a series and date")
    av = table["available_on"]
    if request.grid == "native":
        if _count(pc.is_valid(table["session_date"])):
            problems.append("a native-grid row carries a session")
        if request.mode == "as_of":
            cut = pa.scalar(request.as_of, pa.date32())
            k = _count(pc.greater_equal(av, cut))
            if k:
                problems.append(
                    f"{k} values known on or after {request.as_of}, the as-of date: a value is "
                    "usable from the session after it is known (fafnir ADR 0032 section 3)"
                )
    else:
        if _count(pc.is_null(table["session_date"])):
            problems.append(f"a {request.grid}-grid row without its session")
        lo = pa.scalar(request.start, pa.date32())
        hi = pa.scalar(request.end, pa.date32())
        if _count(pc.or_(pc.less(table["grid_date"], lo), pc.greater(table["grid_date"], hi))):
            problems.append("rows outside the range asked for")
        if request.grid == "session" and _count(
            pc.not_equal(table["grid_date"], table["session_date"])
        ):
            problems.append("a session-grid row dated other than its session")
        if not request.latest:
            k = _count(pc.greater_equal(av, table["session_date"]))
            if k:
                problems.append(
                    f"{k} values known on or after their own session: a value is usable "
                    "from the session after it is known (fafnir ADR 0032 section 3)"
                )
    dated = _count(table["dated_by_rule"])
    if dated and not request.include_lag_rule:
        problems.append(
            f"{dated} values dated_by_rule (lag_rule values before their realtime_start) "
            "in a read that did not include them"
        )
    if _count(pc.and_(table["strict_gap"], pc.is_valid(table["value"]))):
        problems.append("a strict gap carrying a value")
    if request.latest and _count(table["strict_gap"]):
        problems.append("a strict gap in a latest read")
    if problems:
        raise InputError(
            "the indicator read could look ahead or is not what was asked: " + "; ".join(problems),
            problems=problems,
        )


def _indicator_summary(request: IndicatorRequest, table: pa.Table) -> dict[str, Any]:
    """The provenance every result built on the read reports (ADR 0011, decision 12)."""
    has_value = pc.fill_null(pc.is_valid(table["value"]), False)
    observed = table.filter(has_value)
    n_obs = observed.num_rows
    sources: dict[str, int] = {}
    for src in observed["vintage_source"].to_pylist():
        sources[str(src)] = sources.get(str(src), 0) + 1
    dated = _count(observed["dated_by_rule"]) if n_obs else 0
    return {
        "read_mode": request.mode,
        "label": request.label,
        "as_of": None if request.duk_as_of is None else request.duk_as_of.isoformat(),
        "start": None if request.start is None else request.start.isoformat(),
        "end": None if request.end is None else request.end.isoformat(),
        "grid": request.grid,
        "transform": request.transform,
        "real_time": request.real_time,
        "include_lag_rule": request.include_lag_rule,
        "rows": table.num_rows,
        "observations": n_obs,
        "strict_gaps": _count(table["strict_gap"]) if table.num_rows else 0,
        "vintage_source_share": {k: sources[k] / n_obs for k in sorted(sources)},
        "dated_by_rule": {
            "included": request.include_lag_rule,
            "observations": dated,
            "share": dated / n_obs if n_obs else 0.0,
        },
    }


def check_indicator_read(
    request: IndicatorRequest, table: pa.Table, lineage: dict[str, Any]
) -> IndicatorRead:
    """An indicator read as fu takes it: checked (refused with exit 3 otherwise) and
    summarized. Both sources end here."""
    _validate_indicator_read(request, table, lineage)
    return IndicatorRead(
        table, lineage, request=request, summary=_indicator_summary(request, table)
    )


class IndicatorSource(Protocol):
    """The indicator read. Separate from :class:`Source`: the exposure engine never
    reads indicators, and the factor pipeline must not need the release that has them."""

    def indicators(
        self,
        codes: Sequence[str],
        *,
        mode: str | None = None,
        as_of: date | None = None,
        start: date | None = None,
        end: date | None = None,
        grid: str | None = None,
        transform: str = "level",
        include_lag_rule: bool = False,
    ) -> IndicatorRead: ...


# ---------------------------------------------------------------------------
# Factor returns stored by fafnir (ADR 0011, amendment EI-7.5 and 7.6)
# ---------------------------------------------------------------------------
def parse_model_spec(text: str | None) -> tuple[str, str]:
    """``NAME@VERSION``, both parts present. fafnir also accepts a bare name for "the
    production version"; fu does not: a result names the version it was computed on, and
    the production version can change between two runs of the same command."""
    if not text or text.count("@") != 1:
        raise UsageError(f"--model takes NAME@VERSION, not {text!r}")
    name, version = (part.strip() for part in text.split("@"))
    if not name or not version:
        raise UsageError(f"--model takes NAME@VERSION, not {text!r}")
    return name, version


@dataclass
class FactorReturnsRead(Read):
    """The factor-return read's answer: the table and provenance block as fafnir sent
    them, and the model version both name."""

    model: dict[str, Any] = field(default_factory=dict)


def check_factor_returns_read(
    model: str, start: date, end: date, table: pa.Table, provenance: dict[str, Any]
) -> FactorReturnsRead:
    """The factor-return read as fu takes it, or :class:`~fu.errors.InputError` (exit 3).

    Refused: the column contract broken; a provenance block that is not
    ``factor_returns``, names another model version, or another range; a row outside the
    range; two rows for a session and factor; a return or a run id that is missing, or
    a return that is not finite (fu stores only finite returns, so a gap is a session
    with no row, never a null).
    """
    check_contract("factor_returns", table)
    name, version = parse_model_spec(model)
    problems: list[str] = []
    if provenance.get("read") != "factor_returns":
        problems.append(f"provenance read is {provenance.get('read')!r}, not 'factor_returns'")
    block = provenance.get("model") or {}
    if (block.get("name"), block.get("version")) != (name, version):
        problems.append(
            f"provenance names model {block.get('name')}@{block.get('version')}, "
            f"asked {name}@{version}"
        )
    for key, want in (("start_date", start), ("end_date", end)):
        if provenance.get(key) != want.isoformat():
            problems.append(f"provenance {key} is {provenance.get(key)!r}, asked {want}")
    if table.num_rows:
        lo = pa.scalar(start, pa.date32())
        hi = pa.scalar(end, pa.date32())
        if _count(pc.or_(pc.less(table["trade_date"], lo), pc.greater(table["trade_date"], hi))):
            problems.append("rows outside the range asked for")
        keys = pa.table({"d": table["trade_date"], "f": table["factor_code"]})
        if keys.group_by(["d", "f"]).aggregate([]).num_rows != table.num_rows:
            problems.append("more than one row for a session and factor")
        r = table["factor_return"]
        if _count(pc.is_null(r)) or _count(pc.invert(pc.is_finite(pc.fill_null(r, 0.0)))):
            problems.append("a factor return that is missing or not finite")
        if _count(pc.is_null(table["run_id"])):
            problems.append("a row without its run id")
    if problems:
        raise InputError(
            "the factor-return read is not the read asked for: " + "; ".join(problems),
            problems=problems,
        )
    return FactorReturnsRead(table, dict(provenance), model=dict(block))


class FactorReturnSource(Protocol):
    """The factor-return read: what fafnir stored from fu's runs, one model version."""

    def factor_returns(self, model: str, start: date, end: date) -> FactorReturnsRead: ...


# -- fafnir's indicator read, computed from a file of vintages (FixtureSource) --------
#
# This is fafnir's ``mart.fn_indicator_transform`` (migration 0058) restated over a
# Parquet file of every vintage, so the tests read what the warehouse would answer.
# It is a test double, never a production path: DukSource asks fafnir, which applies
# its rules once (ADR 0011, decision 10). Its arithmetic is in Decimal from the stored
# text, as fafnir's is in NUMERIC, and rounds to a float once.
_FAR = date(9999, 12, 31)


def _known_before(available_on: date, before: date | None) -> bool:
    """The next-session rule (fafnir ADR 0032 section 3): a value known on ``d`` is used
    from the session after ``d``, so as of ``before`` only if ``d < before``. ``None``
    is a latest read."""
    return before is None or available_on < before


def _year_earlier(d: date) -> date:
    """PostgreSQL's ``d - interval '1 year'``: 29 February becomes 28 February."""
    try:
        return d.replace(year=d.year - 1)
    except ValueError:
        return d.replace(year=d.year - 1, day=28)


def _month_end(d: date) -> date:
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


class _VintageBook:
    """Every vintage of the fixture's series, indexed as fafnir's reads walk them."""

    def __init__(self, vintages: pa.Table, series: pa.Table, sessions: list[date]) -> None:
        self.series = {r["code"]: r for r in series.to_pylist()}
        by: dict[tuple[str, date], list[dict[str, Any]]] = {}
        for r in vintages.to_pylist():
            by.setdefault((r["code"], r["obs_date"]), []).append(r)
        for rows in by.values():  # newest first, fafnir's order
            rows.sort(
                key=lambda r: (r["available_on"], r["realtime_start"], r["vintage_id"]),
                reverse=True,
            )
        self.vintages = by
        self.obs: dict[str, list[date]] = {}
        self.first_known: dict[tuple[str, date], date] = {}
        for (code, obs), rows in sorted(by.items()):
            self.obs.setdefault(code, []).append(obs)
            self.first_known[(code, obs)] = min(r["available_on"] for r in rows)
        self.sessions = sessions

    def _known(self, code: str, obs: date, before: date | None) -> bool:
        return _known_before(self.first_known[(code, obs)], before)

    def obs_dates(
        self, code: str, before: date | None, start: date | None, end: date | None
    ) -> list[date]:
        return [
            o
            for o in self.obs.get(code, [])
            if (start is None or o >= start)
            and (end is None or o <= end)
            and self._known(code, o, before)
        ]

    def last_obs(self, code: str, before: date | None, on: date) -> date | None:
        """The latest observation on or before ``on`` known before ``before``."""
        dates = self.obs.get(code, [])
        for i in range(bisect_right(dates, on) - 1, -1, -1):
            if self._known(code, dates[i], before):
                return dates[i]
        return None

    def value(
        self, code: str, obs: date, before: date | None, strict: bool
    ) -> dict[str, Any] | None:
        """``mart.fn_indicator_stored_value``: the observation as known before
        ``before``; under ``strict`` a ``lag_rule`` vintage read on or before its
        ``realtime_start`` is skipped, and a gap is reported if nothing else is known."""
        gap: dict[str, Any] | None = None
        for r in self.vintages.get((code, obs), []):
            if not _known_before(r["available_on"], before):
                continue
            early = (
                before is not None
                and r["vintage_source"] == "lag_rule"
                and before <= r["realtime_start"]
            )
            if early and strict:
                gap = gap or r
                continue
            text = r["value_exact"]
            return {
                "period_end": r["period_end"],
                "value": None if text is None else Decimal(text),
                "vintage_source": r["vintage_source"],
                "realtime_start": r["realtime_start"],
                "available_on": r["available_on"],
                "dated_by_rule": early,
                "strict_gap": False,
            }
        if gap is not None:
            return {
                "period_end": gap["period_end"],
                "value": None,
                "vintage_source": gap["vintage_source"],
                "realtime_start": gap["realtime_start"],
                "available_on": None,
                "dated_by_rule": False,
                "strict_gap": True,
            }
        return None

    def base(
        self, code: str, obs: date, before: date | None, strict: bool
    ) -> dict[str, Any] | None:
        """The observation a change is taken from, read in the same vintage set as the
        value it is compared with: known before the same date (fafnir ADR 0033 section 3)."""
        return self.value(code, obs, before, strict)

    def grid_rows(
        self, code: str, request: IndicatorRequest
    ) -> list[tuple[date, date | None, date | None, date | None]]:
        """(grid date, session, knowledge cutoff, observation) per row of the grid."""
        latest = request.latest
        if request.grid == "native":
            cut = None if latest else request.as_of
            return [
                (o, None, cut, o) for o in self.obs_dates(code, cut, request.start, request.end)
            ]
        assert request.start is not None and request.end is not None
        if request.grid == "session":
            days = [s for s in self.sessions if request.start <= s <= request.end]
            return [(s, s, None if latest else s, self.last_obs(code, s, _FAR)) for s in days]
        out: list[tuple[date, date | None, date | None, date | None]] = []
        month = date(request.start.year, request.start.month, 1)
        while month <= request.end:
            me = _month_end(month)
            month = me + timedelta(days=1)
            if not request.start <= me <= request.end:
                continue
            i = bisect_right(self.sessions, me) - 1
            if i < 0 or self.sessions[i] <= me - timedelta(days=31):
                continue
            ms = self.sessions[i]
            out.append((me, ms, None if latest else ms, self.last_obs(code, ms, _FAR)))
        return out

    def rows(self, request: IndicatorRequest) -> list[dict[str, Any]]:
        strict = request.real_time == "strict"
        out: list[dict[str, Any]] = []
        for code in request.codes:
            s = self.series.get(code)
            if s is None:
                raise InputError(f"no indicator series {code}")
            if s["source"] == "derived" and code not in self.obs:
                # A composite is derived but stored (fafnir ADR 0033 section 5): its
                # vintages are served like any stored series'. Other derived series are
                # computed on read, which the fixture does not do.
                raise InputError(
                    f"{code} is derived; the fixture source computes stored series only"
                )
            units = (s["units"] or "").lower()
            if request.transform == "yoy" and s["units"] is None:
                raise InputError(
                    f"yoy is a percent change, or a difference for a series in percent: the "
                    f"units of {code} are not recorded, so neither can be chosen"
                )
            in_points = units.startswith("percent") or s["units"] == "pct_points"
            for grid_date, session, cut, obs in self.grid_rows(code, request):
                if obs is None:
                    continue  # nothing known yet: no row, never a carried-back value
                v = self.value(code, obs, cut, strict)
                assert v is not None
                bdate: date | None = None
                if request.transform in ("diff", "pct", "log_diff"):
                    bdate = self.last_obs(code, cut, obs - timedelta(days=1))
                elif request.transform == "yoy":
                    if s["frequency"] in ("M", "Q"):
                        bdate = _year_earlier(obs)
                    elif s["frequency"] == "W":
                        bdate = obs - timedelta(days=364)
                    else:
                        bdate = self.last_obs(code, cut, _year_earlier(obs))
                        if bdate is not None and bdate < _year_earlier(obs) - timedelta(days=7):
                            bdate = None
                b = self.base(code, bdate, cut, strict) if bdate is not None else None
                if b is None:
                    bdate = None
                out.append(
                    _transformed(code, grid_date, session, obs, v, bdate, b, request, in_points)
                    | {"derivation_version": s["derivation_version"]}
                )
        return out


def _transformed(
    code: str,
    grid_date: date,
    session: date | None,
    obs: date,
    v: dict[str, Any],
    bdate: date | None,
    b: dict[str, Any] | None,
    request: IndicatorRequest,
    in_points: bool,
) -> dict[str, Any]:
    """One output row: the transform within one vintage set, and its flags."""
    x = v["value"]
    y = None if b is None else b["value"]
    result: Decimal | None = None
    with localcontext() as ctx:
        ctx.prec = 34
        t = request.transform
        if t == "level":
            result = x
        elif x is not None and y is not None:
            if t == "diff" or (t == "yoy" and in_points):
                result = x - y
            elif t in ("pct", "yoy") and y != 0:
                result = 100 * (x - y) / y
            elif t == "log_diff" and x > 0 and y > 0:
                result = x.ln() - y.ln()
    known = [d for d in (v["available_on"], None if b is None else b["available_on"]) if d]
    available = None if v["available_on"] is None else max(known)
    return {
        "code": code,
        "grid_date": grid_date,
        "session_date": session,
        "obs_date": obs,
        "period_end": v["period_end"],
        "transform": request.transform,
        "value": None if result is None else float(result),
        "value_exact": None if result is None else str(result),
        "base_obs_date": bdate,
        "age_days": (session - available).days if session and available else None,
        "vintage_source": v["vintage_source"],
        "realtime_start": v["realtime_start"],
        "available_on": available,
        "dated_by_rule": bool(v["dated_by_rule"] or (b is not None and b["dated_by_rule"])),
        "strict_gap": bool(v["strict_gap"] or (b is not None and b["strict_gap"])),
        "hindsight": False,
        "label_basis": None,
    }


class DukSource:
    """fafnir's bulk reads through duk, over a database connection (ADR 0006)."""

    def __init__(self, dsn: str) -> None:
        try:
            import fafnir
            from duk.datasource import panels
        except ImportError as exc:  # pragma: no cover - depends on the host
            raise InputError(
                "duk is not installed: install the fafnir distribution "
                f"{'.'.join(map(str, MIN_FAFNIR))} or later beside fu (ADR 0006)"
            ) from exc
        version = tuple(int(p) for p in str(fafnir.__version__).split(".")[:3])
        if version < MIN_FAFNIR:  # pragma: no cover - depends on the host
            raise InputError(
                f"fafnir {fafnir.__version__} lacks reads fu makes; "
                f"{'.'.join(map(str, MIN_FAFNIR))} or later is required"
            )
        self._panels = panels
        self._dsn = dsn
        self._fafnir_version = str(fafnir.__version__)
        self._version = version

    def indicators(
        self,
        codes: Sequence[str],
        *,
        mode: str | None = None,
        as_of: date | None = None,
        start: date | None = None,
        end: date | None = None,
        grid: str | None = None,
        transform: str = "level",
        include_lag_rule: bool = False,
    ) -> IndicatorRead:
        """Indicator values through ``duk.datasource.macro.panel_indicators`` (fafnir
        3.31.0 or later; ADR 0011, decisions 8 to 12).

        ``mode`` is required: ``real_time`` (``grid`` session or month_end, ``start``
        and ``end``: each row as known on its own session), ``as_of`` (``as_of``: every
        value as known at that date, on the native grid, optionally observations in
        ``start``..``end``) or ``latest`` (the revised history, labelled so). Reads are
        fafnir's ``strict``: a ``lag_rule`` value is left out as of a date on or before
        its ``realtime_start``. ``include_lag_rule`` reads it there too (fafnir's
        ``dated``), and every row it reaches carries ``dated_by_rule``; the summary
        says so. A refusal by duk, a fafnir too old for this read and an answer that
        fails :func:`check_indicator_read` are :class:`~fu.errors.InputError` (exit 3).
        """
        request = indicator_request(
            codes,
            mode=mode,
            as_of=as_of,
            start=start,
            end=end,
            grid=grid,
            transform=transform,
            include_lag_rule=include_lag_rule,
        )
        if self._version < MIN_FAFNIR_INDICATORS:
            raise InputError(
                f"fafnir {self._fafnir_version} has no indicator reads fu can use; "
                f"{'.'.join(map(str, MIN_FAFNIR_INDICATORS))} or later is required for "
                "this read (the factor pipeline needs only "
                f"{'.'.join(map(str, MIN_FAFNIR))})"
            )
        try:
            from duk.datasource import macro
            from duk.datasource.base import DataSourceError
        except ImportError as exc:  # pragma: no cover - depends on the host
            raise InputError(f"duk has no indicator reads: {exc}") from exc
        try:
            panel = macro.panel_indicators(dsn=self._dsn, **request.duk_kwargs())
        except DataSourceError as exc:
            raise InputError(f"duk refused the indicator read: {exc}") from exc
        return check_indicator_read(request, panel.table, dict(panel.lineage))

    def indicator_vintage_dates(self, code: str) -> tuple[list[date], dict[str, Any]]:
        """Every date on which a vintage of ``code`` became known (its ``available_on``),
        sorted, through ``duk.datasource.macro.panel_indicator_vintages(latest=True)``,
        and the read's lineage block. A regime backfill runs as of the day after each
        (fu ADR 0012, decision 20): the dates its input's usable vintage changed."""
        if self._version < MIN_FAFNIR_INDICATORS:
            raise InputError(
                f"fafnir {self._fafnir_version} has no indicator reads fu can use; "
                f"{'.'.join(map(str, MIN_FAFNIR_INDICATORS))} or later is required"
            )
        try:
            from duk.datasource import macro
            from duk.datasource.base import DataSourceError
        except ImportError as exc:  # pragma: no cover - depends on the host
            raise InputError(f"duk has no indicator reads: {exc}") from exc
        try:
            panel = macro.panel_indicator_vintages(dsn=self._dsn, codes=[code], latest=True)
        except DataSourceError as exc:
            raise InputError(f"duk refused the vintage read: {exc}") from exc
        table = panel.table
        if "available_on" not in table.column_names:
            raise InputError("the vintage read has no available_on column")
        days = sorted({d for d in table["available_on"].to_pylist() if d is not None})
        if not days:
            raise InputError(f"fafnir holds no vintage of {code}")
        return days, dict(panel.lineage)

    def factor_returns(self, model: str, start: date, end: date) -> FactorReturnsRead:
        """Factor returns of one model version through
        ``duk.datasource.factors.factor_returns`` (fafnir 3.22.2 or later): each
        session's current run only, every factor of the model. ``model`` is
        ``NAME@VERSION``. A refusal by duk, a fafnir too old for this read and an
        answer that fails :func:`check_factor_returns_read` are
        :class:`~fu.errors.InputError` (exit 3)."""
        parse_model_spec(model)
        if end < start:
            raise UsageError(f"end date {end} precedes start date {start}")
        if self._version < MIN_FAFNIR_FACTOR_RETURNS:
            raise InputError(
                f"fafnir {self._fafnir_version} cannot serve the factor-return read; "
                f"{'.'.join(map(str, MIN_FAFNIR_FACTOR_RETURNS))} or later is required for "
                "this read (the factor pipeline needs only "
                f"{'.'.join(map(str, MIN_FAFNIR))})"
            )
        try:
            from duk.datasource import factors
            from duk.datasource.base import DataSourceError
        except ImportError as exc:  # pragma: no cover - depends on the host
            raise InputError(f"duk has no factor-return read: {exc}") from exc
        try:
            panel = factors.factor_returns(
                dsn=self._dsn, start_date=start, end_date=end, model=model
            )
        except DataSourceError as exc:
            raise InputError(f"duk refused the factor-return read: {exc}") from exc
        return check_factor_returns_read(model, start, end, panel.table, dict(panel.lineage))

    @staticmethod
    def _read(name: str, panel: Any) -> Read:  # pragma: no cover - needs a warehouse
        extras = dict(getattr(panel, "extras", {}) or {})
        return Read(check_contract(name, panel.table), dict(panel.lineage), extras)

    #: How far before a range's start ``panel_prices`` looks for the bar a security's
    #: first return in the range is measured from (``mart.fn_total_return_panel``,
    #: fafnir migration 0053). Beyond it the first bar's return is NULL. This is why
    #: a security's first row in a read depends on where the read starts
    #: (:class:`CarriedPrices`).
    prior_days: int | None = 400

    def prices(
        self, start: date, end: date, security_ids: Sequence[int] | None = None
    ) -> Read:  # pragma: no cover
        ids = None if security_ids is None else sorted({int(i) for i in security_ids})
        panel = self._panels.panel_prices(
            dsn=self._dsn, start_date=start, end_date=end, security_ids=ids
        )
        return self._read("prices", panel)

    def statements(
        self,
        items: tuple[str, ...],
        start: date,
        end: date,
        security_ids: Sequence[int] | None = None,
    ) -> Read:  # pragma: no cover
        ids = None if security_ids is None else sorted({int(i) for i in security_ids})
        panel = self._panels.panel_statements(
            dsn=self._dsn, items=list(items), start_date=start, end_date=end, security_ids=ids
        )
        read = self._read("statements", panel)
        check_contract("splits", read.extras["splits"])
        return read

    def universe(self, start: date, end: date) -> Read:  # pragma: no cover
        panel = self._panels.panel_universe(dsn=self._dsn, start_date=start, end_date=end)
        return self._read("universe", panel)

    def classification(self) -> Read:  # pragma: no cover
        return self._read("classification", self._panels.panel_classification(dsn=self._dsn))

    def filings(self, start: date, end: date) -> Read:  # pragma: no cover
        panel = self._panels.panel_filings(dsn=self._dsn, start_date=start, end_date=end)
        return self._read("filings", panel)

    def rates(self, start: date, end: date) -> Read:  # pragma: no cover
        panel = self._panels.panel_rates(dsn=self._dsn, start_date=start, end_date=end)
        return self._read("rates", panel)


class FixtureSource:
    """The same reads from Parquet files, for tests and offline research.

    The directory holds ``prices.parquet``, ``statements.parquet``,
    ``splits.parquet``, ``universe.parquet``, ``classification.parquet``,
    ``filings.parquet`` and ``rates.parquet`` in the reads' schemas, each optionally with a
    ``NAME.lineage.json`` (``duk panel`` writes both). Each read filters its file
    exactly as fafnir's read filters the warehouse.

    The indicator read is computed from ``indicator_vintages.parquet`` (every vintage,
    fafnir's ``panel_indicator_vintages(latest=True)``) and ``indicator_series.parquet``
    (the registry), by fafnir's rules, on the sessions of ``rates.parquet``.
    """

    def __init__(self, directory: str | Path, cache: bool = True) -> None:
        self.directory = Path(directory)
        self.cache = cache
        self._tables: dict[str, pa.Table] = {}
        self._book: _VintageBook | None = None

    def table(self, name: str) -> pa.Table:
        """The whole file; held between reads unless ``cache`` is off (a timing run)."""
        if name in self._tables:
            return self._tables[name]
        path = self.directory / f"{name}.parquet"
        if not path.exists():
            raise InputError(f"fixture read {name} is missing: {path}")
        table = check_contract(name, pq.read_table(path))
        if self.cache:
            self._tables[name] = table
        return table

    def replace(self, name: str, table: pa.Table) -> None:
        """Substitute a table (a test perturbing an input)."""
        self._tables[name] = check_contract(name, table)
        self._book = None

    def _vintage_book(self) -> _VintageBook:
        if self._book is None:
            sessions = sorted(self.table("rates")["date"].to_pylist())
            self._book = _VintageBook(
                self.table("indicator_vintages"), self.table("indicator_series"), sessions
            )
        return self._book

    def panel_indicators(self, request: IndicatorRequest) -> tuple[pa.Table, dict[str, Any]]:
        """fafnir's ``panel_indicators`` answer to ``request``, unchecked: the table and
        lineage block DukSource would receive."""
        book = self._vintage_book()
        if request.grid != "native":
            assert request.start is not None and request.end is not None
            if not book.sessions or not (
                book.sessions[0] <= request.start and request.end <= book.sessions[-1]
            ):
                raise InputError(
                    f"the fixture's calendar (rates.parquet) does not cover "
                    f"{request.start} to {request.end}"
                )
        # fafnir also sends value_exact, the decimal text (a regime run digests it).
        schema = pa.schema([*CONTRACT["indicators"].items(), ("value_exact", pa.string())])
        table = pa.Table.from_pylist(book.rows(request), schema=schema)
        base = self._lineage("indicator_vintages", {})
        lineage = {
            "read": "panel_indicators",
            "relations": [
                "fixture:indicator_vintages.parquet",
                "fixture:indicator_series.parquet",
                "fixture:rates.parquet",
            ],
            "sources": base.get("sources", []),
            "as_of": request.lineage_args()["as_of"],
            "read_basis": "latest (revised)" if request.latest else "as of",
            "real_time": request.real_time,
            "series": list(request.codes),
            "third_party": "served",
            "withheld": [],
            "flags": {
                "strict_gaps": _count(table["strict_gap"]) if table.num_rows else 0,
                "dated_by_rule": _count(table["dated_by_rule"]) if table.num_rows else 0,
                "hindsight": 0,
                "nber_announced": 0,
                "nber_stated": 0,
            },
            "read_at": base["read_at"],
            "fafnir_version": base["fafnir_version"],
            "args": request.lineage_args(),
        }
        return table, lineage

    def indicators(
        self,
        codes: Sequence[str],
        *,
        mode: str | None = None,
        as_of: date | None = None,
        start: date | None = None,
        end: date | None = None,
        grid: str | None = None,
        transform: str = "level",
        include_lag_rule: bool = False,
    ) -> IndicatorRead:
        """The indicator read, as :meth:`DukSource.indicators`, from the fixture."""
        request = indicator_request(
            codes,
            mode=mode,
            as_of=as_of,
            start=start,
            end=end,
            grid=grid,
            transform=transform,
            include_lag_rule=include_lag_rule,
        )
        table, lineage = self.panel_indicators(request)
        return check_indicator_read(request, table, lineage)

    def indicator_vintage_dates(self, code: str) -> tuple[list[date], dict[str, Any]]:
        """Every date on which a vintage of ``code`` became known (``available_on``),
        sorted, and the read's lineage block: as :meth:`DukSource.indicator_vintage_dates`,
        from ``indicator_vintages.parquet``."""
        t = self.table("indicator_vintages")
        days = sorted(
            {
                d
                for c, d in zip(t["code"].to_pylist(), t["available_on"].to_pylist(), strict=True)
                if c == code
            }
        )
        if not days:
            raise InputError(f"the fixture holds no vintage of {code}")
        base = self._lineage("indicator_vintages", {})
        lineage = {
            "read": "panel_indicator_vintages",
            "relations": ["fixture:indicator_vintages.parquet"],
            "sources": base.get("sources", []),
            "as_of": "latest",
            "read_at": base["read_at"],
            "fafnir_version": base["fafnir_version"],
            "args": {"codes": [code], "latest": True},
        }
        return days, lineage

    def factor_returns(self, model: str, start: date, end: date) -> FactorReturnsRead:
        """``factor_returns.parquet`` (duk's columns) of the model its provenance block,
        ``factor_returns.lineage.json``, names; filtered to the range as duk's read is.
        A fixture without that block, or naming another model, is refused."""
        name, version = parse_model_spec(model)
        if end < start:
            raise UsageError(f"end date {end} precedes start date {start}")
        path = self.directory / "factor_returns.lineage.json"
        if not path.exists():
            raise InputError(f"the fixture's factor returns have no provenance block: {path}")
        block = json.loads(path.read_text(encoding="utf-8"))
        held = block.get("model") or {}
        if (held.get("name"), held.get("version")) != (name, version):
            raise InputError(
                f"duk refused the factor-return read: the fixture holds "
                f"{held.get('name')}@{held.get('version')}, not {name}@{version}"
            )
        t = self.table("factor_returns")
        mask = pc.and_(
            pc.greater_equal(t["trade_date"], pa.scalar(start, pa.date32())),
            pc.less_equal(t["trade_date"], pa.scalar(end, pa.date32())),
        )
        table = t.filter(mask)
        provenance = {
            **block,
            "read": "factor_returns",
            "run_ids": sorted(set(table["run_id"].to_pylist())),
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "args": {
                "model": model,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "factors": None,
                "cumulative": False,
            },
        }
        return check_factor_returns_read(model, start, end, table, provenance)

    def _lineage(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        path = self.directory / f"{name}.lineage.json"
        block: dict[str, Any]
        if path.exists():
            block = json.loads(path.read_text(encoding="utf-8"))
        else:
            block = {
                "read": f"panel_{name}",
                "relations": [f"fixture:{name}.parquet"],
                "sources": [],
                "read_at": "1970-01-01T00:00:00Z",
                "fafnir_version": "fixture",
            }
        block["args"] = args
        return block

    #: The fixture's rows are fafnir's answer as read once: no row depends on the
    #: range asked (contrast :attr:`DukSource.prior_days`).
    prior_days: int | None = None

    def prices(self, start: date, end: date, security_ids: Sequence[int] | None = None) -> Read:
        if self.cache or "prices" in self._tables:
            t = self.table("prices")
        else:  # read only the range, as the warehouse read does
            t = check_contract(
                "prices",
                pq.read_table(
                    self.directory / "prices.parquet",
                    filters=[("trade_date", ">=", start), ("trade_date", "<=", end)],
                ),
            )
        mask = pc.and_(
            pc.greater_equal(t["trade_date"], pa.scalar(start, pa.date32())),
            pc.less_equal(t["trade_date"], pa.scalar(end, pa.date32())),
        )
        args: dict[str, Any] = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        if security_ids is not None:
            ids = sorted({int(i) for i in security_ids})
            mask = pc.and_(mask, pc.is_in(t["security_id"], value_set=pa.array(ids, pa.int64())))
            args["security_ids"] = ids
        return Read(t.filter(mask), self._lineage("prices", args))

    def statements(
        self,
        items: tuple[str, ...],
        start: date,
        end: date,
        security_ids: Sequence[int] | None = None,
    ) -> Read:
        t = self.table("statements")
        known = pc.less_equal(t["known_from"], pa.scalar(end, pa.date32()))
        # Kleene logic: an open interval (null known_to) is still in force.
        open_after = pc.or_kleene(
            pc.is_null(t["known_to"]),
            pc.greater(t["known_to"], pa.scalar(start, pa.date32())),
        )
        wanted = pc.is_in(t["item"], value_set=pa.array(sorted(set(items))))
        mask = pc.and_kleene(pc.and_kleene(known, open_after), wanted)
        args: dict[str, Any] = {
            "items": sorted(set(items)),
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        if security_ids is not None:
            ids = sorted({int(i) for i in security_ids})
            mask = pc.and_kleene(
                mask, pc.is_in(t["security_id"], value_set=pa.array(ids, pa.int64()))
            )
            args["security_ids"] = ids
        table = t.filter(mask)
        return Read(table, self._lineage("statements", args), {"splits": self.table("splits")})

    def _traded(self, start: date, end: date) -> pa.Array:
        """The securities with a bar in the range (the universe and filings reads')."""
        if self.cache or "prices" in self._tables:
            ids = self.prices(start, end).table["security_id"]
        else:  # only the two columns, as a timing run's reads should cost what fafnir's do
            ids = pq.read_table(
                self.directory / "prices.parquet",
                columns=["security_id", "trade_date"],
                filters=[("trade_date", ">=", start), ("trade_date", "<=", end)],
            )["security_id"]
        return pc.unique(ids)

    def universe(self, start: date, end: date) -> Read:
        traded = self._traded(start, end)
        t = self.table("universe")
        args = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        return Read(
            t.filter(pc.is_in(t["security_id"], value_set=traded)),
            self._lineage("universe", args),
        )

    def classification(self) -> Read:
        return Read(self.table("classification"), self._lineage("classification", {}))

    def filings(self, start: date, end: date) -> Read:
        """Every filing dated on or before ``end``, before ``start`` too, of securities
        with a bar in the range: fafnir's ``panel_filings`` contract."""
        traded = self._traded(start, end)
        t = self.table("filings")
        mask = pc.and_(
            pc.is_in(t["security_id"], value_set=traded),
            pc.less_equal(t["filing_date"], pa.scalar(end, pa.date32())),
        )
        args = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        return Read(t.filter(mask), self._lineage("filings", args))

    def rates(self, start: date, end: date) -> Read:
        t = self.table("rates")
        mask = pc.and_(
            pc.greater_equal(t["date"], pa.scalar(start, pa.date32())),
            pc.less_equal(t["date"], pa.scalar(end, pa.date32())),
        )
        args = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        return Read(t.filter(mask), self._lineage("rates", args))


# ---------------------------------------------------------------------------
# Carrying the price read from one chunk to the next
# ---------------------------------------------------------------------------
#: The price columns the exposure engine reads (:func:`fu.frames.build_price_frame`),
#: with ``prev_trade_date``, which :class:`CarriedPrices` needs to answer exactly.
CARRIED_PRICE_COLUMNS: tuple[str, ...] = (
    "security_id",
    "trade_date",
    "close_raw",
    "total_return",
    "prev_trade_date",
    "sessions_spanned",
    "volume",
    "shares_outstanding",
    "market_cap",
    "currency",
)

#: The columns a security's first bar in a read takes from the bar before the read.
_FROM_THE_BAR_BEFORE = ("total_return", "prev_trade_date", "sessions_spanned")

_EPOCH = date(1970, 1, 1)


def _day_number(day: date) -> int:
    return (day - _EPOCH).days


def _day_numbers(column: pa.ChunkedArray | pa.Array) -> np.ndarray:
    """date32 values as days since 1970, with -1 for a null (no date is that early)."""
    filled = pc.fill_null(column.cast(pa.int32()), -1)
    return np.asarray(filled.to_numpy(zero_copy_only=False), dtype=np.int64)


class CarriedPrices:
    """A source whose price read carries what it has read to the next chunk.

    The engine reads a chunk's month with ``LOOKBACK_DAYS`` before it, so consecutive
    monthly chunks ask for ranges that overlap in all but one month. Reading each in
    full reads every bar about sixteen times. This reads only the dates the last
    request did not reach and serves the rest from the bars it holds, dropping those
    before the earliest date a later chunk can ask for.

    The answer is the inner source's own answer to the same request, row for row.
    One thing in fafnir's read depends on where a range starts:

    - **A security's first bar in the range** takes its return, its previous trade date
      and the sessions spanned from the security's last bar before the range, if that
      bar is at most ``prior_days`` before the start; otherwise all three are null.
    - **Every later bar** takes them from the bar before it, however long the gap.

    A held bar was read with some start ``S``, and a request starts at ``R``. A bar
    with a previous trade date ``p`` was read with the true previous bar, so its answer
    for ``R`` is known: unchanged, except that the first bar at or after ``R`` has all
    three nulled when ``p`` is more than ``prior_days`` before ``R``. A bar with none
    has no earlier bar within ``prior_days`` of ``S``. For ``R`` that settles it only if
    the bar is the security's first at or after ``R`` and ``S <= R``. Otherwise the
    securities concerned are read again from ``R`` (a listing's first month, a relisting
    after a long gap), and the bars of that read are held as read from ``R``.

    Every other column is a function of the bar's own date: the market cap of
    ``mart.fn_daily_market_cap`` is the count in force that day, whichever range is
    asked. A source with ``prior_days`` None (:class:`FixtureSource`) has no row that
    depends on the range, and is only sliced. Other reads pass through unchanged.

    The rows come back in security and date order, with :data:`CARRIED_PRICE_COLUMNS`
    only, which is what the engine reads; the inner read's row order is by year, then
    security and date, and nothing reads the order. The held rows are kept in that
    order, so an answer shares their buffers instead of being a copy beside them; the
    first answer is the held copy too, and the inner read's other columns are freed
    with it (fu#45). The lineage is that of the reads
    this request made, each block as duk returned it: the new dates' read as
    ``lineage`` and a read again in ``more_lineage``. The held rows' reads were
    recorded by the chunks that made them, so a run's manifest still lists every read
    the run made. A request that needs no new read names the last read held.
    """

    def __init__(self, inner: Source) -> None:
        self.inner = inner
        self.prior_days: int | None = getattr(inner, "prior_days", None)
        self._table: pa.Table | None = None
        self._read_from = np.zeros(0, np.int64)  # per held row: the start it was read with
        self._lo = date.min
        self._hi = date.min
        self._last_block: dict[str, Any] = {}  # the last whole read's lineage block
        self._made: list[dict[str, Any]] = []  # blocks of the reads this request made
        #: Each inner price read made: (start, end, security_ids or None). For tests and
        #: for the timing scripts.
        self.reads: list[tuple[date, date, tuple[int, ...] | None]] = []

    # -- the other reads --------------------------------------------------------
    def statements(
        self,
        items: tuple[str, ...],
        start: date,
        end: date,
        security_ids: Sequence[int] | None = None,
    ) -> Read:
        if security_ids is None:
            return self.inner.statements(items, start, end)
        return self.inner.statements(items, start, end, security_ids)

    def universe(self, start: date, end: date) -> Read:
        return self.inner.universe(start, end)

    def classification(self) -> Read:
        return self.inner.classification()

    def filings(self, start: date, end: date) -> Read:
        return self.inner.filings(start, end)

    def rates(self, start: date, end: date) -> Read:
        return self.inner.rates(start, end)

    # -- prices -----------------------------------------------------------------
    def _inner_prices(
        self, start: date, end: date, security_ids: Sequence[int] | None = None
    ) -> Read:
        self.reads.append((start, end, None if security_ids is None else tuple(security_ids)))
        if security_ids is None:
            return self.inner.prices(start, end)
        return self.inner.prices(start, end, security_ids)

    def prices(self, start: date, end: date, security_ids: Sequence[int] | None = None) -> Read:
        if security_ids is not None or end < start:
            return self.inner.prices(start, end, security_ids)
        reachable = self._table is not None and self._lo <= start <= self._hi + timedelta(days=1)
        if not reachable:
            read = self._inner_prices(start, end)
            held = read.table.select(list(CARRIED_PRICE_COLUMNS))
            lineage, more = read.lineage, read.more_lineage
            del read  # the columns nothing reads are freed as the held copy is made
            starts = np.full(held.num_rows, _day_number(start), np.int64)
            self._table, self._read_from = _in_security_order(held, starts)
            self._lo, self._hi = start, end
            self._last_block = lineage
            return Read(self._table, lineage, more_lineage=list(more))
        self._made = []
        tail: pa.Table | None = None
        if end > self._hi:
            read = self._inner_prices(self._hi + timedelta(days=1), end)
            tail = read.table.select(list(CARRIED_PRICE_COLUMNS))
            self._last_block = read.lineage
            self._made.append(read.lineage)
            del read
        self._hold(tail, start, end)
        table, read_from = self._table_and_starts(end)
        if self.prior_days is not None:
            table = self._as_read_from(table, read_from, start, end)
        # The held rows are in security and date order, so the answer shares their
        # buffers: a copy of a year's bars beside the held ones was most of what a
        # month after the first added to the run (fu#45).
        made = self._made or [self._last_block]
        return Read(table, made[0], more_lineage=made[1:])

    def _hold(self, tail: pa.Table | None, start: date, end: date) -> None:
        """Add ``tail``, the bars after the held ones up to ``end``, and drop the held
        bars before ``start``, in one copy that keeps security and date order."""
        assert self._table is not None
        keep: np.ndarray | None = None
        if start > self._lo:
            keep = _day_numbers(self._table["trade_date"]) >= _day_number(start)
            if keep.all():
                keep = None
        self._lo = max(self._lo, start)
        if tail is None and keep is None:
            return
        table, starts = self._table, self._read_from
        if tail is not None:  # every bar of it is after the held ones, so on or after start
            table = pa.concat_tables([table, tail])
            hi_start = _day_number(self._hi + timedelta(days=1))
            starts = np.concatenate([starts, np.full(tail.num_rows, hi_start, np.int64)])
            if keep is not None:
                keep = np.concatenate([keep, np.ones(tail.num_rows, bool)])
            self._hi = max(self._hi, end)
        self._table, self._read_from = _in_security_order(table, starts, keep)

    def _table_and_starts(self, end: date) -> tuple[pa.Table, np.ndarray]:
        assert self._table is not None
        if end >= self._hi:
            return self._table, self._read_from
        keep = _day_numbers(self._table["trade_date"]) <= _day_number(end)
        return self._table.filter(pa.array(keep)), self._read_from[keep]

    def _as_read_from(
        self, table: pa.Table, read_from: np.ndarray, start: date, end: date
    ) -> pa.Table:
        """The held rows as a read starting at ``start`` returns them (the class's rule)."""
        assert self.prior_days is not None
        sid = np.asarray(table["security_id"].to_numpy(zero_copy_only=False), np.int64)
        day = _day_numbers(table["trade_date"])
        prev = _day_numbers(table["prev_trade_date"])
        order = np.lexsort((day, sid))
        first = np.zeros(len(sid), bool)
        if len(sid):
            s = sid[order]
            first[order] = np.concatenate([[True], s[1:] != s[:-1]])
        r = _day_number(start)
        no_prev = prev < 0
        unknown = (no_prev & ~first) | (no_prev & first & (read_from > r))
        too_old = first & ~no_prev & (prev < r - self.prior_days)
        if too_old.any():
            mask = pa.array(too_old)
            for name in _FROM_THE_BAR_BEFORE:
                i = table.schema.get_field_index(name)
                column = table[name]
                table = table.set_column(
                    i, name, pc.if_else(mask, pa.nulls(len(mask), column.type), column)
                )
        if unknown.any():
            ids = sorted({int(i) for i in sid[unknown]})
            again = self._inner_prices(start, end, ids)
            fresh = again.table.select(list(CARRIED_PRICE_COLUMNS))
            table = self._replace(table, ids, fresh)
            self._replace_held(ids, start, end, fresh)
            self._made.append(again.lineage)
        return table

    @staticmethod
    def _replace(table: pa.Table, ids: list[int], fresh: pa.Table) -> pa.Table:
        others = pc.invert(pc.is_in(table["security_id"], value_set=pa.array(ids, pa.int64())))
        replaced = pa.concat_tables([table.filter(others), fresh])
        return _in_security_order(replaced, np.zeros(replaced.num_rows, np.int64))[0]

    def _replace_held(self, ids: list[int], start: date, end: date, fresh: pa.Table) -> None:
        """Hold the securities read again as read from ``start``: their held rows in
        ``[start, end]`` are the fresh read's (the same bars)."""
        assert self._table is not None
        day = _day_numbers(self._table["trade_date"])
        sid = np.asarray(self._table["security_id"].to_numpy(zero_copy_only=False), np.int64)
        drop = np.isin(sid, ids) & (day >= _day_number(start)) & (day <= _day_number(end))
        table = pa.concat_tables([self._table, fresh])
        starts = np.concatenate(
            [self._read_from, np.full(fresh.num_rows, _day_number(start), np.int64)]
        )
        keep = np.concatenate([~drop, np.ones(fresh.num_rows, bool)])
        self._table, self._read_from = _in_security_order(table, starts, keep)


def _in_security_order(
    table: pa.Table, starts: np.ndarray, keep: np.ndarray | None = None
) -> tuple[pa.Table, np.ndarray]:
    """``table``'s rows (those ``keep`` marks) in security and date order, and their
    ``starts``: one copy of the rows. A security has one bar a date in every table
    this is given, so the order is the one ``pc.sort_indices`` gives too."""
    sid = np.asarray(table["security_id"].to_numpy(zero_copy_only=False), np.int64)
    order = np.lexsort((_day_numbers(table["trade_date"]), sid))
    del sid
    if keep is not None:
        order = order[keep[order]]
    return table.take(pa.array(order)), starts[order]


# ---------------------------------------------------------------------------
# Reading the slow-moving reads ahead and slicing them per chunk
# ---------------------------------------------------------------------------
#: How far past a request's end :class:`ReadAhead` reads, so that the chunks after it
#: are served from one read: a year of monthly chunks.
READ_AHEAD_DAYS = 366

#: The string columns of a held statements read kept dictionary-encoded: each takes a
#: handful of values, and the held table lives for a year of chunks. The answers
#: sliced from it keep them encoded too (:meth:`ReadAhead.statements`).
_STATEMENT_CODES = (
    "statement",
    "item",
    "item_class",
    "period_type",
    "knowledge_source",
    "reported_currency",
)


def _narrowest_codes(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """A dictionary column with the narrowest index type its dictionary fits."""
    size = max((len(c.dictionary) for c in column.chunks), default=0)
    for index, values in ((pa.int8(), 2**7), (pa.int16(), 2**15)):
        if size <= values:
            return column.cast(pa.dictionary(index, pa.string()))
    return column.cast(pa.dictionary(pa.int32(), pa.string()))


def _encode_statements(table: pa.Table) -> pa.Table:
    """``table`` with the :data:`_STATEMENT_CODES` columns dictionary-encoded, each
    with the narrowest index its values allow (a byte for each of them in practice:
    a row of the held read is 38 bytes instead of 56 with 32-bit indices, and about
    100 with the text decoded)."""
    for name in _STATEMENT_CODES:
        i = table.schema.get_field_index(name)
        column = table[name]
        if pa.types.is_dictionary(column.type):  # widened first, so a merge cannot overflow
            column = column.cast(pa.string())
        table = table.set_column(i, name, _narrowest_codes(pc.dictionary_encode(column)))
    return table


@dataclass
class _Held:
    """One inner read that later requests are sliced from."""

    key: tuple[Any, ...]
    start: date
    end: date
    table: pa.Table
    lineage: dict[str, Any]
    splits: pa.Table | None = None
    #: The securities read (statements only); None: every security.
    ids: frozenset[int] | None = None
    #: The blocks of the reads that added securities to it, after the first.
    more_lineage: list[dict[str, Any]] = field(default_factory=list)


class ReadAhead:
    """A source whose statements, universe and filings reads serve the chunks after them.

    The engine reads each month with ``LOOKBACK_DAYS`` before it, and each of these
    reads used to be made again in full every month. Unlike ``panel_prices``
    (:class:`CarriedPrices`), none of the three derives a value from where its range
    starts or ends: each row is returned or not by a plain filter on its own columns,
    and is the same row whichever range returns it. So a read of ``[R, H]`` with ``H``
    up to :data:`READ_AHEAD_DAYS` past the request's end (never past ``until``, the
    run's last day) answers every later request ``[R', E']`` with ``R <= R'`` and
    ``E' <= H`` by filtering it, and the read is made about once a year instead of
    once a month.

    What each answer is, against the inner source's own answer to the same request:

    - **statements**: the same rows in the same order. fafnir returns a version when
      ``known_from <= end`` and ``known_to`` is null or after ``start`` (its knowledge
      interval is half-open and overlaps the range); the held rows are filtered by the
      same test. ``extras["splits"]`` are the held read's splits of the securities the
      answer has, which are fafnir's splits for them: that read is by security only.
      The columns are those of :data:`CONTRACT`; fafnir's others are not kept, and the
      text columns (:data:`_STATEMENT_CODES`) come dictionary-encoded, as they are held:
      decoded, the same values (a decoded copy of a year's versions was the largest
      thing in a chunk after the first; fu#45). A
      request naming ``security_ids`` is read for those securities alone (fafnir's
      filter on securities is a plain one), and a later request naming others adds
      them to the held read with a read of their own over the held range, merged in
      security order: fafnir orders the read by ``security_id`` first, and each
      security's rows come whole from one read. The engine asks for its chunk's
      securities, so what is held is theirs, not the warehouse's. On 2026-12-18 the
      read of every security was 8.78 million versions of 17,148 securities, about
      twice what the frame's 6,107 have, and it passed the 2 GB cap on its own
      (fu#45). A request naming none, after one that named some, reads every
      security again.
    - **filings**: fafnir returns every filing dated on or before ``end`` of the
      securities with a bar in the range. The held rows are filtered by date. The
      securities are those with a bar anywhere in ``[R, H]``, so the answer can also
      hold filings of securities with no bar in ``[R', E']``.
    - **universe**: one row per security with a bar in the range, none of whose
      columns depends on the range. The held rows are returned unfiltered, so they can
      also hold securities with no bar in ``[R', E']``.

    The extra securities never reach a value: the engine reads both tables only through
    the chunk's own securities (:func:`fu.universe.align_universe`,
    :func:`fu.universe.filer_status_panel`), which are those with a price row in the
    range. ``panel_prices`` and the universe and filings reads all take their bars from
    ``core.daily_price``, so each of those securities has its rows in both answers.

    ``classification`` takes no range, and is read once.

    Nothing in a held read is used before the date it was known: a version known after
    a chunk's end is filtered out of that chunk exactly as fafnir leaves it out of a
    read ending there, and the leakage test reads ahead across its cut. The lineage of
    an answer served from a held read is that read's block, as duk returned it; a
    run's manifest therefore still records every read the run made, with the range it
    was made over. Prices and rates pass through unchanged.
    """

    def __init__(self, inner: Source, until: date | None = None, ahead_days: int = READ_AHEAD_DAYS):
        self.inner = inner
        self.until = until
        self.ahead_days = ahead_days
        self.prior_days: int | None = getattr(inner, "prior_days", None)
        self._held: dict[str, _Held] = {}
        self._classification: Read | None = None
        #: Each inner read made: (read, start, end). For tests and the timing scripts.
        self.reads: list[tuple[str, date | None, date | None]] = []

    # -- pass-through ------------------------------------------------------------
    def prices(self, start: date, end: date, security_ids: Sequence[int] | None = None) -> Read:
        if security_ids is None:
            return self.inner.prices(start, end)
        return self.inner.prices(start, end, security_ids)

    def rates(self, start: date, end: date) -> Read:
        return self.inner.rates(start, end)

    def classification(self) -> Read:
        if self._classification is None:
            self.reads.append(("classification", None, None))
            self._classification = self.inner.classification()
        return self._classification

    # -- the reads held --------------------------------------------------------------
    def _horizon(self, end: date) -> date:
        """The end a read for a request ending at ``end`` is made to."""
        ahead = end + timedelta(days=self.ahead_days)
        if self.until is not None:
            ahead = min(ahead, self.until)
        return max(ahead, end)

    def _covering(self, name: str, key: tuple[Any, ...], start: date, end: date) -> _Held | None:
        held = self._held.get(name)
        if held is None or held.key != key or start < held.start or end > held.end:
            return None
        return held

    def statements(
        self,
        items: tuple[str, ...],
        start: date,
        end: date,
        security_ids: Sequence[int] | None = None,
    ) -> Read:
        key = tuple(sorted(set(items)))
        wanted = None if security_ids is None else frozenset(int(i) for i in security_ids)
        held = self._covering("statements", key, start, end)
        if held is not None and held.ids is not None and wanted is None:
            held = None  # every security asked for: what is held is a part of them
        if held is None:
            hi = self._horizon(end)
            held = self._read_statements(items, key, start, hi, wanted)
            self._held["statements"] = held
        elif wanted is not None and held.ids is not None and not wanted <= held.ids:
            self._add_statements(items, held, wanted - held.ids)
        t = held.table
        known = pc.less_equal(t["known_from"], pa.scalar(end, pa.date32()))
        open_after = pc.or_kleene(
            pc.is_null(t["known_to"]), pc.greater(t["known_to"], pa.scalar(start, pa.date32()))
        )
        mask = pc.and_kleene(known, open_after)
        if wanted is not None:
            value_set = pa.array(sorted(wanted), pa.int64())
            mask = pc.and_kleene(mask, pc.is_in(t["security_id"], value_set=value_set))
        table = t.filter(mask)
        assert held.splits is not None
        returned = pc.unique(table["security_id"])
        splits = held.splits.filter(pc.is_in(held.splits["security_id"], value_set=returned))
        return Read(table, held.lineage, {"splits": splits}, list(held.more_lineage))

    def _read_statements(
        self,
        items: tuple[str, ...],
        key: tuple[Any, ...],
        start: date,
        end: date,
        ids: frozenset[int] | None,
    ) -> _Held:
        """One inner statements read of ``ids`` (None: every security), held."""
        self.reads.append(("statements", start, end))
        if ids is None:
            read = self.inner.statements(items, start, end)
        else:
            read = self.inner.statements(items, start, end, sorted(ids))
        table = read.table.select(list(CONTRACT["statements"]))
        lineage, splits = read.lineage, read.extras["splits"]
        del read  # each plain text column is freed as soon as it is encoded
        return _Held(key, start, end, _encode_statements(table), lineage, splits, ids)

    def _add_statements(self, items: tuple[str, ...], held: _Held, ids: frozenset[int]) -> None:
        """Read ``ids`` over the held range and merge them in, in security order.

        Each security's rows come whole from one read, in fafnir's order, so a stable
        sort on ``security_id`` alone gives the order one read of them all returns."""
        assert held.ids is not None and held.splits is not None
        more = self._read_statements(items, held.key, held.start, held.end, ids)
        assert more.splits is not None
        table = _encode_statements(pa.concat_tables([held.table, more.table]))
        order = pc.sort_indices(table, sort_keys=[("security_id", "ascending")])
        splits = pa.concat_tables([held.splits, more.splits])
        split_order = pc.sort_indices(
            splits, sort_keys=[("security_id", "ascending"), ("ex_date", "ascending")]
        )
        held.table = table.take(order)
        held.splits = splits.take(split_order)
        held.ids = held.ids | ids
        held.more_lineage.append(more.lineage)

    def universe(self, start: date, end: date) -> Read:
        held = self._covering("universe", (), start, end)
        if held is None:
            hi = self._horizon(end)
            self.reads.append(("universe", start, hi))
            read = self.inner.universe(start, hi)
            held = _Held((), start, hi, read.table, read.lineage)
            self._held["universe"] = held
        return Read(held.table, held.lineage)

    def filings(self, start: date, end: date) -> Read:
        held = self._covering("filings", (), start, end)
        if held is None:
            hi = self._horizon(end)
            self.reads.append(("filings", start, hi))
            read = self.inner.filings(start, hi)
            held = _Held((), start, hi, read.table, read.lineage)
            self._held["filings"] = held
        t = held.table
        return Read(
            t.filter(pc.less_equal(t["filing_date"], pa.scalar(end, pa.date32()))), held.lineage
        )


def chunk_source(source: Source, until: date) -> CarriedPrices:
    """The source the chunked engine reads through, for chunks ending by ``until``:
    prices carried from chunk to chunk, the other reads read ahead and sliced."""
    return CarriedPrices(ReadAhead(source, until=until))
