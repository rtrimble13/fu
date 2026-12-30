"""Regime model versions: the document, its hash, and the model file (ADR 0012, decisions
17 and 18; EI-14.2).

A regime model is a model kind beside the factor models (decision 1). A version is a
**model document** (every choice that changes a number: the input and its transform,
the specification, the window rule, the estimation options, the starts and the seed,
the refusal rules), whose fields are fixed by fafnir's regime contract
(``fu/artifacts/schema/regime-manifest.schema.json``, ``$defs/model_document``), and its
hash, computed in one place, ``fu.artifacts.registry.regime_config_hash``
(invariant 11).

A version lives in a **model file**: the document, the name and version label, the
status (``draft`` or ``published``), the hash it was written with, and the version it
was made from. ``fu regime new`` writes a draft; ``fu regime publish FILE --yes``
publishes it, the owner's decision only. A model file is never rewritten: ``new``
refuses a path that exists, and ``publish`` refuses a file that is already published.
A file whose document no longer hashes to its recorded hash was edited and is refused.

Drafts run only as research (decision 18); the run commands hold to that (EI-14.3).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from fu.artifacts.registry import regime_config_hash, regime_manifest_schema
from fu.errors import InputError, UsageError
from fu.regime.switching import SwitchingInputError, SwitchingOptions

#: The model file's own layout version.
REGIME_MODEL_FILE_VERSION = 1

#: The first version's configuration, proposed for the owner's review (ADR 0012,
#: decisions 4 to 10; Gate B, 2026-12-06): the coincident composite's monthly log
#: change alone, two states with switching means and variances, no autoregressive term.
#: Every value is in the document and its hash; ``fu regime new`` writes it as a draft.
FIRST_DRAFT: dict[str, Any] = {
    "kind": "regime",
    "name": "us_cycle_v1",
    "input": {"code": "EI_COINCIDENT", "derivation_version": 1, "transform": "log_diff"},
    "specification": {
        "family": "markov_switching",
        "states": ["contraction", "expansion"],
        "switching": ["mean", "variance"],
        "ar_order": 0,
        "initial": "ergodic",
        "identification": "contraction_lower_mean",
    },
    "window": {"rule": "expanding", "start_month": "1960-01-01", "min_months": 120},
    "estimation": {
        "method": "maximum_likelihood_hamilton_filter",
        "optimizer": "scipy_bfgs",
        "max_iter": 500,
        "gtol": 1e-5,
        # In the input's units: a monthly log change has a standard deviation of
        # order 0.005, so this floor is about a five-hundredth of it.
        "sigma_floor": 1e-5,
        "floor_margin": 0.01,
    },
    "starts": {"split_quantiles": [0.1, 0.2, 0.3], "n_random": 7, "seed": 20261206},
    "refusal": {"grad_tolerance": 1e-3, "loglik_tolerance": 1e-6, "min_agreeing_starts": 2},
}

FIRST_VERSION = "1"

#: The document's parts a version may leave out (fafnir's contract version 2).
OPTIONAL_PARTS = ("outliers",)


@cache
def _document_validator() -> Draft202012Validator:
    schema = regime_manifest_schema()
    return Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/model_document"})


def switching_options(document: dict[str, Any]) -> SwitchingOptions:
    """The estimator's options a document states; refused if they do not make a valid
    set (the starts fewer than the agreement asked of them, a quantile repeated)."""
    est, starts, refusal = document["estimation"], document["starts"], document["refusal"]
    try:
        return SwitchingOptions(
            min_obs=int(document["window"]["min_months"]),
            sigma_floor=float(est["sigma_floor"]),
            floor_margin=float(est["floor_margin"]),
            split_quantiles=tuple(float(q) for q in starts["split_quantiles"]),
            n_random_starts=int(starts["n_random"]),
            seed=int(starts["seed"]),
            max_iter=int(est["max_iter"]),
            gtol=float(est["gtol"]),
            grad_tolerance=float(refusal["grad_tolerance"]),
            loglik_tolerance=float(refusal["loglik_tolerance"]),
            min_agreeing_starts=int(refusal["min_agreeing_starts"]),
        )
    except SwitchingInputError as exc:
        raise InputError(f"the model document's estimator options are invalid: {exc}") from exc


def check_document(document: Any, where: str = "the model document") -> dict[str, Any]:
    """``document`` if it is a regime model document fafnir's contract accepts and whose
    estimator options make a valid set; refused (``InputError``) otherwise."""
    errors = sorted(
        _document_validator().iter_errors(document), key=lambda e: list(e.absolute_path)
    )
    if errors:
        first = errors[0]
        at = "/".join(str(p) for p in first.absolute_path) or "(the document)"
        more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
        raise InputError(f"{where} is not a regime model document at {at}: {first.message}{more}")
    assert isinstance(document, dict)
    switching_options(document)
    return document


@dataclass
class RegimeModelFile:
    """A regime model version as a file."""

    name: str
    version: str
    document: dict[str, Any]
    status: str = "draft"
    #: ``{"name", "version", "config_hash"}`` of the version this one was made from.
    predecessor: dict[str, str] | None = None

    @property
    def config_hash(self) -> str:
        return regime_config_hash(self.document)

    @property
    def key(self) -> str:
        return f"{self.name}@{self.version}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "regime_model_file_version": REGIME_MODEL_FILE_VERSION,
            "kind": "regime",
            "name": self.name,
            "version": self.version,
            "status": self.status,
            "config_hash": self.config_hash,
            "predecessor": self.predecessor,
            "document": self.document,
        }

    def text(self) -> str:
        return json.dumps(self.as_dict(), indent=2, sort_keys=True) + "\n"


def load_regime_model(path: str | Path) -> RegimeModelFile:
    """A regime model file, checked: its layout, its document against fafnir's contract,
    its name against the document's, and its recorded hash against the document's."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read the regime model file {p}: {exc}") from exc
    if not isinstance(data, dict) or data.get("regime_model_file_version") != (
        REGIME_MODEL_FILE_VERSION
    ):
        raise InputError(
            f"{p}: not a regime model file (regime_model_file_version {REGIME_MODEL_FILE_VERSION})"
        )
    unknown = sorted(set(data) - set(RegimeModelFile("x", "x", {}).as_dict()))
    if unknown:
        raise InputError(f"{p}: unknown key(s) {', '.join(unknown)}")
    if data.get("status") not in ("draft", "published"):
        raise InputError(f"{p}: status must be draft or published")
    document = check_document(data.get("document"), f"{p}'s document")
    held = RegimeModelFile(
        name=str(data.get("name")),
        version=str(data.get("version")),
        document=document,
        status=data["status"],
        predecessor=data.get("predecessor"),
    )
    if held.name != document["name"]:
        raise InputError(f"{p}: the file names {held.name!r}, its document {document['name']!r}")
    if data.get("config_hash") != held.config_hash:
        raise InputError(
            f"{held.key} hashes to {held.config_hash[:12]}, not the "
            f"{str(data.get('config_hash'))[:12]} it was written with: the file was edited. "
            "A change is a new model version (fu regime new --from)"
        )
    return held


