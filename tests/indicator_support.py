"""The indicator leakage check (test strategy, section 3; ADR 0011, decision 14).

Every indicator read fu makes is computed on the golden fixture's synthetic indicator
panel, before and after a perturbation of what is published on or after the cut, and
compared. A result *as of the cut* is a real-time row whose session is on or before
it, or an as-of read whose date is on or before it. Each must be unchanged, bit for
bit; a result after the cut must be moved by every perturbation (or it tested
nothing). A read that includes ``lag_rule`` values before their ``realtime_start``
may differ as of the cut only on rows it marks ``dated_by_rule``.

The macro diagnostics (EI-7.5 and 7.6) are held to the same four perturbations, and to
factor returns changed after the cut, in ``tests/test_macro.py`` on the long synthetic
fixture of ``tests/macro_support.py`` (the same codes, so :func:`perturb` applies).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
import pyarrow as pa

from fu.data import FixtureSource

CODES = ("SYN_LATE", "SYN_PAYROLL", "SYN_SPREAD")
CUT = date(2020, 4, 30)  # test_golden.CUT
CAL_START, CAL_END = date(2019, 1, 2), date(2020, 6, 16)
TRANSFORMS = ("level", "diff", "pct", "log_diff", "yoy")
#: The four perturbations of ADR 0011, decision 14.
FORMS = (
    "new_observations",
    "revised_after_the_cut",
    "published_on_the_cut",
    "lag_rule_before_realtime_start",
)


def _as_of_dates(source: FixtureSource) -> list[date]:
    """Every month's last session, and the sessions around the cut and the planted
    dates (ALFRED's starts, a revision, the last vintage)."""
    sessions = sorted(source.table("rates")["date"].to_pylist())
    last_of_month = [
        s
        for s, n in zip(sessions, sessions[1:] + [None], strict=True)
        if n is None or n.month != s.month
    ]
    around = [d for d in sessions if date(2020, 4, 28) <= d <= date(2020, 5, 19)]
    extra = [date(2019, 6, 7), date(2019, 6, 10), date(2020, 2, 7), date(2020, 2, 10), CAL_END]
    return sorted(set(last_of_month) | set(around) | set(extra))


def _frame(read_table: pa.Table, known_at: pd.Series | date) -> pd.DataFrame:
    df = read_table.to_pandas()
    df.insert(0, "known_at", known_at if isinstance(known_at, date) else known_at)
    return df


def results(source: FixtureSource) -> dict[str, pd.DataFrame]:
    """Every indicator read fu makes, each with the date it is known at."""
    out: dict[str, pd.DataFrame] = {}
    for strictness, include in (("strict", False), ("dated", True)):
        transforms = TRANSFORMS if not include else ("level", "yoy")
        for grid in ("session", "month_end"):
            for t in transforms:
                r = source.indicators(
                    CODES,
                    mode="real_time",
                    grid=grid,
                    start=CAL_START,
                    end=CAL_END,
                    transform=t,
                    include_lag_rule=include,
                )
                df = r.table.to_pandas()
                df.insert(0, "known_at", df["session_date"])
                out[f"{strictness}/real_time/{grid}/{t}"] = df
        for t in ("level", "diff", "yoy") if not include else ("level",):
            frames = []
            for d in _as_of_dates(source):
                r = source.indicators(
                    CODES, mode="as_of", as_of=d, transform=t, include_lag_rule=include
                )
                frames.append(_frame(r.table, d))
            out[f"{strictness}/as_of/{t}"] = pd.concat(frames, ignore_index=True)
    return out


def _same(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    try:
        pd.testing.assert_frame_equal(
            a.reset_index(drop=True), b.reset_index(drop=True), check_exact=True
        )
    except AssertionError:
        return False
    return True


def _upto(df: pd.DataFrame, cut: date) -> pd.DataFrame:
    return df[df["known_at"] <= cut]


def _after(df: pd.DataFrame, cut: date) -> pd.DataFrame:
    return df[df["known_at"] > cut]


KEY = ["known_at", "code", "grid_date"]


def breaches(
    base: dict[str, pd.DataFrame], other: dict[str, pd.DataFrame], cut: date = CUT
) -> list[str]:
    """The reads whose results as of ``cut`` differ: a strict read anywhere, a read
    including ``lag_rule`` values on a row it does not mark ``dated_by_rule``."""
    out = []
    for key in base:
        a, b = _upto(base[key], cut), _upto(other[key], cut)
        if key.startswith("dated/"):
            marked_a = a.loc[a["dated_by_rule"], KEY]
            marked_b = b.loc[b["dated_by_rule"], KEY]
            if not _same(a[~a["dated_by_rule"]], b[~b["dated_by_rule"]]) or not _same(
                marked_a, marked_b
            ):
                out.append(key)
        elif not _same(a, b):
            out.append(key)
    return out


def moved_after(
    base: dict[str, pd.DataFrame], other: dict[str, pd.DataFrame], cut: date = CUT
) -> list[str]:
    """The reads whose results after ``cut`` differ: the perturbation was real."""
    return [k for k in base if not _same(_after(base[k], cut), _after(other[k], cut))]


def moved_as_of(
    base: dict[str, pd.DataFrame], other: dict[str, pd.DataFrame], key: str, cut: date = CUT
) -> pd.DataFrame:
    """The rows of one read, as of ``cut``, whose value differs (aligned on the key)."""
    a, b = _upto(base[key], cut), _upto(other[key], cut)
    m = a.merge(b, on=KEY, suffixes=("_a", "_b"))
    differ = ~((m["value_a"] == m["value_b"]) | (m["value_a"].isna() & m["value_b"].isna()))
    return m[differ]


# -- the perturbations --------------------------------------------------------------------
def _set(row: dict, value: Decimal | None) -> None:
    row["value_exact"] = None if value is None else str(value)
    row["value_text"] = "." if value is None else str(value)
    row["value"] = None if value is None else float(value)


def _scale(row: dict, factor: str) -> None:
    if row["value_exact"] is not None:
        _set(row, Decimal(row["value_exact"]) * Decimal(factor))


def _vintage(code: str, obs: date, period_end: date, day: date, value: str, source: str) -> dict:
    row = {
        "code": code,
        "obs_date": obs,
        "period_end": period_end,
        "realtime_start": day,
        "realtime_end": None,
        "vintage_source": source,
        "available_on": day,
        "available_at": None,
        "dated_by_rule": False,
    }
    _set(row, Decimal(value))
    return row


def perturb(source: FixtureSource, form: str, cut: date = CUT) -> FixtureSource:
    """Change, in one of the four forms, what the fixture says is published on or after
    ``cut`` (or, for ``lag_rule`` values in their window, becomes true at their
    ``realtime_start`` after it). Everything known before the cut is left as it is."""
    table = source.table("indicator_vintages")
    rows = table.to_pylist()
    first: dict[tuple[str, date], date] = {}
    for r in rows:
        k = (r["code"], r["obs_date"])
        first[k] = min(first.get(k, r["available_on"]), r["available_on"])
    new: list[dict] = []
    if form == "new_observations":
        # Observations first published after the cut: other values, and the last ones
        # absent altogether.
        for r in rows:
            if first[(r["code"], r["obs_date"])] > cut:
                _scale(r, "3")
        rows = [
            r for r in rows if not (r["code"] == "SYN_SPREAD" and r["obs_date"] > date(2020, 6, 9))
        ]
    elif form == "revised_after_the_cut":
        # Observations known before the cut: their vintages published after it differ,
        # and new ones appear (the analogue of a restated statement).
        for r in rows:
            if first[(r["code"], r["obs_date"])] < cut < r["available_on"]:
                _scale(r, "1.5")
        new += [
            _vintage(
                "SYN_PAYROLL",
                date(2019, 12, 1),
                date(2019, 12, 31),
                date(2020, 5, 22),
                "1",
                "alfred",
            ),
            _vintage(
                "SYN_PAYROLL", date(2020, 1, 1), date(2020, 1, 31), date(2020, 5, 22), "2", "alfred"
            ),
            _vintage(
                "SYN_SPREAD",
                date(2020, 4, 28),
                date(2020, 4, 28),
                date(2020, 5, 4),
                "9.99",
                "alfred",
            ),
            _vintage(
                "SYN_LATE", date(2019, 6, 1), date(2019, 6, 30), date(2020, 6, 5), "7.7", "alfred"
            ),
        ]
    elif form == "published_on_the_cut":
        # Published on the cut date itself: usable from the next session only.
        for r in rows:
            if r["available_on"] == cut:
                _scale(r, "2")
        new += [
            _vintage("SYN_PAYROLL", date(2020, 3, 1), date(2020, 3, 31), cut, "777", "alfred"),
            _vintage("SYN_LATE", date(2020, 2, 1), date(2020, 2, 29), cut, "9.9", "alfred"),
        ]
    elif form == "lag_rule_before_realtime_start":
        # lag_rule values dated before the cut whose first real vintage comes after it:
        # what that vintage says is not known at the cut.
        for r in rows:
            if r["vintage_source"] == "lag_rule" and r["available_on"] < cut <= r["realtime_start"]:
                _scale(r, "-2")
    else:  # pragma: no cover - a test's typo
        raise ValueError(form)
    top = max(r["vintage_id"] for r in rows)
    for i, r in enumerate(new):
        r["vintage_id"] = top + 1 + i
    source.replace("indicator_vintages", pa.Table.from_pylist(rows + new, schema=table.schema))
    return source


def perturb_all(source: FixtureSource, cut: date = CUT) -> FixtureSource:
    for form in FORMS:
        perturb(source, form, cut)
    return source
