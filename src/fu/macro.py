"""The ``fu macro`` commands: inputs read, diagnostics called, research outputs written.

ADR 0011 (decisions 8 to 16, and its amendment for EI-7.5 and 7.6). This module is the
glue between the reads and the macro layer, as :mod:`fu.run` is for a run: it reads the
indicators through :mod:`fu.data` (on fafnir's month-end grid, in the mode the command
states), the calendar (the rates read, the sessions the model estimates on) and the
factor returns (from run artifacts, or through duk's factor-return read), passes frames
to :mod:`fu.diagnostics.macro`, and writes what it returns to ``--out``: Parquet tables,
``summary.json``, ``provenance.json`` (the fu version and commit, every read's lineage
block, the read mode, every parameter and the bootstrap's seed), and Markdown with
``--report``.

These are research outputs, not run artifacts: fafnir does not load them, and nothing
here writes a manifest. The tables and the summary are a deterministic function of the
inputs and parameters: the same inputs and seed give the same bytes. ``provenance.json``
also holds each read's lineage block as fafnir sent it, whose ``read_at`` is the time
of the read.
"""

from __future__ import annotations

import json
import math
import operator
import shutil
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from fu._planned import planned
from fu.artifacts.reader import RunArtifact
from fu.artifacts.writer import ROW_GROUP, write_parquet
from fu.data import INDICATOR_TRANSFORMS, parse_model_spec
from fu.diagnostics import macro as mm
from fu.errors import FuError, InputError, UsageError

