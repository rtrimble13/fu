"""The factor library and model versions: fu's half of the factor lifecycle (ADR 0009).

The **library** is every factor fu can compute: the styles of the models it ships
(``fu.descriptors`` and :mod:`fu.model`) and the research factors ``fu factor add``
defines. A **model version** is a fixed set of factors and methodology; once fafnir
has it published it never changes, and any change that alters outputs is a new
version (``fu model new``). fafnir holds the lifecycle states readers see
(``factor.factor_def.status``: research, candidate, active, deprecated, retired) and
the model statuses (draft, published, production, superseded); fu writes the registry
files that move them (``fafnir factor registry sync``). Promotion, purges and every
load into the warehouse are fafnir's and the owner's, never fu's.

What lives here:

- :class:`FactorDefinition`: a factor's library row as ``fu factor add`` writes it
  (``factor.json``), with its descriptors and their weights.
- Research descriptor modules: a Python file whose ``@descriptor`` functions define a
  factor not yet merged into ``fu.descriptors``. A model that uses one records its
  sha256 in its configuration (so in its hash) and refuses a changed file.
- :class:`ModelFile`: a model version as a file, the full configuration plus its
  status, predecessor and the statuses of the factors it adds.
- The operations behind ``fu factor add``, ``fu factor retire``, ``fu model new``,
  ``fu model publish`` and ``fu index rebuild``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from dataclasses import dataclass, field, fields, replace
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from fu import descriptors as desc
from fu.data import V1_ITEMS
from fu.errors import InputError, OutputInvariantError, UsageError
from fu.indices import IndexState
from fu.model import IMPUTATION_ANCHOR, US_EQUITY_V1, DelistingRule, EstuRule, ModelConfig, Style

#: A factor code: fafnir's registry pattern.
CODE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")

#: What a descriptor may declare it reads: the fields ``fu.data``'s reads give the
#: engine (prices and returns, the risk-free return, the statement line items).
#: A descriptor that needs anything else needs ``fu.data`` (and perhaps duk) extended
#: first, in its own change.
PRICE_INPUTS: tuple[str, ...] = (
    "prices.total_return",
    "prices.market_cap",
    "prices.volume",
    "prices.shares_outstanding",
    "prices.close_raw",
)
RATE_INPUTS: tuple[str, ...] = ("rates.rf_return",)
STATEMENT_INPUTS: tuple[str, ...] = tuple(f"statements.{i}" for i in V1_ITEMS)
#: The universe read's attributes a descriptor may read. They are as fafnir holds them
#: today, not as of the session: a descriptor reading one states that limitation.
UNIVERSE_INPUTS: tuple[str, ...] = ("universe.exchange_code_current",)
KNOWN_INPUTS: frozenset[str] = frozenset(
    PRICE_INPUTS + RATE_INPUTS + STATEMENT_INPUTS + UNIVERSE_INPUTS
)

#: The longest window a descriptor may need: what the exposure engine reads before
#: each chunk (``fu.exposures.LOOKBACK_DAYS`` calendar days) covers 252 sessions and the
#: one before them, with a margin.
MAX_LOOKBACK_SESSIONS = 252

#: Families a library factor may have (fafnir's registry enum, less market and
#: industry: those are the model's, not the library's).
LIBRARY_FAMILIES = ("style", "technical", "fundamental")

#: Built-in model versions: those fu ships in code.
BUILTIN: dict[tuple[str, str], ModelConfig] = {
    (US_EQUITY_V1.name, US_EQUITY_V1.version): US_EQUITY_V1,
}

MODEL_FILE_VERSION = 1


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Research descriptor modules
# ---------------------------------------------------------------------------
def load_descriptor_module(
    path: str | Path, expected_sha256: str | None = None
) -> tuple[str, str, tuple[str, ...]]:
    """Import a research descriptor module; return (file name, sha256, codes it registers).

    The module registers its descriptors with ``fu.descriptors.descriptor``. A module
    already imported (same content) is not executed again, so its descriptors are not
    registered twice. With ``expected_sha256``, a file whose content differs is refused
    before it is executed: a changed definition is a new factor definition, or a new
    model version.
    """
    p = Path(path)
    if not p.is_file():
        raise InputError(f"no descriptor module at {p}")
    sha = _sha256(p)
    if expected_sha256 is not None and sha != expected_sha256:
        raise InputError(
            f"{p} has changed since it was recorded (sha256 {sha[:12]}, recorded "
            f"{expected_sha256[:12]}): a changed definition is defined again (fu factor "
            "add) and, in a model, is a new model version (fu model new)"
        )
    name = f"fu_research_{sha[:16]}"
    module: ModuleType | None = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, p)
        if spec is None or spec.loader is None:
            raise InputError(f"{p} is not an importable Python file")
        module = importlib.util.module_from_spec(spec)
        before = set(desc.REGISTRY)
        try:
            spec.loader.exec_module(module)
        except ValueError as exc:  # a code registered twice
            raise InputError(f"{p}: {exc}") from exc
        module.__dict__["__fu_descriptors__"] = tuple(sorted(set(desc.REGISTRY) - before))
        sys.modules[name] = module
    codes: tuple[str, ...] = module.__dict__.get("__fu_descriptors__", ())
    return p.name, sha, codes


def check_descriptor(code: str) -> desc.Descriptor:
    """The registered descriptor ``code``, its inputs checked against what fu reads."""
    found = desc.REGISTRY.get(code)
    if found is None:
        raise InputError(
            f"descriptor {code} is not registered: define it in fu.descriptors, or in the "
            "module given with --from-module"
        )
    unknown = sorted(set(found.inputs) - KNOWN_INPUTS)
    if unknown:
        raise InputError(
            f"descriptor {code} declares inputs fu does not read: {', '.join(unknown)}",
            problems=[
                "fu.data's reads give: " + ", ".join(sorted(KNOWN_INPUTS)),
                "a new input is its own change: fu.data (and duk, in fafnir, if the "
                "warehouse does not serve it) first",
            ],
        )
    if found.lookback_sessions > MAX_LOOKBACK_SESSIONS:
        raise InputError(
            f"descriptor {code} looks back {found.lookback_sessions} sessions; the exposure "
            f"engine reads {MAX_LOOKBACK_SESSIONS} (fu.exposures.LOOKBACK_DAYS): a longer "
            "window is its own change to the engine first"
        )
    return found


# ---------------------------------------------------------------------------
# Factor definitions
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FactorDefinition:
    """A library factor as ``fu factor add`` defines it (``factor.json``)."""

    code: str
    name: str
    factor_family: str
    descriptors: tuple[tuple[str, float], ...]
    orthogonalize_against: tuple[str, ...] = ()
    description: str | None = None
    definition_version: str = "1"
    #: ``(file name, sha256)`` of the research module defining its descriptors, or None
    #: when they are in ``fu.descriptors``.
    module: tuple[str, str] | None = None
    status: str = "research"
    first_observed_date: str | None = None

    @property
    def inputs(self) -> tuple[str, ...]:
        found: set[str] = set()
        for d, _ in self.descriptors:
            found.update(desc.REGISTRY[d].inputs)
        return tuple(sorted(found))

    @property
    def lookback_sessions(self) -> int:
        return max(desc.REGISTRY[d].lookback_sessions for d, _ in self.descriptors)

    @property
    def definition_ref(self) -> str:
        if self.module is None:
            return "fu.descriptors." + "+".join(d for d, _ in self.descriptors)
        return f"research:{self.module[0]}#" + "+".join(d for d, _ in self.descriptors)

    def style(self) -> Style:
        return Style(self.code, self.descriptors, self.orthogonalize_against)

    def registry_row(self, status: str | None = None) -> dict[str, Any]:
        """The factor's row in fafnir's registry file."""
        # As a style's row says: the exposure is standardized on the ESTU, so it also
        # reads the universe and filer status, whatever its descriptors read.
        reads = ["panel_prices", "rates", "panel_universe", "panel_filings"]
        if any(i.startswith("statements.") for i in self.inputs):
            reads.append("panel_statements")
        return {
            "code": self.code,
            "name": self.name,
            "description": self.description
            or "Descriptors: " + ", ".join(f"{d} x {w:g}" for d, w in self.descriptors),
            "factor_family": self.factor_family,
            "definition_ref": self.definition_ref,
            "definition_version": self.definition_version,
            "inputs": {"reads": reads, "fields": list(self.inputs)},
            "lookback_sessions": self.lookback_sessions,
            "first_observed_date": self.first_observed_date,
            "status": status or self.status,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "factor_family": self.factor_family,
            "description": self.description,
            "descriptors": [[d, w] for d, w in self.descriptors],
            "orthogonalize_against": list(self.orthogonalize_against),
            "definition_version": self.definition_version,
            "module": None if self.module is None else list(self.module),
            "status": self.status,
            "first_observed_date": self.first_observed_date,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FactorDefinition:
        try:
            return cls(
                code=data["code"],
                name=data["name"],
                factor_family=data["factor_family"],
                descriptors=tuple((str(d), float(w)) for d, w in data["descriptors"]),
                orthogonalize_against=tuple(data.get("orthogonalize_against") or ()),
                description=data.get("description"),
                definition_version=str(data.get("definition_version") or "1"),
                module=None if not data.get("module") else (data["module"][0], data["module"][1]),
                status=data.get("status") or "research",
                first_observed_date=data.get("first_observed_date"),
            )
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise InputError(f"not a factor definition: {exc}") from exc


def load_factor(path: str | Path) -> tuple[FactorDefinition, Path | None]:
    """A ``factor.json``, with its research module imported and checked.

    Returns the definition and the module's path (None for a library factor). The
    module is looked for beside the file, under its recorded file name; a module whose
    content differs from the recorded sha256 is refused.
    """
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read the factor definition {p}: {exc}") from exc
    factor = FactorDefinition.from_dict(data)
    module_path: Path | None = None
    if factor.module is not None:
        module_path = p.parent / factor.module[0]
        load_descriptor_module(module_path, factor.module[1])
    for d, _ in factor.descriptors:
        check_descriptor(d)
    return factor, module_path


def _parse_descriptors(specs: list[str]) -> tuple[tuple[str, float], ...]:
    """``CODE`` or ``CODE:WEIGHT``; weights default to equal and must sum to 1."""
    if not specs:
        raise UsageError("give at least one --descriptor CODE[:WEIGHT]")
    parsed: list[tuple[str, float | None]] = []
    for spec in specs:
        code, _, weight = spec.partition(":")
        try:
            parsed.append((code, float(weight) if weight else None))
        except ValueError as exc:
            raise UsageError(f"--descriptor {spec!r}: the weight is not a number") from exc
    if any(w is None for _, w in parsed):
        if any(w is not None for _, w in parsed):
            raise UsageError("give a weight for every descriptor, or for none")
        out = tuple((c, 1.0 / len(parsed)) for c, _ in parsed)
    else:
        out = tuple((c, float(w)) for c, w in parsed)  # type: ignore[arg-type]
    if any(w <= 0 for _, w in out):
        raise UsageError("descriptor weights must be positive")
    if abs(sum(w for _, w in out) - 1.0) > 1e-12:
        raise UsageError(f"descriptor weights sum to {sum(w for _, w in out):g}, not 1")
    if len({c for c, _ in out}) != len(out):
        raise UsageError("a descriptor is listed twice")
    return out


# ---------------------------------------------------------------------------
# Model files
# ---------------------------------------------------------------------------
def config_to_dict(config: ModelConfig) -> dict[str, Any]:
    """The configuration as plain data, every field (the model file's ``config``)."""
    from dataclasses import asdict

    data = asdict(config)
    data["styles"] = [
        {
            "code": s.code,
            "descriptors": [[d, w] for d, w in s.descriptors],
            "orthogonalize_against": list(s.orthogonalize_against),
        }
        for s in config.styles
    ]
    data["descriptor_modules"] = [list(m) for m in config.descriptor_modules]
    return data


def _tupled(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_tupled(v) for v in value)
    return value


def _build(cls: type, data: dict[str, Any], where: str) -> Any:
    names = {f.name for f in fields(cls)}
    unknown = sorted(set(data) - names)
    if unknown:
        raise InputError(f"{where}: unknown setting(s) {', '.join(unknown)}")
    return cls(**{k: _tupled(v) for k, v in data.items()})


def config_from_dict(data: dict[str, Any]) -> ModelConfig:
    """Inverse of :func:`config_to_dict`; refuses an unknown setting."""
    data = dict(data)
    try:
        estu = _build(EstuRule, data.pop("estu", {}), "estu")
        delisting = _build(DelistingRule, data.pop("delisting", {}), "delisting")
        styles = tuple(
            Style(
                s["code"],
                tuple((str(d), float(w)) for d, w in s["descriptors"]),
                tuple(s.get("orthogonalize_against") or ()),
            )
            for s in data.pop("styles")
        )
        config: ModelConfig = _build(ModelConfig, data, "config")
    except (KeyError, TypeError, ValueError) as exc:
        raise InputError(f"not a model configuration: {exc}") from exc
    return replace(config, estu=estu, delisting=delisting, styles=styles)


@dataclass
class ModelFile:
    """A model version as a file (``fu model new``): what fafnir's registry will hold."""

    config: ModelConfig
    status: str = "draft"
    #: ``{"name", "version", "config_hash"}`` of the version this one was made from.
    predecessor: dict[str, str] | None = None
    #: Factor code -> status, for factors this version adds (``candidate`` until it is
    #: production). Every other factor of the model is ``active``.
    factor_status: dict[str, str] = field(default_factory=dict)
    #: Factor code -> its library row, for factors not defined in ``fu.descriptors``.
    factor_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Research module file name -> its absolute path. Written relative to the model
    #: file's directory where the module is under it.
    module_paths: dict[str, str] = field(default_factory=dict)
    #: The configuration's hash when the file was written (None for a built-in model,
    #: whose hash depends on the maps it is run with). Checked on every use.
    config_hash: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.config.name, self.config.version)

    def as_dict(self, at: Path | None = None) -> dict[str, Any]:
        """The file's content; ``at`` is where it is written (module paths relative to it)."""
        paths = {
            m: p if at is None else str(_relative(Path(p), at.parent))
            for m, p in self.module_paths.items()
        }
        return {
            "model_file_version": MODEL_FILE_VERSION,
            "status": self.status,
            "config_hash": self.config_hash,
            "predecessor": self.predecessor,
            "factor_status": dict(sorted(self.factor_status.items())),
            "factor_rows": {k: self.factor_rows[k] for k in sorted(self.factor_rows)},
            "module_paths": dict(sorted(paths.items())),
            "config": config_to_dict(self.config),
        }

    def text(self, at: Path | None = None) -> str:
        return json.dumps(self.as_dict(at), indent=2, sort_keys=True) + "\n"

    def write(self, path: Path) -> None:
        """Write the file; a research module not under its directory is copied beside it.

        So a model file and its modules move together, and the file holds no absolute
        path. A copy has the same bytes, so the same sha256 the configuration records.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        for name, held in sorted(self.module_paths.items()):
            src = Path(held)
            if not _relative(src, path.parent).is_absolute():
                continue
            target = path.parent / name
            if target.exists() and target.read_bytes() != src.read_bytes():
                raise InputError(f"{target} exists with other content: not overwritten")
            target.write_bytes(src.read_bytes())
            self.module_paths[name] = str(target.resolve())
        path.write_text(self.text(path), encoding="utf-8")

    def registry_statuses(self) -> dict[str, str]:
        """What a registry export of this version says of its factors' statuses."""
        if self.status == "published":
            return {}  # every factor of a published version is active once it is production
        return dict(self.factor_status)


