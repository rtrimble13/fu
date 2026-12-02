"""Reads from the fafnir warehouse, through duk's bulk point-in-time panel reads only (ADR 0006).

The one module that may import duk. No SQL and no database driver anywhere in fu. Every
read returns its lineage block, which the run manifest records.

Not built yet: milestone M4. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from fu._planned import planned


def read_price_panel(date_from: str, date_to: str) -> None:
    """Planned: the bulk price, total-return, volume and market-cap panel read (M4)."""
    planned("M4", "The bulk price, total-return, volume and market-cap panel read")


def read_statement_versions(line_items: list[str]) -> None:
    """Planned: the bulk read of statement versions with their knowledge dates (M4)."""
    planned("M4", "The bulk read of statement versions with their knowledge dates")


def read_universe(date_from: str, date_to: str) -> None:
    """Planned: the universe and lifecycle read (listings, delisting reasons) (M4)."""
    planned("M4", "The universe and lifecycle read (listings, delisting reasons)")


def read_classification(date_from: str, date_to: str) -> None:
    """Planned: the point-in-time classification read (M4)."""
    planned("M4", "The point-in-time classification read")


def read_risk_free(date_from: str, date_to: str) -> None:
    """Planned: the risk-free rate read (M4)."""
    planned("M4", "The risk-free rate read")
