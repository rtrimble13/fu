"""Generic regression diagnostics (ADR 0008).

This module imports nothing else from fu, so it can be extracted into its own package
when a second consumer exists. A test holds it to that.

Not built yet: milestone M8. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from typing import NoReturn


def _planned(what: str) -> NoReturn:
    raise NotImplementedError(
        f"{what} is not built yet: it is delivered in milestone M8 (see ROADMAP.md)."
    )


def variance_inflation_factors() -> None:
    """Planned: variance inflation factors (M8)."""
    _planned("Variance inflation factors")


def condition_number() -> None:
    """Planned: the condition number of X'WX (M8)."""
    _planned("The condition number of X'WX")


def heteroskedasticity_test() -> None:
    """Planned: a heteroskedasticity test on regression residuals (M8)."""
    _planned("A heteroskedasticity test on regression residuals")


def influence_measures() -> None:
    """Planned: leverage and Cook's distance (M8)."""
    _planned("Leverage and Cook's distance")