def load_model_file(path: str | Path) -> ModelFile:
    """A model file, its research modules imported and checked against the configuration."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read the model file {p}: {exc}") from exc
    if not isinstance(data, dict) or data.get("model_file_version") != MODEL_FILE_VERSION:
        raise InputError(f"{p}: not a model file (model_file_version {MODEL_FILE_VERSION})")
    if data.get("status") not in ("draft", "published"):
        raise InputError(f"{p}: status must be draft or published")
    held_hash = data.get("config_hash")
    if not isinstance(held_hash, str) or not held_hash:
        # A file with no recorded hash could not be checked, so any edit to it would
        # run under the version's name (the audit before M9, R2-2). fu model new
        # always records one; a built-in model is not a file.
        raise InputError(
            f"{p}: no config_hash: a model file records the hash it was written with, "
            "so that an edited file is refused (fu model new writes it)"
        )
    config = config_from_dict(data["config"])
    module_paths = {
        m: str((p.parent / rel).resolve()) for m, rel in (data.get("module_paths") or {}).items()
    }
    for name, sha in config.descriptor_modules:
        rel = module_paths.get(name)
        if rel is None:
            raise InputError(f"{p}: the model needs module {name} but names no path for it")
        load_descriptor_module(rel, sha)
    for style in config.styles:
        for d, _ in style.descriptors:
            if d not in desc.DERIVED:
                check_descriptor(d)
    return ModelFile(
        config,
        status=data["status"],
        predecessor=data.get("predecessor"),
        factor_status=dict(data.get("factor_status") or {}),
        factor_rows=dict(data.get("factor_rows") or {}),
        module_paths=module_paths,
        config_hash=held_hash,
    )


def check_model_hash(held: ModelFile, sic_map: Any, industry_map: Any) -> str:
    """The model's hash with these maps; refused if it is not the hash the file recorded.

    A model file edited by hand, or run with other industry maps than it was made with,
    is not the model version it names (ADR 0009, decision 2).
    """
    found = model_hash(held.config, sic_map, industry_map)
    if held.config_hash is None:
        # Only a built-in model has no recorded hash (resolve_model), and only as built.
        if BUILTIN.get(held.key) != held.config:
            raise InputError(
                f"{held.config.name} version {held.config.version} records no config_hash "
                "and is not a built-in model: it cannot be checked, so it is refused"
            )
        return found
    if found != held.config_hash:
        raise InputError(
            f"{held.config.name} version {held.config.version} hashes to {found[:12]}, "
            f"not the {held.config_hash[:12]} it was written with: the file was edited. "
            "A change is a new model version (fu model new)"
        )
    return found


def resolve_model(spec: str) -> ModelFile:
    """``NAME@VERSION`` of a built-in model, or the path of a model file."""
    if "@" in spec and not Path(spec).exists():
        name, _, version = spec.partition("@")
        found = BUILTIN.get((name, version))
        if found is None:
            known = ", ".join(f"{n}@{v}" for n, v in sorted(BUILTIN))
            raise InputError(f"no built-in model {spec}; built in: {known}; or give a model file")
        return ModelFile(found, status="published")
    return load_model_file(spec)


def model_hash(config: ModelConfig, sic_map: Any, industry_map: Any) -> str:
    """The configuration's ``config_hash``, maps bound (the one rule, fu.artifacts)."""
    from fu.estimation import model_factors
    from fu.run import bind_maps, model_entry

    bound = bind_maps(config, sic_map, industry_map)
    return str(model_entry(bound, model_factors(bound, industry_map.industries))["config_hash"])


