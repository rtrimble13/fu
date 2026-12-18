"""Industries from point-in-time SEC SIC codes (ADR 0004).

Three steps, each data rather than code:

1. **SIC to Fama-French 49.** Kenneth French's ``Siccodes49`` file lists, for each of
   the 49 industries, the SIC ranges it covers. :func:`load_sic_map` reads that file.
   A SIC code in no range goes to the recorded bucket :data:`UNMAPPED`.
2. **Fama-French 49 to model industries.** A versioned map built once per model
   version by :func:`build_industry_map`: an industry with too few ESTU names over
   history is merged into a neighbour the model names, until none is thin.
3. **As of a date.** A security's SIC code on day ``d`` is the code of its latest
   interval that started on or before ``d``. The interval's end is never read: when it
   ended is known only from a later filing.

fu holds no published Fama-French map in this repository: the authoritative file must
be loaded from French's data library before a model is built on real data. Tests use a
synthetic file in the same format.
"""

from __future__ import annotations

import csv
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from fu.errors import InputError

#: The bucket for a SIC code no Fama-French industry covers (ADR 0004, decision 8).
UNMAPPED = 0

_HEADER = re.compile(r"^\s*(\d{1,2})\s+(\S+)\s*(.*)$")
_RANGE = re.compile(r"^\s+(\d{4})-(\d{4})(?:\s+(.*))?$")


@dataclass(frozen=True)
class SicMap:
    """SIC ranges to Fama-French industries, from one file, with its checksum."""

    ranges: tuple[tuple[int, int, int], ...]  # (low, high, ff code), inclusive
    names: dict[int, str]
    sha256: str

    def industry_of(self, sic: int) -> int:
        for low, high, code in self.ranges:
            if low <= sic <= high:
                return code
        return UNMAPPED


def load_sic_map(path: str | Path) -> SicMap:
    """Read a ``Siccodes49``-format file: an industry line, then its SIC ranges."""
    raw = Path(path).read_bytes()
    ranges: list[tuple[int, int, int]] = []
    names: dict[int, str] = {}
    current: int | None = None
    for number, line in enumerate(raw.decode("latin-1").splitlines(), start=1):
        if not line.strip():
            continue
        m = _RANGE.match(line)
        if m:
            if current is None:
                raise InputError(f"{path}:{number}: a SIC range before any industry")
            low, high = int(m.group(1)), int(m.group(2))
            if low > high:
                raise InputError(f"{path}:{number}: range {low}-{high} is reversed")
            ranges.append((low, high, current))
            continue
        h = _HEADER.match(line)
        if not h:
            raise InputError(f"{path}:{number}: neither an industry nor a SIC range: {line!r}")
        current = int(h.group(1))
        if current in names or current == UNMAPPED:
            raise InputError(f"{path}:{number}: industry {current} appears twice or is 0")
        names[current] = h.group(2)
    ranges.sort()
    for (_, high_a, code_a), (low_b, _, code_b) in zip(ranges, ranges[1:], strict=False):
        if low_b <= high_a:
            raise InputError(f"{path}: SIC ranges of industries {code_a} and {code_b} overlap")
    if not ranges:
        raise InputError(f"{path}: no SIC ranges")
    return SicMap(tuple(ranges), names, hashlib.sha256(raw).hexdigest())


@dataclass(frozen=True)
class IndustryMap:
    """Fama-French industries (and the unmapped bucket) to model industries."""

    model_industry: dict[int, str]
    merges: tuple[tuple[int, int], ...] = field(default=())  # (thin, merged into), in order

    @property
    def industries(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.model_industry.values())))

    def as_rows(self) -> list[tuple[int, str]]:
        return sorted(self.model_industry.items())


def load_industry_map(path: str | Path) -> IndustryMap:
    """Read ``ff_code,model_industry`` CSV lines (a header line is allowed).

    A model industry's name may hold a comma, quoted as CSV quotes it.
    """
    mapping: dict[int, str] = {}
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("ff_code"):
            continue
        parts = next(csv.reader([line]))
        if len(parts) != 2 or not parts[1].strip():
            raise InputError(f"{path}:{number}: expected ff_code,model_industry")
        try:
            code = int(parts[0])
        except ValueError as exc:
            raise InputError(f"{path}:{number}: {exc}") from exc
        if code in mapping:
            raise InputError(f"{path}:{number}: industry {code} appears twice")
        mapping[code] = parts[1].strip()
    if UNMAPPED not in mapping:
        raise InputError(f"{path}: the unmapped bucket (code 0) must be placed explicitly")
    return IndustryMap(mapping)


