"""Raw descriptors: the model-independent variables behind each factor (ADR 0005).

A descriptor uses a fundamental value only from its knowledge date, never from its
period end.

Not built yet: milestone M4. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from fu._planned import planned


def compute_descriptors(date_from: str, date_to: str) -> None:
    """Planned: the descriptor framework and the v1 descriptors (M4)."""
    planned("M4", "The descriptor framework and the v1 descriptors")
