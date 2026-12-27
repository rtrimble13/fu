"""A run: exposures, estimation, risk and indices over a date range, as one artifact.

:func:`compute_run` drives the exposure engine (:mod:`fu.exposures`) chunk by chunk and,
for every session ``t`` it produces, estimates the day's factor returns from the
previous session's cross-section and ``t``'s total returns (:mod:`fu.estimation`),
updates the risk model (:mod:`fu.risk`) and the indices (:mod:`fu.indices`), and
streams the security-level rows to the artifact writer. At the end it writes the small
files and the manifest, publishes the artifact, and stores the state the next run
starts from (:mod:`fu.state`).

What a row of the exposure file holds
-------------------------------------
Everything in the row dated ``d`` is known at the close of ``d``:

- the exposures computed at the close of ``d`` (they explain returns over ``d+1``);
- ``total_return``, the security's return over ``d``;
- ``specific_return``: that return minus the part the factors explain, from the
  regression for ``d`` (which used the exposures of ``d-1``), and
  ``regression_weight``, the security's normalized weight in that regression (null if
  it was not in it);
- ``specific_risk``: the daily specific volatility forecast at the close of ``d``.

The run id
----------
A run's id is a UUID derived from everything that determines its output: the model's
configuration hash, its name and version label, the run type and dates, the fu version
and commit, the state it started from, and every read's lineage apart from the time it
was read. The same inputs give the same id and the same files, so recomputing an
already-published run publishes nothing new, and fafnir's loader sees the same
``run_id`` and does nothing (fafnir ADR 0026 §4).
"""

from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from fu import __version__, memory
from fu import descriptors as desc
from fu import state as state_store
from fu.artifacts.manifest import model_path_token
from fu.artifacts.registry import canonical_json, config_hash, registry_schema
from fu.artifacts.writer import ArtifactWriter
from fu.data import Source
from fu.diagnostics.factor import DEFAULT_DIAGNOSTICS, DiagnosticsConfig, RunDiagnostics
from fu.diagnostics.factor import lineage_block as diagnostics_lineage
from fu.errors import FuError, InputError
from fu.estimation import CrossSection, FactorSpec, estimate_day, model_factors
from fu.exposures import build_exposures
from fu.indices import METHOD, IndexState
from fu.industries import IndustryMap, SicMap
from fu.model import ModelConfig, Style
from fu.risk import FactorRiskState, SpecificRiskState, decay, pack_upper, specific_risk
from fu.stages import stage
from fu.universe import EstuState

#: Namespace of run ids (uuid5): a fixed, arbitrary UUID.
RUN_NAMESPACE = uuid.UUID("5d3f6f6c-3b5e-4b8e-9a0e-2f6a1c7d4e10")
#: Calendar days searched for the session before a run's first.
_CALENDAR_LOOKBACK = 20
#: The definition version of the market and industry factors, whose definitions are
#: fu's estimation and industry rules; a style's is its descriptors'
#: (:func:`style_definition_version`).
DEFINITION_VERSION = "1"


# ---------------------------------------------------------------------------
# Code version, model identity, the registry file
# ---------------------------------------------------------------------------
def _checkout_state() -> tuple[str, bool] | None:
    """The commit of the checkout fu runs from and whether it has uncommitted changes;
    None when fu is not running from a git checkout."""
    here = Path(__file__).resolve().parent
    try:
        sha = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(here), "status", "--porcelain", "--untracked-files=no"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return sha, bool(dirty)


def code_version(allow_dirty: bool = False) -> tuple[str, str]:
    """fu's version and the full commit it runs from.

    A run must name the exact code that produced it (CLAUDE.md, invariant 4). The commit
    is read from the checkout fu is installed from, or from ``FU_GIT_SHA`` where there is
    no checkout. A checkout with uncommitted changes is refused unless ``allow_dirty``
    (research only, :func:`compute_run`): its commit would not describe the code that
    ran. ``FU_GIT_SHA`` beside a checkout must name the checkout's commit, and the
    checkout is held to the same rule (the audit before M9, R2-6).
    """
    import os

    env = os.environ.get("FU_GIT_SHA", "").strip()
    if env and (len(env) != 40 or any(c not in "0123456789abcdef" for c in env)):
        raise FuError("FU_GIT_SHA must be a full 40-character lower-case commit")
    checkout = _checkout_state()
    if checkout is None:
        if env:
            return __version__, env
        raise FuError(
            "cannot tell which commit fu is running: install from a git checkout or set FU_GIT_SHA"
        )
    sha, dirty = checkout
    if env and env != sha:
        raise FuError(
            f"FU_GIT_SHA names {env}, but fu runs from a checkout at {sha}: the manifest "
            "would name code that did not run; unset it, or check out that commit"
        )
    if dirty and not allow_dirty:
        raise FuError(
            "fu's checkout has uncommitted changes, so its commit does not describe the "
            "code that would run; commit them, or pass --allow-dirty for a research run"
        )
    return __version__, sha


def industry_map_sha256(industry_map: IndustryMap) -> str:
    rows = {"model_industry": industry_map.as_rows(), "merges": list(industry_map.merges)}
    return hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()


def bind_maps(config: ModelConfig, sic_map: SicMap, industry_map: IndustryMap) -> ModelConfig:
    """The configuration with the industry maps' hashes in it (so in the model hash)."""
    ind_sha = industry_map_sha256(industry_map)
    for field_name, value in (("sic_map_sha256", sic_map.sha256), ("industry_map_sha256", ind_sha)):
        held = getattr(config, field_name)
        if held and held != value:
            raise InputError(
                f"the model's {field_name} is {held}, but the map given hashes to {value}"
            )
    return replace(config, sic_map_sha256=sic_map.sha256, industry_map_sha256=ind_sha)


def style_definition_version(style: Style) -> str:
    """A style factor's definition version, from its descriptors' (the audit before M9, R2-7).

    ``"1"`` while every descriptor is at version ``"1"``, which keeps every model
    document, and so every ``config_hash``, written before this rule. Otherwise each
    descriptor's ``code=version``, in the style's order: a bumped descriptor changes its
    style's document and so the model's hash, as ADR 0005 says it must.
    """
    versions = []
    for code, _ in style.descriptors:
        try:
            versions.append((code, desc.definition_version(code)))
        except KeyError as exc:
            raise InputError(f"style {style.code}: {exc.args[0]}") from exc
    if all(v == "1" for _, v in versions):
        return "1"
    return ",".join(f"{c}={v}" for c, v in versions)