def build_industry_map(
    counts: dict[int, np.ndarray],
    neighbours: dict[int, tuple[int, ...]],
    names: dict[int, str],
    min_names: int = 20,
    max_thin_share: float = 0.05,
) -> IndustryMap:
    """Merge thin industries into named neighbours until none is thin (ADR 0004).

    ``counts`` gives, per Fama-French industry (and :data:`UNMAPPED`), its ESTU name
    count at each review date over the whole history. An industry is *thin* when it
    holds fewer than ``min_names`` on more than ``max_thin_share`` of the dates. The
    thinnest (lowest median count) is merged first, into the first industry in its
    ``neighbours`` list that still stands; counts are summed and the test repeated.
    An industry that is thin and has no standing neighbour is refused: the merge is a
    model decision and is never guessed.
    """
    groups: dict[int, set[int]] = {code: {code} for code in counts}
    total = {code: np.asarray(c, dtype=float).copy() for code, c in counts.items()}
    merges: list[tuple[int, int]] = []

    def thin(code: int) -> bool:
        return float(np.mean(total[code] < min_names)) > max_thin_share

    while True:
        candidates = [c for c in total if thin(c)]
        if not candidates:
            break
        victim = min(candidates, key=lambda c: (float(np.median(total[c])), c))
        target = next((n for n in neighbours.get(victim, ()) if n in total and n != victim), None)
        if target is None:
            raise InputError(
                f"industry {victim} is thin and none of its named neighbours stands; "
                "add a neighbour to the model's merge order"
            )
        total[target] = total[target] + total.pop(victim)
        groups[target] |= groups.pop(victim)
        merges.append((victim, target))
    model_industry: dict[int, str] = {}
    labels = {
        root: names.get(root, "Unmapped" if root == UNMAPPED else f"FF{root}") for root in groups
    }
    if len(set(labels.values())) != len(labels):
        raise InputError(f"two standing industries share a model-industry name: {labels}")
    for root, members in groups.items():
        for m in members:
            model_industry[m] = labels[root]
    return IndustryMap(model_industry, tuple(merges))


@dataclass
class IndustryPanel:
    """Model industry per session and security, and whether its code was carried back."""

    industries: tuple[str, ...]  # index -> model industry name
    code: np.ndarray  # int16: index into ``industries``; -1 where unclassified
    carried_back: np.ndarray  # bool


def industry_panel(
    classification: pa.Table,
    sic_map: SicMap,
    industry_map: IndustryMap,
    sessions: np.ndarray,
    ids: np.ndarray,
) -> IndustryPanel:
    """Each security's model industry on each session, from its SIC intervals."""
    names = industry_map.industries
    index_of = {name: i for i, name in enumerate(names)}
    t, n = len(sessions), len(ids)
    code = np.full((t, n), -1, dtype=np.int16)
    carried = np.zeros((t, n), bool)
    sic = classification.filter(pc.equal(classification["scheme"], "sic"))
    if sic.num_rows == 0:
        return IndustryPanel(names, code, carried)
    sid = sic["security_id"].to_numpy(zero_copy_only=False).astype(np.int64)
    start = np.asarray(sic["valid_from"].to_pylist(), dtype="datetime64[D]")
    codes = sic["code"].to_pylist()
    source = sic["knowledge_source"].to_pylist()
    column_of = {int(s): j for j, s in enumerate(ids.tolist())}
    order = np.lexsort((start, sid))
    for k in order:
        j = column_of.get(int(sid[k]))
        if j is None:
            continue
        raw = codes[k]
        rows = sessions >= start[k]
        if raw is None or not str(raw).isdigit():
            # An interval with no usable code: unclassified from its start, not the
            # previous code carried on.
            code[rows, j] = -1
            carried[rows, j] = False
            continue
        ff = sic_map.industry_of(int(raw))
        name = industry_map.model_industry.get(ff)
        if name is None:
            raise InputError(f"Fama-French industry {ff} has no model industry in the map")
        # Later intervals (sorted by start) overwrite earlier ones from their start on.
        code[rows, j] = index_of[name]
        carried[rows, j] = source[k] == "carried_back"
    return IndustryPanel(names, code, carried)
