"""Shared test setup.

A daily or backfill run refuses a checkout with uncommitted changes, and
``--allow-dirty`` is for research only (ADR 0006, amendment 2026-12-03, item 3; the
audit before M9, R2-6). A developer's working tree is dirty whenever the tests matter
most, so every test sees a clean checkout at a fixed commit, and the run tests never
depend on the state of the tree they run from. The tests of the rule itself
(``tests/test_audit_m9.py``) are marked ``real_checkout`` and see the real function.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

import fu.run

TEST_COMMIT = "0123456789abcdef0123456789abcdef01234567"
_REAL_CHECKOUT_STATE = fu.run._checkout_state


@pytest.fixture(autouse=True, scope="session")
def _clean_checkout() -> Iterator[None]:
    # session-wide, so that module-scoped run fixtures see the same commit as the tests
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fu.run, "_checkout_state", lambda: (TEST_COMMIT, False))
        yield


@pytest.fixture(autouse=True)
def _real_checkout_where_marked(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.node.get_closest_marker("real_checkout"):
        monkeypatch.setattr(fu.run, "_checkout_state", _REAL_CHECKOUT_STATE)