#: Exposure-file columns that are not a style (the same list ``fu factor evaluate`` uses).
_NOT_STYLES = {
    "security_id",
    "date",
    "industry_code",
    "industry_carried_back",
    "in_estu",
    "market_cap",
    "imputed",
    "total_return",
    "return_imputed",
    "regression_weight",
    "specific_return",
    "specific_risk",
    "specific_risk_structural",
    "covered",
    "run_id",
}
_COMPARISONS: dict[str, Callable[[Any, Any], Any]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------
def parse_lags(text: str) -> int | str:
    if text == "nw1994":
        return text
    try:
        value = int(text)
    except ValueError as exc:
        raise UsageError(f"--lags is a non-negative integer or nw1994, not {text!r}") from exc
    if value < 0:
        raise UsageError(f"--lags is a non-negative integer or nw1994, not {text!r}")
    return value


def bootstrap(seed: int, block_length: float, n_boot: int) -> mm.Bootstrap:
    if seed < 0:
        raise UsageError("--seed is a non-negative integer")
    if not math.isfinite(block_length) or block_length < 1:
        raise UsageError("--block-length is a mean block length of at least 1 month")
    if n_boot < 99:
        raise UsageError("--n-boot is at least 99 resamples")
    return mm.Bootstrap(seed=seed, block_length=float(block_length), n_boot=n_boot)


def parse_horizons(text: str) -> list[int]:
    try:
        hs = [int(h) for h in text.split(",") if h.strip()]
    except ValueError as exc:
        raise UsageError(f"--horizons {text!r}: expected whole months like 1,3,12") from exc
    if not hs or min(hs) < 1 or len(set(hs)) != len(hs):
        raise UsageError(f"--horizons {text!r}: distinct positive whole months, like 1,3,12")
    return sorted(hs)


def indicators(text: str) -> tuple[mm.IndicatorSpec, ...]:
    return mm.parse_indicators(text, INDICATOR_TRANSFORMS)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def _code() -> dict[str, Any]:
    """fu's version and commit; whether the checkout had uncommitted changes."""
    from fu.run import code_version

    try:
        version, sha = code_version(allow_dirty=False)
        dirty = False
    except FuError:
        version, sha = code_version(allow_dirty=True)
        dirty = True
    return {"fu_version": version, "fu_git_sha": sha, "checkout_dirty": dirty}


def prepare_out(out: str | Path) -> Path:
    """``--out``: a directory that does not exist or is empty. Outputs are written
    beside it under ``.NAME.partial`` and renamed into place at the end, so a refused
    or failed command leaves no half-written outputs behind."""
    path = Path(out)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise UsageError(f"--out {path} exists and is not an empty directory")
    shutil.rmtree(staging(path), ignore_errors=True)  # a failed attempt's; nothing published
    return path


def staging(out: Path) -> Path:
    return out.parent / f".{out.name}.partial"


def months_in(start: date, end: date) -> list[date]:
    if end < start:
        raise UsageError(f"--to {end} precedes --from {start}")
    months = mm.whole_months(start, end)
    if not months:
        raise UsageError(f"no whole calendar month lies between {start} and {end}")
    return months


@dataclass
class Calendar:
    sessions: list[date]
    lineage: dict[str, Any]

    @property
    def by_month(self) -> dict[date, list[date]]:
        out: dict[date, list[date]] = {}
        for d in self.sessions:
            out.setdefault(mm.month_end(d), []).append(d)
        return out

    @property
    def last_sessions(self) -> dict[date, date]:
        return {m: days[-1] for m, days in self.by_month.items()}


def read_calendar(source: Any, start: date, end: date) -> Calendar:
    """The model's sessions: the rates read, as a run takes its calendar."""
    read = source.rates(start, end)
    days = sorted(set(read.table["date"].to_pylist()))
    if not days:
        raise InputError(f"the calendar has no session between {start} and {end}")
    return Calendar(days, read.lineage)


@dataclass
class FactorReturns:
    daily: pd.DataFrame  # date, factor_code, factor_return
    provenance: dict[str, Any]
    artifacts: list[RunArtifact] = field(default_factory=list)


def factor_returns_from_artifacts(paths: Sequence[str], start: date, end: date) -> FactorReturns:
    """Factor returns from run artifacts of one model version whose ranges do not
    overlap; refused otherwise (exit 3)."""
    arts = [RunArtifact.open(p) for p in paths]
    models = {
        (
            (a.manifest.get("model") or {}).get("name"),
            (a.manifest.get("model") or {}).get("version"),
            (a.manifest.get("model") or {}).get("config_hash"),
        )
        for a in arts
    }
    if len(models) != 1:
        raise InputError(
            "the run artifacts name more than one model version: "
            + "; ".join(f"{n}@{v} ({h})" for n, v, h in sorted(models, key=str))
        )
    if len({a.run_id for a in arts}) != len(arts):
        raise InputError("a run artifact is named twice")
    arts.sort(key=lambda a: (a.manifest["date_from"], a.run_id))
    for a, b in zip(arts, arts[1:], strict=False):
        if b.manifest["date_from"] <= a.manifest["date_to"]:
            raise InputError(
                f"run artifacts {a.run_id} ({a.manifest['date_from']} to "
                f"{a.manifest['date_to']}) and {b.run_id} ({b.manifest['date_from']} to "
                f"{b.manifest['date_to']}) overlap: which run's returns stand is fafnir's "
                "current-run rule, so read the stored returns with --model instead"
            )
    frames = []
    for a in arts:
        f = a.small("factor_return")
        f = f[(f["date"] >= start) & (f["date"] <= end)]
        frames.append(f[["date", "factor_code", "factor_return"]])
    daily = pd.concat(frames, ignore_index=True)
    name, version, config_hash = next(iter(models))
    provenance = {
        "source": "run artifacts",
        "model": {"name": name, "version": version, "config_hash": config_hash},
        "runs": [
            {
                "run_id": a.run_id,
                "path": str(a.path),
                "date_from": a.manifest["date_from"],
                "date_to": a.manifest["date_to"],
                "fu_version": (a.manifest.get("code") or {}).get("fu_version"),
                "fu_git_sha": (a.manifest.get("code") or {}).get("fu_git_sha"),
            }
            for a in arts
        ],
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    }
    return FactorReturns(daily, provenance, arts)


def factor_returns_from_duk(source: Any, model: str, start: date, end: date) -> FactorReturns:
    read = source.factor_returns(model, start, end)
    t = read.table
    daily = pd.DataFrame(
        {
            "date": t["trade_date"].to_pylist(),
            "factor_code": t["factor_code"].to_pylist(),
            "factor_return": t["factor_return"].to_numpy(zero_copy_only=False),
        }
    )
    return FactorReturns(daily, {"source": "duk factor_returns", "lineage": read.lineage})


def factor_returns_input(
    source: Any,
    artifacts: Sequence[str] | None,
    model: str | None,
    start: date,
    end: date,
    factors: Sequence[str] | None,
) -> FactorReturns:
    if bool(artifacts) == bool(model):
        raise UsageError("name the factor returns once: --artifact RUN ... or --model NAME@VERSION")
    if model:
        parse_model_spec(model)
        fr = factor_returns_from_duk(source, model, start, end)
    else:
        assert artifacts
        fr = factor_returns_from_artifacts(artifacts, start, end)
    if factors:
        unknown = sorted(set(factors) - set(fr.daily["factor_code"]))
        if unknown:
            raise InputError(f"no returns of factor(s) {', '.join(unknown)} in the range")
        fr.daily = fr.daily[fr.daily["factor_code"].isin(set(factors))].reset_index(drop=True)
        fr.provenance["factors"] = sorted(factors)
    if fr.daily.empty:
        raise InputError(f"no factor returns between {start} and {end}")
    dup = fr.daily.duplicated(["date", "factor_code"])
    if dup.any():
        raise InputError("two returns of one factor on one session")
    return fr


def monthly_returns(
    fr: FactorReturns, calendar: Calendar, months: Sequence[date]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    return mm.monthly_factor_returns(fr.daily, calendar.sessions, months)


def read_indicators(
    source: Any,
    specs: Sequence[mm.IndicatorSpec],
    mode: str,
    start: date,
    end: date,
    include_lag_rule: bool,
    months: Sequence[date],
    last_sessions: dict[date, date] | None,
) -> mm.MonthlyIndicators:
    """Indicators on the month-end grid, one read per transform, as known in ``mode``
    (``real_time`` or ``latest``)."""
    reads = []
    for transform in sorted({s.transform for s in specs}):
        codes = [s.code for s in specs if s.transform == transform]
        reads.append(
            source.indicators(
                codes,
                mode=mode,
                grid="month_end",
                start=start,
                end=end,
                transform=transform,
                include_lag_rule=include_lag_rule,
            )
        )
    panel = mm.monthly_indicators(reads, specs, months, last_sessions)
    panel.summaries = [{**dict(r.summary), "lineage": r.lineage} for r in reads]
    return panel


def read_label(
    source: Any,
    code: str,
    start: date,
    end: date,
    months: Sequence[date],
    last_sessions: dict[date, date] | None,
) -> mm.MonthlyIndicators:
    """An NBER label, latest (revised) on the month-end grid: ex post (decision 13)."""
    if code not in mm.LABEL_CODES:
        raise UsageError(f"--nber is one of {', '.join(mm.LABEL_CODES)}, not {code!r}")
    read = source.indicators(
        [code], mode="latest", grid="month_end", start=start, end=end, transform="level"
    )
    spec = mm.IndicatorSpec(code, "level")
    panel = mm.monthly_indicators([read], [spec], months, last_sessions)
    panel.summaries = [{**dict(read.summary), "lineage": read.lineage}]
    vals = panel.values[spec.key].dropna()
    if not vals.isin([0.0, 1.0]).all():
        raise InputError(f"{code} holds a value other than 0 or 1: it is not a recession label")
    panel.label = f"{read.summary['label']}; {mm.EX_POST}"
    return panel


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------
def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_plain(v) for v in value.tolist()]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
    return value


def _table(frame: pd.DataFrame) -> pa.Table:
    return pa.Table.from_pandas(frame, preserve_index=False).replace_schema_metadata(None)


def write_outputs(
    out: Path,
    tables: dict[str, pd.DataFrame],
    summary: dict[str, Any],
    provenance: dict[str, Any],
    report: str | None,
    report_text: str,
    dry_run: bool = False,
) -> list[str]:
    """Write the outputs beside ``out`` and rename them into place; with ``dry_run``,
    everything is computed and written to the staging directory, which is then
    removed: the files listed are the ones a run would publish."""
    work = staging(out)
    work.mkdir(parents=True, exist_ok=True)
    for name, frame in tables.items():
        write_parquet(_table(frame), work / f"{name}.parquet")
    (work / "summary.json").write_text(
        json.dumps(_plain(summary), indent=2, sort_keys=True, allow_nan=False) + "\n", "utf-8"
    )
    (work / "provenance.json").write_text(
        json.dumps(_plain(provenance), indent=2, sort_keys=True, allow_nan=False) + "\n", "utf-8"
    )
    files = sorted(p.name for p in work.iterdir())
    if dry_run:
        shutil.rmtree(work)
        return files
    if out.exists():
        out.rmdir()  # empty: prepare_out checked
    work.rename(out)
    if report:
        Path(report).write_text(report_text, encoding="utf-8")
    return files


def _provenance(command: str, parameters: dict[str, Any], **reads: Any) -> dict[str, Any]:
    return {
        "command": f"fu macro {command}",
        **_code(),
        "kind": "research output (ADR 0011, decision 15): not a run artifact; fafnir does "
        "not load it",
        "parameters": parameters,
        "reads": reads,
    }


def _fmt(v: Any) -> str:
    v = _plain(v)
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def _md_table(frame: pd.DataFrame, columns: Sequence[str]) -> list[str]:
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for _, row in frame.iterrows():
        lines.append("| " + " | ".join(_fmt(row[c]) for c in columns) + " |")
    return lines


def _header(title: str, summary: dict[str, Any]) -> list[str]:
    lines = [f"# {title}", "", f"- Read mode: {summary.get('read_mode')}"]
    if summary.get("lag_rule_included"):
        lines.append("- **Built on lag_rule values before their realtime_start (dated_by_rule)**")
    if "alignment" in summary:
        lines.append(f"- Alignment: {summary['alignment']}")
    return lines


def _result(
    out: Path, files: list[str], summary: dict[str, Any], report: str | None, dry_run: bool
) -> dict[str, Any]:
    return {
        "out": str(out),
        "files": files,
        "report": None if dry_run else report,
        "dry_run": dry_run,
        "summary": _plain(summary),
    }


def _check_include(include_lag_rule: bool, panel: mm.MonthlyIndicators) -> None:
    if include_lag_rule != panel.include_lag_rule:  # pragma: no cover - a defect
        raise InputError("the read did not honour --include-lag-rule")


# ---------------------------------------------------------------------------
# fu macro series
# ---------------------------------------------------------------------------
def series(
    source: Any,
    specs: Sequence[mm.IndicatorSpec],
    *,
    mode: str,
    as_of: date | None,
    start: date,
    end: date,
    include_lag_rule: bool,
    nber: str | None,
    out: str,
    report: str | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """The indicators' own properties (decision 15): ADF, KPSS, the AR(1) half-life,
    Bai-Perron breaks (HAC-robust, with the non-robust result beside them as a labelled
    secondary result) and, with ``nber``, Harding-Pagan
    concordance with NBER's dates (ex post). Real time and latest are on the month-end
    grid; as of a date is the native grid, the only one fafnir serves as of a date."""
    target = prepare_out(out)
    if end < start:
        raise UsageError(f"--to {end} precedes --from {start}")
    if nber and mode == "as_of":
        raise UsageError(
            "--nber compares month-end states: use --real-time or --latest (the month-end "
            "grid); an as-of read is on the native grid"
        )
    per_key: dict[str, tuple[pd.Series, pd.DataFrame, pd.DataFrame]] = {}
    reads_prov: list[dict[str, Any]] = []
    label = ""
    if mode in ("real_time", "latest"):
        months = months_in(start, end)
        panel = read_indicators(source, specs, mode, start, end, include_lag_rule, months, None)
        label = panel.label
        reads_prov = panel.summaries
        for s in specs:
            per_key[s.key] = (
                panel.values[s.key],
                panel.vintage_source[[s.key]],
                panel.dated_by_rule[[s.key]],
            )
    else:
        for transform in sorted({s.transform for s in specs}):
            codes = [s.code for s in specs if s.transform == transform]
            read = source.indicators(
                codes,
                mode="as_of",
                as_of=as_of,
                start=start,
                end=end,
                transform=transform,
                include_lag_rule=include_lag_rule,
            )
            label = read.summary["label"]
            reads_prov.append({**dict(read.summary), "lineage": read.lineage})
            rows = read.table.to_pylist()
            gaps: dict[str, list[Any]] = {}
            for r in rows:
                if r["value"] is None and r.get("strict_gap"):
                    gaps.setdefault(f"{r['code']}:{transform}", []).append(r["grid_date"])
            mm.refuse_strict_gaps(gaps)
            for code in codes:
                key = f"{code}:{transform}"
                mine = sorted((r for r in rows if r["code"] == code), key=lambda r: r["grid_date"])
                if not mine:
                    raise InputError(f"no value of {key} as of {as_of} in the range")
                idx = pd.Index([r["grid_date"] for r in mine], name="obs_date")
                vals = pd.Series(
                    [np.nan if r["value"] is None else float(r["value"]) for r in mine],
                    index=idx,
                )
                vs = pd.DataFrame(
                    {key: [r["vintage_source"] if r["value"] is not None else None for r in mine]},
                    index=idx,
                )
                db = pd.DataFrame({key: [bool(r["dated_by_rule"]) for r in mine]}, index=idx)
                per_key[key] = (vals, vs, db)
    labels = None
    if nber:
        months = months_in(start, end)
        labels = read_label(source, nber, start, end, months, None)
        reads_prov.append({"nber": labels.summaries[0]})
    rows_out: list[dict[str, Any]] = []
    breaks_out: list[dict[str, Any]] = []
    conc_out: list[dict[str, Any]] = []
    brk_by: dict[str, dict[str, Any]] = {}
    for s in specs:
        vals, vs, db = per_key[s.key]
        sample = mm.contiguous_sample(vals.notna(), f"{s.key}")
        y = vals.loc[sample].to_numpy(dtype=float)
        shares = mm.observation_shares(vs, db, sample, [s.key])
        props = mm.series_properties(s.key, y)
        brk = mm.series_breaks(s.key, y, sample)
        brk_by[s.key] = brk
        row = {
            "indicator": s.key,
            "sample_start": sample[0],
            "sample_end": sample[-1],
            "grid": "native" if mode == "as_of" else "month_end",
            **props,
            "n_breaks": brk["n_breaks"],
            "breaks_robust": brk["robust"],
            "breaks_options": json.dumps(brk["options"], sort_keys=True),
            "breaks_label": brk["label"],
            "n_breaks_secondary": brk["secondary"]["n_breaks"],
            "breaks_secondary_robust": brk["secondary"]["robust"],
            "breaks_secondary_label": brk["secondary"]["label"],
            "read_mode": label,
            "lag_rule_included": include_lag_rule,
            "sample": mm.IN_SAMPLE,
            "indicator_observations": shares["indicator_observations"],
            "vintage_source_share": json.dumps(shares["vintage_source_share"], sort_keys=True),
            "lag_rule_share": shares["lag_rule_share"],
            "dated_by_rule_share": shares["dated_by_rule_share"],
        }
        rows_out.append(row)
        for result, b in (("primary", brk), ("secondary", brk["secondary"])):
            for d in b["break_dates"]:
                breaks_out.append(
                    {
                        "indicator": s.key,
                        "result": result,
                        "break_date": d,
                        "n_breaks": b["n_breaks"],
                        "sup_f_1": b["sup_f_1"],
                        "sup_f_1_critical": b["sup_f_1_critical"],
                        "robust": b["robust"],
                        "label": b["label"],
                    }
                )
        if labels is not None:
            lab = labels.values.iloc[:, 0].reindex(sample)
            if lab.isna().any():
                raise InputError(
                    f"{nber} has no value in a month of {s.key}'s sample "
                    f"(first {lab[lab.isna()].index[0]})"
                )
            c = mm.nber_concordance(s.key, y, lab.to_numpy(dtype=float))
            conc_out.append({"indicator": s.key, "nber_code": nber, **c})
    table = pd.DataFrame(rows_out)
    tables = {"series": table}
    breaks = pd.DataFrame(
        breaks_out,
        columns=[
            "indicator",
            "result",
            "break_date",
            "n_breaks",
            "sup_f_1",
            "sup_f_1_critical",
            "robust",
            "label",
        ],
    )
    tables["breaks"] = breaks
    if labels is not None:
        tables["concordance"] = pd.DataFrame(conc_out)
    summary = {
        "read_mode": label,
        "lag_rule_included": include_lag_rule,
        "grid": "native" if mode == "as_of" else "month_end",
        "indicators": [s.key for s in specs],
        "specification": mm.SERIES_SPEC,
        "breaks": {
            "robust": True,
            "options": mm.BREAKS_OPTIONS,
            "label": mm.BREAKS_ROBUST,
            "found": {r["indicator"]: r["n_breaks"] for r in rows_out},
            "by_indicator": {
                k: {x: v for x, v in b.items() if x != "secondary"} for k, b in brk_by.items()
            },
            "secondary": {
                "robust": False,
                "label": mm.BREAKS_SECONDARY,
                "found": {r["indicator"]: r["n_breaks_secondary"] for r in rows_out},
                "by_indicator": {k: b["secondary"] for k, b in brk_by.items()},
            },
        },
        "concordance": None
        if labels is None
        else {
            "nber_code": nber,
            "label": mm.EX_POST,
            "by_indicator": {c["indicator"]: c["concordance"] for c in conc_out},
        },
        "results": rows_out,
    }
    parameters = {
        "indicators": [s.key for s in specs],
        "mode": mode,
        "as_of": as_of,
        "from": start,
        "to": end,
        "include_lag_rule": include_lag_rule,
        "nber": nber,
        "specification": mm.SERIES_SPEC,
    }
    prov = _provenance("series", parameters, indicators=reads_prov)
    lines = _header("Indicator properties", summary)
    lines += [
        "",
        f"Breaks: {mm.BREAKS_ROBUST}.",
        "",
        f"Breaks, `n_breaks_secondary`: {mm.BREAKS_SECONDARY}.",
        "",
    ]
    lines += _md_table(
        table,
        [
            "indicator",
            "n_obs",
            "adf_p_value",
            "kpss_p_value",
            "ar1_rho",
            "half_life",
            "n_breaks",
            "n_breaks_secondary",
            "lag_rule_share",
            "dated_by_rule_share",
        ],
    )
    if conc_out:
        lines += ["", f"## Concordance with {nber}, {mm.EX_POST}", ""]
        lines += _md_table(
            tables["concordance"], ["indicator", "concordance", "correlation", "p_value"]
        )
    files = write_outputs(target, tables, summary, prov, report, "\n".join(lines) + "\n", dry_run)
    return _result(target, files, summary, report, dry_run)


# ---------------------------------------------------------------------------
# fu macro betas
# ---------------------------------------------------------------------------
_SECURITY_SCHEMA = pa.schema(
    [
        ("month", pa.date32()),
        ("security_id", pa.int64()),
        ("indicator", pa.string()),
        ("raw_beta", pa.float64()),
        ("std_error", pa.float64()),
        ("shrunk_beta", pa.float64()),
        ("shrink_weight", pa.float64()),
        ("target", pa.float64()),
        ("market_cap", pa.float64()),
    ]
)


def _styles(artifact: RunArtifact) -> list[str]:
    names: list[str] = []
    for o in artifact.manifest["outputs"]:
        if o["dataset"] == "exposure":
            names = [c["name"] for c in o["columns"]]
            break
    return [c for c in names if c not in _NOT_STYLES and not c.endswith("__transformed")]


def _security_month(
    arts: Sequence[RunArtifact], sessions: list[date], styles: list[str]
) -> tuple[pd.Series, pd.Series, pd.DataFrame]:
    """One month's compounded security returns (complete months only), whether each
    includes an imputed (delisting) return, and the cross-section at the month's last
    session, read from the artifacts' exposure files."""
    columns = [
        "security_id",
        "date",
        "in_estu",
        "market_cap",
        "total_return",
        "return_imputed",
        *styles,
    ]
    frames = []
    lo, hi = sessions[0], sessions[-1]
    for a in arts:
        if a.manifest["date_to"] < lo.isoformat() or a.manifest["date_from"] > hi.isoformat():
            continue
        frames.append(a.exposures(columns=columns, start=lo, end=hi))
    if not frames:
        return pd.Series(dtype=float), pd.Series(dtype=bool), pd.DataFrame(columns=columns)
    df = pd.concat(frames, ignore_index=True)
    if df.duplicated(["security_id", "date"]).any():
        raise InputError(f"two exposure rows for one security and session in {hi:%Y-%m}")
    ok = df[np.isfinite(df["total_return"].astype(float))]
    counts = ok.groupby("security_id")["date"].nunique()
    full = counts.index[counts == len(sessions)]
    ok = ok[ok["security_id"].isin(set(full))].sort_values(["security_id", "date"])
    monthly = ok.groupby("security_id")["total_return"].apply(
        lambda r: float(np.prod(1.0 + r.to_numpy(dtype=float)) - 1.0)
    )
    imputed = ok.groupby("security_id")["return_imputed"].apply(
        lambda f: bool(f.fillna(False).any())
    )
    cs = df[df["date"] == hi]
    return monthly, imputed, cs.reset_index(drop=True)


def _security_betas(
    fr: FactorReturns,
    calendar: Calendar,
    months: list[date],
    panel: mm.MonthlyIndicators,
    window: int,
    lags: int | str,
    path: Path,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Security-level betas month by month, streamed to ``path``; memory follows one
    month of exposure rows and ``window`` months of returns (ADR 0010, decision 5)."""
    styles = _styles(fr.artifacts[0])
    by_month = calendar.by_month
    keys = panel.keys
    buffer: dict[date, pd.Series] = {}
    imputed: dict[date, pd.Series] = {}
    coverage: list[dict[str, Any]] = []
    rows_written = 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with pq.ParquetWriter(path, _SECURITY_SCHEMA, compression="zstd") as writer:
        for i, m in enumerate(months):
            monthly, imputed[m], cs = _security_month(fr.artifacts, by_month[m], styles)
            buffer[m] = monthly
            if i < window - 1:
                continue
            win = months[i - window + 1 : i + 1]
            wr = pd.DataFrame({w: buffer[w] for w in win}).T.reindex(win)
            x = panel.values.loc[win, keys].to_numpy(dtype=float)
            shares = mm.observation_shares(panel.vintage_source, panel.dated_by_rule, win, keys)
            if cs.empty:
                rows = pd.DataFrame()
                cov = [
                    {
                        "month": m,
                        "indicator": k,
                        "n_estu": 0,
                        "n_beta": 0,
                        "refused": "no exposure rows at the month's last session",
                    }
                    for k in keys
                ]
            else:
                rows, cov = mm.security_betas_at(m, wr, x, keys, cs, styles, lags)
            ids = sorted(set(rows["security_id"])) if len(rows) else []
            n_imputed = int(
                sum(imputed[w].reindex(ids, fill_value=False).astype(bool).sum() for w in win)
            )
            for c in cov:
                c.update(
                    {
                        "imputed_return_months": n_imputed,
                        "imputed_return_share": n_imputed / (len(ids) * window) if ids else None,
                        "indicator_observations": shares["indicator_observations"],
                        "vintage_source_share": json.dumps(
                            shares["vintage_source_share"], sort_keys=True
                        ),
                        "lag_rule_share": shares["lag_rule_share"],
                        "dated_by_rule_share": shares["dated_by_rule_share"],
                        "read_mode": panel.label,
                        "lag_rule_included": panel.include_lag_rule,
                        "sample": mm.IN_SAMPLE,
                    }
                )
            coverage.extend(cov)
            if len(rows):
                table = pa.Table.from_pandas(rows, schema=_SECURITY_SCHEMA, preserve_index=False)
                writer.write_table(table.replace_schema_metadata(None), row_group_size=ROW_GROUP)
                rows_written += len(rows)
            del buffer[win[0]], imputed[win[0]]
    frame = pd.DataFrame(coverage)
    summary = {
        "source": "the run artifacts' exposure files: in_estu and market_cap at each month's "
        "last session, total_return compounded over every session of a month (total "
        "returns, imputed delisting returns included and counted in imputed_return_months)",
        "styles": styles,
        "rows": rows_written,
        "months_with_betas": int(frame.loc[frame["n_beta"] > 0, "month"].nunique())
        if len(frame)
        else 0,
        "shrinkage": "Vasicek's form toward the cap-weighted mean of the ESTU's raw betas",
        "note": "security-level betas carry no p-value: they are candidates, not findings",
    }
    return frame, summary


def betas(
    source: Any,
    specs: Sequence[mm.IndicatorSpec],
    *,
    start: date,
    end: date,
    window: int,
    lags: int | str,
    artifacts: Sequence[str] | None,
    model: str | None,
    factors: Sequence[str] | None,
    securities: bool,
    include_lag_rule: bool,
    boot: mm.Bootstrap,
    out: str,
    report: str | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    target = prepare_out(out)
    if securities and not artifacts:
        raise UsageError(
            "--securities needs --artifact: security-level betas are computed from the run "
            "artifacts' exposure files (ESTU, market_cap, total_return), which the "
            "factor-return read does not carry"
        )
    months = months_in(start, end)
    calendar = read_calendar(source, start, end)
    fr = factor_returns_input(source, artifacts, model, start, end, factors)
    monthly, completeness = monthly_returns(fr, calendar, months)
    panel = read_indicators(
        source, specs, "real_time", start, end, include_lag_rule, months, calendar.last_sessions
    )
    _check_include(include_lag_rule, panel)
    result = mm.factor_betas(monthly, panel, window=window, lags=lags, bootstrap=boot)
    tables = {
        "factor_betas": result.full_sample,
        "factor_betas_rolling": result.rolling,
        "collinearity": result.collinearity,
        "monthly_factor_returns": monthly.reset_index(),
        "factor_return_months": completeness,
    }
    summary: dict[str, Any] = {**result.summary}
    if securities:
        cov, sec_summary = _security_betas(
            fr, calendar, months, panel, window, lags, staging(target) / "security_betas.parquet"
        )
        tables["security_coverage"] = cov
        summary["securities"] = sec_summary
    parameters = {
        "indicators": [s.key for s in specs],
        "from": start,
        "to": end,
        "window": window,
        "lags": lags,
        "artifacts": list(artifacts or []),
        "model": model,
        "factors": list(factors or []),
        "securities": securities,
        "include_lag_rule": include_lag_rule,
        "bootstrap": boot.as_dict(),
    }
    prov = _provenance(
        "betas",
        parameters,
        indicators=panel.summaries,
        factor_returns=fr.provenance,
        calendar=calendar.lineage,
    )
    lines = _header("Macro betas of factor returns", summary)
    ws = summary["whole_sample"]
    lines += [
        f"- Whole sample {_fmt(ws['start'])} to {_fmt(ws['end'])}, {ws['months']} months, "
        f"{ws['sample']}; family size {ws['family_size']}",
        "",
    ]
    lines += _md_table(
        result.full_sample,
        [
            "factor_code",
            "indicator",
            "raw_beta",
            "shrunk_beta",
            "t_stat",
            "bh_adjusted_p",
            "rw_adjusted_p",
        ],
    )
    files = write_outputs(target, tables, summary, prov, report, "\n".join(lines) + "\n", dry_run)
    return _result(target, files, summary, report, dry_run)


# ---------------------------------------------------------------------------
# fu macro predict
# ---------------------------------------------------------------------------
def predict(
    source: Any,
    specs: Sequence[mm.IndicatorSpec],
    *,
    start: date,
    end: date,
    horizons: Sequence[int],
    se_method: str,
    lags: int | str,
    min_window: int,
    artifacts: Sequence[str] | None,
    model: str | None,
    factors: Sequence[str] | None,
    compare_revised: bool,
    include_lag_rule: bool,
    boot: mm.Bootstrap,
    out: str,
    report: str | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    target = prepare_out(out)
    months = months_in(start, end)
    calendar = read_calendar(source, start, end)
    fr = factor_returns_input(source, artifacts, model, start, end, factors)
    monthly, completeness = monthly_returns(fr, calendar, months)
    panel = read_indicators(
        source, specs, "real_time", start, end, include_lag_rule, months, calendar.last_sessions
    )
    _check_include(include_lag_rule, panel)
    kw = {
        "horizons": horizons,
        "se_method": se_method,
        "lags": lags,
        "min_window": min_window,
        "bootstrap": boot,
    }
    result = mm.predictive_regressions(monthly, panel, **kw)  # type: ignore[arg-type]
    tables = {
        "predictive": result.in_sample,
        "out_of_sample": result.out_of_sample,
        "oos_forecasts": result.forecasts,
        "indicator_properties": result.indicator_properties,
        "monthly_factor_returns": monthly.reset_index(),
        "factor_return_months": completeness,
    }
    summary: dict[str, Any] = {**result.summary}
    reads: dict[str, Any] = {
        "indicators": panel.summaries,
        "factor_returns": fr.provenance,
        "calendar": calendar.lineage,
    }
    if compare_revised:
        latest = read_indicators(
            source, specs, "latest", start, end, False, months, calendar.last_sessions
        )
        factors_ = list(monthly.columns)
        observed = (
            monthly[factors_].notna().all(axis=1)
            & panel.values.notna().all(axis=1)
            & latest.values.notna().all(axis=1)
        )
        sample = mm.contiguous_sample(observed, "the real-time against revised comparison")
        rt = mm.predictive_regressions(monthly, panel, sample=sample, **kw)  # type: ignore[arg-type]
        lt = mm.predictive_regressions(monthly, latest, sample=sample, **kw)  # type: ignore[arg-type]
        tables["compare_revised"] = mm.compare_revised(rt, lt)
        tables["predictive_latest"] = lt.in_sample
        tables["out_of_sample_latest"] = lt.out_of_sample
        summary["compare_revised"] = {
            "sample_start": sample[0],
            "sample_end": sample[-1],
            "real_time": panel.label,
            "latest": latest.label,
            "difference": "latest minus real time, in slope, t-statistic and out-of-sample R2: "
            "the revision look-ahead a revised result carries",
            "family_size_latest": lt.summary["family_size"],
        }
        reads["indicators_latest"] = latest.summaries
    parameters = {
        "indicators": [s.key for s in specs],
        "from": start,
        "to": end,
        "horizons": list(horizons),
        "se": se_method,
        "lags": lags,
        "min_window": min_window,
        "artifacts": list(artifacts or []),
        "model": model,
        "factors": list(factors or []),
        "compare_revised": compare_revised,
        "include_lag_rule": include_lag_rule,
        "bootstrap": boot.as_dict(),
    }
    prov = _provenance("predict", parameters, **reads)
    lines = _header("Predictive regressions of factor returns", summary)
    lines += [
        f"- In-sample {_fmt(summary['sample_start'])} to {_fmt(summary['sample_end'])}; "
        f"family size {summary['family_size']}; {summary['note']}",
        "",
    ]
    lines += _md_table(
        result.in_sample,
        [
            "factor_code",
            "indicator",
            "horizon",
            "slope",
            "t_stat",
            "bh_adjusted_p",
            "rw_adjusted_p",
        ],
    )
    lines += ["", "## Out of sample", ""]
    lines += _md_table(
        result.out_of_sample,
        ["factor_code", "indicator", "horizon", "r2_oos", "clark_west_p_value", "forecasts"],
    )
    if compare_revised:
        lines += ["", "## Real time against latest (revised)", ""]
        lines += _md_table(
            tables["compare_revised"],
            [
                "factor_code",
                "indicator",
                "horizon",
                "slope_difference",
                "t_stat_difference",
                "r2_oos_difference",
            ],
        )
    files = write_outputs(target, tables, summary, prov, report, "\n".join(lines) + "\n", dry_run)
    return _result(target, files, summary, report, dry_run)


# ---------------------------------------------------------------------------
# fu macro premia
# ---------------------------------------------------------------------------
_RULE_KEYS = {"name", "code", "transform", "comparison", "threshold"}


def load_label_rule(path: str) -> dict[str, Any]:
    """A label rule: one real-time indicator, its transform, a comparison and a
    threshold. Every key is required; nothing is defaulted."""
    try:
        doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise InputError(f"cannot read the label rule {path}: {exc}") from exc
    missing = sorted(_RULE_KEYS - set(doc))
    extra = sorted(set(doc) - _RULE_KEYS)
    problems = [f"missing {k}" for k in missing] + [f"unknown key {k}" for k in extra]
    if not problems:
        if doc["comparison"] not in _COMPARISONS:
            problems.append(f"comparison is one of {', '.join(_COMPARISONS)}")
        if doc["transform"] not in INDICATOR_TRANSFORMS:
            problems.append(f"transform is one of {', '.join(INDICATOR_TRANSFORMS)}")
        th = doc["threshold"]
        if isinstance(th, bool) or not isinstance(th, int | float) or not math.isfinite(th):
            problems.append("threshold is a finite number")
        if not isinstance(doc["code"], str) or not doc["code"]:
            problems.append("code is a series code")
        if not isinstance(doc["name"], str) or not doc["name"]:
            problems.append("name is the label's name")
    if problems:
        raise InputError(
            f"the label rule {path} is not valid: " + "; ".join(problems), problems=problems
        )
    if doc["code"] in mm.LABEL_CODES:
        raise UsageError(
            f"{doc['code']} is an NBER label: use --nber, whose results are labelled ex post"
        )
    return dict(doc)


def premia(
    source: Any,
    *,
    label_rule: str | None,
    regime_artifacts: Sequence[str] | None,
    nber: str | None,
    start: date,
    end: date,
    lags: int | str,
    artifacts: Sequence[str] | None,
    model: str | None,
    factors: Sequence[str] | None,
    include_lag_rule: bool,
    boot: mm.Bootstrap,
    out: str,
    report: str | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if sum(bool(x) for x in (label_rule, regime_artifacts, nber)) != 1:
        raise UsageError("give one label: --label-rule F, --regime-artifact RUN ... or --nber")
    if regime_artifacts:
        planned(
            "EI-14",
            "Premia by the regime model's real-time probabilities (--regime-artifact)",
        )
    target = prepare_out(out)
    months = months_in(start, end)
    calendar = read_calendar(source, start, end)
    fr = factor_returns_input(source, artifacts, model, start, end, factors)
    monthly, completeness = monthly_returns(fr, calendar, months)
    rule: dict[str, Any] | None = None
    if label_rule:
        rule = load_label_rule(label_rule)
        spec = mm.IndicatorSpec(rule["code"], rule["transform"])
        panel = read_indicators(
            source,
            [spec],
            "real_time",
            start,
            end,
            include_lag_rule,
            months,
            calendar.last_sessions,
        )
        values = panel.values[spec.key]
        cmp = _COMPARISONS[rule["comparison"]]
        states = values.map(
            lambda v: np.nan if not np.isfinite(v) else float(bool(cmp(v, rule["threshold"])))
        )
        kind = (
            f"rule on real-time data: {rule['name']} = {rule['code']}:{rule['transform']} "
            f"{rule['comparison']} {rule['threshold']} (state 1 when it holds)"
        )
    else:
        assert nber
        if include_lag_rule:
            raise UsageError("--include-lag-rule does not apply to --nber, a latest read")
        panel = read_label(source, nber, start, end, months, calendar.last_sessions)
        states = panel.values.iloc[:, 0]
        kind = f"NBER recession months from {nber} (state 1 in recession), {mm.EX_POST}"
    observed = monthly.notna().all(axis=1) & states.notna()
    sample = mm.contiguous_sample(observed, "the premia")
    shares = mm.observation_shares(panel.vintage_source, panel.dated_by_rule, sample, panel.keys)
    result = mm.premia(
        monthly,
        states,
        label_kind=kind,
        lags=lags,
        bootstrap=boot,
        shares=shares,
        read_mode=panel.label,
        lag_rule_included=panel.include_lag_rule,
    )
    tables = {
        "premia": result.table,
        "states": result.states,
        "monthly_factor_returns": monthly.reset_index(),
        "factor_return_months": completeness,
    }
    parameters = {
        "label_rule": rule,
        "label_rule_file": label_rule,
        "nber": nber,
        "from": start,
        "to": end,
        "lags": lags,
        "artifacts": list(artifacts or []),
        "model": model,
        "factors": list(factors or []),
        "include_lag_rule": include_lag_rule,
        "bootstrap": boot.as_dict(),
    }
    prov = _provenance(
        "premia",
        parameters,
        label=panel.summaries,
        factor_returns=fr.provenance,
        calendar=calendar.lineage,
    )
    summary = result.summary
    lines = _header("Factor premia by state", summary)
    lines += [f"- Label: {kind}", f"- Family size {summary['family_size']}", ""]
    lines += _md_table(
        result.table,
        [
            "factor_code",
            "mean_state_0",
            "mean_state_1",
            "difference",
            "t_stat",
            "bh_adjusted_p",
            "rw_adjusted_p",
        ],
    )
    files = write_outputs(target, tables, summary, prov, report, "\n".join(lines) + "\n", dry_run)
    return _result(target, files, summary, report, dry_run)
