"""The generic regression layer against hand-worked values (ADR 0008).

Its import isolation is tested in ``test_stubs.py``.
"""

from __future__ import annotations

import numpy as np
import pytest
from scipy import stats

from fu.diagnostics import regression as g


def test_vif_of_two_columns_is_one_over_one_minus_their_squared_correlation() -> None:
    rng = np.random.default_rng(1)
    a = rng.normal(size=200)
    e = rng.normal(size=200)
    # Remove the constant and a's direction from e, so corr(a, b) is exactly rho.
    a -= a.mean()
    e -= e.mean()
    e -= a * (a @ e) / (a @ a)
    a /= np.linalg.norm(a)
    e /= np.linalg.norm(e)
    rho = 0.8
    b = rho * a + np.sqrt(1 - rho**2) * e
    vif = g.variance_inflation_factors(np.column_stack([a, b]))
    assert vif == pytest.approx([1 / (1 - rho**2)] * 2, rel=1e-12)


def test_an_exactly_collinear_column_has_an_infinite_vif() -> None:
    x = np.arange(10.0)
    vif = g.variance_inflation_factors(np.column_stack([x, 2 * x + 1, np.sin(x)]))
    assert np.isinf(vif[0]) and np.isinf(vif[1]) and np.isfinite(vif[2])


def test_condition_number_is_that_of_the_weighted_normal_matrix() -> None:
    rng = np.random.default_rng(2)
    x = rng.normal(size=(50, 4))
    w = rng.uniform(0.5, 2.0, size=50)
    expected = np.linalg.cond(x.T @ (x * w[:, None]))
    assert g.condition_number(x, w) == pytest.approx(expected, rel=1e-9)


def test_breusch_pagan_is_n_r_squared_of_the_squared_residuals() -> None:
    """One regressor: R^2 is the squared correlation of e^2 with x (textbook form)."""
    rng = np.random.default_rng(3)
    x = rng.normal(size=120)
    e = rng.normal(size=120) * (1 + 0.5 * np.abs(x))
    result = g.breusch_pagan(e, x)
    lm = 120 * np.corrcoef(e**2, x)[0, 1] ** 2
    assert result.statistic == pytest.approx(lm, rel=1e-10)
    assert result.dof == 1
    assert result.p_value == pytest.approx(stats.chi2.sf(lm, 1), rel=1e-10)


def test_breusch_pagan_tells_heteroskedastic_from_homoskedastic() -> None:
    rng = np.random.default_rng(4)
    x = rng.normal(size=(2000, 2))
    calm = rng.normal(size=2000)
    wild = rng.normal(size=2000) * np.exp(x[:, 0])
    assert g.breusch_pagan(calm, x).p_value > 0.01
    assert g.breusch_pagan(wild, x).p_value < 1e-6
    # The right weights absorb the heteroskedasticity: sqrt(w) e is homoskedastic.
    w = np.exp(-2 * x[:, 0])
    assert g.breusch_pagan(wild, x, w).p_value > 0.01


def test_ljung_box_by_hand() -> None:
    y = np.array([1.0, 2, 3, 4, 5, 4, 3, 2, 1, 2])
    d = y - y.mean()
    den = d @ d
    r1 = (d[1:] @ d[:-1]) / den
    r2 = (d[2:] @ d[:-2]) / den
    n = len(y)
    q = n * (n + 2) * (r1**2 / (n - 1) + r2**2 / (n - 2))
    result = g.ljung_box(y, 2)
    assert result.statistic == pytest.approx(q, rel=1e-12)
    assert result.p_value == pytest.approx(stats.chi2.sf(q, 2), rel=1e-12)
    assert g.autocorrelation(y, 1) == pytest.approx(r1, rel=1e-12)


@pytest.mark.parametrize("weighted", [False, True])
def test_cooks_distance_equals_its_leave_one_out_definition(weighted: bool) -> None:
    """D_i = sum_j (yhat_j - yhat_j(i))^2 w_j / (p s^2), by refitting without i."""
    rng = np.random.default_rng(5)
    n, p = 30, 3
    x = np.column_stack([np.ones(n), rng.normal(size=(n, p - 1))])
    w = rng.uniform(0.5, 3.0, size=n) if weighted else np.ones(n)
    y = x @ np.array([0.1, 1.0, -0.5]) + rng.normal(size=n)
    y[7] += 6.0  # one influential point

    def fit(rows: np.ndarray) -> np.ndarray:
        sw = np.sqrt(w[rows])
        beta, *_ = np.linalg.lstsq(x[rows] * sw[:, None], y[rows] * sw, rcond=None)
        return beta

    beta = fit(np.arange(n))
    resid = y - x @ beta
    s2 = float(np.sum(w * resid**2) / (n - p))
    brute = np.empty(n)
    for i in range(n):
        b_i = fit(np.delete(np.arange(n), i))
        brute[i] = np.sum(w * (x @ beta - x @ b_i) ** 2) / (p * s2)
    infl = g.influence(x, resid, w if weighted else None)
    assert infl.cooks_distance == pytest.approx(brute, rel=1e-9)
    assert int(np.argmax(infl.cooks_distance)) == 7
    assert infl.leverage.sum() == pytest.approx(p, rel=1e-12)
