"""Reading a published run artifact back (``fu diagnose``, ``fu factor evaluate``).

The analysis library takes data, not files (ADR 0008 §6); this module is how the
commands turn an artifact directory into that data. It reads only what it is asked
for: security-level files are read column by column and filtered by date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from fu.artifacts.manifest import load_manifest
from fu.errors import InputError


@dataclass(frozen=True)
class RunArtifact:
    """A published artifact: its directory and manifest."""

    path: Path
    manifest: dict[str, Any]

    @classmethod
    def open(cls, path: str | Path) -> RunArtifact:
        root = Path(path)
        if root.is_file():
            root = root.parent
        if not (root / "manifest.json").exists():
            raise InputError(f"{root} is not a run artifact: it has no manifest.json")
        return cls(root, load_manifest(root / "manifest.json"))

    @property
    def run_id(self) -> str:
        return str(self.manifest["run_id"])

    def context(self) -> dict[str, Any]:
        """What every analysis result names: the model version, dates and run ids."""
        model = self.manifest.get("model") or {}
        return {
            "model_name": model.get("name"),
            "model_version": model.get("version"),
            "config_hash": model.get("config_hash"),
            "date_from": self.manifest["date_from"],
            "date_to": self.manifest["date_to"],
            "run_ids": [self.run_id],
        }

    def _outputs(self, dataset: str) -> list[dict[str, Any]]:
        return [o for o in self.manifest["outputs"] if o["dataset"] == dataset]

    def small(self, name: str) -> pd.DataFrame:
        found = self._outputs(name)
        if not found:
            raise InputError(f"the artifact has no {name} file")
        return pq.read_table(self.path / found[0]["path"]).to_pandas()

    def diagnostic_rows(self) -> list[dict[str, Any]]:
        table = pq.read_table(self.path / self._outputs("diagnostic")[0]["path"])
        rows: list[dict[str, Any]] = table.to_pylist()
        return rows

    def diagnostics_configuration(self) -> dict[str, Any] | None:
        """The diagnostics configuration the run recorded, or None (an older run)."""
        for block in self.manifest["inputs"]:
            if block["read"] == "fu_diagnostics":
                config: dict[str, Any] = block["sources"][0]["configuration"]
                return config
        return None

    def exposures(
        self,
        columns: list[str] | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> pd.DataFrame:
        """The exposure file's rows, sorted by date then security."""
        tables = []
        for out in self._outputs("exposure"):
            if start and out["date_to"] < start.isoformat():
                continue
            if end and out["date_from"] > end.isoformat():
                continue
            table = pq.read_table(self.path / out["path"], columns=columns)
            if start or end:
                mask = None
                if start:
                    mask = pc.greater_equal(table["date"], pa.scalar(start, pa.date32()))
                if end:
                    upper = pc.less_equal(table["date"], pa.scalar(end, pa.date32()))
                    mask = upper if mask is None else pc.and_(mask, upper)
                table = table.filter(mask)
            tables.append(table)
        if not tables:
            raise InputError("the artifact has no exposure rows in that range")
        frame = pa.concat_tables(tables).to_pandas()
        return frame.sort_values(["date", "security_id"], kind="stable").reset_index(drop=True)
