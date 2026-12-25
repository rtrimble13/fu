"""The state a run carries to the next one, kept by fu on disk (ADR 0006, amendment).

A day's factor returns need the previous session's exposures, the ESTU review carries
hysteresis, and the risk model and indices are recursive. So a run that does not start
on the model's first session starts from the state the previous run left as of the
session before it. That state is fu's own working data, not the warehouse's: it is
written by fu, read by fu, and recorded in the next run's manifest as an input with its
sha256, so a run stays traceable to everything it used.

Layout, one directory per model version and session::

    <state_dir>/<name>.<version>/<YYYY-MM-DD>/
      state.json            ESTU review, index levels, factor-risk sums, provenance
      cross_section.parquet the session's covered securities: final exposures,
                            industry, ESTU membership, market cap
      specific.parquet      per security decayed sums of squared specific returns
      departed.parquet      securities that left the coverage universe: the last
                            cross-section row of each, its specific risk and its age
                            in sessions, held for an imputed delisting return

A directory is written under a temporary name and renamed into place, and never edited
afterwards. Its sha256 is the hash of its files' hashes, in name order.

Generations
-----------
A recompute of sessions already computed (``fu backfill --recompute``; ADR 0006,
amendment 2026-12-25) leaves other states for the same dates. They go into a new
*generation* beside the earlier ones, which stay whole::

    <state_dir>/<name>.<version>/<YYYY-MM-DD>/          generation 1, the first
    <state_dir>/<name>.<version>/gen-<n>/generation.json
    <state_dir>/<name>.<version>/gen-<n>/<YYYY-MM-DD>/  generation n, from its first session

One generation holds each date: the newest whose first session is on or before it. So
the sessions before a recompute keep the chain they had, and every session from its
start on is read from it alone. A date it has not reached is missing, and a run that
needs it refuses; it never falls back to the generation being replaced.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from fu.artifacts.writer import sha256_file, write_parquet
from fu.errors import InputError
from fu.estimation import CrossSection
from fu.indices import IndexState
from fu.risk import FactorRiskState, SpecificRiskState
from fu.universe import EstuState

FILES = ("cross_section.parquet", "departed.parquet", "specific.parquet", "state.json")
STATE_VERSION = 2
GENERATION_FILE = "generation.json"
_GENERATION_DIR = re.compile(r"gen-([1-9][0-9]*)")


@dataclass
class Departed:
    """Securities that left the coverage universe, each with its last covered row.

    A delisted security's imputed return lands when the delisting is known (ADR 0003,
    amendment), which can be after it left the coverage universe. Its last row is kept
    here, aged in sessions, so that return still meets the exposures, cap and ESTU
    membership it last had (the audit before M9, finding C1). Nothing in a row is dated
    after the session it was covered on.
    """

    rows: CrossSection
    vol: np.ndarray  # specific risk at the row's close
    age: np.ndarray  # int: sessions since the row's close

    @staticmethod
    def empty(n_styles: int) -> Departed:
        return Departed(
            CrossSection(
                np.zeros(0, np.int64),
                np.zeros((0, n_styles)),
                np.zeros(0, int),
                np.zeros(0, bool),
                np.zeros(0),
            ),
            np.zeros(0),
            np.zeros(0, np.int64),
        )


@dataclass
class RunState:
    """Everything a run carries forward, as of the close of ``as_of``."""

    model_key: str  # <name>.<version>
    config_hash: str
    as_of: date
    estu: EstuState
    cross_section: CrossSection
    style_codes: tuple[str, ...]
    factor_risk: FactorRiskState
    specific: SpecificRiskState
    index: IndexState
    produced_by: str  # the run_id that wrote it
    departed: Departed | None = None


@dataclass(frozen=True)
class Generation:
    """One chain of states of a model version (see the module's text)."""

    number: int
    first_session: date | None  # None: the first generation, which holds every date
    config_hash: str | None = None

    def holds(self, as_of: date) -> bool:
        return self.first_session is None or self.first_session <= as_of


FIRST_GENERATION = Generation(1, None)


def generations(state_dir: Path, model_key: str) -> list[Generation]:
    """The model version's generations, oldest first.

    A ``gen-<n>`` directory without its ``generation.json`` is a recompute that was
    stopped before its first chunk was stored: it holds nothing and is not one yet.
    """
    found = [FIRST_GENERATION]
    root = Path(state_dir) / model_key
    for directory in root.iterdir() if root.is_dir() else ():
        match = _GENERATION_DIR.fullmatch(directory.name)
        if match is None or not (directory / GENERATION_FILE).exists():
            continue
        doc = json.loads((directory / GENERATION_FILE).read_text(encoding="utf-8"))
        number = int(match.group(1))
        if doc.get("generation") != number or doc.get("model_key") != model_key:
            raise InputError(f"{directory / GENERATION_FILE} describes another generation")
        found.append(
            Generation(number, date.fromisoformat(doc["first_session"]), doc["config_hash"])
        )
    return sorted(found, key=lambda g: g.number)


def generation_of(state_dir: Path, model_key: str, as_of: date) -> Generation:
    """The generation that holds ``as_of``: the newest that starts on or before it."""
    return [g for g in generations(state_dir, model_key) if g.holds(as_of)][-1]


def _generation_dir(state_dir: Path, model_key: str, generation: Generation) -> Path:
    root = Path(state_dir) / model_key
    return root if generation.number == 1 else root / f"gen-{generation.number}"


def _dir(
    state_dir: Path, model_key: str, as_of: date, generation: Generation | None = None
) -> Path:
    held_by = generation or generation_of(state_dir, model_key, as_of)
    return _generation_dir(state_dir, model_key, held_by) / as_of.isoformat()


def relation(state_dir: Path, directory: Path) -> str:
    """How a manifest names the stored state in ``directory``."""
    return f"fu-state:{directory.relative_to(state_dir).as_posix()}"


def _last_stored(state_dir: Path, model_key: str, generation: Generation) -> date | None:
    root = _generation_dir(state_dir, model_key, generation)
    days = [
        date.fromisoformat(p.parent.name)
        for p in root.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]/state.json")
    ]
    return max(days, default=None)


