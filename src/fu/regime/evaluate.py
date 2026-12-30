"""``fu regime evaluate``: the regime model's review report (ADR 0012, decision 15; EI-14.4).

The report is what the owner reads before publishing a version (decision 18). It
takes the version's runs, the artifacts ``fu regime backfill`` (or ``compute``) wrote,
and sets their **real-time path** against NBER's dates, which are evaluation labels
only (decision 14): never an input to a run, read here and nowhere else.

The real-time path is one probability per reference month: the filtered probability of
contraction that the **first** run to report the month gave (the earliest as-of date;
at one date a daily run before a backfill run before a research run). That is what was
known then. Against the labels (``USREC``, read latest: ex post) the report gives

- Harding and Pagan's concordance of the model's state with NBER's. The state is
  contraction where ``P(contraction) >= level`` in the month and in the
  ``confirm_months - 1`` months before it, one after the other (1, the default: the
  month alone)
  (:func:`fu.diagnostics.timeseries.concordance`);
- the quadratic probability score ``mean((p - r)^2)`` and the log score
  ``-mean(r log p + (1 - r) log(1 - p))`` (``inf`` where a run gave a certain wrong
  answer: nothing is clipped);
- at each NBER peak and trough in the span, the first run whose reference month is
  after the turn and whose state is contraction (after a peak) or is not (after a
  trough), before the next turn: its as-of date, and the months from
  the turn and from NBER's announcement of it to that date. The announcement date is
  the one fafnir serves with the label read (``inputs.nber_turns``); a turn served
  without one says so;
- false signals: each run of consecutive reference months in the contraction state
  that holds no NBER recession month;
- the parameters' path: every run's estimates and standard errors, by as-of date;
- past recessions under the last run's parameters: whether each still registers as a
  contraction when those parameters are run over the last input (``last_parameters``).

Every result is given for all months and split into **genuine real time** (the run's
input rested on no ``lag_rule`` value: ``dated_by_rule`` is 0) and **pseudo real
time** (it did), labelled so.

**Smoothed probabilities appear here and nowhere else**, labelled "smoothed (uses data
after each month; evaluation only)": the Kim smoother over the input as known at the
last run's as-of date, with that run's parameters, beside the real-time path. The read
must be the one the run digested (its ``values_sha256``), so the two describe the same
data.

Nothing here is a forecast (EI-R15): no probability of a month after a run's reference
month, no projection through the transition probabilities, no expected duration turned
into a date. A test holds every output to that. The outputs are research outputs in an
empty ``--out`` (ADR 0011, decision 15): never a run artifact, never loaded by fafnir.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from fu.diagnostics import timeseries as ts
from fu.diagnostics.macro import EX_POST, LABEL_CODES
from fu.errors import InputError, UsageError
from fu.regime.model import RegimeModelFile, check_document
from fu.regime.run import RegimeSource, estimation_values, read_input
from fu.regime.switching import (
    PARAMETERS,
    STATES,
    SwitchingInputError,
    SwitchingParams,
    hamilton_filter,
    kim_smoother,
)

FILTERED = "filtered probability; not a forecast"
SMOOTHED = "smoothed (uses data after each month; evaluation only)"
LAST_PARAMETERS = (
    "the last run's parameters over its whole input (uses data after each month; evaluation only)"
)
GENUINE = "genuine real time (no lag_rule value in the run's input)"
PSEUDO = "pseudo real time (the run's input rested on lag_rule values)"
BASES = {"genuine": GENUINE, "pseudo": PSEUDO}
#: At one as-of date, the run the real-time path takes.
RUN_TYPE_ORDER = ("daily", "backfill", "research")


def _month(d: date) -> date:
    return date(d.year, d.month, 1)


def _months_between(a: date, b: date) -> int:
    """Whole months from ``a``'s month to ``b``'s."""
    return (b.year * 12 + b.month) - (a.year * 12 + a.month)


# --------------------------------------------------------------------------------------
# The runs


@dataclass(frozen=True)
class Run:
    """One regime run, as its artifact records it."""

    run_id: str
    run_type: str
    as_of: date
    reference_month: date
    p_contraction: float
    basis: str  # genuine | pseudo
    parameters: dict[str, float]
    standard_errors: dict[str, float | None]
    input: dict[str, Any]
    path: Path


def _artifact_dirs(paths: Sequence[str | Path]) -> list[Path]:
    found: list[Path] = []
    for p in map(Path, paths):
        if (p / "manifest.json").is_file():
            found.append(p)
        elif p.is_dir():
            found.extend(sorted(m.parent for m in p.glob("*/manifest.json")))
        else:
            raise UsageError(f"--runs {p} is neither a run artifact nor a directory of them")
    return found


def read_runs(paths: Sequence[str | Path], model: RegimeModelFile) -> list[Run]:
    """The regime runs under ``paths`` (artifacts, or directories of them), each of
    ``model``'s version: a run of another model or hash is refused, not skipped."""
    runs: list[Run] = []
    for directory in _artifact_dirs(paths):
        manifest = json.loads((directory / "manifest.json").read_text("utf-8"))
        if manifest.get("kind") != "regime":
            continue
        m = manifest["model"]
        if (m["name"], m["version"], m["config_hash"]) != (
            model.name,
            model.version,
            model.config_hash,
        ):
            raise InputError(
                f"{directory} is a run of {m['name']}@{m['version']} ({m['config_hash'][:12]}), "
                f"not {model.key} ({model.config_hash[:12]}): a report is of one version"
            )
        prob = pq.read_table(directory / "probability.parquet").to_pylist()
        by_state = {r["state"]: float(r["probability"]) for r in prob}
        params = pq.read_table(directory / "parameter.parquet").to_pylist()
        runs.append(
            Run(
                run_id=manifest["run_id"],
                run_type=manifest["run_type"],
                as_of=date.fromisoformat(manifest["as_of"]),
                reference_month=date.fromisoformat(manifest["reference_month"]),
                p_contraction=by_state["contraction"],
                basis="pseudo" if manifest["input"]["dated_by_rule"] > 0 else "genuine",
                parameters={r["parameter"]: float(r["estimate"]) for r in params},
                standard_errors={
                    r["parameter"]: (
                        None if r["standard_error"] is None else float(r["standard_error"])
                    )
                    for r in params
                },
                input=manifest["input"],
                path=directory,
            )
        )
    if not runs:
        raise InputError("no regime run of the model under --runs")
    return sorted(runs, key=lambda r: (r.as_of, RUN_TYPE_ORDER.index(r.run_type), r.run_id))


