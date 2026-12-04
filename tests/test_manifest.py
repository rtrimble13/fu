"""The manifest contract: what fu must write and fafnir's loader will accept (ADR 0006)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from fu.artifacts import ManifestError, load_manifest, model_path_token, validate_manifest

# fafnir's own example manifest, copied verbatim from its doc/schemas/examples/: both
# repositories validate this one document against the one schema.
FIXTURE = Path(__file__).parent / "fixtures" / "factor-manifest.example.json"


@pytest.fixture
def manifest() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def test_fixture_manifest_is_valid() -> None:
    assert load_manifest(FIXTURE)["contract_version"] == 2


def test_model_is_named_without_fafnirs_model_id(manifest: dict[str, Any]) -> None:
    # fu cannot know fafnir's model_id: name, version and config_hash identify the model.
    assert "model_id" not in manifest["model"]
    validate_manifest(manifest)
    manifest["model"]["model_id"] = 7  # allowed when known; the loader cross-checks it
    validate_manifest(manifest)


def test_model_path_token_is_name_dot_version(manifest: dict[str, Any]) -> None:
    token = model_path_token("us_equity_v1", "1")
    assert token == "us_equity_v1.1"
    exposure = manifest["outputs"][1]
    exposure["path"] = f"exposure/model={token}/year=2026/part-0.parquet"
    validate_manifest(manifest)


def test_descriptor_only_run_is_valid(manifest: dict[str, Any]) -> None:
    manifest["model"] = None
    manifest["outputs"] = manifest["outputs"][:1]
    validate_manifest(manifest)


def _break(m: dict[str, Any], how: str) -> None:
    if how == "wrong contract version":
        m["contract_version"] = 3  # neither 1 nor 2
    elif how == "no outputs":
        m["outputs"] = []
    elif how == "lineage without read_at":
        del m["inputs"][0]["read_at"]
    elif how == "lineage source without its load marker":
        del m["inputs"][0]["sources"][0]["max_ingestion_run_id"]
    elif how == "model without config_hash":
        del m["model"]["config_hash"]
    elif how == "code without fu_git_sha":
        del m["code"]["fu_git_sha"]
    elif how == "summary without sessions":
        del m["summary"]["sessions"]
    elif how == "small file in a directory":
        m["outputs"][2]["path"] = "extra/factor_return.parquet"
    elif how == "bad checksum":
        m["outputs"][0]["sha256"] = "abc"
    elif how == "absolute path":
        m["outputs"][0]["path"] = "/etc/descriptor/year=2025/x.parquet"
    elif how == "path escapes":
        m["outputs"][0]["path"] = "descriptor/../../x.parquet"
    elif how == "unknown field":
        m["surprise"] = 1
    elif how == "dates reversed":
        m["date_from"], m["date_to"] = "2026-12-03", "2026-12-02"
    elif how == "not a calendar date":
        m["date_from"] = m["date_to"] = "2026-02-30"
    elif how == "output outside run range":
        m["outputs"][2]["date_to"] = "2026-12-10"
    elif how == "duplicate path":
        m["outputs"][1]["path"] = m["outputs"][0]["path"]
    elif how == "exposure files under two model segments":
        second = copy.deepcopy(m["outputs"][1])
        second["path"] = "exposure/model=another_model.1/year=2026/part-0.parquet"
        m["outputs"].append(second)
    elif how == "security-level file without security_id":
        m["outputs"][0]["columns"] = m["outputs"][0]["columns"][1:]
    elif how == "model datasets in a descriptor-only run":
        m["model"] = None
    elif how == "finished before started":
        m["finished_at"] = "2026-12-03T03:00:00Z"
    else:  # pragma: no cover
        raise AssertionError(how)


@pytest.mark.parametrize(
    "how",
    [
        "wrong contract version",
        "no outputs",
        "lineage without read_at",
        "lineage source without its load marker",
        "model without config_hash",
        "code without fu_git_sha",
        "summary without sessions",
        "small file in a directory",
        "bad checksum",
        "absolute path",
        "path escapes",
        "unknown field",
        "dates reversed",
        "not a calendar date",
        "output outside run range",
        "duplicate path",
        "exposure files under two model segments",
        "security-level file without security_id",
        "model datasets in a descriptor-only run",
        "finished before started",
    ],
)
def test_contract_breaches_are_refused(manifest: dict[str, Any], how: str) -> None:
    broken = copy.deepcopy(manifest)
    _break(broken, how)
    with pytest.raises(ManifestError) as caught:
        validate_manifest(broken)
    assert caught.value.problems


def test_every_breach_is_reported_not_only_the_first(manifest: dict[str, Any]) -> None:
    manifest["contract_version"] = 3
    manifest["outputs"][0]["sha256"] = "abc"
    with pytest.raises(ManifestError) as caught:
        validate_manifest(manifest)
    assert len(caught.value.problems) == 2


def test_missing_and_unparseable_files_are_input_errors(tmp_path: Path) -> None:
    with pytest.raises(ManifestError):
        load_manifest(tmp_path / "absent.json")
    bad = tmp_path / "manifest.json"
    bad.write_text("{not json")
    with pytest.raises(ManifestError):
        load_manifest(bad)
