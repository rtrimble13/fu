"""Re-running a published run from its manifest, and comparing (ADR 0006, decision 11).

``fu run reproduce`` recomputes the manifest's model, dates and run type against the
same input snapshot (and the same stored starting state, whose sha256 the manifest
records) into a scratch directory, then compares every output file with the original:

- identifiers, dates, flags, counts and strings must be identical;
- floating-point values must agree within ``1e-9`` relative (``|a - b| <= 1e-9 *
  max(|a|, |b|)``), and missing where the original is missing.

The ``run_id`` column is left out of the comparison and reported separately: it is
derived from the inputs and the code, so a different id says *why* outputs might
differ, while the comparison says whether they do.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from fu.artifacts import load_manifest
from fu.data import Source
from fu.diagnostics.factor import DEFAULT_DIAGNOSTICS, DiagnosticsConfig
from fu.errors import InputError, ReproductionMismatch
from fu.industries import IndustryMap, SicMap
from fu.library import model_hash
from fu.model import ModelConfig
from fu.run import compute_run

RTOL = 1e-9
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _key(path: str) -> str:
    return _UUID.sub("<run_id>", path)


def _floats(column: pa.ChunkedArray) -> np.ndarray:
    if pa.types.is_list(column.type):
        flat = column.combine_chunks().flatten()
        return np.asarray(flat.to_numpy(zero_copy_only=False), dtype=float)
    return np.asarray(column.to_numpy(zero_copy_only=False), dtype=float)


def compare_tables(a: pa.Table, b: pa.Table, label: str) -> list[str]:
    """Differences between two output tables, by the tolerance above."""
    problems: list[str] = []
    if a.schema.names != b.schema.names:
        return [f"{label}: columns differ: {a.schema.names} vs {b.schema.names}"]
    if a.num_rows != b.num_rows:
        return [f"{label}: {a.num_rows} rows vs {b.num_rows}"]
    for name in a.schema.names:
        if name == "run_id":
            continue
        x, y = a[name], b[name]
        kind = x.type.value_type if pa.types.is_list(x.type) else x.type
        if pa.types.is_floating(kind):
            if pa.types.is_list(x.type) and x.to_pylist() is not None:
                lx = [len(v) if v is not None else -1 for v in x.to_pylist()]
                ly = [len(v) if v is not None else -1 for v in y.to_pylist()]
                if lx != ly:
                    problems.append(f"{label}.{name}: list lengths differ")
                    continue
            u, v = _floats(x), _floats(y)
            both_nan = np.isnan(u) & np.isnan(v)
            close = (u == v) | (np.abs(u - v) <= RTOL * np.maximum(np.abs(u), np.abs(v)))
            bad = ~(both_nan | close)
            if bad.any():
                i = int(np.flatnonzero(bad)[0])
                problems.append(
                    f"{label}.{name}: {int(bad.sum())} values differ beyond {RTOL:g} "
                    f"relative (first at row {i}: {u[i]!r} vs {v[i]!r})"
                )
        elif not x.equals(y):
            problems.append(f"{label}.{name}: values differ")
    return problems


def reproduce(
    manifest_path: Path,
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    state_dir: Path,
    *,
    allow_dirty: bool = False,
) -> dict[str, Any]:
    """Re-run the manifest's run and compare; raise :class:`ReproductionMismatch` if it differs."""
    manifest_path = Path(manifest_path)
    original = load_manifest(manifest_path)
    if original["model"] is None:
        raise InputError("a descriptor-only run cannot be reproduced by this command yet")
    model = original["model"]
    config = replace(config, name=model["name"], version=model["version"])
    original_state = next((b for b in original["inputs"] if b["read"] == "fu_state"), None)
    # The thresholds the original was judged by are part of its identity: re-use them.
    recorded = next((b for b in original["inputs"] if b["read"] == "fu_diagnostics"), None)
    diagnostics = (
        DiagnosticsConfig.from_dict(recorded["sources"][0]["configuration"])
        if recorded is not None
        else DEFAULT_DIAGNOSTICS
    )
    # The configuration is compared before anything runs. A run that starts from stored
    # state would otherwise stop at the state's hash check (exit 3), not report the
    # mismatch the runbook promises (exit 6; the audit before M9, R2-8).
    given = model_hash(config, sic_map, industry_map)
    if given != model["config_hash"]:
        raise ReproductionMismatch(
            f"the reproduced run differs from {original['run_id']}: another configuration",
            problems=[
                f"the configuration hashes to {given}, the original to {model['config_hash']}"
            ],
            manifest=str(manifest_path),
            run_id=original["run_id"],
            reproduced_run_id=None,
            same_run_id=False,
            files_compared=0,
            tolerance_relative=RTOL,
        )
    with tempfile.TemporaryDirectory(prefix="fu-reproduce-") as scratch:
        result = compute_run(
            source,
            config,
            sic_map,
            industry_map,
            date.fromisoformat(original["date_from"]),
            date.fromisoformat(original["date_to"]),
            original["run_type"],
            Path(scratch),
            state_dir,
            allow_dirty=allow_dirty,
            write_state=False,
            diagnostics=diagnostics,
            start_state_sha256=(
                None if original_state is None else original_state["sources"][0].get("sha256")
            ),
        )
        again = result.manifest
        problems: list[str] = []
        if again["model"]["config_hash"] != model["config_hash"]:
            problems.append(
                f"the configuration hashes to {again['model']['config_hash']}, the original "
                f"to {model['config_hash']}"
            )
        new_state = next((b for b in again["inputs"] if b["read"] == "fu_state"), None)
        if (original_state is None) != (new_state is None) or (
            original_state is not None
            and new_state is not None
            and original_state["sources"][0].get("sha256") != new_state["sources"][0].get("sha256")
        ):
            problems.append("the stored starting state differs from the one the original read")
        theirs = {_key(o["path"]): o for o in original["outputs"]}
        ours = {_key(o["path"]): o for o in again["outputs"]}
        if set(theirs) != set(ours):
            problems.append(f"output files differ: {sorted(set(theirs) ^ set(ours))}")
        for key in sorted(set(theirs) & set(ours)):
            a = pq.read_table(manifest_path.parent / theirs[key]["path"])
            b = pq.read_table(result.artifact / ours[key]["path"])
            problems += compare_tables(a, b, key)
        report = {
            "manifest": str(manifest_path),
            "run_id": original["run_id"],
            "reproduced_run_id": result.run_id,
            "same_run_id": result.run_id == original["run_id"],
            "files_compared": len(set(theirs) & set(ours)),
            "tolerance_relative": RTOL,
        }
    if problems:
        raise ReproductionMismatch(
            f"the reproduced run differs from {original['run_id']}", problems=problems, **report
        )
    return report