def path_runs(runs: Sequence[Run]) -> list[Run]:
    """One run per as-of date: daily before backfill before research."""
    chosen: dict[date, Run] = {}
    for r in runs:  # sorted by as_of, then run type order
        chosen.setdefault(r.as_of, r)
    return [chosen[d] for d in sorted(chosen)]


def realtime_path(runs: Sequence[Run]) -> pd.DataFrame:
    """Per reference month, the first run to report it (the earliest as-of date)."""
    first: dict[date, Run] = {}
    for r in path_runs(runs):
        first.setdefault(r.reference_month, r)
    rows = [
        {
            "reference_month": m,
            "as_of": r.as_of,
            "run_id": r.run_id,
            "run_type": r.run_type,
            "basis": r.basis,
            "p_contraction": r.p_contraction,
            "label": FILTERED,
        }
        for m, r in sorted(first.items())
    ]
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# The measures (pure)


def turning_points(labels: pd.Series) -> list[dict[str, Any]]:
    """NBER's turns in a 0/1 recession series indexed by month (first days): a peak is
    the month before a recession's first month, a trough its last month."""
    out: list[dict[str, Any]] = []
    months = list(labels.index)
    values = [int(v) for v in labels.to_numpy()]
    for i in range(1, len(months)):
        if values[i - 1] == 0 and values[i] == 1:
            out.append({"turn": "peak", "month": months[i - 1]})
        elif values[i - 1] == 1 and values[i] == 0:
            out.append({"turn": "trough", "month": months[i - 1]})
    return out


