"""The ESTU's industry census: what the industry map is built from (ADR 0004).

The model's industry map merges a thin Fama-French industry into a named neighbour,
where *thin* is fewer than 20 ESTU names on more than 5% of review dates over the whole
history (ADR 0004, amendment 2026-12-03). Building it needs those counts, and the counts
need the ESTU on every review date. :func:`industry_census` computes them with the
engine's own reads and rules (:func:`fu.exposures.chunk_inputs`, one calendar month at
a time, carrying the ESTU state), so a count is the name count a run would see.

Two universes are followed side by side:

- **The model's ESTU.** Its eligibility needs a classified security (ADR 0004,
  decision 7), so every member has a Fama-French industry or the unmapped bucket. Its
  counts per industry are what :func:`build_from_census` merges on. Which model
  industry a code lands in does not change who is eligible (every code maps to one), so
  these counts do not depend on the map being built.
- **The ESTU without the classification condition** (``require_industry=False``). The
  M0b review's gate asks what share of *this* universe's market cap has a ``filed`` or
  ``carried_back`` interval on each month-end: measured on the model's ESTU it would be
  100% by construction.

Nothing here writes a run artifact or changes a model. The outputs are research files
in an empty directory: ``industry_counts.csv``, ``coverage.csv`` and ``census.json``.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from fu.data import Source, chunk_source
from fu.errors import InputError, OutputInvariantError
from fu.estimation import industry_code
from fu.exposures import _months, chunk_inputs
from fu.frames import session_month_ends
from fu.industries import UNMAPPED, IndustryMap, SicMap, build_industry_map
from fu.model import ModelConfig
from fu.universe import EstuState, estimation_universe

#: ADR 0004's thin rule, as :func:`fu.industries.build_industry_map` applies it.
MIN_NAMES = 20
MAX_THIN_SHARE = 0.05
#: The M0b review's gate: the share of ESTU cap with an interval on each month-end.
GATE_SHARE = 0.95

COUNTS_FILE = "industry_counts.csv"
COVERAGE_FILE = "coverage.csv"
CENSUS_FILE = "census.json"


def identity_map(sic_map: SicMap) -> IndustryMap:
    """Every Fama-French industry, and the unmapped bucket, as its own model industry.

    The label is the code itself, so the census reads codes back from the panel.
    """
    codes = [UNMAPPED, *sorted(sic_map.names)]
    return IndustryMap({c: f"{c:02d}" for c in codes})


@dataclass(frozen=True)
class ReviewCensus:
    """One ESTU review date."""

    date: np.datetime64
    #: Fama-French code (0 = unmapped) -> model-ESTU names.
    counts: dict[int, int]
    #: The ESTU without the classification condition.
    names: int
    cap: float
    classified_names: int
    classified_cap: float
    carried_back_cap: float


def _reviews(
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    start: date,
    end: date,
    lineage: list[dict[str, Any]],
) -> Iterator[ReviewCensus]:
    imap = identity_map(sic_map)
    model_state = EstuState()
    open_state = EstuState()
    source = chunk_source(source, end)  # as the engine reads (fu.exposures.build_exposures)
    for chunk_start, chunk_end in _months(start, end):
        # Both universes review on the same dates, so either state gives the same
        # first review row for the fundamentals the chunk derives.
        inputs = chunk_inputs(source, config, sic_map, imap, chunk_start, chunk_end, model_state)
        lineage.extend(inputs.lineage)
        common = (
            inputs.frame,
            inputs.universe,
            inputs.fundamentals,
            inputs.industries,
            inputs.coverage,
            inputs.cap,
            config.estu,
        )
        model_mask, model_state = estimation_universe(
            *common, model_state, inputs.complete, inputs.filer
        )
        open_mask, open_state = estimation_universe(
            *common, open_state, inputs.complete, inputs.filer, require_industry=False
        )
        code_of = np.asarray([int(n) for n in inputs.industries.industries], dtype=np.int64)
        sessions = inputs.frame.sessions
        for m in session_month_ends(sessions, inputs.complete):
            if m < inputs.lo:
                continue
            if model_state.review_date is None or sessions[m] > model_state.review_date:
                continue  # no review decided this date (no full trading window yet)
            code = inputs.industries.code[m]
            members = model_mask[m]
            if (code[members] < 0).any():
                raise OutputInvariantError(  # ADR 0004, decision 7
                    f"an ESTU member on {sessions[m]} has no industry"
                )
            found = np.bincount(code[members], minlength=len(code_of))
            counts = {int(code_of[i]): int(found[i]) for i in range(len(code_of))}
            cap = np.nan_to_num(inputs.cap[m], nan=0.0)
            open_members = open_mask[m]
            classified = open_members & (code >= 0)
            carried = classified & inputs.industries.carried_back[m]
            yield ReviewCensus(
                date=sessions[m],
                counts=counts,
                names=int(open_members.sum()),
                cap=float(cap[open_members].sum()),
                classified_names=int(classified.sum()),
                classified_cap=float(cap[classified].sum()),
                carried_back_cap=float(cap[carried].sum()),
            )


@dataclass
class Census:
    counts: pd.DataFrame  # date, ff_code, ff_name, estu_names
    coverage: pd.DataFrame  # date, names, cap, classified_*, carried_back_cap, shares
    lineage: list[dict[str, Any]]


def industry_census(
    source: Source, config: ModelConfig, sic_map: SicMap, start: date, end: date
) -> Census:
    """The ESTU's industry counts and classification coverage on every review date."""
    if end < start:
        raise InputError(f"the range ends ({end}) before it starts ({start})")
    lineage: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    cover: list[dict[str, Any]] = []
    for r in _reviews(source, config, sic_map, start, end, lineage):
        day = str(r.date)
        for code, n in sorted(r.counts.items()):
            rows.append(
                {"date": day, "ff_code": code, "ff_name": _name(sic_map, code), "estu_names": n}
            )
        cover.append(
            {
                "date": day,
                "names": r.names,
                "cap": r.cap,
                "classified_names": r.classified_names,
                "classified_cap": r.classified_cap,
                "carried_back_cap": r.carried_back_cap,
                "classified_cap_share": r.classified_cap / r.cap if r.cap > 0 else None,
                "carried_back_cap_share": r.carried_back_cap / r.cap if r.cap > 0 else None,
            }
        )
    if not cover:
        raise InputError(
            f"no ESTU review date between {start} and {end}: a review needs a month's last "
            "session and a full trading window before it"
        )
    return Census(pd.DataFrame(rows), pd.DataFrame(cover), lineage)


