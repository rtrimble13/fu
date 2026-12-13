#!/usr/bin/env python3
"""Compare the model's factor returns with Kenneth French's published factors (M9 pilot).

A check for the pilot review, not part of the model: do ``us_equity_v1``'s market,
size, value and momentum factors move with the published factors built from the same
ideas? They should be strongly related but not identical. fu's are pure-factor returns
from a cross-sectional regression on the model's own universe, with industries and the
other styles held out. French's are long-short portfolio returns on CRSP.

The pairs and the sign each should have:

| fu | French | sign | why |
|---|---|---|---|
| ``market`` | ``Mkt-RF`` | + | both are the market in excess of the risk-free rate |
| ``size`` | ``SMB`` | - | fu's size is long large caps; SMB is long small ones |
| ``value`` | ``HML`` | + | both are long high book-to-price |
| ``momentum`` | ``Mom`` | + | both are long past winners |

``--pair FU:FRENCH:SIGN`` replaces that list. For each pair, over the sessions both
have, the script reports:

- the daily and the monthly correlation. Monthly compounds each series over the
  calendar month's common sessions;
- the slope of fu's return on French's;
- each series' annualised volatility (252 sessions);
- whether the correlation's sign is the expected one.

It sets no pass mark: what counts as close enough is the review's decision.

French's files come from his data library, and the session that built this could not
reach it. Pass them as downloaded and unzipped:

- ``F-F_Research_Data_Factors_daily.CSV`` (or the five-factor file) with ``--french``;
- ``F-F_Momentum_Factor_daily.CSV`` with ``--momentum``.

His values are percent. A missing value (``-99.99`` or ``-999``) is left out, and the
count of such values is reported.

    python scripts/compare_french_factors.py --artifact RUN [RUN ...] \\
        --french F-F_Research_Data_Factors_daily.CSV \\
        --momentum F-F_Momentum_Factor_daily.CSV --from 2020-01-02 --to 2020-12-31
    python scripts/compare_french_factors.py --dsn DSN --model us_equity_v1@1 ...

The script writes one JSON object to stdout and changes nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fu.errors import FuError, InputError  # noqa: E402

#: (fu code, French column, expected sign of the correlation).
DEFAULT_PAIRS: tuple[tuple[str, str, int], ...] = (
    ("market", "Mkt-RF", 1),
    ("size", "SMB", -1),
    ("value", "HML", 1),
    ("momentum", "Mom", 1),
)
#: French's markers for a missing value.
MISSING = (-99.99, -999.0)
SESSIONS_PER_YEAR = 252

_ROW = re.compile(r"^\s*(\d{8})\s*,")


@dataclass
class FrenchFile:
    frame: pd.DataFrame  # index: date; columns: factor names; values: decimals, NaN missing
    sha256: str
    missing: dict[str, int]


def read_french(path: str | Path) -> FrenchFile:
    """The daily section of one of French's CSV files, in decimals.

    The file opens with lines of text, then a header line that starts with a comma,
    then rows ``YYYYMMDD,value,...``. A copyright line or a blank line ends it. A file
    with a second (annual) section is refused: only the daily files are read.
    """
    raw = Path(path).read_bytes()
    lines = raw.decode("latin-1").splitlines()
    header: list[str] | None = None
    rows: list[list[str]] = []
    for number, line in enumerate(lines, 1):
        if header is None:
            if line.startswith(","):
                header = [c.strip() for c in line.split(",")[1:]]
            continue
        if _ROW.match(line):
            parts = [p.strip() for p in line.split(",")]
            if len(parts) != len(header) + 1:
                raise InputError(f"{path}:{number}: {len(parts) - 1} values, not {len(header)}")
            rows.append(parts)
        elif line.startswith(","):
            raise InputError(
                f"{path}:{number}: a second section; pass French's daily file, which has one"
            )
    if header is None or not rows:
        raise InputError(f"{path}: no header line and daily rows in French's format")
    days = pd.to_datetime([r[0] for r in rows], format="%Y%m%d").date
    values = np.array([[float(v) for v in r[1:]] for r in rows])
    gone = np.isin(values, MISSING)
    values[gone] = np.nan
    frame = pd.DataFrame(values / 100.0, index=pd.Index(days, name="date"), columns=header)
    if frame.index.duplicated().any():
        raise InputError(f"{path}: a date appears twice")
    missing = {c: int(n) for c, n in zip(header, gone.sum(axis=0), strict=True) if n}
    return FrenchFile(frame, hashlib.sha256(raw).hexdigest(), missing)


def parse_pair(text: str) -> tuple[str, str, int]:
    parts = text.split(":")
    if len(parts) != 3 or parts[2] not in ("+", "-", "1", "-1"):
        raise InputError(f"--pair {text!r}: expected FU:FRENCH:+ or FU:FRENCH:-")
    return parts[0], parts[1], -1 if parts[2] in ("-", "-1") else 1


def _monthly(daily: pd.DataFrame) -> pd.DataFrame:
    """Compound each column within its calendar month."""
    months = pd.PeriodIndex(pd.to_datetime(daily.index), freq="M")
    return (1.0 + daily).groupby(months).prod() - 1.0


def compare(
    fu_daily: pd.DataFrame,
    french: pd.DataFrame,
    pairs: Sequence[tuple[str, str, int]],
) -> list[dict[str, Any]]:
    """Per pair, the statistics in the module's docstring.

    ``fu_daily`` has columns ``date``, ``factor_code`` and ``factor_return``. ``french``
    is indexed by date, one column per factor, in decimals.
    """
    wide = fu_daily.pivot(index="date", columns="factor_code", values="factor_return")
    wide.index = pd.Index([pd.Timestamp(d).date() for d in wide.index], name="date")
    out = []
    for code, name, sign in pairs:
        if code not in wide.columns:
            raise InputError(f"the model's returns have no factor {code!r}")
        if name not in french.columns:
            raise InputError(
                f"French's files have no column {name!r}: they have {', '.join(french.columns)}"
            )
        both = pd.concat([wide[code], french[name]], axis=1, keys=["fu", "french"]).dropna()
        if len(both) < 3:
            raise InputError(f"{code} and {name} share {len(both)} sessions: too few to compare")
        monthly = _monthly(both)
        daily_corr = float(both["fu"].corr(both["french"]))
        x = both["french"].to_numpy()
        y = both["fu"].to_numpy()
        xc = x - x.mean()
        slope = float(xc @ (y - y.mean()) / (xc @ xc)) if (xc @ xc) > 0 else float("nan")
        out.append(
            {
                "fu": code,
                "french": name,
                "expected_sign": "+" if sign > 0 else "-",
                "sessions": int(len(both)),
                "first": both.index[0].isoformat(),
                "last": both.index[-1].isoformat(),
                "fu_only_sessions": int(wide[code].dropna().index.difference(both.index).size),
                "daily_correlation": daily_corr,
                "months": int(len(monthly)),
                "monthly_correlation": (
                    float(monthly["fu"].corr(monthly["french"])) if len(monthly) >= 3 else None
                ),
                "slope_fu_on_french": slope,
                "annualised_volatility": {
                    "fu": float(both["fu"].std(ddof=1) * np.sqrt(SESSIONS_PER_YEAR)),
                    "french": float(both["french"].std(ddof=1) * np.sqrt(SESSIONS_PER_YEAR)),
                },
                "sign_as_expected": bool(np.sign(daily_corr) == sign),
            }
        )
    return out


def _returns(args: argparse.Namespace) -> Any:
    from fu.macro import factor_returns_input

    source = None
    if args.model:
        if not args.dsn:
            raise InputError("--model reads stored returns through duk: give --dsn")
        from fu.data import DukSource

        source = DukSource(args.dsn)
    codes = sorted({p[0] for p in args.pairs})
    return factor_returns_input(
        source, args.artifact, args.model, args.date_from, args.date_to, codes
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--artifact", nargs="+", help="run artifacts of one model version")
    parser.add_argument("--model", help="NAME@VERSION: the stored returns, through duk")
    parser.add_argument("--dsn", help="the warehouse connection, with --model")
    parser.add_argument("--french", type=Path, required=True, help="French's daily factors")
    parser.add_argument("--momentum", type=Path, help="French's daily momentum factor")
    parser.add_argument("--from", dest="date_from", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="date_to", type=date.fromisoformat, required=True)
    parser.add_argument(
        "--pair", action="append", help="FU:FRENCH:SIGN, repeatable; replaces the default list"
    )
    args = parser.parse_args(argv)
    try:
        args.pairs = [parse_pair(p) for p in args.pair] if args.pair else list(DEFAULT_PAIRS)
        files = [read_french(args.french)]
        if args.momentum:
            files.append(read_french(args.momentum))
        frames = [f.frame for f in files]
        clash = set(frames[0].columns) & set(frames[-1].columns) if len(frames) > 1 else set()
        if clash:
            raise InputError(f"both French files have column(s) {sorted(clash)}")
        french = pd.concat(frames, axis=1)
        # The default list's pairs whose file was not given are left out, and said so;
        # a pair named with --pair must be there.
        skipped = [] if args.pair else [p for p in args.pairs if p[1] not in french.columns]
        args.pairs = [p for p in args.pairs if p not in skipped]
        returns = _returns(args)
        pairs = compare(returns.daily, french, args.pairs)
    except FuError as exc:
        sys.stderr.write(f"compare_french_factors: {exc.message}\n")
        return int(exc.exit_code)
    out = {
        "range": [args.date_from.isoformat(), args.date_to.isoformat()],
        "fu_returns": returns.provenance,
        "french_files": [
            {"path": str(p), "sha256": f.sha256, "missing_values": f.missing}
            for p, f in zip(
                [args.french, *([args.momentum] if args.momentum else [])], files, strict=True
            )
        ],
        "pairs": pairs,
        "skipped": [
            {"fu": c, "french": n, "reason": "no French file with this column was given"}
            for c, n, _ in skipped
        ],
    }
    json.dump(out, sys.stdout, indent=1, sort_keys=True, default=str)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