def next_generation(
    state_dir: Path, model_key: str, first_session: date, config_hash: str
) -> Generation:
    """The generation a recompute from ``first_session`` starts; nothing is written.

    Refused where there is nothing to recompute, and where the states it would replace
    are another configuration's (the audit before M9, R2-1).
    """
    known = generations(state_dir, model_key)
    held = [(g, _last_stored(state_dir, model_key, g)) for g in known]
    replaced = [(g, last) for g, last in held if last is not None and last >= first_session]
    if not replaced:
        raise InputError(
            f"nothing to recompute: {state_dir} holds no state of {model_key} on or after "
            f"{first_session}; run the backfill without --recompute"
        )
    generation, last = replaced[-1]
    path = _generation_dir(state_dir, model_key, generation) / last.isoformat() / "state.json"
    stored = json.loads(path.read_text(encoding="utf-8"))["config_hash"]
    if stored != config_hash:
        raise InputError(
            f"the state as of {last} in {state_dir} was written for configuration {stored}, "
            f"not this one ({config_hash}), under the same name and version {model_key}: a "
            "recompute replaces the runs of one configuration, never another's"
        )
    return Generation(known[-1].number + 1, first_session, config_hash)


def state_sha256(directory: Path) -> str:
    digest = hashlib.sha256()
    for name in FILES:
        digest.update(f"{name}:{sha256_file(directory / name)}\n".encode())
    return digest.hexdigest()


def exists(state_dir: Path, model_key: str, as_of: date) -> bool:
    return (_dir(state_dir, model_key, as_of) / "state.json").exists()


@dataclass
class StagedState:
    """A state written beside its final place and checked, but not yet in place.

    :func:`stage` refuses, before anything is published, a state that differs from one
    already stored for the date; :func:`commit` then moves it into place. A run stages
    its state before it publishes its artifact, so it never publishes and then fails
    on its state.
    """

    partial: Path
    final: Path
    digest: str
    already_stored: bool
    begins: dict[str, Any] | None = None  # the generation.json of a generation it starts


def save(state_dir: Path, state: RunState) -> tuple[Path, str]:
    """Write ``state`` atomically; an existing directory for the date must be identical."""
    return commit(stage(state_dir, state))


def discard(staged: StagedState) -> None:
    """Drop a staged state that will not be committed (its run did not publish)."""
    if staged.partial.exists():
        shutil.rmtree(staged.partial)