# ---------------------------------------------------------------------------
# fu factor add
# ---------------------------------------------------------------------------
def add_factor(
    code: str,
    *,
    descriptors: list[str],
    family: str,
    name: str,
    out_dir: Path,
    module_path: Path | None = None,
    description: str | None = None,
    orthogonalize_against: tuple[str, ...] = (),
    base: ModelConfig = US_EQUITY_V1,
    compute: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Define a research factor in the library and, optionally, compute its history.

    Writes ``factor.json`` (the definition), ``registry.json`` (the factor's row,
    status ``research``, and no model: syncing it changes no model version) and, when
    ``compute`` names a source and a range, ``descriptors.parquet`` (the raw
    descriptors) and ``candidate.parquet`` (``date, security_id, value``: the factor's
    transformed exposure, standardized on the ESTU exactly as a style would be, for
    ``fu factor evaluate``). No published model changes: ``base`` is only read.
    """
    if not CODE.match(code):
        raise UsageError(f"{code!r} is not a factor code (lower case, digits, _; 63 at most)")
    if code == "market" or code.startswith("ind_"):
        raise UsageError(f"{code}: market and industry factors are the model's, not the library's")
    if family not in LIBRARY_FAMILIES:
        raise UsageError(f"--family {family!r}: one of {', '.join(LIBRARY_FAMILIES)}")
    if code in {s.code for s in base.styles}:
        raise InputError(f"{code} is already a style of {base.name} version {base.version}")
    module: tuple[str, str] | None = None
    if module_path is not None:
        file_name, sha, registered = load_descriptor_module(module_path)
        module = (file_name, sha)
    parsed = _parse_descriptors(descriptors)
    for d, _ in parsed:
        check_descriptor(d)
    if module is not None and not any(d in registered for d, _ in parsed):
        raise InputError(
            f"{module_path} registers none of the descriptors named: "
            f"it registers {', '.join(registered) or 'nothing'}"
        )
    bad = sorted(set(orthogonalize_against) - {s.code for s in base.styles})
    if bad:
        raise InputError(f"--orthogonalize-against: not styles of the base model: {', '.join(bad)}")
    factor = FactorDefinition(
        code=code,
        name=name,
        factor_family=family,
        descriptors=parsed,
        orthogonalize_against=tuple(orthogonalize_against),
        description=description,
        module=module,
    )
    result: dict[str, Any] = {
        "factor": code,
        "factor_status": "research",
        "definition_ref": factor.definition_ref,
        "inputs": list(factor.inputs),
        "lookback_sessions": factor.lookback_sessions,
        "out_dir": str(out_dir),
        "dry_run": dry_run,
    }
    if compute is not None:
        history = factor_history(factor, base, module_path=module_path, **compute)
        result.update(
            {
                "computed": {
                    k: v for k, v in history.items() if k not in ("descriptors", "candidate")
                }
            }
        )
    registry = factor_registry(factor)
    held = out_dir / "factor.json"
    if held.exists():
        other = json.loads(held.read_text(encoding="utf-8")).get("code")
        if other != code:
            raise InputError(f"{out_dir} holds the definition of {other}: give another --out")
    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        if module_path is not None:
            target = out_dir / module_path.name
            if target.resolve() != module_path.resolve():
                target.write_bytes(module_path.read_bytes())
        (out_dir / "factor.json").write_text(
            json.dumps(factor.as_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (out_dir / "registry.json").write_text(
            json.dumps(registry, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if compute is not None:
            pq.write_table(
                pa.Table.from_pandas(history["descriptors"], preserve_index=False),
                out_dir / "descriptors.parquet",
            )
            pq.write_table(
                pa.Table.from_pandas(history["candidate"], preserve_index=False),
                out_dir / "candidate.parquet",
            )
    result["files"] = (
        []
        if dry_run
        else sorted(p.name for p in out_dir.iterdir() if p.suffix in (".json", ".parquet", ".py"))
    )
    return result


def factor_registry(factor: FactorDefinition, status: str | None = None) -> dict[str, Any]:
    """A registry file with this one factor's row and no model."""
    return registry_file([factor.registry_row(status)])


def registry_file(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A factors-only registry file, checked against fafnir's schema.

    fafnir's sync adds or updates the factors it names and leaves every other factor,
    and every model, alone: such a file changes no model version.
    """
    from jsonschema import Draft202012Validator

    from fu.artifacts.registry import registry_schema
    from fu.run import code_version

    version, sha = code_version(allow_dirty=True)
    doc = {
        "registry_version": 1,
        "generated_by": {"fu_version": version, "fu_git_sha": sha},
        "factors": rows,
        "models": [],
    }
    errors = sorted(Draft202012Validator(registry_schema()).iter_errors(doc), key=str)
    if errors:
        raise OutputInvariantError(
            "the registry file does not match fafnir's schema: " + errors[0].message
        )
    return doc


def factor_history(
    factor: FactorDefinition,
    base: ModelConfig,
    *,
    source: Any,
    sic_map: Any,
    industry_map: Any,
    start: date,
    end: date,
    module_path: Path | None = None,
) -> dict[str, Any]:
    """The factor's raw descriptors and transformed exposure over [start, end].

    Runs the exposure engine on a research configuration: ``base`` with the factor
    appended as a style. Adding a style changes no other style's exposure (each is
    standardized, imputed and orthogonalized on its own definition), so the candidate is
    exactly what it would be inside a new model version. Nothing is published.
    """
    from fu.exposures import build_exposures, first_fully_observed

    modules = base.descriptor_modules
    if factor.module is not None:
        modules = modules + (factor.module,)
    research = replace(base, styles=base.styles + (factor.style(),), descriptor_modules=modules)
    frames = [
        c.rows
        for c in build_exposures(source, research, sic_map, industry_map, start, end)
        if len(c.rows)
    ]
    if not frames:
        raise InputError(f"no covered security between {start} and {end}")
    rows = pd.concat(frames, ignore_index=True)
    codes = [d for d, _ in factor.descriptors]
    keep = ["date", "security_id", "in_estu", "cap"] + [f"d_{d}" for d in codes]
    raw = rows[keep].rename(columns={f"d_{d}": d for d in codes})
    candidate = rows[["date", "security_id", f"t_{factor.code}"]].rename(
        columns={f"t_{factor.code}": "value"}
    )
    candidate = candidate[candidate["value"].notna()].reset_index(drop=True)
    styles = tuple(s.code for s in research.styles)
    first = first_fully_observed(rows, styles)[factor.code]
    estu = rows[rows["in_estu"]]
    observed = estu[f"t_{factor.code}"].notna().groupby(estu["date"]).mean()
    return {
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "sessions": int(rows["date"].nunique()),
        "rows": int(len(rows)),
        "candidate_rows": int(len(candidate)),
        "estu_observed_share_mean": float(observed.mean()) if len(observed) else None,
        "first_observed_date": first,
        "first_observed_note": "within the computed range only, and not recorded: the "
        "registry's date is measured over the full history (ADR 0005)",
        "descriptors": raw,
        "candidate": candidate,
    }


# ---------------------------------------------------------------------------
# fu factor retire
# ---------------------------------------------------------------------------
#: The longest gap in calendar days between two runs taken as consecutive. The exchange's
#: longest closure in the model's life is seven (2001-09-10 to 2001-09-17).
_MAX_RUN_GAP_DAYS = 7


def measure_first_observed(
    artifacts: list[Path], config: ModelConfig, config_hash: str
) -> dict[str, Any]:
    """Each style's first fully observed date (ADR 0005), from the model's own runs.

    ``artifacts`` are run artifacts of this model that start on its first session and
    follow one another with no gap or overlap. Anything else is refused: a date measured
    from a later start, or across a hole, would be later than the true one. A style that
    never reaches the share is null. The runs are read in date order, one at a time, and
    no further than the date the last style is found.
    """
    from fu.artifacts.reader import RunArtifact
    from fu.exposures import first_fully_observed

    runs = sorted((RunArtifact.open(p) for p in artifacts), key=lambda r: r.manifest["date_from"])
    if not runs:
        raise UsageError("no run artifacts to measure from")
    for run in runs:
        held = (run.manifest.get("model") or {}).get("config_hash")
        if held != config_hash:
            raise InputError(
                f"run {run.run_id} was computed by configuration {held}, not by "
                f"{config.name}@{config.version} ({config_hash})"
            )
    if runs[0].manifest["date_from"] > config.start_date:
        raise InputError(
            f"the runs start on {runs[0].manifest['date_from']}, after the model's start "
            f"date {config.start_date}: a date measured from them could be too late"
        )
    for before, after in zip(runs, runs[1:], strict=False):
        end = date.fromisoformat(before.manifest["date_to"])
        start = date.fromisoformat(after.manifest["date_from"])
        if not 0 < (start - end).days <= _MAX_RUN_GAP_DAYS:
            raise InputError(
                f"run {after.run_id} starts on {start}, and the run before it ends on "
                f"{end}: the runs must follow one another"
            )

    codes = [s.code for s in config.styles]
    found: dict[str, str | None] = dict.fromkeys(codes)
    read: list[RunArtifact] = []
    for run in runs:
        rows = run.exposures(["date", "security_id", "in_estu", "market_cap", "imputed", *codes])
        read.append(run)
        rows = rows.rename(
            columns={"market_cap": "cap", "imputed": "imputed_mask"} | {c: f"x_{c}" for c in codes}
        )
        for code, first in first_fully_observed(rows, tuple(codes)).items():
            found[code] = found[code] or first
        if all(found.values()):
            break
    return {
        "first_observed": found,
        "date_from": read[0].manifest["date_from"],
        "date_to": read[-1].manifest["date_to"],
        "run_ids": [r.run_id for r in read],
    }


def retire_factor(
    code: str,
    *,
    registry_path: Path,
    status: str,
    production: ModelFile,
    replacement: ModelFile | None = None,
) -> dict[str, Any]:
    """The registry file that soft-retires ``code``: its row with a new status, no model.

    ``deprecated`` or ``retired``; lineage is kept (fafnir keeps the row and every run
    that used it). A factor in the production model's factor set is refused, unless
    ``replacement`` is a model version made from production without it, and then only
    ``deprecated``: it is retired once the replacement is production. A hard purge is
    not fu's: it is ``fafnir factor purge``, run by the operator with confirmation.
    """
    if status not in ("deprecated", "retired"):
        raise UsageError(f"--status {status!r}: deprecated or retired")
    if code == "market" or code.startswith("ind_"):
        raise UsageError(
            f"{code}: market and industry factors are not retired here; an industry "
            "changes with the industry map, which is a new model version"
        )
    in_production = code in {s.code for s in production.config.styles}
    prod = f"{production.config.name} version {production.config.version}"
    if in_production:
        if replacement is None:
            raise InputError(
                f"{code} is in the production model ({prod}): retiring it needs a new model "
                "version without it (fu model new --remove), given with --replacement-model",
            )
        if code in {s.code for s in replacement.config.styles}:
            raise InputError(f"the replacement model still has {code}")
        pred = replacement.predecessor or {}
        if (pred.get("name"), pred.get("version")) != production.key:
            raise InputError(
                f"the replacement model was not made from the production model ({prod})"
            )
        if status != "deprecated":
            raise InputError(
                f"{code} is in the production model: it can only be deprecated until the "
                "replacement is production; retire it then"
            )
    try:
        doc = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read the registry file {registry_path}: {exc}") from exc
    rows = [f for f in doc.get("factors", []) if f.get("code") == code]
    if not rows:
        raise InputError(f"{registry_path} has no row for {code}")
    row = dict(rows[0])
    was = row.get("status")
    if was == "retired":
        raise InputError(f"{code} is already retired")
    row["status"] = status
    out = registry_file([row])
    return {
        "factor": code,
        "factor_status_was": was,
        "factor_status": status,
        "in_production_model": in_production,
        "replacement_model": None
        if replacement is None
        else f"{replacement.config.name}@{replacement.config.version}",
        "registry": out,
        "hard_purge": "not fu's: fafnir never deletes a factor's registry row; a model "
        "version's security-level files are removed by fafnir factor purge --model M "
        "--version V, which the operator runs after its --dry-run, with --yes",
    }


# ---------------------------------------------------------------------------
# fu model new / fu model publish
# ---------------------------------------------------------------------------
_SETTABLE_PREFIXES = {"estu": EstuRule, "delisting": DelistingRule}


def _apply_sets(config: ModelConfig, sets: list[str]) -> tuple[ModelConfig, dict[str, Any]]:
    """``PARAM=VALUE`` for a setting, or ``estu.PARAM`` / ``delisting.PARAM``.

    A scalar takes its value. A list of strings (``estu.domestic_forms``) takes
    ``A,B,C`` as the whole list, or ``PARAM+=A,B`` to append to the source's: items are
    trimmed, and an empty, repeated or (with ``+=``) already present item is refused.
    """
    applied: dict[str, Any] = {}
    for item in sets:
        key, sep, raw = item.partition("=")
        if not sep:
            raise UsageError(f"--set {item!r}: expected PARAM=VALUE")
        append = key.endswith("+")
        key = key.removesuffix("+")
        target: Any = config
        prefix, dot, leaf = key.partition(".")
        if dot:
            if prefix not in _SETTABLE_PREFIXES:
                raise UsageError(f"--set {key}: nested settings are estu.* and delisting.*")
            target = getattr(config, prefix)
        else:
            leaf = key
        names = {f.name for f in fields(target)}
        if leaf not in names or leaf in ("name", "version", "styles", "descriptor_modules"):
            raise UsageError(f"--set {key}: not a settable model setting")
        current = getattr(target, leaf)
        value: Any
        if isinstance(current, tuple) and all(isinstance(v, str) for v in current):
            value = _string_list(key, raw, current if append else ())
        elif append:
            raise UsageError(f"--set {key}+=: only a list setting can be appended to")
        elif not isinstance(current, (str, int, float, bool)):
            raise UsageError(f"--set {key}: only scalar and string-list settings can be set")
        else:
            try:
                if isinstance(current, bool):
                    value = {"true": True, "false": False}[raw.lower()]
                else:
                    value = type(current)(raw)
            except (KeyError, ValueError) as exc:
                raise UsageError(f"--set {key}={raw}: not a {type(current).__name__}") from exc
        if dot:
            config = replace(config, **{prefix: replace(target, **{leaf: value})})
        else:
            config = replace(config, **{leaf: value})
        applied[key] = list(value) if isinstance(value, tuple) else value
    return config, applied


def _string_list(key: str, raw: str, base: tuple[str, ...]) -> tuple[str, ...]:
    """``A,B,C`` as a tuple appended to ``base``; nothing empty, repeated or present."""
    items = [part.strip() for part in raw.split(",")]
    if any(not part for part in items):
        raise UsageError(f"--set {key}: an empty item in {raw!r}")
    seen = set(base)
    for part in items:
        if part in seen:
            raise UsageError(f"--set {key}: {part!r} is listed twice")
        seen.add(part)
    return base + tuple(items)


def _restyle(
    styles: list[Style], specs: list[str], factor_rows: dict[str, Any]
) -> dict[str, Style]:
    """``CODE=D:W,D:W`` per spec: the style ``CODE`` with these descriptors."""
    out: dict[str, Style] = {}
    codes = {s.code: s for s in styles}
    for spec in specs:
        code, sep, raw = spec.partition("=")
        code = code.strip()
        if not sep or not raw.strip():
            raise UsageError(f"--style {spec!r}: expected CODE=DESCRIPTOR:WEIGHT,...")
        if code not in codes:
            raise InputError(f"--style {code}: not a style of the source model")
        if code in out:
            raise UsageError(f"--style {code}: given twice")
        if code in factor_rows:
            raise InputError(
                f"--style {code}: a factor added from the library keeps its definition; "
                "define the new one with fu factor add and --add it"
            )
        parsed = _parse_descriptors([part.strip() for part in raw.split(",")])
        for d, _ in parsed:
            check_descriptor(d)
        if parsed == codes[code].descriptors:
            raise InputError(f"--style {code}: these are the source's descriptors and weights")
        out[code] = replace(codes[code], descriptors=parsed)
    return out


def new_model(
    source: ModelFile,
    *,
    version: str,
    name: str | None,
    add: list[Path],
    remove: list[str],
    sets: list[str],
    sic_map: Any,
    industry_map: Any,
    out: Path,
    dry_run: bool = False,
    restyle: list[str] | None = None,
) -> tuple[ModelFile, dict[str, Any]]:
    """A new draft model version from ``source``; ``source`` itself is never written.

    Refuses: the same name and version as the source (a version is never edited; a
    published one is immutable), an output file holding a published version, removing
    the imputation anchor or a style another style is orthogonalized against, adding a
    factor already present, and a configuration identical to the source's (the same
    configuration is the same model version).

    ``restyle`` (``CODE=D:W,D:W``) gives a style of the source new descriptors and
    weights in place: its code, its order and what it is orthogonalized against stay.
    """
    config = source.config
    new_name = name or config.name
    if (new_name, version) == source.key:
        raise InputError(
            f"{new_name} version {version} is the version this is made from: a model "
            "version is never edited; give a new --version"
        )
    if not CODE.match(new_name):
        raise UsageError(f"--name {new_name!r} is not a model name")
    if out.exists():
        held = load_model_file(out)
        if held.status != "draft":
            raise InputError(f"{out} holds a published model version: it is never rewritten")
        if held.key != (new_name, version):
            raise InputError(f"{out} holds {held.key[0]} version {held.key[1]}, not this one")
    styles = list(config.styles)
    codes = [s.code for s in styles]
    for code in remove:
        if code not in codes:
            raise InputError(
                f"--remove {code}: not a style of {config.name} version {config.version}"
            )
        if code == IMPUTATION_ANCHOR:
            raise InputError(f"--remove {code}: the other styles are imputed on it")
    kept = [s for s in styles if s.code not in remove]
    restyled = _restyle(kept, restyle or [], source.factor_rows)
    kept = [restyled.get(s.code, s) for s in kept]
    for s in kept:
        bad = sorted(set(s.orthogonalize_against) & set(remove))
        if bad:
            raise InputError(f"--remove {', '.join(bad)}: {s.code} is orthogonalized against it")
    modules = dict(config.descriptor_modules)
    module_paths = dict(source.module_paths)
    factor_status = {k: v for k, v in source.factor_status.items() if k not in remove}
    factor_rows = {k: v for k, v in source.factor_rows.items() if k not in remove}
    added: list[str] = []
    for path in add:
        factor, module_path = load_factor(path)
        if factor.code in {s.code for s in kept}:
            raise InputError(f"--add {path}: {factor.code} is already in the model")
        bad = sorted(set(factor.orthogonalize_against) - {s.code for s in kept})
        if bad:
            raise InputError(
                f"--add {factor.code}: orthogonalized against styles not in the model: "
                + ", ".join(bad)
            )
        kept.append(factor.style())
        added.append(factor.code)
        factor_status[factor.code] = "candidate"
        if factor.module is not None and module_path is not None:
            modules[factor.module[0]] = factor.module[1]
            module_paths[factor.module[0]] = str(module_path.resolve())
        factor_rows[factor.code] = factor.registry_row()
    config, applied = _apply_sets(config, sets)
    used = {d for s in kept for d, _ in s.descriptors}
    modules = {
        m: sha
        for m, sha in modules.items()
        if any(d in _module_codes(Path(module_paths.get(m, m))) for d in used)
    }
    module_paths = {m: p for m, p in module_paths.items() if m in modules}
    config = replace(
        config,
        name=new_name,
        version=version,
        styles=tuple(kept),
        descriptor_modules=tuple(sorted(modules.items())),
        sic_map_sha256="",
        industry_map_sha256="",
    )
    from fu.exposures import check_winsor_among_nonzero

    check_winsor_among_nonzero(config)
    # The new version is bound to the maps given: they are in its hash, and a run with
    # other maps is refused (fu.run.bind_maps).
    from fu.run import bind_maps

    config = bind_maps(config, sic_map, industry_map)
    before = source.config_hash or model_hash(source.config, sic_map, industry_map)
    after = model_hash(config, sic_map, industry_map)
    if after == before:
        raise InputError(
            "the new version's configuration is the source's (same config_hash): the same "
            "configuration is the same model version"
        )
    made = ModelFile(
        config,
        status="draft",
        predecessor={
            "name": source.config.name,
            "version": source.config.version,
            "config_hash": before,
        },
        factor_status=factor_status,
        factor_rows=factor_rows,
        module_paths=module_paths,
        config_hash=after,
    )
    if not dry_run:
        made.write(out)
    return made, {
        "model": f"{new_name}@{version}",
        "model_status": "draft",
        "config_hash": after,
        "predecessor": made.predecessor,
        "added": added,
        "removed": list(remove),
        "restyled": {c: [list(d) for d in st.descriptors] for c, st in restyled.items()},
        "set": applied,
        "styles": [s.code for s in kept],
        "out": str(out),
        "dry_run": dry_run,
    }


def _relative(path: Path, base: Path) -> Path:
    try:
        return path.resolve().relative_to(base.resolve())
    except ValueError:
        return path.resolve()


def _module_codes(path: Path) -> tuple[str, ...]:
    if not path.is_file():
        return ()
    return load_descriptor_module(path)[2]


def publish_model(path: Path, *, dry_run: bool) -> dict[str, Any]:
    """Mark a draft model file ``published``: the owner's decision (ADR 0009).

    Only the file's status changes; fafnir freezes the version when the registry file
    that says ``published`` is synced. A published file is never rewritten again.

    A version that uses a research descriptor module is refused: a published version
    runs nightly on the host from the released fu, so every descriptor it uses is in
    ``fu.descriptors``, reviewed and released, first (the add-factor skill, step 7).
    """
    made = load_model_file(path)
    if made.status == "published":
        raise InputError(f"{path} is already published")
    if made.config.descriptor_modules:
        names = ", ".join(m for m, _ in made.config.descriptor_modules)
        raise InputError(
            f"{made.config.name} version {made.config.version} uses research descriptor "
            f"modules ({names}): move the descriptors into fu.descriptors in a release, "
            "define the factor again without --from-module, and make the version from that"
        )
    made.status = "published"
    if not dry_run:
        made.write(path)
    return {
        "model": f"{made.config.name}@{made.config.version}",
        "model_status": "published",
        "out": str(path),
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# fu index rebuild
# ---------------------------------------------------------------------------
def rebuild_indices(artifacts: list[Path]) -> dict[str, Any]:
    """Recompute index levels from the runs' stored factor returns and compare.

    Index levels come only from runs: a run chains them in passing (ADR 0002), and a
    restated history is a new run, which chains them again. An index built apart from a
    run would be a second source of the same numbers, so this command builds none: it
    rechains ``factor_return.parquet`` from each factor's first stored level, across the
    runs given in date order, and reports every level that differs from
    ``index_level.parquet``. It is the consistency check for a restatement or a restore.
    """
    from fu.artifacts.reader import RunArtifact

    if not artifacts:
        raise UsageError("give the run artifacts")
    runs = [RunArtifact.open(p) for p in artifacts]
    models = {
        (r.context()["model_name"], r.context()["model_version"], r.context()["config_hash"])
        for r in runs
    }
    if len(models) != 1:
        raise InputError("the artifacts are of more than one model version or configuration")
    returns = pd.concat([r.small("factor_return") for r in runs], ignore_index=True)
    stored = pd.concat([r.small("index_level") for r in runs], ignore_index=True)
    stored = stored.sort_values(["factor_code", "date"], kind="stable")
    if stored.duplicated(["factor_code", "date"]).any():
        raise InputError("the artifacts overlap: a date appears in more than one run")
    f = returns.set_index(["factor_code", "date"])["factor_return"]
    checked = 0
    mismatches: list[dict[str, Any]] = []
    for code, rows in stored.groupby("factor_code", sort=True):
        state = IndexState((str(code),), np.array([float(rows["level"].iloc[0])]))
        for day, level, stored_ret in (
            rows[["date", "level", "index_return"]].iloc[1:].itertuples(index=False)
        ):
            r = f.get((code, day))
            ret = state.chain(np.array([np.nan if r is None else float(r)]))[0]
            want = float(state.levels[0])
            checked += 1
            same_ret = (np.isnan(ret) and pd.isna(stored_ret)) or (
                not pd.isna(stored_ret) and float(stored_ret) == float(ret)
            )
            if want != float(level) or not same_ret:
                mismatches.append(
                    {
                        "factor_code": str(code),
                        "date": str(day),
                        "stored_level": float(level),
                        "rebuilt_level": want,
                        "stored_index_return": None if pd.isna(stored_ret) else float(stored_ret),
                        "factor_return": None if np.isnan(ret) else float(ret),
                    }
                )
    if mismatches:
        raise OutputInvariantError(
            f"{len(mismatches)} stored index level(s) differ from the stored factor returns "
            "(or the runs given are not contiguous)",
            mismatches=mismatches[:50],
            checked=checked,
        )
    model = next(iter(models))
    return {
        "model": f"{model[0]}@{model[1]}",
        "config_hash": model[2],
        "run_ids": [r.run_id for r in runs],
        "factors": int(stored["factor_code"].nunique()),
        "levels_checked": checked,
        "mismatches": 0,
    }