def _name(sic_map: SicMap, code: int) -> str:
    return "Unmapped" if code == UNMAPPED else sic_map.names[code]


def thin_table(counts: pd.DataFrame) -> pd.DataFrame:
    """Per Fama-French industry: median and minimum names, and the share of review
    dates under :data:`MIN_NAMES`; thin by ADR 0004 where that share exceeds
    :data:`MAX_THIN_SHARE`."""
    g = counts.groupby(["ff_code", "ff_name"])["estu_names"]
    out = pd.DataFrame(
        {
            "median_names": g.median(),
            "min_names": g.min(),
            "share_under_min": g.apply(lambda s: float((s < MIN_NAMES).mean())),
        }
    ).reset_index()
    out["thin"] = out["share_under_min"] > MAX_THIN_SHARE
    return out.sort_values(["median_names", "ff_code"], kind="stable").reset_index(drop=True)


def gate(coverage: pd.DataFrame, gate_from: date, share: float = GATE_SHARE) -> dict[str, Any]:
    """The M0b gate on the review dates from ``gate_from``: every one at ``share`` or more.

    A review date whose ESTU holds no cap has no share (``None``), and it fails the
    gate: an empty ESTU is not full coverage (the audit before M9, R1-3). Such a date
    is the lowest, with a share of ``None``.
    """
    judged = coverage[coverage["date"] >= gate_from.isoformat()]
    if judged.empty:
        return {"from": gate_from.isoformat(), "share": share, "dates": 0, "passed": None}
    s = judged["classified_cap_share"].astype(float)
    missing = s.isna()
    failing = missing | (s < share)
    worst = int(missing.to_numpy().argmax()) if missing.any() else int(s.to_numpy().argmin())

    def value(v: float) -> float | None:
        return None if pd.isna(v) else float(v)

    below = judged[failing.to_numpy()]
    return {
        "from": gate_from.isoformat(),
        "share": share,
        "dates": int(len(judged)),
        "passed": not bool(failing.any()),
        "lowest": {
            "date": judged["date"].iloc[worst],
            "classified_cap_share": value(s.iloc[worst]),
        },
        "dates_below": [
            {"date": d, "classified_cap_share": value(v)}
            for d, v in zip(below["date"], s[failing].to_numpy(), strict=True)
        ],
        "mean_carried_back_cap_share": float(judged["carried_back_cap_share"].astype(float).mean()),
    }


