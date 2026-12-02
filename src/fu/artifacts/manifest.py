"""The run manifest: fu's half of the contract with fafnir's factor loader.

The JSON Schema in ``schema/factor-manifest.schema.json`` is vendored from fafnir
(``doc/schemas/factor-manifest.schema.json``), where the original lives; a test in
each repository checks a fixture manifest against it (fu ADR 0006, fafnir ADR 0026).

Validation here has two parts. The schema checks shape. ``validate_manifest`` then
checks what a schema cannot say: dates are real dates in order, a run ends after it
starts, no output is listed twice, and a model run and a descriptor-only run each
carry the datasets they must.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from fu.errors import InputError

#: The contract version this fu writes and reads (the manifest's ``contract_version``).
CONTRACT_VERSION = 1

#: Datasets that only exist for a model: a descriptor-only run must not list them.
_MODEL_DATASETS = frozenset(
    {
        "exposure",
        "factor_return",
        "regression_stat",
        "factor_covariance",
        "index_level",
        "diagnostic",
    }
)


class ManifestError(InputError):
    """A manifest is unreadable or breaks the contract. ``problems`` lists every breach."""

    code = "manifest_invalid"

    def __init__(self, message: str, problems: list[str]) -> None:
        super().__init__(message, problems=problems)
        self.problems = problems


@cache
def manifest_schema() -> dict[str, Any]:
    """The vendored JSON Schema of the manifest, contract version 1."""
    text = (
        resources.files("fu.artifacts")
        .joinpath("schema/factor-manifest.schema.json")
        .read_text(encoding="utf-8")
    )
    schema: dict[str, Any] = json.loads(text)
    return schema


def _where(path: Any) -> str:
    parts = [str(p) for p in path]
    return "/".join(parts) if parts else "(top level)"


def _timestamp(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _semantic_problems(m: dict[str, Any]) -> list[str]:
    """Breaches the schema cannot express. Called only on a schema-valid manifest."""
    problems: list[str] = []

    def real_date(where: str, text: str) -> date | None:
        try:
            return date.fromisoformat(text)
        except ValueError:
            problems.append(f"{where}: {text!r} is not a calendar date")
            return None

    run_from = real_date("date_from", m["date_from"])
    run_to = real_date("date_to", m["date_to"])
    if run_from and run_to and run_from > run_to:
        problems.append(f"date_from {m['date_from']} is after date_to {m['date_to']}")

    try:
        if _timestamp(m["finished_at"]) < _timestamp(m["started_at"]):
            problems.append("finished_at is before started_at")
    except ValueError:
        problems.append("started_at or finished_at is not a real timestamp")

    seen: set[str] = set()
    datasets: set[str] = set()
    for i, out in enumerate(m["outputs"]):
        where = f"outputs/{i}"
        if out["path"] in seen:
            problems.append(f"{where}: path {out['path']!r} is listed twice")
        seen.add(out["path"])
        datasets.add(out["dataset"])
        out_from = real_date(f"{where}/date_from", out["date_from"])
        out_to = real_date(f"{where}/date_to", out["date_to"])
        if out_from and out_to and out_from > out_to:
            problems.append(f"{where}: date_from is after date_to")
        if run_from and run_to and out_from and out_to and (out_from < run_from or out_to > run_to):
            problems.append(f"{where}: its dates fall outside the run's date range")
        names = [c["name"] for c in out["columns"]]
        if len(names) != len(set(names)):
            problems.append(f"{where}: a column name is repeated")
        if out["dataset"] in ("descriptor", "exposure"):
            prefix = out["dataset"] + "/"
            if not out["path"].startswith(prefix):
                problems.append(f"{where}: a {out['dataset']} file must sit under {prefix}")
            for key in ("security_id", "date"):
                if key not in names:
                    problems.append(f"{where}: security-level file has no {key!r} column")

    if m["model"] is None:
        extra = sorted(datasets & _MODEL_DATASETS)
        if extra:
            problems.append(
                "a descriptor-only run (model is null) lists model datasets: " + ", ".join(extra)
            )
    else:
        model_dir = f"exposure/model={m['model']['model_id']}/"
        for i, out in enumerate(m["outputs"]):
            if out["dataset"] == "exposure" and not out["path"].startswith(model_dir):
                problems.append(f"outputs/{i}: an exposure file must sit under {model_dir}")
    return problems


def validate_manifest(manifest: Any) -> dict[str, Any]:
    """Return ``manifest`` if it honours the contract; raise ``ManifestError`` otherwise.

    Every breach is reported, not only the first.
    """
    validator = Draft202012Validator(manifest_schema())
    problems = sorted(
        f"{_where(e.absolute_path)}: {e.message}" for e in validator.iter_errors(manifest)
    )
    if not problems:
        problems = _semantic_problems(manifest)
    if problems:
        raise ManifestError(
            f"the manifest breaks the contract in {len(problems)} place(s)", problems
        )
    checked: dict[str, Any] = manifest
    return checked


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Read and validate a ``manifest.json``."""
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ManifestError(f"no manifest at {p}", [f"{p}: file not found"]) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot read the manifest at {p}", [f"{p}: {exc}"]) from exc
    return validate_manifest(raw)
