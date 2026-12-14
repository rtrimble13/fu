"""The model document and its hash: how a model version is identified to fafnir.

``config_hash`` is written into every run manifest and into the registry file fu
exports; fafnir's loader refuses a run whose hash is not the one it stored. Both
sides must compute it the same way, so the rule is fafnir's (its
``doc/operations.md``, "The model hash"; ``fafnir.factor.registry.config_hash``) and
this module reproduces it. A test pins the hash of fafnir's example registry model.

This is the only place fu computes the hash, for both model kinds: ``config_hash`` for
a factor model (fafnir's factor rule, over the four-key document built here) and
``regime_config_hash`` for a regime model (fafnir's regime contract, over the whole
regime model document; its ``doc/schemas/README.md``, "The regime model hash"). Both
are the sha256 of the same canonical JSON.

The registry file's JSON Schema, ``schema/factor-registry.schema.json``, is a
byte-for-byte copy of fafnir's ``doc/schemas/factor-registry.schema.json``; the regime
manifest's, ``schema/regime-manifest.schema.json``, of its
``doc/schemas/regime-manifest.schema.json``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from functools import cache
from importlib import resources
from typing import Any


def _canonical_value(value: Any) -> Any:
    """One spelling per number: a float with an integral value becomes an int.

    ``5.0`` and ``5`` are the same number and must hash the same, whatever wrote
    the file (JSONB, a YAML reader, another language's JSON writer). Other floats
    are left for ``json`` to write in their shortest round-trip form. Booleans are
    not numbers. This mirrors ``fafnir.factor.registry`` exactly.
    """
    if isinstance(value, Mapping):
        return {key: _canonical_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, bool) or not isinstance(value, float):
        return value
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("NaN and infinities have no canonical JSON form")
    return int(value) if value.is_integer() else value


def canonical_json(value: Any) -> str:
    """``value`` as the one JSON text a hash is taken over.

    Object keys sorted, ``,`` and ``:`` as separators with no whitespace, non-ASCII
    characters written as themselves, a number with an integral value written as an
    integer (``5.0`` as ``5``) and any other number in its shortest round-trip form.
    NaN and the infinities are refused with ``ValueError``.
    """
    return json.dumps(
        _canonical_value(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def model_document(model: Mapping[str, Any]) -> dict[str, Any]:
    """Everything that can change a model version's outputs, and nothing else.

    Exactly four keys: ``model_family``, ``start_date`` (``YYYY-MM-DD``), ``config``
    and ``factors``. The factors are in ``position`` order, each with exactly
    ``code``, ``role``, ``position``, ``definition_version`` (empty string when
    absent or null), ``orthogonalize_against`` (a list of codes, in order; empty when absent)
    and ``descriptor_weights`` (an object; empty when absent). The name, the version
    label, the status and the index definitions are left out: none changes a number.
    A changed factor set is therefore a changed document and a changed hash.
    """
    return {
        "model_family": model["model_family"],
        "start_date": model["start_date"],
        "config": model["config"],
        "factors": [
            {
                "code": f["code"],
                "role": f["role"],
                "position": f["position"],
                "definition_version": f.get("definition_version") or "",
                "orthogonalize_against": list(f.get("orthogonalize_against") or []),
                "descriptor_weights": dict(f.get("descriptor_weights") or {}),
            }
            for f in sorted(model["factors"], key=lambda f: f["position"])
        ],
    }


def config_hash(model: Mapping[str, Any]) -> str:
    """sha256, as lower-case hex, of the UTF-8 canonical JSON of the model document."""
    return hashlib.sha256(canonical_json(model_document(model)).encode("utf-8")).hexdigest()


def regime_config_hash(document: Mapping[str, Any]) -> str:
    """sha256, as lower-case hex, of the UTF-8 canonical JSON of a regime model document.

    The whole document is hashed: its ``kind``, ``name``, input, specification, window,
    estimation, starts and refusal rules (fu ADR 0012, decision 17; fafnir's regime
    contract). The version label is not in it, so a version that changes nothing hashes
    as its predecessor.
    """
    return hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()


@cache
def regime_manifest_schema() -> dict[str, Any]:
    """The vendored JSON Schema of a regime run's manifest, contract version 1."""
    text = (
        resources.files("fu.artifacts")
        .joinpath("schema/regime-manifest.schema.json")
        .read_text(encoding="utf-8")
    )
    schema: dict[str, Any] = json.loads(text)
    return schema


@cache
def registry_schema() -> dict[str, Any]:
    """The vendored JSON Schema of the registry file, registry version 1."""
    text = (
        resources.files("fu.artifacts")
        .joinpath("schema/factor-registry.schema.json")
        .read_text(encoding="utf-8")
    )
    schema: dict[str, Any] = json.loads(text)
    return schema