def write_census(
    census: Census,
    out: Path,
    *,
    sic_map: SicMap,
    config: ModelConfig,
    start: date,
    end: date,
    code: dict[str, Any],
) -> dict[str, str]:
    """Write the census to ``out``, which must be empty or absent."""
    if out.exists() and any(out.iterdir()):
        raise InputError(f"{out} is not empty: the census writes to an empty directory")
    out.mkdir(parents=True, exist_ok=True)
    census.counts.to_csv(out / COUNTS_FILE, index=False, quoting=csv.QUOTE_MINIMAL)
    census.coverage.to_csv(out / COVERAGE_FILE, index=False)
    doc = {
        "kind": "fu industry census",
        "model": f"{config.name}@{config.version}",
        # The ESTU rule the counts follow; the model's hash also covers the maps,
        # which a census precedes, so the rule is recorded instead.
        "estu_rule": asdict(config.estu),
        "sic_map_sha256": sic_map.sha256,
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "review_dates": int(len(census.coverage)),
        "thin_rule": {"min_names": MIN_NAMES, "max_thin_share": MAX_THIN_SHARE},
        "code": code,
        "written_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "lineage": census.lineage,
    }
    (out / CENSUS_FILE).write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n")
    return {k: str(out / f) for k, f in (("counts", COUNTS_FILE), ("coverage", COVERAGE_FILE))}


# ---------------------------------------------------------------------------
# The build
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Neighbours:
    """The model's merge order: per Fama-French industry, its neighbours in order.

    ``labels`` names the model industry of a group whose standing industry (the one the
    others merged into) is that Fama-French industry; a row without one keeps French's
    short name (ADR 0004, amendment 2026-12-18).
    """

    order: dict[int, tuple[int, ...]]
    labels: dict[int, str] = field(default_factory=dict)


def load_neighbours(path: str | Path, sic_map: SicMap) -> Neighbours:
    """Read ``ff_code,ff_name,neighbours[,label]`` lines (CSV; quote a label with a comma).

    ``neighbours`` is space-separated codes. Every industry of ``sic_map`` and the
    unmapped bucket (0, named ``Unmapped``) has a row, and each row's name is the map's:
    a file written for another numbering is refused rather than applied. An optional
    ``label`` names the model industry when this industry is the one a group stands on;
    two labels that give the same factor code are refused.
    """
    expected = {UNMAPPED: "Unmapped", **sic_map.names}
    order: dict[int, tuple[int, ...]] = {}
    labels: dict[int, str] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise InputError(f"cannot read the neighbour order {path}: {exc}") from exc
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.startswith("#") or line.startswith("ff_code"):
            continue
        parts = next(csv.reader([line]))
        if len(parts) not in (3, 4):
            raise InputError(f"{path}:{number}: expected ff_code,ff_name,neighbours[,label]")
        try:
            code = int(parts[0])
            near = tuple(int(x) for x in parts[2].split())
        except ValueError as exc:
            raise InputError(f"{path}:{number}: {exc}") from exc
        if code not in expected:
            raise InputError(f"{path}:{number}: industry {code} is not in the SIC map")
        if parts[1].strip() != expected[code]:
            raise InputError(
                f"{path}:{number}: industry {code} is {expected[code]!r} in the SIC map, "
                f"not {parts[1].strip()!r}"
            )
        if code in order:
            raise InputError(f"{path}:{number}: industry {code} appears twice")
        bad = [n for n in near if n not in expected or n == code]
        if bad:
            raise InputError(f"{path}:{number}: neighbour(s) {bad} of {code} are not usable")
        if len(set(near)) != len(near):
            raise InputError(f"{path}:{number}: a neighbour of {code} is named twice")
        order[code] = near
        if len(parts) == 4 and parts[3].strip():
            labels[code] = parts[3].strip()
    missing = sorted(set(expected) - set(order))
    if missing:
        raise InputError(f"{path}: no neighbour order for industry(ies) {missing}")
    # Every row's model-industry name, labelled or not, must give its own factor code:
    # two groups under one code would be one industry factor, silently.
    seen: dict[str, int] = {}
    for code in sorted(order):
        factor = industry_code(labels.get(code, expected[code]))
        if factor in seen:
            raise InputError(
                f"{path}: industries {seen[factor]} and {code} would both be {factor!r}; "
                "give each a label of its own"
            )
        seen[factor] = code
    return Neighbours(order, labels)