def contraction_state(
    months: Sequence[date], p: Sequence[float], level: float, confirm_months: int = 1
) -> list[bool]:
    """The model's state at each of ``months`` (in order): contraction where ``p`` is at
    or above ``level`` in the month and in the ``confirm_months - 1`` months before it.

    A month missing from ``months`` confirms nothing: the count starts again after it.
    The first month below ``level`` ends the state. A month's state uses no later month.
    """
    out: list[bool] = []
    count = 0
    prev: date | None = None
    for month, value in zip(months, p, strict=True):
        if prev is not None and _months_between(prev, month) != 1:
            count = 0
        count = count + 1 if value >= level else 0
        out.append(count >= confirm_months)
        prev = month
    return out


def run_states(path: Sequence[Run], level: float, confirm_months: int = 1) -> list[bool]:
    """The state each run of ``path`` (in as-of order) gives its own reference month.

    The months before it are taken as first reported, by runs no later than it: what
    was known when it ran."""
    first: dict[date, float] = {}
    out: list[bool] = []
    for r in path:
        months = [m for m in sorted(first) if m < r.reference_month]
        months = months[len(months) - min(len(months), confirm_months - 1) :]
        values = [first[m] for m in months]
        state = contraction_state(
            [*months, r.reference_month], [*values, r.p_contraction], level, confirm_months
        )
        out.append(state[-1])
        first.setdefault(r.reference_month, r.p_contraction)
    return out


def detections(
    turns: Sequence[dict[str, Any]],
    runs: Sequence[Run],
    level: float,
    announced: dict[tuple[str, date], date],
    confirm_months: int = 1,
) -> list[dict[str, Any]]:
    """At each turn, the first run (by as-of date) whose reference month is after the
    turn and whose state is the turn's (contraction after a peak, not after a trough),
    before the next turn's month is reported."""
    path = path_runs(runs)
    states = run_states(path, level, confirm_months)
    out = []
    for i, t in enumerate(turns):
        nxt = turns[i + 1]["month"] if i + 1 < len(turns) else None
        peak = t["turn"] == "peak"
        between = [
            (r, state)
            for r, state in zip(path, states, strict=True)
            if r.reference_month > t["month"] and (nxt is None or r.reference_month <= nxt)
        ]
        hit = next(
            (r for r, state in between if state == peak),
            None,
        )
        ann = announced.get((t["turn"], t["month"]))
        out.append(
            {
                "turn": t["turn"],
                "month": t["month"],
                "announced_on": ann,
                "runs_after_turn": len(between),
                "detected": hit is not None,
                "as_of": hit.as_of if hit else None,
                "reference_month": hit.reference_month if hit else None,
                "run_id": hit.run_id if hit else None,
                "basis": hit.basis if hit else None,
                "months_from_turn": _months_between(t["month"], hit.as_of) if hit else None,
                "months_from_announcement": (
                    _months_between(ann, hit.as_of) if hit and ann else None
                ),
                "note": "; ".join(
                    n
                    for n in (
                        None if ann else "NBER's announcement date was not served",
                        None if between else "no run reports a month after the turn",
                    )
                    if n
                )
                or None,
            }
        )
    return out


def false_signals(
    path: pd.DataFrame, labels: pd.Series, level: float, confirm_months: int = 1
) -> list[dict[str, Any]]:
    """Each run of consecutive reference months in the contraction state that holds no
    NBER recession month."""
    states = _path_states(path, level, confirm_months)
    episodes: list[list[Any]] = []
    open_episode = False
    prev: date | None = None
    for row, above in zip(path.itertuples(index=False), states, strict=True):
        follows = prev is not None and _months_between(prev, row.reference_month) == 1
        if above and open_episode and follows:
            episodes[-1].append(row)
        elif above:
            episodes.append([row])
        open_episode = above
        prev = row.reference_month
    out = []
    for rows in episodes:
        months = [r.reference_month for r in rows]
        if any(labels.get(m) == 1 for m in months):
            continue
        out.append(
            {
                "first_month": months[0],
                "last_month": months[-1],
                "months": len(months),
                "first_as_of": rows[0].as_of,
                "bases": sorted({r.basis for r in rows}),
            }
        )
    return out


