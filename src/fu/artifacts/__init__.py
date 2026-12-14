"""Run artifacts: the files a run writes and the manifest that describes them (ADR 0006).

The manifest contract and its validation and the model hash (``config_hash``) that the
manifest and the registry file both carry (M1); the artifact writer (M5).
"""

from __future__ import annotations

from fu.artifacts.manifest import (
    CONTRACT_VERSION,
    ManifestError,
    load_manifest,
    manifest_schema,
    model_path_token,
    validate_manifest,
)
from fu.artifacts.registry import (
    canonical_json,
    config_hash,
    model_document,
    regime_config_hash,
    regime_manifest_schema,
    registry_schema,
)
from fu.artifacts.writer import ArtifactWriter

__all__ = [
    "CONTRACT_VERSION",
    "ArtifactWriter",
    "ManifestError",
    "canonical_json",
    "config_hash",
    "load_manifest",
    "manifest_schema",
    "model_document",
    "model_path_token",
    "regime_config_hash",
    "regime_manifest_schema",
    "registry_schema",
    "validate_manifest",
]
