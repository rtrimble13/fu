"""Factor-model diagnostics: exposures, returns, research factors and risk (ADR 0008).

Not built yet: milestone M8. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from fu._planned import planned


def exposure_diagnostics() -> None:
    """Planned: exposure diagnostics (coverage, imputation, moments, turnover) (M8)."""
    planned("M8", "Exposure diagnostics (coverage, imputation, moments, turnover)")


def return_diagnostics() -> None:
    """Planned: return diagnostics (R-squared, t-statistics, constraint checks) (M8)."""
    planned("M8", "Return diagnostics (R-squared, t-statistics, constraint checks)")


def bias_statistics() -> None:
    """Planned: bias statistics for the risk forecasts (M8)."""
    planned("M8", "Bias statistics for the risk forecasts")