def _path_states(path: pd.DataFrame, level: float, confirm_months: int) -> list[bool]:
    return contraction_state(
        path["reference_month"].tolist(), path["p_contraction"].tolist(), level, confirm_months
    )


def scores(p: np.ndarray, r: np.ndarray) -> dict[str, Any]:
    """The quadratic probability score and the log score; nothing is clipped."""
    p = np.asarray(p, dtype=float)
    r = np.asarray(r, dtype=float)
    if len(p) == 0:
        return {"n_months": 0, "qps": None, "log_score": None}
    with np.errstate(divide="ignore", invalid="ignore"):
        terms = np.where(r == 1.0, -np.log(p), -np.log1p(-p))
    return {
        "n_months": int(len(p)),
        "qps": float(np.mean((p - r) ** 2)),
        "log_score": float(np.mean(terms)),
    }


def concordance_of(state: np.ndarray, r: np.ndarray) -> dict[str, Any]:
    """Concordance of the model's state (true: contraction) with NBER's 0/1 label."""
    state = np.asarray(state).astype(float)
    r = np.asarray(r, dtype=float)
    if len(state) < 3 or np.ptp(state) == 0 or np.ptp(r) == 0:
        return {
            "n_months": int(len(state)),
            "concordance": None,
            "note": "the model's state or NBER's never changes over these months, so "
            "concordance says nothing",
        }
    c = ts.concordance(state, r, lags=ts.newey_west_lags(len(state)))
    return {
        "n_months": c.n_obs,
        "concordance": c.concordance,
        "independent_concordance": c.independent_concordance,
        "correlation": c.correlation,
        "statistic": c.statistic,
        "p_value": c.p_value,
        "distribution": c.distribution,
        "lags": c.lags,
    }


def by_basis(
    path: pd.DataFrame, labels: pd.Series, level: float, confirm_months: int = 1
) -> dict[str, Any]:
    """Concordance and scores over all labelled months, and over each basis apart. The
    state is the whole path's: a month's confirmation may come from the other basis."""
    states = np.array(_path_states(path, level, confirm_months), dtype=bool)
    lab = path["reference_month"].map(labels)
    known = path[lab.notna()]
    states = states[lab.notna().to_numpy()]
    lab = lab[lab.notna()].astype(float)
    out: dict[str, Any] = {}
    for key, mask in (
        ("all", np.ones(len(known), dtype=bool)),
        ("genuine", (known["basis"] == "genuine").to_numpy()),
        ("pseudo", (known["basis"] == "pseudo").to_numpy()),
    ):
        p = known["p_contraction"].to_numpy()[mask]
        r = lab.to_numpy()[mask]
        out[key] = {
            "label": {"all": "all months", **BASES}[key],
            "scores": scores(p, r),
            "concordance": concordance_of(states[mask], r),
        }
    return out


def parameter_path(runs: Sequence[Run]) -> pd.DataFrame:
    rows = []
    for r in path_runs(runs):
        row: dict[str, Any] = {
            "as_of": r.as_of,
            "run_id": r.run_id,
            "run_type": r.run_type,
            "basis": r.basis,
            "window_months": int(r.input["months"]),
        }
        for name in PARAMETERS:
            row[name] = r.parameters[name]
            row[f"{name}_se"] = r.standard_errors[name]
        rows.append(row)
    return pd.DataFrame(rows)


