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

from fu.artifacts import canonical_json, config_hash, model_document, registry_schema

FIXTURES = Path(__file__).parent / "fixtures"
# fafnir's example registry, copied verbatim from its doc/schemas/examples/.
REGISTRY = FIXTURES / "factor-registry.example.json"
# The hash fafnir's doc/operations.md ("The model hash") states for that file's model,
# and which a test pins on fafnir's side too.
EXAMPLE_HASH = "986b2c36a2efa3d98b72e3c0fae830020b0fcf05f9e5f159d2ec6c306d6b3270"

# The schemas under src/fu/artifacts/schema/ are byte-for-byte copies of
# rtrimble13/fafnir doc/schemas/*.schema.json, which are authoritative. Never edit the
# copies. To refresh after fafnir changes one (a new contract or registry version):
#   cp <fafnir>/doc/schemas/factor-*.schema.json src/fu/artifacts/schema/
#   cp <fafnir>/doc/schemas/examples/*.json tests/fixtures/
# then update these checksums, the code that reads the changed fields, and CHANGELOG.md.
VENDORED_SHA256 = {
    "factor-manifest.schema.json": (
        "d22d3383c76f384e818400153e7fbe858987974a6f6b554ba8ab51f8d95ab029"
    ),
    "factor-registry.schema.json": (
        "77a1d0bc5b953a16ae1997c94a61881d96c8aaefb9bd77a44e9913301e59f592"
    ),
}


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
    assert canonical_json({"b": 1.0, "a": ["é", 2]}) == '{"a":["é",2],"b":1.0}'
    with pytest.raises(ValueError):
        canonical_json({"x": float("nan")})
