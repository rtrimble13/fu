"""The coverage universe and the estimation universe (ESTU), point in time (ADR 0003).

Not built yet: milestone M4. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from fu._planned import planned


def coverage_universe(as_of: str) -> None:
    """Planned: the coverage universe (M4)."""
    planned("M4", "The coverage universe")


def estimation_universe(as_of: str) -> None:
    """Planned: the estimation universe (ESTU) rule with its monthly review (M4)."""
    planned("M4", "The estimation universe (ESTU) rule with its monthly review")


def impute_delisting_returns() -> None:
    """Planned: delisting-return imputation from the recorded delisting reason (M4)."""
    planned("M4", "Delisting-return imputation from the recorded delisting reason")