def commit(staged: StagedState) -> tuple[Path, str]:
    """Move a staged state into place; an identical stored state is kept as it is."""
    if staged.already_stored:
        return staged.final, staged.digest
    if staged.begins is not None:
        _begin(staged.final.parent, staged.begins)
    staged.partial.rename(staged.final)
    return staged.final, staged.digest


def _begin(directory: Path, doc: dict[str, Any]) -> None:
    """Record a new generation, whole or not at all, and never over an existing one."""
    partial = directory / f".{GENERATION_FILE}.partial"
    partial.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        os.link(partial, directory / GENERATION_FILE)
    except FileExistsError as exc:
        raise InputError(
            f"{directory} was started by another recompute while this one ran"
        ) from exc
    finally:
        partial.unlink()


def stage(state_dir: Path, state: RunState, begins: Generation | None = None) -> StagedState:
    """Write ``state`` beside its final place and check it against any stored state.

    ``begins`` is the new generation this state is the first of; it exists from
    :func:`commit` on. Otherwise the state goes to the generation that holds its date.

    Raises :class:`InputError` if a different state is already stored for the date in
    that generation; nothing is left behind in that case.
    """
    final = _dir(state_dir, state.model_key, state.as_of, begins)
    partial = final.with_name(f".{final.name}.partial")
    if partial.exists():
        shutil.rmtree(partial)
    partial.mkdir(parents=True)
    xs = state.cross_section
    columns: dict[str, Any] = {"security_id": pa.array(xs.ids, pa.int64())}
    for j, code in enumerate(state.style_codes):
        columns[code] = pa.array(xs.exposures[:, j], pa.float64())
    columns["industry"] = pa.array(xs.industry.astype(np.int32), pa.int32())
    columns["in_estu"] = pa.array(xs.in_estu, pa.bool_())
    columns["cap"] = pa.array(xs.cap, pa.float64())
    write_parquet(pa.table(columns), partial / "cross_section.parquet")
    dep = state.departed or Departed.empty(len(state.style_codes))
    dcols: dict[str, Any] = {"security_id": pa.array(dep.rows.ids, pa.int64())}
    for j, code in enumerate(state.style_codes):
        dcols[code] = pa.array(dep.rows.exposures[:, j], pa.float64())
    dcols["industry"] = pa.array(dep.rows.industry.astype(np.int32), pa.int32())
    dcols["in_estu"] = pa.array(dep.rows.in_estu, pa.bool_())
    dcols["cap"] = pa.array(dep.rows.cap, pa.float64())
    dcols["specific_risk"] = pa.array(dep.vol, pa.float64())
    dcols["age"] = pa.array(dep.age.astype(np.int64), pa.int64())
    write_parquet(pa.table(dcols), partial / "departed.parquet")
    sp = state.specific
    write_parquet(
        pa.table(
            {
                "security_id": pa.array(sp.ids, pa.int64()),
                "sums": pa.array(sp.sums, pa.float64()),
                "weights": pa.array(sp.weights, pa.float64()),
                "counts": pa.array(sp.counts, pa.int64()),
            }
        ),
        partial / "specific.parquet",
    )
    fr = state.factor_risk
    doc = {
        "state_version": STATE_VERSION,
        "model_key": state.model_key,
        "config_hash": state.config_hash,
        "as_of": state.as_of.isoformat(),
        "produced_by": state.produced_by,
        "style_codes": list(state.style_codes),
        "estu": {
            "review_date": None if state.estu.review_date is None else str(state.estu.review_date),
            "members": sorted(int(m) for m in state.estu.members),
        },
        "index": {"codes": list(state.index.codes), "levels": state.index.levels.tolist()},
        "factor_risk": {
            "codes": list(fr.codes),
            "sums": fr.sums.tolist(),
            "weight": fr.weight,
            "count": fr.count,
        },
    }
    (partial / "state.json").write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
    digest = state_sha256(partial)
    if final.exists():
        shutil.rmtree(partial)
        if state_sha256(final) != digest:
            raise InputError(
                f"a different state is already stored for {state.model_key} as of "
                f"{state.as_of}; states are never overwritten (remove it deliberately)"
            )
        return StagedState(partial, final, digest, already_stored=True)
    if begins is None:
        return StagedState(partial, final, digest, already_stored=False)
    assert begins.first_session is not None
    doc = {
        "generation": begins.number,
        "model_key": state.model_key,
        "first_session": begins.first_session.isoformat(),
        "config_hash": begins.config_hash,
    }
    return StagedState(partial, final, digest, already_stored=False, begins=doc)