def model_entry(
    config: ModelConfig, factors: tuple[FactorSpec, ...], status: str = "draft"
) -> dict[str, Any]:
    """The model as the registry file carries it, with its ``config_hash``.

    ``status`` is the file's: ``draft`` or ``published`` (fafnir's registry schema).
    ``production`` and ``superseded`` are set by fafnir, never by a file.
    """
    entries = []
    for pos, f in enumerate(factors):
        entry: dict[str, Any] = {
            "code": f.code,
            "role": f.role,
            "position": pos,
            "definition_version": DEFINITION_VERSION,
            "orthogonalize_against": [],
            "descriptor_weights": {},
        }
        if f.role == "style":
            style = config.style(f.code)
            entry["definition_version"] = style_definition_version(style)
            entry["orthogonalize_against"] = list(style.orthogonalize_against)
            entry["descriptor_weights"] = {c: w for c, w in style.descriptors}
        entries.append(entry)
    model: dict[str, Any] = {
        "name": config.name,
        "version": config.version,
        "model_family": config.model_family,
        "start_date": config.start_date,
        "status": status,
        "config": config.as_config(),
        "factors": entries,
        "indices": [
            {
                "factor": f.code,
                "method": METHOD,
                "base_date": config.start_date,
                "base_level": config.index_base_level,
            }
            for f in factors
        ],
    }
    model["config_hash"] = config_hash(model)
    return model


