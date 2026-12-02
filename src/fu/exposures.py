"""From descriptors to exposures: winsorize, standardize, combine, orthogonalize, impute (ADR 0005).

Not built yet: milestone M4. Every function here raises ``NotImplementedError``.
"""

from __future__ import annotations

from fu._planned import planned


def winsorize() -> None:
    """Planned: robust winsorization at the median plus or minus k MADs (M4)."""
    planned("M4", "Robust winsorization at the median plus or minus k MADs")


def standardize() -> None:
    """Planned: standardization on the ESTU (cap-weighted mean 0, sd 1) (M4)."""
    planned(
        "M4",
        "Standardization on the ESTU (cap-weighted mean 0, sd 1)",
    )


def orthogonalize() -> None:
    """Planned: orthogonalization of one style against others (M4)."""
    planned("M4", "Orthogonalization of one style against others")


def impute_missing() -> None:
    """Planned: imputation of missing exposures by regression on size and industry (M4)."""
    planned(
        "M4",
        "Imputation of missing exposures by regression on size and industry",
    )


def build_exposures(as_of: str) -> None:
    """Planned: the exposure pipeline (M4)."""
    planned("M4", "The exposure pipeline")