def last_parameters(
    frame: pd.DataFrame, labels: pd.Series, level: float, confirm_months: int = 1
) -> list[dict[str, Any]]:
    """Whether the last run's parameters still classify each past recession as one.

    ``frame`` is the smoothed frame; its filtered column runs the last run's parameters
    over the last input. For each NBER recession with both turns in ``labels``: the
    months, those in the contraction state, and the highest probability. The real-time
    path cannot show this: it ran each recession with that day's parameters, and a later
    extreme month can change them so that an ordinary recession no longer registers."""
    months = frame["month"].tolist()
    p = frame["p_contraction_last_parameters"].tolist()
    states = contraction_state(months, p, level, confirm_months)
    turns = turning_points(labels)
    out = []
    for peak, trough in zip(turns, turns[1:], strict=False):
        if peak["turn"] != "peak":
            continue
        rows = [i for i, m in enumerate(months) if peak["month"] < m <= trough["month"]]
        if not rows:
            continue
        in_state = sum(states[i] for i in rows)
        out.append(
            {
                "peak": peak["month"],
                "trough": trough["month"],
                "months": len(rows),
                "months_in_state": in_state,
                "recognised": in_state > 0,
                "highest_p": max(p[i] for i in rows),
            }
        )
    return out


# --------------------------------------------------------------------------------------
# Reads


def labels_and_announcements(
    source: Any, code: str, first: date, last: date
) -> tuple[pd.Series, dict[tuple[str, date], date], dict[str, Any]]:
    """NBER's 0/1 label by month (first days), read latest (ex post) on the native
    monthly grid, and the announcement dates fafnir served with it."""
    if code not in LABEL_CODES:
        raise UsageError(f"--nber is one of {', '.join(LABEL_CODES)}, not {code!r}")
    end = date(last.year + (last.month == 12), last.month % 12 + 1, 1) - timedelta(days=1)
    read = source.indicators(
        [code], mode="latest", start=first, end=end, grid="native", transform="level"
    )
    by_month: dict[date, float] = {}
    for obs, value in zip(
        read.table["obs_date"].to_pylist(), read.table["value"].to_pylist(), strict=True
    ):
        if value is None:
            continue
        if value not in (0.0, 1.0):
            raise InputError(f"{code} holds {value} for {obs}: it is not a recession label")
        by_month[_month(obs)] = float(value)
    if not by_month:
        raise InputError(f"{code} has no month from {first} to {end}")
    labels = pd.Series(by_month).sort_index()
    announced: dict[tuple[str, date], date] = {}
    for t in (read.lineage or {}).get("inputs", {}).get("nber_turns") or []:
        if t.get("announced_on") and t.get("basis") == "announced":
            announced[(t["turn_type"], _month(date.fromisoformat(t["turn_month"])))] = (
                date.fromisoformat(t["announced_on"])
            )
    summary = {**dict(read.summary), "label": EX_POST, "lineage": read.lineage}
    return labels, announced, summary


