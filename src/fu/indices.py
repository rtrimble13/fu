"""Factor-mimicking index levels, chained from factor returns (ADR 0002).

Each factor's pure-factor index compounds its daily return,
``I_k(t) = I_k(t-1) * (1 + f_k(t))``, from ``index_base_level`` on the model's first
date. On a day a factor is absent (no return was estimated), its level is carried and
its ``index_return`` is null: the row says the day had no return, rather than showing
a return of zero.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

#: The one index construction built in v1 (ADR 0002).
METHOD = "pure_factor"


@dataclass
class IndexState:
    """Each factor's level after the last session chained."""

    codes: tuple[str, ...]
    levels: np.ndarray  # float64, aligned with codes

    @classmethod
    def base(cls, codes: tuple[str, ...], level: float) -> IndexState:
        return cls(codes, np.full(len(codes), float(level)))

    def chain(self, factor_return: np.ndarray) -> np.ndarray:
        """Advance one session; return the session's index returns (NaN where absent)."""
        seen = np.isfinite(factor_return)
        self.levels = np.where(
            seen, self.levels * (1.0 + np.where(seen, factor_return, 0.0)), self.levels
        )
        return np.where(seen, factor_return, np.nan)
