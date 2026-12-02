"""The analysis library every skill and consumer calls (ADR 0008).

Attribution, risk decomposition and candidate-factor evaluation are implemented once,
here, so a skill, a report and a manual analysis give the same numbers.

Not built yet: milestone M8. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from fu._planned import planned


def performance_attribution() -> None:
    """Planned: performance attribution into factor and specific contributions (M8)."""
    planned("M8", "Performance attribution into factor and specific contributions")


def risk_decomposition() -> None:
    """Planned: decomposition of total and active risk into factor and specific parts (M8)."""
    planned("M8", "Decomposition of total and active risk into factor and specific parts")


def evaluate_candidate_factor() -> None:
    """Planned: the candidate-factor research path (IC, decay, net return, VIF) (M8)."""
    planned(
        "M8",
        "The candidate-factor research path (IC, decay, net return, VIF)",
    )
