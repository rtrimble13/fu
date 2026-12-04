"""The simple risk model: EWMA factor covariance and EWMA specific risk (ADR 0007).

Both estimators are recursive, so the state a run carries forward is small: per factor
pair a decayed sum of products and a decayed count, and per security a decayed sum of
squared specific returns and a decayed count. Every session decays every sum by
``lambda = 0.5 ** (1 / half_life)``; an observation adds to it. A forecast is a sum
divided by its count, so a missing day neither adds a zero nor stops the clock.

Returns are taken to have mean zero (the sums are of raw products, not of deviations
from a mean): at a daily horizon the mean is far smaller than its estimation error.

Factor covariance
-----------------
Complete-case: every session decays the sums, and a session on which every factor of
the model has a return adds its outer product. A session on which a factor is absent (a
style before its history exists, an industry with no ESTU member) adds nothing, and the
caller reports it. Every pair therefore shares one weight, so the matrix is a weighted
sum of outer products and positive semi-definite by construction; the check that it is
guards only against a coding error. A matrix is produced once ``factor_cov_min_sessions``
complete sessions have been added; before that the date has no covariance, which is
reported, never filled.

Specific risk
-------------
A security with at least ``specific_min_obs`` specific returns gets its own EWMA
volatility. One with fewer gets the structural fallback: a cross-sectional weighted
regression (weights the square root of cap) of log EWMA volatility on the style
exposures and industry dummies, fitted on the day's ESTU securities with full history,
evaluated at the security's exposures and scaled by Duan's smearing factor (the mean of
the exponentiated residuals) so the prediction is of the volatility, not of its log.
The row is flagged as structural. A security the fallback cannot score (no exposures,
or too few names to fit) has no forecast that day.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from fu.errors import OutputInvariantError

FloatArray = np.ndarray

#: The most negative eigenvalue, relative to the largest, that is taken as rounding.
PSD_TOLERANCE = 1e-10


def decay(half_life: float) -> float:
    """The one-session decay factor of an EWMA with ``half_life`` sessions."""
    return float(0.5 ** (1.0 / half_life))


@dataclass
class FactorRiskState:
    """Decayed sums over the model's factor list, as of one session's close."""

    codes: tuple[str, ...]
    sums: FloatArray  # (k, k) decayed sum of f f' over complete sessions
    weight: float  # decayed count of complete sessions
    count: int  # complete sessions added

    @classmethod
    def empty(cls, codes: tuple[str, ...]) -> FactorRiskState:
        k = len(codes)
        return cls(codes, np.zeros((k, k)), 0.0, 0)

    def update(self, factor_return: FloatArray, lam: float) -> bool:
        """Decay one session; add the session if every factor has a return. Whether it did."""
        self.sums = lam * self.sums
        self.weight = lam * self.weight
        if not np.all(np.isfinite(factor_return)):
            return False
        self.sums = self.sums + np.outer(factor_return, factor_return)
        self.weight += 1.0
        self.count += 1
        return True

    def covariance(self, min_sessions: int) -> FloatArray | None:
        """The daily covariance, or None until ``min_sessions`` complete sessions."""
        if self.count < min_sessions or self.weight <= 0:
            return None
        cov = self.sums / self.weight
        cov = (cov + cov.T) / 2.0
        eig = np.linalg.eigvalsh(cov)
        if eig[0] < -PSD_TOLERANCE * max(float(eig[-1]), 1e-300):
            raise OutputInvariantError(
                "the factor covariance is not positive semi-definite "
                f"(smallest eigenvalue {eig[0]:.3e}, largest {eig[-1]:.3e})"
            )
        return np.asarray(cov)


def pack_upper(matrix: FloatArray) -> list[float]:
    """The upper triangle, row by row (fafnir's ``packed_upper``)."""
    k = matrix.shape[0]
    return [float(matrix[i, j]) for i in range(k) for j in range(i, k)]


def unpack_upper(values: list[float] | FloatArray, k: int) -> FloatArray:
    """The symmetric matrix of a packed upper triangle."""
    out = np.zeros((k, k))
    it = iter(values)
    for i in range(k):
        for j in range(i, k):
            out[i, j] = out[j, i] = next(it)
    return out


@dataclass
class SpecificRiskState:
    """Per security decayed sums of squared specific returns, ids ascending."""

    ids: np.ndarray  # int64
    sums: FloatArray
    weights: FloatArray
    counts: np.ndarray  # int64

    @classmethod
    def empty(cls) -> SpecificRiskState:
        return cls(np.zeros(0, np.int64), np.zeros(0), np.zeros(0), np.zeros(0, np.int64))

    def update(self, ids: np.ndarray, specific: FloatArray, lam: float) -> None:
        """Decay every security one session, then add the observed specific returns."""
        seen = np.isfinite(specific)
        new = np.setdiff1d(ids[seen], self.ids)
        if new.size:
            all_ids = np.union1d(self.ids, new)
            pos = np.searchsorted(all_ids, self.ids)
            sums, weights = np.zeros(len(all_ids)), np.zeros(len(all_ids))
            counts = np.zeros(len(all_ids), np.int64)
            sums[pos], weights[pos], counts[pos] = self.sums, self.weights, self.counts
            self.ids, self.sums, self.weights, self.counts = all_ids, sums, weights, counts
        self.sums *= lam
        self.weights *= lam
        pos = np.searchsorted(self.ids, ids[seen])
        self.sums[pos] += specific[seen] ** 2
        self.weights[pos] += 1.0
        self.counts[pos] += 1

    def lookup(self, ids: np.ndarray) -> tuple[FloatArray, np.ndarray]:
        """EWMA variance and observation count for ``ids`` (NaN and 0 where unseen)."""
        var = np.full(len(ids), np.nan)
        count = np.zeros(len(ids), np.int64)
        if self.ids.size == 0:
            return var, count
        pos = np.searchsorted(self.ids, ids)
        hit = (pos < len(self.ids)) & (self.ids[np.minimum(pos, len(self.ids) - 1)] == ids)
        p = pos[hit]
        with np.errstate(invalid="ignore", divide="ignore"):
            var[hit] = self.sums[p] / self.weights[p]
        count[hit] = self.counts[p]
        return var, count

    def weight(self, ids: np.ndarray) -> FloatArray:
        """The decayed weight of each of ``ids``' observations (0 where unseen)."""
        out = np.zeros(len(ids))
        if self.ids.size == 0:
            return out
        pos = np.searchsorted(self.ids, ids)
        hit = (pos < len(self.ids)) & (self.ids[np.minimum(pos, len(self.ids) - 1)] == ids)
        out[hit] = self.weights[pos[hit]]
        return out


def recent_weight(min_obs: int, lam: float) -> float:
    """The decayed weight of ``min_obs`` consecutive observations ending today.

    ``(1 - lam**min_obs) / (1 - lam)``: a security has its own history when its
    observations' decayed weight reaches this, so returns long ago do not count as a
    recent history (ADR 0007, amendment 2026-12-04, the owner's decision on the audit's
    minor finding 3).
    """
    return float((1.0 - lam**min_obs) / (1.0 - lam))


def specific_risk(
    state: SpecificRiskState,
    ids: np.ndarray,
    exposures: FloatArray,
    industry: np.ndarray,
    in_estu: np.ndarray,
    cap: FloatArray,
    min_obs: int,
    lam: float,
) -> tuple[FloatArray, np.ndarray]:
    """Daily specific volatility for ``ids`` and whether it is the structural fallback.

    A security's own EWMA is used when the decayed weight of its specific returns
    reaches that of ``min_obs`` consecutive sessions ending today
    (:func:`recent_weight`); otherwise the structural fallback scores it, flagged.
    """
    var, _ = state.lookup(ids)
    enough = state.weight(ids) >= recent_weight(min_obs, lam) * (1.0 - 1e-12)
    own = enough & np.isfinite(var) & (var > 0)
    vol = np.where(own, np.sqrt(np.where(own, var, 0.0)), np.nan)
    structural = np.zeros(len(ids), bool)
    need = ~own
    if not need.any():
        return vol, structural
    # The styles present today (an absent style is NaN for every security).
    styles = (
        np.any(np.isfinite(exposures[in_estu]), axis=0)
        if in_estu.any()
        else np.zeros(exposures.shape[1], bool)
    )
    x_ok = np.all(np.isfinite(exposures[:, styles]), axis=1) & (industry >= 0)
    fit = own & in_estu & x_ok & np.isfinite(cap) & (cap > 0)
    inds = np.unique(industry[fit])
    p = int(styles.sum()) + len(inds)
    if fit.sum() <= p + 1:
        return vol, structural
    col = {int(i): j for j, i in enumerate(inds)}

    def design(rows: np.ndarray) -> FloatArray:
        d = np.zeros((int(rows.sum()), p))
        d[:, : int(styles.sum())] = exposures[np.ix_(rows, styles)]
        for r, i in enumerate(industry[rows]):
            j = col.get(int(i))
            if j is not None:
                d[r, int(styles.sum()) + j] = 1.0
        return d

    x = design(fit)
    y = np.log(vol[fit])
    w = np.sqrt(np.sqrt(cap[fit]))
    coef, *_ = np.linalg.lstsq(x * w[:, None], y * w, rcond=None)
    smear = float(np.mean(np.exp(y - x @ coef)))
    score = need & x_ok & np.isin(industry, inds)
    if score.any():
        vol[score] = np.exp(design(score) @ coef) * smear
        structural[score] = True
    return vol, structural
