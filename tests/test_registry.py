"""The model hash and the vendored schemas: fu's copy of what fafnir owns (ADR 0006)."""

from __future__ import annotations

import copy
import hashlib
import json
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from fu.artifacts import (
    canonical_json,
    config_hash,
    model_document,
    regime_config_hash,
    regime_manifest_schema,
    registry_schema,
)

FIXTURES = Path(__file__).parent / "fixtures"
# fafnir's example registry, copied verbatim from its doc/schemas/examples/.
REGISTRY = FIXTURES / "factor-registry.example.json"
# The hash fafnir's doc/operations.md ("The model hash") states for that file's model,
# and which a test pins on fafnir's side too.
EXAMPLE_HASH = "0001f1cc35eca239ca028e1ca6a2223c66be87c7a8de9ecfd514c3bbc3fe7016"

# The schemas under src/fu/artifacts/schema/ are byte-for-byte copies of
# rtrimble13/fafnir doc/schemas/*.schema.json, which are authoritative. Never edit the
# copies. To refresh after fafnir changes one (a new contract or registry version):
#   cp <fafnir>/doc/schemas/{factor,regime}-*.schema.json src/fu/artifacts/schema/
#   cp <fafnir>/doc/schemas/examples/*.json tests/fixtures/
# then update these checksums, the code that reads the changed fields, and CHANGELOG.md.
VENDORED_SHA256 = {
    "factor-manifest.schema.json": (
        "b432f7ef17d4970378bb1f261b2c1876dab856df54c9808945ed40f9225e8d3c"
    ),
    "factor-registry.schema.json": (
        "77a1d0bc5b953a16ae1997c94a61881d96c8aaefb9bd77a44e9913301e59f592"
    ),
    "regime-manifest.schema.json": (
        "1e26b91f18c748fc481bf85945aaaabcf6aa2a4a1b073abf9437776a3f8daf96"
    ),
}

# The hash fafnir's doc/schemas/README.md ("The regime model hash") states for its
# example regime manifest's model document, and which fafnir's test pins too.
REGIME_EXAMPLE_HASH = "1ea07e6235b66393745fe7759cb6092de179b4f3ffcc32d7ba71da8f9ac6e5d2"


@pytest.fixture
def registry() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return loaded


@pytest.mark.parametrize("name", sorted(VENDORED_SHA256))
def test_vendored_schemas_are_the_recorded_copies(name: str) -> None:
    data = resources.files("fu.artifacts").joinpath(f"schema/{name}").read_bytes()
    assert hashlib.sha256(data).hexdigest() == VENDORED_SHA256[name]


def test_fafnirs_example_registry_is_valid(registry: dict[str, Any]) -> None:
    assert list(Draft202012Validator(registry_schema()).iter_errors(registry)) == []


def test_model_hash_reproduces_fafnirs(registry: dict[str, Any]) -> None:
    model = registry["models"][0]
    assert config_hash(model) == EXAMPLE_HASH == model["config_hash"]


def test_manifest_example_carries_the_same_hash(registry: dict[str, Any]) -> None:
    manifest = json.loads((FIXTURES / "factor-manifest.example.json").read_text())
    assert manifest["model"]["config_hash"] == config_hash(registry["models"][0])


def test_what_changes_the_hash_and_what_does_not(registry: dict[str, Any]) -> None:
    model = registry["models"][0]
    same = copy.deepcopy(model)
    same.update(name="renamed", version="9", status="draft", indices=[])
    same["factors"].reverse()  # the document orders by position, not by file order
    assert config_hash(same) == EXAMPLE_HASH

    dropped = copy.deepcopy(model)
    dropped["factors"].pop()  # a changed factor set is a different model
    reweighted = copy.deepcopy(model)
    reweighted["factors"][-1]["descriptor_weights"]["daily_std"] = 0.7
    reconfigured = copy.deepcopy(model)
    reconfigured["config"]["winsorize"]["k"] = 4.0
    for changed in (dropped, reweighted, reconfigured):
        assert config_hash(changed) != EXAMPLE_HASH


def test_absent_optional_factor_fields_hash_as_their_empty_values(
    registry: dict[str, Any],
) -> None:
    model = copy.deepcopy(registry["models"][0])
    market = model["factors"][0]
    assert market["orthogonalize_against"] == [] and market["descriptor_weights"] == {}
    del market["orthogonalize_against"]
    market["descriptor_weights"] = None
    assert config_hash(model) == EXAMPLE_HASH
    assert model_document(model)["factors"][0]["definition_version"] == "1"


def test_canonical_json_form() -> None:
    # One spelling per number: 5.0 and 5 are the same number and hash the same.
    assert canonical_json({"b": 1.0, "a": ["é", 2, 0.25]}) == '{"a":["é",2,0.25],"b":1}'
    assert canonical_json({"flag": True}) == '{"flag":true}'
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            canonical_json({"x": bad})


def test_a_respelled_config_keeps_its_hash(registry: dict[str, Any]) -> None:
    model = registry["models"][0]
    respelled = json.loads(
        json.dumps(model),
        parse_float=lambda t: int(float(t)) if float(t).is_integer() else float(t),
    )
    assert config_hash(respelled) == config_hash(model) == EXAMPLE_HASH


def test_a_misspelled_summary_key_is_refused() -> None:
    from fu.artifacts.manifest import validate_manifest  # noqa: PLC0415
    from fu.errors import InputError  # noqa: PLC0415

    example = json.loads((REGISTRY.parent / "factor-manifest.example.json").read_text("utf-8"))
    validate_manifest(example)
    example["summary"]["sesions"] = 3
    with pytest.raises(InputError):
        validate_manifest(example)


def test_regime_hash_reproduces_fafnirs() -> None:
    """fafnir's regime rule: the sha256 of the canonical JSON of the whole document."""
    manifest = json.loads((FIXTURES / "regime-manifest.example.json").read_text())
    document = manifest["model"]["document"]
    assert regime_config_hash(document) == REGIME_EXAMPLE_HASH
    assert manifest["model"]["config_hash"] == REGIME_EXAMPLE_HASH
    # The input digest rule, pinned on both sides (fafnir's README, "The input digest").
    rows = [["1960-02-01", "0.0031"], ["1960-03-01", "-0.0012"]]
    digest = hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()
    assert digest == "1ff19ce3bcd9c71552ed51ca27082a600ce66f5f0bfc9cc723e715adbe070354"


def test_fafnirs_example_regime_manifest_is_valid() -> None:
    manifest = json.loads((FIXTURES / "regime-manifest.example.json").read_text())
    validator = Draft202012Validator(regime_manifest_schema())
    assert list(validator.iter_errors(manifest)) == []