def locate(state_dir: Path, model_key: str, as_of: date, sha256: str | None = None) -> Path:
    """The directory of the state as of ``as_of``.

    With ``sha256``, the state with that hash in whichever generation has it: a
    reproduction starts from the state its original read, which a recompute may have
    replaced since. Without a match, or without ``sha256``, the generation that holds
    the date.
    """
    if sha256 is not None:
        for generation in generations(state_dir, model_key):
            directory = _dir(state_dir, model_key, as_of, generation)
            if (directory / "state.json").exists() and state_sha256(directory) == sha256:
                return directory
    return _dir(state_dir, model_key, as_of)


def load(
    state_dir: Path, model_key: str, as_of: date, sha256: str | None = None
) -> tuple[RunState, str]:
    """The stored state as of ``as_of`` (:func:`locate`), and its sha256."""
    directory = locate(state_dir, model_key, as_of, sha256)
    if not (directory / "state.json").exists():
        generation = generation_of(state_dir, model_key, as_of)
        why = ""
        if generation.number > 1:
            reached = _last_stored(state_dir, model_key, generation) or "no session"
            why = (
                f". Generation {generation.number} recomputes this version from "
                f"{generation.first_session} and has reached "
                f"{reached}: continue it with fu backfill (without --recompute) up to {as_of}"
            )
        raise InputError(
            f"no stored state for {model_key} as of {as_of}: a run that does not start on "
            "the model's first session needs the state the run before it left "
            f"(looked in {directory}){why}"
        )
    doc = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    if doc.get("state_version") != STATE_VERSION:
        raise InputError(f"{directory}: state version {doc.get('state_version')} is not readable")
    codes = tuple(doc["style_codes"])
    t = pq.read_table(directory / "cross_section.parquet")
    xs = CrossSection(
        ids=t["security_id"].to_numpy().astype(np.int64),
        exposures=np.column_stack([t[c].to_numpy(zero_copy_only=False) for c in codes])
        if codes
        else np.zeros((t.num_rows, 0)),
        industry=t["industry"].to_numpy().astype(int),
        in_estu=t["in_estu"].to_numpy(zero_copy_only=False).astype(bool),
        cap=t["cap"].to_numpy(),
    )
    d = pq.read_table(directory / "departed.parquet")
    departed = Departed(
        CrossSection(
            ids=d["security_id"].to_numpy().astype(np.int64),
            exposures=np.column_stack([d[c].to_numpy(zero_copy_only=False) for c in codes])
            if codes
            else np.zeros((d.num_rows, 0)),
            industry=d["industry"].to_numpy().astype(int),
            in_estu=d["in_estu"].to_numpy(zero_copy_only=False).astype(bool),
            cap=d["cap"].to_numpy(),
        ),
        d["specific_risk"].to_numpy(zero_copy_only=False).astype(float),
        d["age"].to_numpy().astype(np.int64),
    )
    s = pq.read_table(directory / "specific.parquet")
    specific = SpecificRiskState(
        ids=s["security_id"].to_numpy().astype(np.int64),
        sums=s["sums"].to_numpy().copy(),
        weights=s["weights"].to_numpy().copy(),
        counts=s["counts"].to_numpy().astype(np.int64).copy(),
    )
    fr = doc["factor_risk"]
    review = doc["estu"]["review_date"]
    state = RunState(
        model_key=doc["model_key"],
        config_hash=doc["config_hash"],
        as_of=date.fromisoformat(doc["as_of"]),
        estu=EstuState(
            None if review is None else np.datetime64(review, "D"),
            frozenset(int(m) for m in doc["estu"]["members"]),
        ),
        cross_section=xs,
        style_codes=codes,
        factor_risk=FactorRiskState(
            tuple(fr["codes"]),
            np.asarray(fr["sums"], float).reshape(len(fr["codes"]), len(fr["codes"])),
            float(fr["weight"]),
            int(fr["count"]),
        ),
        specific=specific,
        index=IndexState(tuple(doc["index"]["codes"]), np.asarray(doc["index"]["levels"], float)),
        produced_by=doc["produced_by"],
        departed=departed,
    )
    return state, state_sha256(directory)
