"""Generic regression diagnostics (ADR 0008).

Arrays in, statistics out. This module imports nothing else from fu, so it can be
lifted out as its own package when a second consumer exists; a test holds it to that.

Weights
-------
Every function that takes ``weights`` treats them as weighted-least-squares weights:
the regression minimizes ``sum w_i e_i^2``. Each statistic is computed on the
transformed model ``sqrt(w) y = sqrt(w) X b + sqrt(w) e``, whose errors are
homoskedastic if the weights are right; that is the model WLS assumes, so it is the one
the diagnostics test. With ``weights=None`` every weight is one (OLS).

The tests chosen
----------------
- **Heteroskedasticity**: the Breusch-Pagan test in Koenker's studentized form: the
  statistic is ``n R^2`` of the regression of the squared (transformed) residuals on the
  regressors, chi-squared with as many degrees of freedom as regressors other than the
  constant. Koenker's form does not assume normal errors, which daily stock returns are
  not.
- **Autocorrelation** of a series (a factor's daily returns): the Ljung-Box ``Q`` at a
  stated number of lags, chi-squared with that many degrees of freedom.
- **Influence**: leverage, the diagonal of the hat matrix of the transformed model, and
  Cook's distance.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import stats

FloatArray = np.ndarray


def _weights(n: int, weights: FloatArray | None) -> FloatArray:
    if weights is None:
        return np.ones(n)
    w = np.asarray(weights, dtype=float)
    if w.shape != (n,) or not np.all(np.isfinite(w)) or np.any(w <= 0):
        raise ValueError("weights must be positive and finite, one per observation")
    return w


def _with_constant(x: FloatArray) -> FloatArray:
    x = np.asarray(x, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    return np.column_stack([np.ones(len(x)), x])


def _weighted_r2(y: FloatArray, x: FloatArray, w: FloatArray) -> float:
    """R-squared of the WLS regression of ``y`` on ``x`` (``x`` holds its constant)."""
    sw = np.sqrt(w)
    beta, *_ = np.linalg.lstsq(x * sw[:, None], y * sw, rcond=None)
    resid = y - x @ beta
    ybar = float(np.dot(w, y) / w.sum())
    tss = float(np.dot(w, (y - ybar) ** 2))
    if tss <= 0:
        return float("nan")
    return 1.0 - float(np.dot(w, resid**2)) / tss


def variance_inflation_factors(x: FloatArray, weights: FloatArray | None = None) -> FloatArray:
    """Each column's variance inflation factor, ``1 / (1 - R_j^2)``.

    ``R_j^2`` is from the (weighted) regression of column ``j`` on a constant and the
    other columns. ``x`` holds no constant column. A column the others explain exactly
    has an infinite factor; a constant column has none (NaN).
    """
    x = np.asarray(x, dtype=float)
    n, k = x.shape
    w = _weights(n, weights)
    out = np.full(k, np.nan)
    for j in range(k):
        others = _with_constant(np.delete(x, j, axis=1))
        r2 = _weighted_r2(x[:, j], others, w)
        if np.isnan(r2):
            continue
        out[j] = np.inf if r2 >= 1.0 - 1e-15 else 1.0 / (1.0 - r2)
    return out


def condition_number(x: FloatArray, weights: FloatArray | None = None) -> float:
    """The 2-norm condition number of ``X' W X``: largest over smallest eigenvalue."""
    x = np.asarray(x, dtype=float)
    w = _weights(len(x), weights)
    eig = np.linalg.eigvalsh(x.T @ (x * w[:, None]))
    if eig[0] <= 0:
        return float("inf")
    return float(eig[-1] / eig[0])


@dataclass(frozen=True)
class TestResult:
    """A test statistic, its degrees of freedom and its p-value."""

    statistic: float
    dof: int
    p_value: float


