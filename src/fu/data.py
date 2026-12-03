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
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from fu.errors import InputError

#: The oldest fafnir release whose duk has every read fu makes. The bulk panel reads
#: arrived in 3.18.0 (migration 0053); ``panel_filings`` (fu ADR 0003, amendment
#: 2026-12-03 M4b) is planned for the fafnir minor after M6's 3.19.0. Confirm this
#: number when that release ships.
MIN_FAFNIR = (3, 20, 0)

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
    """One read's answer: an Arrow table, its lineage block, and supporting tables."""

    table: pa.Table
    lineage: dict[str, Any]
    extras: dict[str, pa.Table] = field(default_factory=dict)


class Source(Protocol):
    """What the exposure engine reads, and nothing else."""

    def prices(self, start: date, end: date) -> Read: ...

    def statements(self, items: tuple[str, ...], start: date, end: date) -> Read: ...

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

    @staticmethod
    def _read(name: str, panel: Any) -> Read:  # pragma: no cover - needs a warehouse
        extras = dict(getattr(panel, "extras", {}) or {})
        return Read(check_contract(name, panel.table), dict(panel.lineage), extras)

    def prices(self, start: date, end: date) -> Read:  # pragma: no cover
        panel = self._panels.panel_prices(dsn=self._dsn, start_date=start, end_date=end)
        return self._read("prices", panel)

    def statements(
        self, items: tuple[str, ...], start: date, end: date
    ) -> Read:  # pragma: no cover
        panel = self._panels.panel_statements(
            dsn=self._dsn, items=list(items), start_date=start, end_date=end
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
    """

    def __init__(self, directory: str | Path, cache: bool = True) -> None:
        self.directory = Path(directory)
        self.cache = cache
        self._tables: dict[str, pa.Table] = {}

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

    def prices(self, start: date, end: date) -> Read:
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
        args = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        return Read(t.filter(mask), self._lineage("prices", args))

    def statements(self, items: tuple[str, ...], start: date, end: date) -> Read:
        t = self.table("statements")
        known = pc.less_equal(t["known_from"], pa.scalar(end, pa.date32()))
        # Kleene logic: an open interval (null known_to) is still in force.
        open_after = pc.or_kleene(
            pc.is_null(t["known_to"]),
            pc.greater(t["known_to"], pa.scalar(start, pa.date32())),
        )
        wanted = pc.is_in(t["item"], value_set=pa.array(sorted(set(items))))
        table = t.filter(pc.and_kleene(pc.and_kleene(known, open_after), wanted))
        args = {
            "items": sorted(set(items)),
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        return Read(table, self._lineage("statements", args), {"splits": self.table("splits")})

    def universe(self, start: date, end: date) -> Read:
        prices = self.prices(start, end).table
        traded = pc.unique(prices["security_id"])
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
        traded = pc.unique(self.prices(start, end).table["security_id"])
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