def _set(document: dict[str, Any], assignment: str) -> None:
    """Apply ``a.b.c=VALUE`` (VALUE as JSON, or a bare string) to an existing key, or to
    an optional part of the document the contract names (``outliers``) that is absent."""
    path, sep, raw = assignment.partition("=")
    if not sep or not path:
        raise UsageError(f"--set {assignment!r}: write KEY=VALUE, KEY a dotted path")
    keys = path.split(".")
    node: Any = document
    for key in keys[:-1]:
        if not isinstance(node, dict) or key not in node:
            raise UsageError(f"--set {path}: the document has no {key!r} there")
        node = node[key]
    optional = len(keys) == 1 and keys[0] in OPTIONAL_PARTS
    if not isinstance(node, dict) or (keys[-1] not in node and not optional):
        raise UsageError(f"--set {path}: the document has no such key")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    node[keys[-1]] = value


def new_regime_model(
    *,
    out: Path,
    version: str,
    source: Path | None,
    name: str | None,
    sets: list[str],
    dry_run: bool,
) -> dict[str, Any]:
    """Write a draft regime model file at ``out`` (never over an existing file).

    From ``source`` (a regime model file) with ``sets`` applied, or, without one, the
    first version's proposed configuration. A version whose document hashes as its
    source's changes nothing and is refused.
    """
    if out.exists():
        raise InputError(f"{out} exists: a model file is never rewritten; choose a new path")
    predecessor = None
    if source is not None:
        base = load_regime_model(source)
        document = copy.deepcopy(base.document)
        predecessor = {"name": base.name, "version": base.version, "config_hash": base.config_hash}
        if (name or base.name, version) == (base.name, base.version):
            raise UsageError(f"{base.key} exists already: give the new version a new label")
    else:
        document = copy.deepcopy(FIRST_DRAFT)
    if name is not None:
        document["name"] = name
    for assignment in sets:
        _set(document, assignment)
    check_document(document)
    made = RegimeModelFile(
        name=document["name"], version=version, document=document, predecessor=predecessor
    )
    if predecessor is not None and made.config_hash == predecessor["config_hash"]:
        raise InputError(
            f"{made.key} changes nothing from {predecessor['name']}@{predecessor['version']} "
            "(the same document and hash): a new version needs a change"
        )
    if not dry_run:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("x", encoding="utf-8") as handle:  # never over a file
            handle.write(made.text())
    return {
        "model": made.key,
        "model_status": "draft",
        "config_hash": made.config_hash,
        "predecessor": predecessor,
        "out": str(out),
        "dry_run": dry_run,
    }


def publish_regime_model(path: Path, *, dry_run: bool) -> dict[str, Any]:
    """Mark a draft regime model file ``published``: the owner's decision (decision 18).

    The draft is checked (layout, contract, hash) and rewritten once, with only its
    status changed. A published file is never rewritten again.
    """
    made = load_regime_model(path)
    if made.status == "published":
        raise InputError(f"{path} is already published; a published file is never rewritten")
    made.status = "published"
    if not dry_run:
        path.write_text(made.text(), encoding="utf-8")
    return {
        "model": made.key,
        "model_status": "published",
        "config_hash": made.config_hash,
        "out": str(path),
        "dry_run": dry_run,
    }