def smoothed_path(
    source: RegimeSource, model: RegimeModelFile, last: Run
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """The Kim smoother over the input as known at ``last``'s as-of date, with its
    parameters, and the filter beside it (:func:`last_parameters`). The read must be the
    one the run digested."""
    document = check_document(model.document)
    data = read_input(
        source,
        document,
        last.as_of,
        include_lag_rule=last.input.get("real_time") == "dated",
    )
    for key in ("values_sha256", "first_month", "last_month", "months"):
        if data.record[key] != last.input[key]:
            raise InputError(
                f"the input as of {last.as_of} is not the one run {last.run_id} digested "
                f"({key}: {data.record[key]} against {last.input[key]}): the smoothed path "
                "would describe other data",
                key=key,
            )
    try:
        params = SwitchingParams(*(last.parameters[name] for name in PARAMETERS))
        values = estimation_values(document, data.values)
        result = kim_smoother(values, params)
        filtered = hamilton_filter(values, params).filtered
    except SwitchingInputError as exc:  # pragma: no cover - a stored estimate is valid
        raise InputError(f"run {last.run_id}'s parameters cannot be smoothed with: {exc}") from exc
    frame = pd.DataFrame(
        {
            "month": list(data.months),
            "p_contraction_smoothed": result.smoothed[:, STATES.index("contraction")],
            "p_contraction_last_parameters": filtered[:, STATES.index("contraction")],
            "label": result.label,
        }
    )
    return frame, {"as_of": last.as_of, "run_id": last.run_id, "lineage": data.lineage}


# --------------------------------------------------------------------------------------
# The command


def evaluate(
    source: RegimeSource,
    model: RegimeModelFile,
    runs_paths: Sequence[str],
    *,
    nber: str,
    level: float,
    out: str,
    report: str | None,
    dry_run: bool = False,
    confirm_months: int = 1,
) -> dict[str, Any]:
    from fu.macro import _code, _md_table, prepare_out, write_outputs

    if not 0.0 < level < 1.0:
        raise UsageError(f"--level must lie strictly between 0 and 1, not {level}")
    if confirm_months < 1:
        raise UsageError(f"--confirm-months must be at least 1, not {confirm_months}")
    target = prepare_out(out)
    runs = read_runs(runs_paths, model)
    path = realtime_path(runs)
    first = path["reference_month"].min()
    last_month = path["reference_month"].max()
    labels, announced, label_read = labels_and_announcements(source, nber, first, last_month)
    path["nber"] = path["reference_month"].map(labels)
    turns = turning_points(labels)
    detected = detections(turns, runs, level, announced, confirm_months)
    false = false_signals(path, labels, level, confirm_months)
    measures = by_basis(path, labels, level, confirm_months)
    params = parameter_path(runs)
    last = path_runs(runs)[-1]
    smoothed, smoothed_read = smoothed_path(source, model, last)
    smoothed["nber"] = smoothed["month"].map(labels)
    recognised = last_parameters(smoothed, labels, level, confirm_months)

    basis_counts = path["basis"].value_counts().to_dict()
    summary = {
        "model": model.key,
        "config_hash": model.config_hash,
        "status": model.status,
        "level": level,
        "confirm_months": confirm_months,
        "runs": len(runs),
        "as_of_dates": len(path_runs(runs)),
        "first_reference_month": first,
        "last_reference_month": last_month,
        "months": {k: int(basis_counts.get(k, 0)) for k in BASES},
        "realtime_label": FILTERED,
        "smoothed_label": SMOOTHED,
        "nber": {"code": nber, "label": EX_POST},
        "bases": BASES,
        "measures": measures,
        "turns": detected,
        "false_signals": {
            "count": len(false),
            "genuine": sum(1 for f in false if f["bases"] == ["genuine"]),
            "pseudo": sum(1 for f in false if "pseudo" in f["bases"]),
            "episodes": false,
        },
        "last_parameters": {
            "label": LAST_PARAMETERS,
            "recessions": len(recognised),
            "recognised": sum(1 for r in recognised if r["recognised"]),
            "episodes": recognised,
        },
        "smoothed": {"as_of": last.as_of, "run_id": last.run_id, "months": len(smoothed)},
    }
    provenance = {
        "command": "fu regime evaluate",
        **_code(),
        "kind": "research output (ADR 0012, decision 15; ADR 0011, decision 15): not a run "
        "artifact; fafnir does not load it",
        "parameters": {
            "model": model.key,
            "config_hash": model.config_hash,
            "nber": nber,
            "level": level,
            "confirm_months": confirm_months,
            "runs": [str(p) for p in runs_paths],
        },
        "reads": {
            "nber": {k: v for k, v in label_read.items()},
            "smoothed_input": smoothed_read,
            "runs": [{"run_id": r.run_id, "as_of": r.as_of, "run_type": r.run_type} for r in runs],
        },
    }
    turns_frame = pd.DataFrame(detected)
    text = _report(summary, path, turns_frame, params, _md_table)
    files = write_outputs(
        target,
        {
            "realtime": path,
            "smoothed": smoothed,
            "turns": turns_frame,
            "parameters": params,
        },
        summary,
        provenance,
        report,
        text,
        dry_run=dry_run,
    )
    return {
        "out": str(target),
        "files": files,
        "report": None if dry_run else report,
        "dry_run": dry_run,
        "summary": _plain_summary(summary),
    }


def _plain_summary(summary: dict[str, Any]) -> dict[str, Any]:
    from fu.macro import _plain

    plain: dict[str, Any] = _plain(summary)
    return plain


def _fmt(v: Any) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "–"
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def _report(
    summary: dict[str, Any],
    path: pd.DataFrame,
    turns: pd.DataFrame,
    params: pd.DataFrame,
    md_table: Any,
) -> str:
    s = summary
    n = s["confirm_months"]
    confirmed = "" if n == 1 else f" in {n} consecutive reference months"
    lines = [
        f"# Regime model review: {s['model']}",
        "",
        f"- Hash {s['config_hash']}; status {s['status']}",
        f"- {s['runs']} runs at {s['as_of_dates']} as-of dates; reference months "
        f"{s['first_reference_month']} to {s['last_reference_month']}",
        f"- Real-time path: the first run's {FILTERED}, per reference month",
        f"- NBER's dates ({s['nber']['code']}) are labels only, {EX_POST}",
        f"- Level: P(contraction) >= {s['level']}{confirmed} is the model's contraction state",
        f"- Months: {s['months']['genuine']} {GENUINE}; {s['months']['pseudo']} {PSEUDO}",
        "",
        "Nothing in this report is a forecast: no probability of a month after a run's "
        "reference month is computed or shown.",
        "",
        "## Concordance and scores",
        "",
        "| months | n | concordance | independent | correlation | p-value | QPS | log score |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for key in ("all", "genuine", "pseudo"):
        m = s["measures"][key]
        c, sc = m["concordance"], m["scores"]
        lines.append(
            f"| {m['label']} | {sc['n_months']} | {_fmt(c.get('concordance'))} | "
            f"{_fmt(c.get('independent_concordance'))} | {_fmt(c.get('correlation'))} | "
            f"{_fmt(c.get('p_value'))} | {_fmt(sc['qps'])} | {_fmt(sc['log_score'])} |"
        )
    lines += ["", "## Turning points", ""]
    if turns.empty:
        lines.append("No NBER turn falls in the span.")
    else:
        cols = [
            "turn",
            "month",
            "announced_on",
            "as_of",
            "basis",
            "months_from_turn",
            "months_from_announcement",
            "runs_after_turn",
        ]
        lines += md_table(turns, cols)
    fs = s["false_signals"]
    lines += [
        "",
        "## False signals",
        "",
        f"{fs['count']} ({fs['genuine']} genuine, {fs['pseudo']} with pseudo-real-time months).",
    ]
    for e in fs["episodes"]:
        lines.append(
            f"- {e['first_month']} to {e['last_month']} ({e['months']} months; first seen "
            f"as of {e['first_as_of']}; {', '.join(e['bases'])})"
        )
    lp = s["last_parameters"]
    lines += [
        "",
        "## Past recessions under the last parameters",
        "",
        f"{lp['recognised']} of {lp['recessions']} recognised: {lp['label']}. The real-time "
        "path cannot show this, since it ran each recession with that day's parameters.",
        "",
    ]
    if lp["episodes"]:
        lines += md_table(pd.DataFrame(lp["episodes"]), list(lp["episodes"][0]))
    lines += [
        "",
        "## The parameters across the expanding window",
        "",
    ]
    lines += md_table(params, ["as_of", "basis", "window_months", *PARAMETERS])
    lines += [
        "",
        "## Smoothed probabilities",
        "",
        f'In `smoothed.parquet`, labelled "{SMOOTHED}": the Kim smoother over the input '
        f"as known at {s['smoothed']['as_of']} with run {s['smoothed']['run_id']}'s "
        "parameters. Each month's value uses the months after it; it was not knowable "
        "then and is never a run's output.",
        "",
    ]
    return "\n".join(lines)
