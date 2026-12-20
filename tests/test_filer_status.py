"""The point-in-time SEC filer rule behind the ESTU's domestic test (ADR 0003, M4b)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pyarrow as pa

from fu.model import EstuRule
from fu.universe import (
    FILER_DOMESTIC,
    FILER_FOREIGN,
    FILER_UNKNOWN,
    _form_family,
    filer_status_panel,
)

RULE = EstuRule()
SESSIONS = np.array(
    ["2020-01-02", "2020-02-14", "2020-02-17", "2020-03-02", "2020-03-31", "2020-04-01"],
    dtype="datetime64[D]",
)


def _filings(rows: list[tuple[int, date, str]]) -> pa.Table:
    return pa.table(
        {
            "security_id": pa.array([r[0] for r in rows], pa.int64()),
            "cik": pa.array([f"{r[0]:010d}" for r in rows], pa.string()),
            "filing_date": pa.array([r[1] for r in rows], pa.date32()),
            "form_type": pa.array([r[2] for r in rows], pa.string()),
        }
    )


def _status(rows: list[tuple[int, date, str]], ids: tuple[int, ...] = (1,)) -> np.ndarray:
    return filer_status_panel(_filings(rows), SESSIONS, np.array(ids, np.int64), RULE)


def test_a_domestic_filer_that_turns_foreign_is_foreign_from_its_20f() -> None:
    s = _status([(1, date(2019, 11, 8), "10-Q"), (1, date(2020, 2, 14), "20-F")])[:, 0]
    assert s.tolist() == [FILER_DOMESTIC, FILER_FOREIGN, *[FILER_FOREIGN] * 4]


def test_a_foreign_filer_that_turns_domestic_is_domestic_from_its_10k() -> None:
    s = _status([(1, date(2019, 6, 3), "6-K"), (1, date(2020, 3, 2), "10-K")])[:, 0]
    assert s.tolist() == [FILER_FOREIGN] * 3 + [FILER_DOMESTIC] * 3


def test_an_amendment_counts_as_its_form() -> None:
    s = _status([(1, date(2019, 6, 3), "20-F"), (1, date(2020, 2, 17), "10-K/A")])[:, 0]
    assert s.tolist() == [FILER_FOREIGN] * 2 + [FILER_DOMESTIC] * 4
    s = _status([(1, date(2019, 6, 3), "10-K"), (1, date(2020, 2, 17), "20-F/A")])[:, 0]
    assert s.tolist() == [FILER_DOMESTIC] * 2 + [FILER_FOREIGN] * 4


def test_no_filing_of_either_family_is_unknown() -> None:
    s = _status([(1, date(2019, 6, 3), "8-K"), (1, date(2020, 1, 2), "SC 13G")], ids=(1, 2))
    assert (s == FILER_UNKNOWN).all()
    # Unknown until the first report, from its own date on.
    s = _status([(1, date(2020, 3, 31), "10-Q")])[:, 0]
    assert s.tolist() == [FILER_UNKNOWN] * 4 + [FILER_DOMESTIC] * 2


def test_other_forms_do_not_interrupt_a_status() -> None:
    s = _status([(1, date(2019, 6, 3), "10-K"), (1, date(2020, 2, 14), "8-K")])[:, 0]
    assert (s == FILER_DOMESTIC).all()


def test_a_day_whose_reports_disagree_changes_nothing() -> None:
    rows = [
        (1, date(2019, 6, 3), "10-Q"),
        (1, date(2020, 3, 2), "6-K"),
        (1, date(2020, 3, 2), "10-Q"),
    ]
    assert (_status(rows)[:, 0] == FILER_DOMESTIC).all()


def test_a_filing_is_known_on_its_own_date_and_never_before() -> None:
    # The knowledge cut of a statement's known_from: filed on the session, known on it.
    s = _status([(1, date(2020, 2, 17), "10-K")])[:, 0]
    assert s[np.datetime64("2020-02-17") > SESSIONS].tolist() == [FILER_UNKNOWN] * 2
    assert s[np.datetime64("2020-02-17") <= SESSIONS].tolist() == [FILER_DOMESTIC] * 4


def test_securities_outside_the_frame_and_order_of_rows_do_not_matter() -> None:
    rows = [(7, date(2019, 1, 2), "20-F"), (1, date(2019, 6, 3), "10-K")]
    a = _status(rows)
    b = _status(list(reversed(rows)))
    assert np.array_equal(a, b)
    assert (a[:, 0] == FILER_DOMESTIC).all()


def test_version_2_counts_the_hyphenless_spellings_and_domestic_only_forms() -> None:
    """ADR 0003, amendment 2026-12-20. EDGAR's index writes the small-business reports
    without a hyphen (``10KSB``, ``10QSB``, ``10KSB40``, ``10KT405``), which version 1's
    list never matches; version 2 counts them, and the forms only a domestic issuer
    files (registration, current reports, proxies). An S-8 (foreign issuers file it
    too) and the F-forms still say nothing. Version 1 is unchanged."""
    from fu.library import load_model_file

    root = Path(__file__).resolve().parents[1]
    v2 = load_model_file(root / "models" / "us_equity_v1-2.json").config.estu
    for form in ("10KSB", "10QSB/A", "10KSB40", "10KT405", "S-1", "SB-2", "S-4", "10-12B",
                 "10SB12G", "8-K", "8-K12G3", "DEF 14A"):  # fmt: skip
        assert _form_family(form, v2) == FILER_DOMESTIC, form
        if form != "8-K":  # version 1 never counted these
            assert _form_family(form, RULE) is None, form
    for form in ("S-8", "F-1", "F-4", "SC 13G", "424B4"):
        assert _form_family(form, v2) is None, form
    # A new holding company: unknown under version 1 until its first 10-Q, domestic
    # under version 2 from its S-4.
    rows = [(1, date(2020, 2, 14), "S-4"), (1, date(2020, 3, 31), "10-Q")]
    assert _status(rows)[:, 0].tolist() == [FILER_UNKNOWN] * 4 + [FILER_DOMESTIC] * 2
    s = filer_status_panel(_filings(rows), SESSIONS, np.array([1], np.int64), v2)[:, 0]
    assert s.tolist() == [FILER_UNKNOWN] + [FILER_DOMESTIC] * 5
