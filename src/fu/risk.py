"""The simple risk model: EWMA factor covariance and EWMA specific risk (ADR 0007).

Not built yet: milestone M5. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from fu._planned import planned


def factor_covariance(as_of: str) -> None:
    """Planned: the EWMA factor covariance matrix (M5)."""
    planned("M5", "The EWMA factor covariance matrix")


def specific_risk(as_of: str) -> None:
    """Planned: the EWMA specific risk forecast with its structural fallback (M5)."""
    planned("M5", "The EWMA specific risk forecast with its structural fallback")
