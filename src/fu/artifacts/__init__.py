"""Run artifacts: the files a run writes and the manifest that describes them (ADR 0006).

Built in M1: the manifest contract and its validation. The artifact writer is M5.
"""

from __future__ import annotations

from fu._planned import planned
from fu.artifacts.manifest import (
    CONTRACT_VERSION,
    ManifestError,
    load_manifest,
    manifest_schema,
    validate_manifest,
)

__all__ = [
    "CONTRACT_VERSION",
    "ManifestError",
    "load_manifest",
    "manifest_schema",
    "validate_manifest",
    "write_run_artifact",
]


def write_run_artifact() -> None:
    """Planned: the run-artifact writer (Parquet files plus manifest) (M5)."""
    planned("M5", "The run-artifact writer")