def registry_document(
    config: ModelConfig,
    factors: tuple[FactorSpec, ...],
    *,
    model_status: str = "draft",
    factor_status: dict[str, str] | None = None,
    factor_rows: dict[str, dict[str, Any]] | None = None,
    first_observed: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """The file ``fafnir factor registry sync`` reads: the factors and this model.

    Every factor of the model is ``active`` unless ``factor_status`` says otherwise (a
    factor a draft model version adds is a ``candidate``; ADR 0009). ``factor_rows``
    gives the library row of a factor fu does not define in ``fu.descriptors`` (a
    research factor ``fu factor add`` defined): its name, family, definition and inputs.
    ``first_observed`` gives each style's first fully observed date
    (:func:`fu.library.measure_first_observed`); without it every date is null.
    """
    from jsonschema import Draft202012Validator

    factor_status = factor_status or {}
    factor_rows = factor_rows or {}

    version, sha = code_version(allow_dirty=True)
    families = {"market": "market", "industry": "industry", "style": "style"}
    rows: list[dict[str, Any]] = []
    for f in factors:
        definition_version = DEFINITION_VERSION
        if f.role == "style":
            style = config.style(f.code)
            definition_version = style_definition_version(style)
            reads = ["panel_prices", "rates", "panel_universe", "panel_filings"]
            if any(c in _FUNDAMENTAL for c, _ in style.descriptors):
                reads.append("panel_statements")
            description = "Style: " + ", ".join(f"{c} x {w}" for c, w in style.descriptors)
            ref = f"fu.descriptors.{f.code}"
        elif f.role == "industry":
            reads, description, ref = (
                ["panel_classification"],
                f"Industry: {f.name}",
                ("fu.industries"),
            )
        else:
            reads, description, ref = [], "Market: every security has exposure 1", "fu.estimation"
        if f.code in factor_rows:
            row = dict(factor_rows[f.code])
        else:
            row = {
                "code": f.code,
                "name": f.name,
                "description": description,
                "factor_family": families[f.role],
                "definition_ref": ref,
                "definition_version": definition_version,
                "inputs": {"reads": reads},
                "lookback_sessions": None,
                "first_observed_date": None,
            }
        if first_observed is not None and f.code in first_observed:
            row["first_observed_date"] = first_observed[f.code]
        row["status"] = factor_status.get(f.code, "active")
        rows.append(row)
    doc = {
        "registry_version": 1,
        "generated_by": {"fu_version": version, "fu_git_sha": sha},
        "factors": rows,
        "models": [model_entry(config, factors, model_status)],
    }
    errors = sorted(Draft202012Validator(registry_schema()).iter_errors(doc), key=str)
    if errors:
        raise FuError("the registry document does not match fafnir's schema: " + errors[0].message)
    return doc


_FUNDAMENTAL = {
    "book_to_price",
    "earnings_to_price",
    "cash_flow_to_price",
    "sales_growth",
    "earnings_growth",
    "market_leverage",
    "debt_to_assets",
    "dividend_to_price",
    "gross_profit_to_assets",
    "return_on_equity",
    "asset_growth",
    "share_issuance",
}


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------
@dataclass
class RunResult:
    run_id: str
    artifact: Path
    manifest: dict[str, Any]
    state_path: Path | None
    state_sha256: str | None
    sessions: int
    new: bool  # False: the identical artifact was already published


def _sessions(source: Source, start: date, end: date) -> tuple[np.ndarray, dict[str, Any]]:
    read = source.rates(start, end)
    days = np.unique(
        np.asarray(read.table["date"].to_numpy(zero_copy_only=False), dtype="datetime64[D]")
    )
    return days, read.lineage


def _to_date(day: np.datetime64) -> date:
    return date.fromisoformat(str(day))


def _engine_end(
    source: Source, run_sessions: np.ndarray, lineage: list[dict[str, Any]]
) -> tuple[date, date | None]:
    """How far the exposure engine may take the calendar as known, and the next session.

    The ESTU is reviewed on the last session of each month, and the engine knows a
    session is a month's last only once its range reaches the month's last calendar
    day. A run ending on a month's last session (a Friday the 29th) would otherwise
    skip the review a longer run makes, and a daily run would disagree with a backfill.
    So when the next session in the exchange calendar falls in a later month, the
    engine's range runs to the month's last day. No session lies in between, so no
    price, and no statement or classification usable at the run's sessions, is added:
    the calendar is published in advance, and the point-in-time test holds every output
    at the run's sessions to the data known then.

    The next session (None when the calendar is not known that far) also tells whether
    the run's last session closes its year (:class:`fu.diagnostics.factor.RunDiagnostics`).
    """
    last = _to_date(run_sessions[-1])
    upcoming, block = _sessions(
        source, last + timedelta(days=1), last + timedelta(days=_CALENDAR_LOOKBACK)
    )
    lineage.append(block)
    if len(upcoming) == 0:
        return last, None  # the calendar is not known further: the month stays open
    nxt = _to_date(upcoming[0])
    if (nxt.year, nxt.month) == (last.year, last.month):
        return last, nxt
    following = date(last.year + (last.month == 12), last.month % 12 + 1, 1)
    return following - timedelta(days=1), nxt


def _whole_years(
    first: date, last: date, before: date | None, after: date | None
) -> tuple[int, ...]:
    """The calendar years every session of which, in the model's life, the run holds.

    A year opens in the run when the session before the run's first (``before``; None
    when the run starts the model) is in an earlier year, and closes in it when the
    session after its last (``after``; None when the calendar is not known that far) is
    in a later one. Years between the run's first and last are whole. A per-year
    statistic computed only over these years is the same whatever the chunking (the
    audit before M9, R2-3).
    """
    opens = before is None or before.year < first.year
    closes = after is not None and after.year > last.year
    return tuple(
        y
        for y in range(first.year, last.year + 1)
        if (y > first.year or opens) and (y < last.year or closes)
    )


def _fingerprint(block: dict[str, Any]) -> dict[str, Any]:
    """A lineage block without the time it was read."""
    return {k: v for k, v in block.items() if k != "read_at"}


def _derive_run_id(parts: dict[str, Any]) -> str:
    return str(uuid.uuid5(RUN_NAMESPACE, canonical_json(parts)))


_SCHEMA_SMALL = {
    "factor_return": pa.schema(
        [
            ("factor_code", pa.string()),
            ("date", pa.date32()),
            ("factor_return", pa.float64()),
            ("std_error", pa.float64()),
            ("t_stat", pa.float64()),
        ]
    ),
    "regression_stat": pa.schema(
        [
            ("date", pa.date32()),
            ("n_obs", pa.int32()),
            ("n_estu", pa.int32()),
            ("r2", pa.float64()),
            ("adj_r2", pa.float64()),
            ("condition_number", pa.float64()),
        ]
    ),
    "factor_covariance": pa.schema(
        [
            ("date", pa.date32()),
            ("n_factors", pa.int32()),
            ("packed_upper", pa.list_(pa.float64())),
            ("half_life_sessions", pa.int32()),
        ]
    ),
    "index_level": pa.schema(
        [
            ("factor_code", pa.string()),
            ("method", pa.string()),
            ("date", pa.date32()),
            ("level", pa.float64()),
            ("index_return", pa.float64()),
        ]
    ),
    "diagnostic": pa.schema(
        [
            ("date", pa.date32()),
            ("scope", pa.string()),
            ("name", pa.string()),
            ("factor_code", pa.string()),
            ("value", pa.float64()),
            ("threshold", pa.float64()),
            ("breached", pa.bool_()),
        ]
    ),
}


@dataclass
class _Small:
    """The small tables, accumulated as column lists."""

    data: dict[str, dict[str, list[Any]]] = field(
        default_factory=lambda: {
            name: {col: [] for col in schema.names} for name, schema in _SCHEMA_SMALL.items()
        }
    )

    def add(self, table: str, /, **row: Any) -> None:
        for col, values in self.data[table].items():
            values.append(row.get(col))

    def tables(self) -> dict[str, pa.Table]:
        return {
            name: pa.table(
                {
                    col: pa.array(vals, schema.field(col).type)
                    for col, vals in self.data[name].items()
                },
                schema=schema,
            )
            for name, schema in _SCHEMA_SMALL.items()
        }


def _diag(
    small: _Small, day: date, scope: str, name: str, value: float, code: str | None = None
) -> None:
    # No threshold applies to these rows, so none is breached: false, never null.
    # fafnir's factor.diagnostic.breached is NOT NULL (fafnir ADR 0026, amendment).
    small.add(
        "diagnostic",
        date=day,
        scope=scope,
        name=name,
        factor_code=code,
        value=float(value),
        threshold=None,
        breached=False,
    )


def _popcount(mask: np.ndarray) -> int:
    m = mask.astype(np.int64)
    total = 0
    while m.any():
        total += int(np.sum(m & 1))
        m = m >> 1
    return total


def compute_run(
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    date_from: date,
    date_to: date,
    run_type: str,
    out_dir: Path,
    state_dir: Path,
    *,
    allow_dirty: bool = False,
    write_state: bool = True,
    diagnostics: DiagnosticsConfig = DEFAULT_DIAGNOSTICS,
    begins: state_store.Generation | None = None,
    start_state_sha256: str | None = None,
) -> RunResult:
    """Compute ``[date_from, date_to]`` for one model version and publish the artifact.

    ``diagnostics`` sets the thresholds the run's diagnostic rows are judged by
    (:mod:`fu.diagnostics.factor`); it is recorded in the manifest and is part of the
    run's identity, not the model's. ``begins`` stores the end state as the first of a
    new generation (:mod:`fu.state`; a backfill's recompute). ``start_state_sha256``
    starts from the stored state with that hash, in whichever generation (a
    reproduction).
    """
    with stage("run", date_from=str(date_from), date_to=str(date_to), run_type=run_type):
        return _compute_run(
            source,
            config,
            sic_map,
            industry_map,
            date_from,
            date_to,
            run_type,
            out_dir,
            state_dir,
            allow_dirty=allow_dirty,
            write_state=write_state,
            diagnostics=diagnostics,
            begins=begins,
            start_state_sha256=start_state_sha256,
        )


def _compute_run(
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    date_from: date,
    date_to: date,
    run_type: str,
    out_dir: Path,
    state_dir: Path,
    *,
    allow_dirty: bool = False,
    write_state: bool = True,
    diagnostics: DiagnosticsConfig = DEFAULT_DIAGNOSTICS,
    begins: state_store.Generation | None = None,
    start_state_sha256: str | None = None,
) -> RunResult:
    """:func:`compute_run`, inside its ``run`` stage (:mod:`fu.stages`)."""
    if run_type not in ("daily", "backfill", "research"):
        raise InputError(f"run type {run_type!r}: expected daily, backfill or research")
    if allow_dirty and run_type != "research" and write_state:
        # ADR 0006, amendment 2026-12-03, item 3: a published daily or backfill run
        # names its commit, and the manifest has no way to say the tree was dirty
        # (the audit before M9, R2-6). A reproduction (write_state=False) publishes
        # nothing and may still run from a dirty tree.
        raise InputError(
            f"--allow-dirty is for research runs only, not a {run_type} run: its "
            "manifest names a commit, which a checkout with uncommitted changes does "
            "not describe; commit the changes, or run it as research"
        )
    started = datetime.now(UTC)
    fu_version, git_sha = code_version(allow_dirty)
    config = bind_maps(config, sic_map, industry_map)
    factors = model_factors(config, industry_map.industries)
    codes = tuple(f.code for f in factors)
    model = model_entry(config, factors)
    model_key = model_path_token(config.name, config.version)
    style_codes = tuple(s.code for s in config.styles)
    recoverable = {s for s in style_codes if s not in config.transformed_stored and s != "size"}
    industry_index = {name: i for i, name in enumerate(industry_map.industries)}
    industry_codes = [f.code for f in factors if f.role == "industry"]
    model_start = date.fromisoformat(config.start_date)
    if date_from < model_start:
        raise InputError(f"{date_from} is before the model's first date, {model_start}")
    if date_to < date_from:
        raise InputError(f"the range ends ({date_to}) before it starts ({date_from})")

    lineage: list[dict[str, Any]] = []
    run_sessions, cal = _sessions(source, date_from, date_to)
    lineage.append(cal)
    if len(run_sessions) == 0:
        raise InputError(f"no sessions between {date_from} and {date_to}")
    first_session = _to_date(run_sessions[0])
    if first_session > model_start:
        earlier, cal = _sessions(source, model_start, first_session - timedelta(days=1))
        lineage.append(cal)
    else:
        # The run starts on the model's first date: there is no earlier range to
        # read, and duk refuses one that ends before it starts.
        earlier = np.array([], dtype="datetime64[D]")
    starts_model = len(earlier) == 0
    engine_end, next_session = _engine_end(source, run_sessions, lineage)

    lam_f = decay(config.factor_cov_half_life)
    lam_s = decay(config.specific_half_life)
    state_input: dict[str, Any] | None = None
    if starts_model:
        estu_state = EstuState()
        prev: CrossSection | None = None
        factor_risk = FactorRiskState.empty(codes)
        specific = SpecificRiskState.empty()
        index = IndexState.base(codes, config.index_base_level)
        prev_day: date | None = None
        departed = state_store.Departed.empty(len(style_codes))
    else:
        prev_day = _to_date(earlier[-1])
        held, held_sha = state_store.load(state_dir, model_key, prev_day, start_state_sha256)
        held_dir = state_store.locate(state_dir, model_key, prev_day, held_sha)
        if held.config_hash != model["config_hash"]:
            raise InputError(
                f"the state as of {prev_day} was written for configuration "
                f"{held.config_hash}, not this model's {model['config_hash']}"
            )
        if held.factor_risk.codes != codes or held.style_codes != style_codes:
            raise InputError(f"the state as of {prev_day} has another factor list")
        estu_state, prev = held.estu, held.cross_section
        factor_risk, specific, index = held.factor_risk, held.specific, held.index
        departed = held.departed or state_store.Departed.empty(len(style_codes))
        state_input = {
            "read": "fu_state",
            "relations": [state_store.relation(state_dir, held_dir)],
            "sources": [
                {
                    "relation": "fu_state",
                    "max_ingestion_run_id": None,
                    "latest_loaded_at": None,
                    "sha256": held_sha,
                    "produced_by_run_id": held.produced_by,
                }
            ],
            "read_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fafnir_version": "none",
            "args": {"as_of": prev_day.isoformat()},
        }

    diag = RunDiagnostics(
        diagnostics,
        codes,
        style_codes,
        tuple(industry_codes),
        {s.code: tuple(c for c, _ in s.descriptors) for s in config.styles},
        whole_years=_whole_years(
            first_session,
            _to_date(run_sessions[-1]),
            None if starts_model else _to_date(earlier[-1]),
            next_session,
        ),
    )
    # The forecasts at the previous close, which today's returns are judged against.
    prev_cov = None
    prev_vol = np.zeros(0)
    if prev is not None:
        diag.seed(prev.ids, prev.exposures, prev.in_estu, prev.cap)
        prev_cov = factor_risk.covariance(config.factor_cov_min_sessions)
        prev_vol, _ = specific_risk(
            specific,
            prev.ids,
            prev.exposures,
            prev.industry,
            prev.in_estu,
            prev.cap,
            config.specific_min_obs,
            lam_s,
        )
    small = _Small()
    writer = ArtifactWriter(out_dir, f"run-{uuid.uuid4()}", model_key)
    per_day_rows: list[int] = []
    per_day_estu: list[int] = []
    imputed_values = 0
    exposure_rows = 0
    first_return_seen = not starts_model
    staged: state_store.StagedState | None = None
    try:
        for chunk in build_exposures(
            source, config, sic_map, industry_map, date_from, engine_end, estu_state
        ):
            lineage.extend(chunk.lineage)
            rows = chunk.rows
            rets = chunk.returns
            if len(rows):
                rows = rows.sort_values(["date", "security_id"], kind="stable").reset_index(
                    drop=True
                )
                bounds = {
                    pd.Timestamp(d): (int(g[0]), int(g[-1]) + 1)
                    for d, g in rows.groupby("date").indices.items()
                }
            else:
                bounds = {}
            ret_by_day = {pd.Timestamp(d): g for d, g in rets.groupby("date")} if len(rets) else {}
            n = len(rows)
            specific_return = np.full(n, np.nan)
            reg_weight = np.full(n, np.nan)
            spec_risk = np.full(n, np.nan)
            structural = np.zeros(n, bool)
            total_return = np.full(n, np.nan)
            return_imputed = np.zeros(n, bool)
            exits: list[dict[str, np.ndarray]] = []
            with stage("estimation", sessions=len(chunk.sessions)):
                for session in chunk.sessions:
                    day = _to_date(session)
                    ts = pd.Timestamp(session)
                    lo, hi = bounds.get(ts, (0, 0))
                    day_ids = rows["security_id"].to_numpy()[lo:hi].astype(np.int64)
                    day_ret = ret_by_day.get(ts)
                    if day_ret is not None and hi > lo:
                        pos = np.searchsorted(day_ret["security_id"].to_numpy(), day_ids)
                        ok = (pos < len(day_ret)) & (
                            day_ret["security_id"].to_numpy()[np.minimum(pos, len(day_ret) - 1)]
                            == day_ids
                        )
                        total_return[lo:hi][ok] = day_ret["total_return"].to_numpy()[pos[ok]]
                        return_imputed[lo:hi][ok] = day_ret["return_imputed"].to_numpy()[pos[ok]]

                    if prev is None:
                        # The model's first session: exposures only; every index starts here.
                        for k, code in enumerate(codes):
                            small.add(
                                "index_level",
                                factor_code=code,
                                method=METHOD,
                                date=day,
                                level=float(index.levels[k]),
                                index_return=None,
                            )
                    else:
                        consumed = np.zeros(0, np.int64)
                        # An imputed delisting return can land after its security left the
                        # coverage universe: its last row (carried in ``departed``) joins
                        # yesterday's cross-section for that return (ADR 0003; finding C1).
                        xs, vol_xs = prev, prev_vol
                        if day_ret is not None:
                            imp_ids = (
                                day_ret["security_id"]
                                .to_numpy()[day_ret["return_imputed"].to_numpy(dtype=bool)]
                                .astype(np.int64)
                            )
                            waiting = imp_ids[~np.isin(imp_ids, prev.ids)]
                            if waiting.size:
                                here = np.isin(waiting, departed.rows.ids)
                                if (~here).any():
                                    _diag(
                                        small,
                                        day,
                                        "return",
                                        "delisting_returns_unplaced",
                                        float((~here).sum()),
                                    )
                                if here.any():
                                    xs, vol_xs = _with_departed(
                                        prev, prev_vol, departed, waiting[here]
                                    )
                                    _diag(
                                        small,
                                        day,
                                        "return",
                                        "delisting_returns_carried",
                                        float(here.sum()),
                                    )
                        r = np.full(len(xs.ids), np.nan)
                        one = np.zeros(len(xs.ids), bool)
                        imputed_prev = np.zeros(len(xs.ids), bool)
                        if day_ret is not None:
                            ids_r = day_ret["security_id"].to_numpy()
                            pos = np.searchsorted(ids_r, xs.ids)
                            ok = (pos < len(ids_r)) & (
                                ids_r[np.minimum(pos, len(ids_r) - 1)] == xs.ids
                            )
                            r[ok] = day_ret["total_return"].to_numpy()[pos[ok]]
                            span = day_ret["sessions_spanned"].to_numpy()[pos[ok]]
                            imp = day_ret["return_imputed"].to_numpy()[pos[ok]]
                            one[ok] = (span == 1) | imp
                            imputed_prev[ok] = imp

                        consumed = xs.ids[imputed_prev & np.isfinite(r)]
                        res = estimate_day(xs, r, one, factors, config, keep_design=True)
                        first_return_seen = True
                        plausible = (r > -1.0) & (r <= config.return_screen_max)
                        diag.factor_bias(res.factor_return, prev_cov)
                        diag.portfolio_bias(
                            day,
                            xs.exposures,
                            xs.industry,
                            xs.in_estu,
                            xs.cap,
                            vol_xs,
                            r,
                            one & plausible,  # an imputed delisting return counts (minor 2)
                            prev_cov,
                        )
                        if res.estimated:
                            diag.regression(day, res.t_stat, res.design)
                            small.add(
                                "regression_stat",
                                date=day,
                                n_obs=res.n_obs,
                                n_estu=res.n_estu,
                                r2=res.r2,
                                adj_r2=res.adj_r2,
                                condition_number=res.condition_number,
                            )
                            for k, code in enumerate(codes):
                                if np.isfinite(res.factor_return[k]):
                                    small.add(
                                        "factor_return",
                                        factor_code=code,
                                        date=day,
                                        factor_return=float(res.factor_return[k]),
                                        std_error=float(res.std_error[k]),
                                        t_stat=float(res.t_stat[k]),
                                    )
                        else:
                            _diag(small, day, "return", "regression_not_run", 1.0)
                        for code in res.absent:
                            _diag(small, day, "return", "factor_absent", 1.0, code)
                        if res.screened.any():
                            _diag(
                                small, day, "return", "returns_screened", float(res.screened.sum())
                            )
                        index_ret = index.chain(res.factor_return)
                        for k, code in enumerate(codes):
                            small.add(
                                "index_level",
                                factor_code=code,
                                method=METHOD,
                                date=day,
                                level=float(index.levels[k]),
                                index_return=None
                                if not np.isfinite(index_ret[k])
                                else float(index_ret[k]),
                            )
                        if not factor_risk.update(res.factor_return, lam_f):
                            _diag(small, day, "risk", "covariance_session_incomplete", 1.0)
                        specific.update(xs.ids, res.specific_return, lam_s)
                        # The day's specific returns and weights go on the day's rows.
                        if hi > lo:
                            pos = np.searchsorted(xs.ids, day_ids)
                            ok = (pos < len(xs.ids)) & (
                                xs.ids[np.minimum(pos, len(xs.ids) - 1)] == day_ids
                            )
                            specific_return[lo:hi][ok] = res.specific_return[pos[ok]]
                            reg_weight[lo:hi][ok] = res.regression_weight[pos[ok]]
                        # A security in yesterday's cross-section with a return today but no
                        # row today (it left the coverage universe: a delisting, a lapsed
                        # cap) gets an exit row, so its return, weight and specific return
                        # are stored and attribution of a portfolio holding it still adds up.
                        gone = ~np.isin(xs.ids, day_ids) & (
                            np.isfinite(res.specific_return) | np.isfinite(res.regression_weight)
                        )
                        if gone.any():
                            exits.append(
                                {
                                    "security_id": xs.ids[gone],
                                    "date": np.full(int(gone.sum()), np.datetime64(day, "D")),
                                    "total_return": r[gone],
                                    "return_imputed": imputed_prev[gone],
                                    "regression_weight": res.regression_weight[gone],
                                    "specific_return": res.specific_return[gone],
                                }
                            )
                            _diag(small, day, "return", "exit_rows", float(gone.sum()))

                    cov = None
                    if first_return_seen and prev is not None:
                        cov = factor_risk.covariance(config.factor_cov_min_sessions)
                        if cov is None:
                            _diag(
                                small,
                                day,
                                "risk",
                                "covariance_absent_complete_sessions",
                                float(factor_risk.count),
                            )
                        else:
                            small.add(
                                "factor_covariance",
                                date=day,
                                n_factors=len(codes),
                                packed_upper=pack_upper(cov),
                                half_life_sessions=config.factor_cov_half_life,
                            )

                    # The cross-section at this close: next session's regressors.
                    if hi > lo:
                        block = rows.iloc[lo:hi]
                        exposures = np.column_stack(
                            [block[f"x_{s}"].to_numpy(dtype=float) for s in style_codes]
                        )
                        names = block["industry"].to_numpy()
                        industry = np.array(
                            [industry_index.get(v, -1) if v is not None else -1 for v in names], int
                        )
                        cur = CrossSection(
                            ids=day_ids,
                            exposures=exposures,
                            industry=industry,
                            in_estu=block["in_estu"].to_numpy(dtype=bool),
                            cap=block["cap"].to_numpy(dtype=float),
                        )
                        vol, struct = specific_risk(
                            specific,
                            cur.ids,
                            cur.exposures,
                            cur.industry,
                            cur.in_estu,
                            cur.cap,
                            config.specific_min_obs,
                            lam_s,
                        )
                        spec_risk[lo:hi] = vol
                        structural[lo:hi] = struct
                        if struct.any():
                            _diag(
                                small, day, "risk", "specific_risk_structural", float(struct.sum())
                            )
                        if np.isnan(vol).any():
                            _diag(
                                small,
                                day,
                                "risk",
                                "specific_risk_missing",
                                float(np.isnan(vol).sum()),
                            )
                        per_day_rows.append(hi - lo)
                        per_day_estu.append(int(cur.in_estu.sum()))
                        diag.cross_section(
                            day,
                            cur.ids,
                            cur.exposures,
                            cur.industry,
                            cur.in_estu,
                            cur.cap,
                            block["imputed_mask"].to_numpy(),
                            block["industry_carried_back"].to_numpy(dtype=bool),
                            block["estimated_fundamentals"].to_numpy(dtype=bool),
                            chunk.winsor_hits.get(str(session), {}),
                        )
                    else:
                        cur = CrossSection(
                            np.zeros(0, np.int64),
                            np.zeros((0, len(style_codes))),
                            np.zeros(0, int),
                            np.zeros(0, bool),
                            np.zeros(0),
                        )
                        _diag(small, day, "exposure", "no_covered_security", 1.0)
                    for style in chunk.absent.get(str(session), []):
                        _diag(small, day, "exposure", "style_absent", 1.0, style)
                    # Step 7's shift and scale for the styles whose transformed exposure is
                    # not stored: transformed = final * scale + shift on rows not imputed.
                    for style, (shift, scale) in chunk.restandardized.get(str(session), {}).items():
                        if style in recoverable and np.isfinite(scale):
                            _diag(small, day, "exposure", "restandardize_shift", shift, style)
                            _diag(small, day, "exposure", "restandardize_scale", scale, style)
                    if prev is not None:
                        departed = _roll_departed(
                            departed,
                            prev,
                            prev_vol,
                            cur.ids,
                            consumed,
                            config.delisting.carry_sessions,
                        )
                    prev, prev_day = cur, day
                    prev_cov = cov
                    prev_vol = spec_risk[lo:hi].copy() if hi > lo else np.zeros(0)

            with stage("artifact.rows", rows=n):
                if n:
                    imputed_values += _popcount(rows["imputed_mask"].to_numpy())
                    writer.add_rows("descriptor", _descriptor_table(rows, config))
                    table = _exposure_table(
                        rows,
                        style_codes,
                        config.transformed_stored,
                        dict(zip(industry_map.industries, industry_codes, strict=True)),
                        total_return,
                        return_imputed,
                        specific_return,
                        reg_weight,
                        spec_risk,
                        structural,
                    )
                    exposure_rows += table.num_rows
                    writer.add_rows("exposure", table)
                if exits:
                    table = _exit_table(exits, style_codes, config.transformed_stored)
                    exposure_rows += table.num_rows
                    writer.add_rows("exposure", table)
            estu_state = chunk.state
            del rows, rets, chunk
            memory.release()  # the chunk's panels back to the system (fu.memory)

        assert prev is not None and prev_day is not None
        fingerprint = {
            "config_hash": model["config_hash"],
            "model": model_key,
            "run_type": run_type,
            "date_from": first_session.isoformat(),
            "date_to": prev_day.isoformat(),
            "fu_version": fu_version,
            "fu_git_sha": git_sha,
            "inputs": [_fingerprint(b) for b in lineage],
            "state": None if state_input is None else state_input["sources"][0]["sha256"],
            "diagnostics": diagnostics.sha256(),
        }
        run_id = _derive_run_id(fingerprint)
        diag_input = diagnostics_lineage(
            diagnostics, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        inputs = ([state_input] if state_input else []) + [diag_input] + lineage
        with stage("diagnostics"):
            for row in diag.rows(
                small.data["factor_return"],
                small.data["regression_stat"],
                small.data["index_level"],
            ):
                small.add("diagnostic", **row)
        manifest = {
            "run_id": run_id,
            "run_type": run_type,
            "date_from": first_session.isoformat(),
            "date_to": prev_day.isoformat(),
            "model": {
                "name": config.name,
                "version": config.version,
                "model_family": config.model_family,
                "config_hash": model["config_hash"],
            },
            "code": {"fu_version": fu_version, "fu_git_sha": git_sha},
            "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "finished_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "host": socket.gethostname(),
            "inputs": inputs,
            "summary": {
                "sessions": len(run_sessions),
                "security_dates": int(exposure_rows),
                "estu_security_dates": int(sum(per_day_estu)),
                "imputed_values": int(imputed_values),
                "securities_per_day": {
                    "min": int(min(per_day_rows, default=0)),
                    "max": int(max(per_day_rows, default=0)),
                },
                "estu_per_day": {
                    "min": int(min(per_day_estu, default=0)),
                    "max": int(max(per_day_estu, default=0)),
                },
            },
        }
        writer.run_id = run_id
        # Stage the state before publishing: a state that differs from one already
        # stored for the date is refused here, while nothing has been published. A run
        # never publishes its artifact and then fails on its state.
        if write_state:
            with stage("state"):
                staged = state_store.stage(
                    state_dir,
                    state_store.RunState(
                        model_key=model_key,
                        config_hash=model["config_hash"],
                        as_of=prev_day,
                        estu=estu_state,
                        cross_section=prev,
                        style_codes=style_codes,
                        factor_risk=factor_risk,
                        specific=specific,
                        index=index,
                        produced_by=run_id,
                        departed=departed,
                    ),
                    begins,
                )
        try:
            with stage("artifact.write"):
                artifact, published, new = writer.finish(
                    small.tables(), manifest, first_session.isoformat(), prev_day.isoformat()
                )
        except BaseException:
            if staged is not None:
                state_store.discard(staged)
            raise
    except BaseException:
        writer.abandon()
        raise
    state_path: Path | None = None
    state_sha: str | None = None
    if staged is not None:
        state_path, state_sha = state_store.commit(staged)
    return RunResult(run_id, artifact, published, state_path, state_sha, len(run_sessions), new)


def _with_departed(
    prev: CrossSection,
    prev_vol: np.ndarray,
    departed: state_store.Departed,
    ids: np.ndarray,
) -> tuple[CrossSection, np.ndarray]:
    """``prev`` with the departed rows of ``ids`` added, in ``security_id`` order."""
    take = np.isin(departed.rows.ids, ids)
    d = departed.rows
    all_ids = np.concatenate([prev.ids, d.ids[take]])
    order = np.argsort(all_ids, kind="stable")
    xs = CrossSection(
        ids=all_ids[order],
        exposures=np.vstack([prev.exposures, d.exposures[take]])[order],
        industry=np.concatenate([prev.industry, d.industry[take]])[order],
        in_estu=np.concatenate([prev.in_estu, d.in_estu[take]])[order],
        cap=np.concatenate([prev.cap, d.cap[take]])[order],
    )
    vol = np.concatenate([prev_vol, departed.vol[take]])[order]
    return xs, vol


def _roll_departed(
    departed: state_store.Departed,
    prev: CrossSection,
    prev_vol: np.ndarray,
    today_ids: np.ndarray,
    consumed: np.ndarray,
    limit: int,
) -> state_store.Departed:
    """The departed set after a session.

    Rows age by one session; a security back in today's cross-section, or whose imputed
    return was placed today, leaves the set; yesterday's securities missing today join
    it with yesterday's row; a row older than ``limit`` sessions is dropped.
    """
    d = departed.rows
    keep = ~np.isin(d.ids, today_ids) & ~np.isin(d.ids, consumed) & (departed.age + 1 <= limit)
    new = ~np.isin(prev.ids, today_ids) & ~np.isin(prev.ids, consumed)
    new &= ~np.isin(prev.ids, d.ids[keep])
    ids = np.concatenate([d.ids[keep], prev.ids[new]])
    order = np.argsort(ids, kind="stable")
    rows = CrossSection(
        ids=ids[order],
        exposures=np.vstack([d.exposures[keep], prev.exposures[new]])[order],
        industry=np.concatenate([d.industry[keep], prev.industry[new]])[order],
        in_estu=np.concatenate([d.in_estu[keep], prev.in_estu[new]])[order],
        cap=np.concatenate([d.cap[keep], prev.cap[new]])[order],
    )
    vol = np.concatenate([departed.vol[keep], prev_vol[new]])[order]
    age = np.concatenate([departed.age[keep] + 1, np.ones(int(new.sum()), np.int64)])[order]
    return state_store.Departed(rows, vol, age)


def _descriptor_table(rows: pd.DataFrame, config: ModelConfig) -> pa.Table:
    cols: dict[str, Any] = {
        "security_id": pa.array(rows["security_id"].to_numpy(np.int64), pa.int64()),
        "date": pa.array(rows["date"].to_numpy("datetime64[D]"), pa.date32()),
    }
    for code in config.descriptor_codes:
        name = f"d_{code}"
        if name in rows:
            cols[code] = pa.array(rows[name].to_numpy(np.float32), pa.float32())
    kd = rows["knowledge_date"].to_numpy("datetime64[D]")
    cols["knowledge_date"] = pa.array(kd, pa.date32(), mask=np.isnat(kd))
    cols["estimated_fundamentals"] = pa.array(rows["estimated_fundamentals"].to_numpy(bool))
    return pa.table(cols)


def _exposure_table(
    rows: pd.DataFrame,
    style_codes: tuple[str, ...],
    transformed_styles: tuple[str, ...],
    industry_code_of: dict[str, str],
    total_return: np.ndarray,
    return_imputed: np.ndarray,
    specific_return: np.ndarray,
    reg_weight: np.ndarray,
    spec_risk: np.ndarray,
    structural: np.ndarray,
) -> pa.Table:
    def f64(values: np.ndarray) -> pa.Array:
        return pa.array(values, pa.float64(), mask=~np.isfinite(values))

    cols: dict[str, Any] = {
        "security_id": pa.array(rows["security_id"].to_numpy(np.int64), pa.int64()),
        "date": pa.array(rows["date"].to_numpy("datetime64[D]"), pa.date32()),
    }
    for s in style_codes:
        cols[s] = pa.array(rows[f"x_{s}"].to_numpy(np.float32), pa.float32())
    for s in transformed_styles:
        cols[f"{s}__transformed"] = pa.array(rows[f"t_{s}"].to_numpy(np.float32), pa.float32())
    cols["industry_code"] = pa.array(
        [industry_code_of.get(v) if v is not None else None for v in rows["industry"]],
        pa.string(),
    )
    cols["industry_carried_back"] = pa.array(rows["industry_carried_back"].to_numpy(bool))
    cols["in_estu"] = pa.array(rows["in_estu"].to_numpy(bool))
    # Contract v2: the cap this row's exposures were standardized with on its date,
    # exactly the array fu.exposures weighted the cap-weighted mean by. Present on every
    # ESTU row; null where fu holds no cap (fafnir ADR 0026, amendment).
    cols["market_cap"] = f64(rows["cap"].to_numpy(np.float64))
    cols["imputed"] = pa.array(rows["imputed_mask"].to_numpy(np.int32), pa.int32())
    cols["total_return"] = f64(total_return)
    cols["return_imputed"] = pa.array(return_imputed, pa.bool_())
    cols["regression_weight"] = f64(reg_weight)
    cols["specific_return"] = f64(specific_return)
    cols["specific_risk"] = f64(spec_risk)
    cols["specific_risk_structural"] = pa.array(structural, pa.bool_())
    cols["covered"] = pa.array(np.ones(len(rows), bool))
    return pa.table(cols, schema=_exposure_schema(style_codes, transformed_styles))


def _exposure_schema(
    style_codes: tuple[str, ...], transformed_styles: tuple[str, ...]
) -> pa.Schema:
    out = [pa.field("security_id", pa.int64()), pa.field("date", pa.date32())]
    out += [pa.field(s, pa.float32()) for s in style_codes]
    out += [pa.field(f"{s}__transformed", pa.float32()) for s in transformed_styles]
    out += [
        pa.field("industry_code", pa.string()),
        pa.field("industry_carried_back", pa.bool_()),
        pa.field("in_estu", pa.bool_()),
        pa.field("market_cap", pa.float64()),
        pa.field("imputed", pa.int32()),
        pa.field("total_return", pa.float64()),
        pa.field("return_imputed", pa.bool_()),
        pa.field("regression_weight", pa.float64()),
        pa.field("specific_return", pa.float64()),
        pa.field("specific_risk", pa.float64()),
        pa.field("specific_risk_structural", pa.bool_()),
        pa.field("covered", pa.bool_()),
    ]
    return pa.schema(out)


def _exit_table(
    exits: list[dict[str, np.ndarray]],
    style_codes: tuple[str, ...],
    transformed_styles: tuple[str, ...],
) -> pa.Table:
    """Rows for securities that left the coverage universe on a day they had a return.

    They carry the day's return, regression weight and specific return; exposures,
    industry and specific risk are null (nothing is known about them at that close),
    and ``covered`` is false.
    """
    col = {k: np.concatenate([e[k] for e in exits]) for k in exits[0]}
    n = len(col["security_id"])
    schema = _exposure_schema(style_codes, transformed_styles)

    def f64(values: np.ndarray) -> pa.Array:
        return pa.array(values, pa.float64(), mask=~np.isfinite(values))

    data: dict[str, Any] = {}
    for fld in schema:
        if fld.name == "security_id":
            data[fld.name] = pa.array(col["security_id"].astype(np.int64), pa.int64())
        elif fld.name == "date":
            data[fld.name] = pa.array(col["date"], pa.date32())
        elif fld.name in ("total_return", "regression_weight", "specific_return"):
            data[fld.name] = f64(col[fld.name].astype(float))
        elif fld.name == "return_imputed":
            data[fld.name] = pa.array(col["return_imputed"].astype(bool), pa.bool_())
        elif fld.name in (
            "in_estu",
            "industry_carried_back",
            "specific_risk_structural",
            "covered",
        ):
            data[fld.name] = pa.array(np.zeros(n, bool), pa.bool_())
        elif fld.name == "imputed":
            data[fld.name] = pa.array(np.zeros(n, np.int32), pa.int32())
        else:
            data[fld.name] = pa.nulls(n, fld.type)
    return pa.table(data, schema=schema)


def registry_json(
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    *,
    model_status: str = "draft",
    factor_status: dict[str, str] | None = None,
    factor_rows: dict[str, dict[str, Any]] | None = None,
    first_observed: dict[str, str | None] | None = None,
) -> str:
    """The registry file's text for this model, maps bound."""
    bound = bind_maps(config, sic_map, industry_map)
    doc = registry_document(
        bound,
        model_factors(bound, industry_map.industries),
        model_status=model_status,
        factor_status=factor_status,
        factor_rows=factor_rows,
        first_observed=first_observed,
    )
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


# ---------------------------------------------------------------------------
# Backfill
# ---------------------------------------------------------------------------
def _chunk_key(day: np.datetime64, chunk: str) -> tuple[int, ...]:
    d = _to_date(day)
    if chunk == "year":
        return (d.year,)
    if chunk == "quarter":
        return (d.year, (d.month - 1) // 3)
    if chunk == "month":
        return (d.year, d.month)
    raise InputError(f"chunk {chunk!r}: expected month, quarter or year")


def backfill(
    source: Source,
    config: ModelConfig,
    sic_map: SicMap,
    industry_map: IndustryMap,
    date_from: date,
    date_to: date,
    out_dir: Path,
    state_dir: Path,
    *,
    chunk: str = "year",
    allow_dirty: bool = False,
    diagnostics: DiagnosticsConfig = DEFAULT_DIAGNOSTICS,
    recompute: bool = False,
) -> list[dict[str, Any]]:
    """Compute a long range as one ``backfill`` run per chunk, resumably.

    Each chunk starts from the state the chunk before it stored, so the chunks equal one
    long run. A chunk whose end state is stored and whose artifact is published is
    skipped, which makes an interrupted backfill resumable and a repeated one a no-op.
    A stored state or artifact of another configuration under the same name and
    version is refused, never reported as this configuration's history (the audit
    before M9, R2-1).

    ``recompute`` computes every chunk of the range again, whatever is stored, into a
    new generation of states that starts at the range's first session (:mod:`fu.state`;
    ADR 0006, amendment 2026-12-25). It is for inputs repaired after they were read. No
    stored state or artifact is changed. The generation exists once its first chunk is
    stored; the same call without ``recompute`` then resumes it.
    """
    if allow_dirty:
        raise InputError(
            "--allow-dirty is for research runs only, not a backfill: its manifests name "
            "a commit, which a checkout with uncommitted changes does not describe"
        )
    sessions, _ = _sessions(source, date_from, date_to)
    if len(sessions) == 0:
        raise InputError(f"no sessions between {date_from} and {date_to}")
    bound = bind_maps(config, sic_map, industry_map)
    key = model_path_token(bound.name, bound.version)
    want = model_entry(bound, model_factors(bound, industry_map.industries))["config_hash"]
    groups: dict[tuple[int, ...], list[np.datetime64]] = {}
    for s in sessions:
        groups.setdefault(_chunk_key(s, chunk), []).append(s)
    begins = (
        state_store.next_generation(state_dir, key, _to_date(sessions[0]), want)
        if recompute
        else None
    )
    report: list[dict[str, Any]] = []
    for days in groups.values():
        first, last = _to_date(days[0]), _to_date(days[-1])
        if begins is None and state_store.exists(state_dir, key, last):
            held, _ = state_store.load(state_dir, key, last)
            if held.config_hash != want:
                raise InputError(
                    f"the state as of {last} in {state_dir} was written for configuration "
                    f"{held.config_hash}, not this one ({want}), under the same name and "
                    f"version {key}: use another --state-dir and --out, or the "
                    "configuration that wrote them"
                )
            manifest_path = Path(out_dir) / held.produced_by / "manifest.json"
            if manifest_path.exists():
                published = json.loads(manifest_path.read_text(encoding="utf-8"))
                if (published.get("model") or {}).get("config_hash") != want:
                    raise InputError(
                        f"the run {held.produced_by} in {out_dir} was computed for "
                        "another configuration than this one "
                        f"({want}) under {key}: use another --out"
                    )
                report.append(
                    {
                        "date_from": first.isoformat(),
                        "date_to": last.isoformat(),
                        "run_id": held.produced_by,
                        "status": "already_done",
                        "generation": state_store.generation_of(state_dir, key, last).number,
                        "computed_at": published["finished_at"],
                    }
                )
                continue
        result = compute_run(
            source,
            config,
            sic_map,
            industry_map,
            first,
            last,
            "backfill",
            out_dir,
            state_dir,
            allow_dirty=allow_dirty,
            diagnostics=diagnostics,
            begins=begins,
        )
        begins = None  # it exists now; the later chunks belong to it by their dates
        report.append(
            {
                "date_from": first.isoformat(),
                "date_to": last.isoformat(),
                "run_id": result.run_id,
                "status": "computed" if result.new else "already_published",
                "generation": state_store.generation_of(state_dir, key, last).number,
                "computed_at": result.manifest["finished_at"],
            }
        )
    return report