def read_census(
    directory: str | Path, sic_map: SicMap
) -> tuple[dict[int, np.ndarray], dict[str, Any]]:
    """A census's counts as ``{ff_code: names per review date}``, and its record.

    Refused when the census was taken with another SIC map.
    """
    d = Path(directory)
    try:
        doc = json.loads((d / CENSUS_FILE).read_text(encoding="utf-8"))
        counts = pd.read_csv(d / COUNTS_FILE, dtype={"date": str})
    except (OSError, json.JSONDecodeError, pd.errors.ParserError) as exc:
        raise InputError(f"cannot read the census in {d}: {exc}") from exc
    if doc.get("sic_map_sha256") != sic_map.sha256:
        raise InputError(
            f"the census in {d} was taken with SIC map {doc.get('sic_map_sha256')}, "
            f"not this one ({sic_map.sha256})"
        )
    wide = counts.pivot(index="date", columns="ff_code", values="estu_names")
    codes = [UNMAPPED, *sorted(sic_map.names)]
    absent = sorted(set(codes) - set(wide.columns))
    if absent or wide.isna().any().any():
        raise InputError(f"the census in {d} is incomplete: industries {absent} lack counts")
    return {c: wide[c].to_numpy(dtype=float) for c in codes}, doc


def build_from_census(
    counts: dict[int, np.ndarray], neighbours: Neighbours, sic_map: SicMap
) -> IndustryMap:
    """ADR 0004's merge over the census's counts, with the model's neighbour order."""
    names = {UNMAPPED: "Unmapped", **sic_map.names, **neighbours.labels}
    return build_industry_map(counts, neighbours.order, names, MIN_NAMES, MAX_THIN_SHARE)


def merged_counts(counts: dict[int, np.ndarray], industry_map: IndustryMap) -> pd.DataFrame:
    """Per model industry after the merge: its members and its name counts."""
    groups: dict[str, list[int]] = {}
    for code, name in industry_map.model_industry.items():
        groups.setdefault(name, []).append(code)
    rows = []
    for name, members in sorted(groups.items()):
        total = sum(counts[c] for c in members)
        rows.append(
            {
                "model_industry": name,
                "ff_codes": " ".join(str(c) for c in sorted(members)),
                "median_names": float(np.median(total)),
                "min_names": float(np.min(total)),
                "share_under_min": float(np.mean(total < MIN_NAMES)),
            }
        )
    return pd.DataFrame(rows)


def write_industry_map(industry_map: IndustryMap, path: Path) -> None:
    """``ff_code,model_industry`` CSV, the format :func:`load_industry_map` reads.

    A name with a comma is quoted; one without is written bare, as before.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["ff_code", "model_industry"])
    writer.writerows(industry_map.as_rows())
    path.write_text(buffer.getvalue(), encoding="utf-8")
