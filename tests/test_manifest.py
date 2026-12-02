"""The manifest contract: what fu must write and fafnir's loader will accept (ADR 0006)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from fu.artifacts import ManifestError, load_manifest, validate_manifest

FIXTURE = Path(__file__).parent / "fixtures" / "manifest_valid.json"


@pytest.fixture
def manifest() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def test_fixture_manifest_is_valid() -> None:
    assert load_manifest(FIXTURE)["contract_version"] == 1


def test_descriptor_only_run_is_valid(manifest: dict[str, Any]) -> None:
    manifest["model"] = None
    manifest["outputs"] = manifest["outputs"][:1]
    validate_manifest(manifest)


def _break(m: dict[str, Any], how: str) -> None:
    if how == "wrong contract version":
        m["contract_version"] = 2
    elif how == "missing lineage":
        m["inputs"] = []
    elif how == "lineage without as_of":
        del m["inputs"][0]["as_of"]
    elif how == "bad checksum":
        m["outputs"][0]["sha256"] = "abc"
    elif how == "absolute path":
        m["outputs"][0]["path"] = "/etc/descriptor/year=2025/x.parquet"
    elif how == "path escapes":
        m["outputs"][0]["path"] = "descriptor/../../x.parquet"
    elif how == "unknown field":
        m["surprise"] = 1
    elif how == "dates reversed":
        m["date_from"], m["date_to"] = "2025-03-04", "2025-03-03"
    elif how == "not a calendar date":
        m["date_from"] = m["date_to"] = "2025-02-30"
    elif how == "output outside run range":
        m["outputs"][2]["date_to"] = "2025-03-10"
    elif how == "duplicate path":
        m["outputs"][1]["path"] = m["outputs"][0]["path"]
    elif how == "exposure under wrong model":
        m["outputs"][1]["path"] = "exposure/model=2/year=2025/part-0.parquet"
    elif how == "security-level file without security_id":
        m["outputs"][0]["columns"] = m["outputs"][0]["columns"][1:]
    elif how == "model datasets in a descriptor-only run":
        m["model"] = None
    elif how == "finished before started":
        m["finished_at"] = "2025-03-04T03:00:00Z"
    else:  # pragma: no cover
        raise AssertionError(how)


@pytest.mark.parametrize(
    "how",
    [
        "wrong contract version",
        "missing lineage",
        "lineage without as_of",
        "bad checksum",
        "absolute path",
        "path escapes",
        "unknown field",
        "dates reversed",
        "not a calendar date",
        "output outside run range",
        "duplicate path",
        "exposure under wrong model",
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
    manifest["contract_version"] = 2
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
