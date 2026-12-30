"""Regime runs and their artifacts (ADR 0012, decisions 8, 11 to 13, 16, 19 to 21;
EI-14.3).

A run as of ``T`` reads the model's input, the composite, as known at ``T`` (fafnir's
as-of read: every value available before ``T``, on the native grid, strict unless a
research run asks otherwise), estimates the model on the expanding window from the
model's start month to the last month the input has, and writes a run artifact under
fafnir's regime contract (``fu/artifacts/schema/regime-manifest.schema.json``):

- ``probability.parquet``: the filtered probability of each state for the reference
  month (the window's last month), as known at ``T``, with the parameters fitted at
  ``T``. Two rows. Nothing else: no smoothed probability, no earlier month's filtered
  probability (an in-sample path), and no probability of a later month (EI-R15).
- ``parameter.parquet``: the six estimated parameters and their standard errors. The
  staying probabilities are fitted parameters; nothing applies them forward.
- ``manifest.json``: the model document and hash, the input read and its digest, the
  window, the optimizer's record and the lineage of every read.

Refusals. An input the run cannot use is refused before estimation (exit 3): a month
inside the window with no value (fafnir's strict gap: a value that rests on a
``lag_rule`` vintage not yet published at ``T``, decision 16), fewer months than the
model's minimum, or a read without fafnir's decimal text. An estimate that fails a
refusal rule exits 4 with the optimizer's record and **no artifact** (decision 10).
A draft model runs only as ``research`` (decision 18), and only a research run may
read ``lag_rule`` values before their ``realtime_start`` (decision 16): its manifest
records the dated read and the count of rows it reached, which marks every row the run
wrote.

NBER dates are never read (decision 14). The run id is derived from what determines
the output (the model's hash, ``T``, the run type, the input read and its digest, fu's
version and commit), so the same inputs give the same run id and the same files, and a
run whose artifact exists writes nothing new.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import socket
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pyarrow as pa
from jsonschema import Draft202012Validator, FormatChecker

from fu.artifacts.registry import canonical_json, regime_manifest_schema
from fu.artifacts.writer import sha256_file, write_parquet
from fu.data import IndicatorRead
from fu.errors import InputError, OutputInvariantError, ReproductionMismatch, UsageError
from fu.regime.model import RegimeModelFile, check_document, switching_options
from fu.regime.switching import (
    PARAMETERS,
    STATES,
    StartRecord,
    SwitchingFit,
    SwitchingInputError,
    SwitchingRefused,
    fit_markov_switching,
    limit_outliers,
)
from fu.run import RUN_NAMESPACE, code_version


def contract_version(document: dict[str, Any]) -> int:
    """fafnir's contract version for a run of ``document``: 2 exactly when it limits
    outliers, so a model that does not writes the manifest and run id it always did."""
    return 2 if "outliers" in document else 1


RUN_TYPES = ("daily", "backfill", "research")

_PROBABILITY_SCHEMA = pa.schema(
    [
        ("as_of", pa.date32()),
        ("reference_month", pa.date32()),
        ("state", pa.string()),
        ("probability", pa.float64()),
    ]
)
_PARAMETER_SCHEMA = pa.schema(
    [("parameter", pa.string()), ("estimate", pa.float64()), ("standard_error", pa.float64())]
)


class WindowTooShort(InputError):
    """The window as of ``T`` has fewer months than the model's minimum: a run is refused
    (exit 3), and a backfill records the date as skipped."""


class RegimeSource(Protocol):
    """The reads a regime run makes (``fu.data``'s sources implement them)."""

    def indicators(
        self,
        codes: Any,
        *,
        mode: str | None = None,
        as_of: date | None = None,
        start: date | None = None,
        end: date | None = None,
        grid: str | None = None,
        transform: str = "level",
        include_lag_rule: bool = False,
    ) -> IndicatorRead: ...

    def indicator_vintage_dates(self, code: str) -> tuple[list[date], dict[str, Any]]: ...


# --------------------------------------------------------------------------------------
# The input


@dataclass(frozen=True)
class RegimeInput:
    """The input as known at ``T``: the months estimated on and what the read was."""

    months: tuple[date, ...]
    values: np.ndarray
    record: dict[str, Any]  # the manifest's ``input`` object
    lineage: dict[str, Any]


def _month(d: date) -> date:
    return date(d.year, d.month, 1)


def input_digest(rows: list[tuple[date, str | None]]) -> str:
    """fafnir's input digest (its ``doc/schemas/README.md``, "The input digest"): the
    sha256 of the canonical JSON of ``[[obs_date, value_exact], ...]`` in date order."""
    body = [[d.isoformat(), text] for d, text in sorted(rows, key=lambda r: r[0])]
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def read_input(
    source: RegimeSource, document: dict[str, Any], as_of: date, *, include_lag_rule: bool
) -> RegimeInput:
    """The model's input as known at ``as_of``, checked for estimation."""
    spec = document["input"]
    start = date.fromisoformat(document["window"]["start_month"])
    read = source.indicators(
        [spec["code"]],
        mode="as_of",
        as_of=as_of,
        start=start,
        grid="native",
        transform=spec["transform"],
        include_lag_rule=include_lag_rule,
    )
    table = read.table
    if "value_exact" not in table.column_names:
        raise InputError(
            "the input read carries no value_exact (fafnir's decimal text), which the "
            "regime contract's input digest is taken over"
        )
    rows = sorted(
        zip(
            table["obs_date"].to_pylist(),
            table["value"].to_pylist(),
            table["value_exact"].to_pylist(),
            table["realtime_start"].to_pylist(),
            table["dated_by_rule"].to_pylist(),
            table["strict_gap"].to_pylist(),
            table["derivation_version"].to_pylist(),
            strict=True,
        ),
        key=lambda r: r[0],
    )
    if not rows:
        raise InputError(f"{spec['code']} has no month from {start} as known at {as_of}")
    versions = {r[6] for r in rows}
    if versions != {spec["derivation_version"]}:
        raise InputError(
            f"{spec['code']} is served at derivation version(s) {sorted(versions)}, the model "
            f"reads version {spec['derivation_version']}: a new method is a new model version"
        )
    gaps = [r[0] for r in rows if r[5]]
    if gaps:
        raise InputError(
            f"{len(gaps)} month(s) of {spec['code']} rest on lag_rule values not yet published "
            f"at {as_of} (strict gaps, first {gaps[0]}); a research run may include them with "
            "--include-lag-rule, which marks the run (ADR 0012, decision 16)",
            months=[d.isoformat() for d in gaps[:24]],
        )
    valued = [i for i, r in enumerate(rows) if r[1] is not None]
    if not valued:
        raise InputError(f"{spec['code']} has no value from {start} as known at {as_of}")
    first, last = valued[0], valued[-1]
    holes = [rows[i][0] for i in range(first, last + 1) if rows[i][1] is None]
    if holes:
        raise InputError(
            f"{spec['code']} has no value for {len(holes)} month(s) inside the window "
            f"(first {holes[0]}); nothing is filled",
            months=[d.isoformat() for d in holes[:24]],
        )
    window = rows[first : last + 1]
    months = tuple(_month(r[0]) for r in window)
    if len(set(months)) != len(months) or any(
        (b.year * 12 + b.month) - (a.year * 12 + a.month) != 1
        for a, b in zip(months, months[1:], strict=False)
    ):
        raise InputError(f"{spec['code']} is not one value per consecutive month")
    if len(months) < document["window"]["min_months"]:
        raise WindowTooShort(
            f"the window as of {as_of} has {len(months)} months; the model's minimum is "
            f"{document['window']['min_months']}"
        )
    record = {
        "code": spec["code"],
        "derivation_version": spec["derivation_version"],
        "transform": spec["transform"],
        "grid": "native",
        "real_time": "dated" if include_lag_rule else "strict",
        "first_month": months[0].isoformat(),
        "last_month": months[-1].isoformat(),
        "months": len(months),
        "last_realtime_start": max(r[3] for r in rows).isoformat(),
        "dated_by_rule": sum(1 for r in rows if r[4]),
        "values_sha256": input_digest([(r[0], r[2]) for r in rows]),
    }
    return RegimeInput(
        months=months,
        values=np.array([float(r[1]) for r in window]),
        record=record,
        lineage=dict(read.lineage),
    )


def estimation_values(document: dict[str, Any], values: np.ndarray) -> np.ndarray:
    """The values the model is estimated and filtered on: the window as read, limited
    where the document says so (``outliers``)."""
    outliers = document.get("outliers")
    if outliers is None:
        return values
    try:
        return limit_outliers(values, float(outliers["max_robust_sd"]))
    except SwitchingInputError as exc:
        raise InputError(f"the input's outliers cannot be limited: {exc}") from exc


# --------------------------------------------------------------------------------------
# A run


@dataclass(frozen=True)
class RegimeRunResult:
    run_id: str
    artifact: Path
    new: bool
    manifest: dict[str, Any]


def _start_record(r: StartRecord) -> dict[str, Any]:
    finite = bool(np.isfinite(r.loglik))
    return {
        "index": r.index,
        "origin": r.origin,
        "success": r.success,
        "message": r.message,
        "iterations": r.iterations,
        "loglik": r.loglik if finite else None,
        "grad_norm": r.grad_norm if np.isfinite(r.grad_norm) else None,
    }


def _convergence(fit: SwitchingFit) -> dict[str, Any]:
    return {
        "status": "converged",
        "reason": None,
        "detail": None,
        "best_start": fit.best_start,
        "agreeing_starts": fit.n_agreeing,
        "loglik": fit.loglik,
        "grad_norm": fit.grad_norm,
        "starts": [_start_record(r) for r in fit.starts],
    }


def _check_run(model: RegimeModelFile, run_type: str, include_lag_rule: bool) -> None:
    if run_type not in RUN_TYPES:
        raise UsageError(f"run type is one of {', '.join(RUN_TYPES)}, not {run_type!r}")
    if model.status != "published" and run_type != "research":
        raise UsageError(
            f"{model.key} is a draft: a draft runs only as research (ADR 0012, decision 18); "
            "the owner publishes it first (fu regime publish --yes)"
        )
    if include_lag_rule and run_type != "research":
        raise UsageError(
            "only a research run may include lag_rule values before their realtime_start "
            "(ADR 0012, decision 16)"
        )


def _validate(manifest: dict[str, Any]) -> None:
    validator = Draft202012Validator(regime_manifest_schema(), format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(manifest), key=lambda e: list(e.absolute_path))
    if errors:
        raise OutputInvariantError(
            "the regime manifest does not meet fafnir's contract",
            problems=[
                f"{'/'.join(str(p) for p in e.absolute_path) or '(manifest)'}: {e.message}"
                for e in errors[:20]
            ],
        )


def _probability_table(fit: SwitchingFit, as_of: date, reference: date) -> pa.Table:
    last = fit.filtered[-1]
    return pa.table(
        {
            "as_of": [as_of, as_of],
            "reference_month": [reference, reference],
            "state": list(STATES),
            "probability": [float(last[0]), float(last[1])],
        },
        schema=_PROBABILITY_SCHEMA,
    )


def _parameter_table(fit: SwitchingFit) -> pa.Table:
    errors = fit.standard_errors.values
    return pa.table(
        {
            "parameter": list(PARAMETERS),
            "estimate": list(fit.params.as_tuple()),
            "standard_error": [None] * len(PARAMETERS) if errors is None else list(errors),
        },
        schema=_PARAMETER_SCHEMA,
    )


def _describe(path: Path, dataset: str, table: pa.Table) -> dict[str, Any]:
    return {
        "path": path.name,
        "dataset": dataset,
        "sha256": sha256_file(path),
        "row_count": table.num_rows,
        "columns": [{"name": f.name, "type": str(f.type)} for f in table.schema],
    }


def compute_regime(
    source: RegimeSource,
    model: RegimeModelFile,
    as_of: date,
    run_type: str,
    out: Path,
    *,
    include_lag_rule: bool = False,
    allow_dirty: bool = False,
) -> RegimeRunResult:
    """One regime run as of ``as_of``, published under ``out/<run_id>/``.

    Raises ``UsageError`` (exit 2) on a run the model's status or the options do not
    allow, ``InputError`` (exit 3) on an input it cannot use, and
    ``OutputInvariantError`` (exit 4) on a refused estimate, with the optimizer's record
    and no artifact.
    """
    _check_run(model, run_type, include_lag_rule)
    document = check_document(model.document)
    options = switching_options(document)
    fu_version, git_sha = code_version(allow_dirty)
    started = datetime.now(UTC)

    data = read_input(source, document, as_of, include_lag_rule=include_lag_rule)
    reference = data.months[-1]
    try:
        fit = fit_markov_switching(estimation_values(document, data.values), options)
    except SwitchingInputError as exc:
        raise InputError(f"the input as of {as_of} cannot be estimated: {exc}") from exc
    except SwitchingRefused as exc:
        raise OutputInvariantError(
            f"the estimate as of {as_of} is refused ({exc.reason}): {exc.detail}; no artifact "
            "is written (ADR 0012, decision 10)",
            reason=exc.reason,
            as_of=as_of.isoformat(),
            starts=[_start_record(r) for r in exc.starts],
        ) from exc

    fingerprint = {
        "kind": "regime",
        "contract_version": contract_version(document),
        "config_hash": model.config_hash,
        "model": model.key,
        "as_of": as_of.isoformat(),
        "run_type": run_type,
        "input": data.record,
        "fu_version": fu_version,
        "fu_git_sha": git_sha,
    }
    run_id = str(uuid.uuid5(RUN_NAMESPACE, canonical_json(fingerprint)))
    final = out / run_id
    if (final / "manifest.json").exists():
        held = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
        return RegimeRunResult(run_id, final, False, held)

    out.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=out))
    try:
        prob = _probability_table(fit, as_of, reference)
        params = _parameter_table(fit)
        write_parquet(prob, scratch / "probability.parquet")
        write_parquet(params, scratch / "parameter.parquet")
        months_at = (as_of.year * 12 + as_of.month) - (reference.year * 12 + reference.month)
        window = {
            "rule": "expanding",
            "first_month": data.record["first_month"],
            "last_month": data.record["last_month"],
            "months": data.record["months"],
        }
        manifest = {
            "contract_version": contract_version(document),
            "kind": "regime",
            "run_id": run_id,
            "run_type": run_type,
            "as_of": as_of.isoformat(),
            "reference_month": reference.isoformat(),
            "reference_age_months": months_at,
            "model": {
                "name": model.name,
                "version": model.version,
                "config_hash": model.config_hash,
                "document": document,
            },
            "input": data.record,
            "window": window,
            "convergence": _convergence(fit),
            "code": {"fu_version": fu_version, "fu_git_sha": git_sha},
            "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "finished_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "host": socket.gethostname(),
            "inputs": [data.lineage],
            "outputs": [
                _describe(scratch / "probability.parquet", "probability", prob),
                _describe(scratch / "parameter.parquet", "parameter", params),
            ],
        }
        _check_outputs(manifest, prob)
        _validate(manifest)
        (scratch / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        scratch.rename(final)
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise
    return RegimeRunResult(run_id, final, True, manifest)


def _check_outputs(manifest: dict[str, Any], prob: pa.Table) -> None:
    """The run's own invariants, before it is published (exit 4 otherwise)."""
    p = prob["probability"].to_pylist()
    problems = []
    if any(not (0.0 <= x <= 1.0) for x in p) or abs(sum(p) - 1.0) > 1e-12:
        problems.append(f"the probabilities {p} are not a distribution")
    if set(prob["reference_month"].to_pylist()) != {
        date.fromisoformat(manifest["reference_month"])
    }:
        problems.append("a row is dated other than the reference month")
    if date.fromisoformat(manifest["reference_month"]) >= date.fromisoformat(manifest["as_of"]):
        problems.append("the reference month is not before the as-of date")
    if problems:
        raise OutputInvariantError("the regime run's output is invalid", problems=problems)


# --------------------------------------------------------------------------------------
# Backfill


def backfill_dates(
    source: RegimeSource, document: dict[str, Any], date_from: date, date_to: date
) -> tuple[list[date], dict[str, Any]]:
    """The as-of dates in ``date_from``..``date_to`` at which the input's usable vintage
    changed: the day after each date a vintage of it became known (a value is usable as
    of dates after its ``available_on``; fafnir ADR 0032 section 3)."""
    if date_to < date_from:
        raise UsageError(f"end date {date_to} precedes start date {date_from}")
    known, lineage = source.indicator_vintage_dates(document["input"]["code"])
    days = sorted({d + timedelta(days=1) for d in known})
    return [d for d in days if date_from <= d <= date_to], lineage


def backfill_regime(
    source: RegimeSource,
    model: RegimeModelFile,
    date_from: date,
    date_to: date,
    run_type: str,
    out: Path,
    *,
    include_lag_rule: bool = False,
    allow_dirty: bool = False,
) -> dict[str, Any]:
    """One run per as-of date at which the input's usable vintage changed, resumably.

    The progress file ``out/regime-backfill.<config_hash[:12]>.json`` records each date
    done (its run id) or refused (the reason); a rerun skips them. A date whose window
    is shorter than the model's minimum is recorded as skipped. Raises
    ``OutputInvariantError`` (exit 4) at the end if any estimate was refused; every
    other date is still run.
    """
    _check_run(model, run_type, include_lag_rule)
    dates, lineage = backfill_dates(source, model.document, date_from, date_to)
    out.mkdir(parents=True, exist_ok=True)
    progress_path = out / f"regime-backfill.{model.config_hash[:12]}.json"
    progress: dict[str, Any] = {"model": model.key, "config_hash": model.config_hash, "dates": {}}
    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if progress.get("config_hash") != model.config_hash:
            raise InputError(f"{progress_path} is another model's progress")
    done: dict[str, Any] = progress["dates"]
    counts = {"run": 0, "existing": 0, "resumed": 0, "skipped": 0, "refused": 0}
    for day in dates:
        key = day.isoformat()
        if key in done and done[key]["outcome"] in ("run", "skipped"):
            counts["resumed"] += 1
            continue
        try:
            result = compute_regime(
                source,
                model,
                day,
                run_type,
                out,
                include_lag_rule=include_lag_rule,
                allow_dirty=allow_dirty,
            )
            done[key] = {"outcome": "run", "run_id": result.run_id}
            counts["run" if result.new else "existing"] += 1
        except WindowTooShort as exc:
            done[key] = {"outcome": "skipped", "reason": exc.message}
            counts["skipped"] += 1
        except OutputInvariantError as exc:
            done[key] = {"outcome": "refused", "reason": exc.message}
            counts["refused"] += 1
        progress_path.write_text(json.dumps(progress, indent=2, sort_keys=True) + "\n")
    report = {
        "model": model.key,
        "config_hash": model.config_hash,
        "dates": len(dates),
        "first": dates[0].isoformat() if dates else None,
        "last": dates[-1].isoformat() if dates else None,
        **counts,
        "progress": str(progress_path),
        "vintage_read": lineage.get("read"),
    }
    if counts["refused"]:
        refused = sorted(k for k, v in done.items() if v["outcome"] == "refused")
        raise OutputInvariantError(
            f"{counts['refused']} as-of date(s) refused; every other date ran",
            refused_dates=refused[:50],
            **report,
        )
    return report


# --------------------------------------------------------------------------------------
# Reproduction


def reproduce_regime(
    manifest_path: Path, source: RegimeSource, *, allow_dirty: bool = False
) -> dict[str, Any]:
    """Re-run a regime manifest's run from its model document and compare the files.

    The probabilities and parameters must agree within ``1e-9`` relative (the same tolerance
    as a factor run's); the input digest, the window and the reference month exactly.
    Raises :class:`ReproductionMismatch` (exit 6) otherwise.
    """
    import pyarrow.parquet as pq

    from fu.reproduce import RTOL, compare_tables

    original = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    _validate_input(original)
    m = original["model"]
    model = RegimeModelFile(
        name=m["name"], version=m["version"], document=m["document"], status="published"
    )
    if model.config_hash != m["config_hash"]:
        raise InputError("the manifest's model document does not hash to its config_hash")
    with tempfile.TemporaryDirectory(prefix="fu-regime-reproduce-") as scratch:
        again = compute_regime(
            source,
            model,
            date.fromisoformat(original["as_of"]),
            original["run_type"],
            Path(scratch),
            include_lag_rule=original["input"]["real_time"] == "dated",
            allow_dirty=allow_dirty,
        )
        problems: list[str] = []
        for key in ("input", "window", "reference_month"):
            if again.manifest[key] != original[key]:
                problems.append(f"{key} differs: {again.manifest[key]} vs {original[key]}")
        for name in ("probability.parquet", "parameter.parquet"):
            a = pq.read_table(Path(manifest_path).parent / name)
            b = pq.read_table(again.artifact / name)
            problems += compare_tables(a, b, name)
        report = {
            "manifest": str(manifest_path),
            "kind": "regime",
            "run_id": original["run_id"],
            "reproduced_run_id": again.run_id,
            "same_run_id": again.run_id == original["run_id"],
            "files_compared": 2,
            "tolerance_relative": RTOL,
        }
    if problems:
        raise ReproductionMismatch(
            f"the reproduced run differs from {original['run_id']}", problems=problems, **report
        )
    return report


def _validate_input(manifest: dict[str, Any]) -> None:
    validator = Draft202012Validator(regime_manifest_schema(), format_checker=FormatChecker())
    errors = list(validator.iter_errors(manifest))
    if errors:
        raise InputError(f"not a regime manifest under fafnir's contract: {errors[0].message}")