def breusch_pagan(
    resid: FloatArray, x: FloatArray, weights: FloatArray | None = None
) -> TestResult:
    """Koenker's studentized Breusch-Pagan test of the residuals' variance against ``x``.

    ``resid`` are the residuals of the (weighted) regression on ``x``; ``x`` holds the
    regressors without a constant (one is added). The statistic is ``n R^2`` of the
    regression of the squared transformed residuals ``w e^2`` on the transformed
    regressors and a constant, chi-squared with ``k`` degrees of freedom, ``k`` the
    columns of ``x`` that vary. A small p-value says the residual variance depends on
    the regressors beyond what the weights allow for.
    """
    e = np.asarray(resid, dtype=float)
    x = np.asarray(x, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    n = len(e)
    w = _weights(n, weights)
    u2 = w * e**2
    z = x * np.sqrt(w)[:, None]
    varying = np.ptp(z, axis=0) > 0
    z = z[:, varying]
    k = int(z.shape[1])
    if k == 0 or n <= k + 1:
        return TestResult(float("nan"), k, float("nan"))
    r2 = _weighted_r2(u2, _with_constant(z), np.ones(n))
    if np.isnan(r2):
        return TestResult(float("nan"), k, float("nan"))
    lm = float(n * r2)
    return TestResult(lm, k, float(stats.chi2.sf(lm, k)))


def ljung_box(series: FloatArray, lags: int) -> TestResult:
    """The Ljung-Box ``Q`` of a series at ``lags`` lags, missing values dropped.

    ``Q = n (n + 2) sum_{h=1}^{L} rho_h^2 / (n - h)``, with ``rho_h`` the sample
    autocorrelation about the mean; chi-squared with ``L`` degrees of freedom.
    """
    y = np.asarray(series, dtype=float)
    y = y[np.isfinite(y)]
    n = len(y)
    if lags < 1 or n <= lags + 1:
        return TestResult(float("nan"), lags, float("nan"))
    d = y - y.mean()
    denom = float(np.dot(d, d))
    if denom <= 0:
        return TestResult(float("nan"), lags, float("nan"))
    q = 0.0
    for h in range(1, lags + 1):
        rho = float(np.dot(d[h:], d[:-h])) / denom
        q += rho * rho / (n - h)
    q *= n * (n + 2)
    return TestResult(float(q), lags, float(stats.chi2.sf(q, lags)))


def autocorrelation(series: FloatArray, lag: int = 1) -> float:
    """The sample autocorrelation of a series at ``lag``, missing values dropped."""
    y = np.asarray(series, dtype=float)
    y = y[np.isfinite(y)]
    if len(y) <= lag + 1:
        return float("nan")
    d = y - y.mean()
    denom = float(np.dot(d, d))
    return float(np.dot(d[lag:], d[:-lag]) / denom) if denom > 0 else float("nan")


@dataclass(frozen=True)
class Influence:
    """Per observation: leverage and Cook's distance."""

    leverage: FloatArray
    cooks_distance: FloatArray


def influence(x: FloatArray, resid: FloatArray, weights: FloatArray | None = None) -> Influence:
    """Leverage and Cook's distance of a (weighted) regression.

    ``x`` is the full design, its constant included, of full column rank ``p``;
    ``resid`` the regression's residuals. On the transformed model the hat matrix is
    ``H = W^1/2 X (X'WX)^-1 X' W^1/2``; leverage is ``h_ii``, and Cook's distance is
    ``D_i = e~_i^2 h_ii / (p s^2 (1 - h_ii)^2)`` with ``e~ = sqrt(w) e`` and
    ``s^2 = sum e~^2 / (n - p)``. The usual flag is ``D_i > 4 / n``.
    """
    x = np.asarray(x, dtype=float)
    e = np.asarray(resid, dtype=float)
    n, p = x.shape
    w = _weights(n, weights)
    sw = np.sqrt(w)
    xt = x * sw[:, None]
    q, _ = np.linalg.qr(xt)
    lev = np.sum(q * q, axis=1)
    et = e * sw
    if n <= p:
        return Influence(lev, np.full(n, np.nan))
    s2 = float(np.dot(et, et)) / (n - p)
    with np.errstate(divide="ignore", invalid="ignore"):
        cooks = (et**2) * lev / (p * s2 * (1.0 - lev) ** 2) if s2 > 0 else np.full(n, np.nan)
    return Influence(lev, cooks)
