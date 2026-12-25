"""The run-artifact writer (ADR 0006; fafnir ADR 0026, contract version 1).

A run's artifact is one directory named by its ``run_id``::

    <run_id>/
      manifest.json
      descriptor/year=YYYY/<run_id>.parquet
      exposure/model=<name>.<version>/year=YYYY/<run_id>.parquet
      factor_return.parquet
      regression_stat.parquet
      factor_covariance.parquet
      index_level.parquet
      diagnostic.parquet

Everything is written under a ``.partial`` directory beside the final one and renamed
into place only once the manifest has validated, so a reader never sees half an
artifact. A writer holds an exclusive lock on ``.<run_id>.partial.lock`` while its
partial exists; a new writer removes every ``.run-*.partial`` in the same directory
whose lock no live process holds: a run killed without its handlers (SIGKILL, an OOM
kill) leaves its partial, and the lock dies with the process (the audit before M9,
R2-5). Security-level tables arrive chunk by chunk as part files; :meth:`finish`
joins each dataset-year, sorts it by ``security_id`` then ``date`` (fafnir ADR 0024 §2),
writes it zstd-compressed and deletes the parts, so memory follows one year of one
dataset, not the run.

The files are a deterministic function of their tables: the same run writes the same
bytes. Only ``manifest.json`` carries wall-clock times and the host.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from fu.artifacts.manifest import CONTRACT_VERSION, validate_manifest
from fu.errors import InputError

SMALL = ("factor_return", "regression_stat", "factor_covariance", "index_level", "diagnostic")
ROW_GROUP = 250_000


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_parquet(table: pa.Table, path: Path) -> None:
    """One file, the same bytes for the same table."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        table.replace_schema_metadata(None),
        path,
        compression="zstd",
        row_group_size=ROW_GROUP,
    )


PARTIAL_GLOB = ".run-*.partial"  # only the partials this writer makes


def _lock_path(partial: Path) -> Path:
    return partial.with_name(f"{partial.name}.lock")


def _hold(path: Path) -> IO[str]:
    """An exclusive lock on ``path``, or BlockingIOError if a live process holds it.

    The lock is on the file now at ``path``: if a cleaner unlinked it between the open
    and the lock, open it again, so two holders never lock two different files.
    """
    while True:
        handle = path.open("a", encoding="utf-8")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise
        try:
            same = os.stat(path).st_ino == os.fstat(handle.fileno()).st_ino
        except FileNotFoundError:
            same = False
        if same:
            return handle
        handle.close()


def remove_stale_partials(root: Path) -> list[Path]:
    """Remove each ``.run-*.partial`` directory under ``root`` (not below it) whose lock
    no live process holds, with its lock file; return what was removed.

    Nothing else is touched: not a published artifact, not another program's
    ``.partial``, not a partial a running writer holds.
    """
    removed: list[Path] = []
    for partial in sorted(Path(root).glob(PARTIAL_GLOB)):
        if not partial.is_dir() or partial.is_symlink():
            continue
        lock = _lock_path(partial)
        try:
            handle = _hold(lock)
        except BlockingIOError:
            continue  # a live run's
        try:
            shutil.rmtree(partial)
            lock.unlink(missing_ok=True)
            removed.append(partial)
        finally:
            handle.close()
    # a lock whose partial is gone: a kill between the rename and the unlock
    for lock in sorted(Path(root).glob(f"{PARTIAL_GLOB}.lock")):
        if lock.with_name(lock.name[: -len(".lock")]).exists() or not lock.is_file():
            continue
        try:
            handle = _hold(lock)
        except BlockingIOError:
            continue
        try:
            lock.unlink(missing_ok=True)
        finally:
            handle.close()
    return removed


@dataclass
class ArtifactWriter:
    """Collects one run's files and publishes them as an artifact."""

    root: Path
    run_id: str  # may be replaced before :meth:`finish`: the id is known only at the end
    model_token: str | None  # ``<name>.<version>``; None for a descriptor-only run
    _parts: dict[tuple[str, int], list[Path]] = field(default_factory=lambda: defaultdict(list))
    _counter: int = 0
    _lock: IO[str] | None = None

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.partial = self.root / f".{self.run_id}.partial"
        # Lock first, then create: a cleaner never sees this partial unlocked.
        self._lock = _hold(_lock_path(self.partial))
        remove_stale_partials(self.root)
        if self.partial.exists():
            shutil.rmtree(self.partial)  # a crashed attempt at this run; nothing published
        self.partial.mkdir(parents=True)
        (self.partial / "_parts").mkdir()

    @property
    def final(self) -> Path:
        return self.root / self.run_id

    def add_rows(self, dataset: str, table: pa.Table) -> None:
        """Part of a security-level dataset (``descriptor`` or ``exposure``)."""
        if table.num_rows == 0:
            return
        years = pc.year(table["date"])
        for year in sorted(set(years.to_pylist())):
            part = table.filter(pc.equal(years, year))
            self._counter += 1
            path = self.partial / "_parts" / f"{dataset}-{year}-{self._counter:06d}.parquet"
            pq.write_table(part, path, compression="zstd")
            self._parts[(dataset, int(year))].append(path)

    def _dataset_path(self, dataset: str, year: int) -> str:
        if dataset == "descriptor":
            return f"descriptor/year={year}/{self.run_id}.parquet"
        return f"exposure/model={self.model_token}/year={year}/{self.run_id}.parquet"

    def finish(
        self,
        small: dict[str, pa.Table],
        manifest: dict[str, Any],
        date_from: str,
        date_to: str,
    ) -> tuple[Path, dict[str, Any], bool]:
        """Write every file and the manifest, validate it, and publish the directory.

        Returns the artifact's path, its manifest, and whether it is new: an artifact
        with this ``run_id`` already published is kept as it is (it is immutable, and
        the same id means the same inputs, code and configuration). One that holds other
        results is refused: an input changed without its lineage showing it, and
        reporting the earlier artifact as this run's would hide the change.
        """
        outputs: list[dict[str, Any]] = []
        for (dataset, year), parts in sorted(self._parts.items()):
            table = pa.concat_tables(pq.read_table(p) for p in parts)
            order = pc.sort_indices(table, [("security_id", "ascending"), ("date", "ascending")])
            table = table.take(order)
            table = table.append_column(
                "run_id", pa.array([self.run_id] * table.num_rows, pa.string())
            )
            rel = self._dataset_path(dataset, year)
            write_parquet(table, self.partial / rel)
            del table
            for p in parts:
                p.unlink()
            outputs.append(self._describe(rel, dataset, date_from, date_to))
        shutil.rmtree(self.partial / "_parts")
        for name in SMALL:
            rel = f"{name}.parquet"
            write_parquet(small[name], self.partial / rel)
            outputs.append(self._describe(rel, name, date_from, date_to))
        manifest = {**manifest, "contract_version": CONTRACT_VERSION, "outputs": outputs}
        validate_manifest(manifest)
        text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        (self.partial / "manifest.json").write_text(text, encoding="utf-8")
        if self.final.exists():
            # The same run_id is the same inputs, code and configuration: the artifact is
            # already published. Keep it (it is immutable) and drop this copy.
            existing: dict[str, Any] = json.loads(
                (self.final / "manifest.json").read_text(encoding="utf-8")
            )
            if existing["outputs"] != outputs:
                raise InputError(
                    f"the run {self.run_id} is already published in {self.final} with other "
                    "results: an input changed and its lineage does not show it, so the two "
                    "results would carry one run id; the published one is kept"
                )
            shutil.rmtree(self.partial)
            self._release()
            return self.final, existing, False
        self.partial.rename(self.final)
        self._release()
        return self.final, manifest, True

    def abandon(self) -> None:
        if self.partial.exists():
            shutil.rmtree(self.partial)
        self._release()

    def _release(self) -> None:
        if self._lock is not None:
            _lock_path(self.partial).unlink(missing_ok=True)
            self._lock.close()  # closing the file releases the lock
            self._lock = None

    def _describe(self, rel: str, dataset: str, date_from: str, date_to: str) -> dict[str, Any]:
        path = self.partial / rel
        meta = pq.read_metadata(path)
        schema = pq.read_schema(path)
        lo, hi = date_from, date_to
        if meta.num_rows and "date" in schema.names:
            dates = pq.read_table(path, columns=["date"])["date"]
            lo, hi = str(pc.min(dates).as_py()), str(pc.max(dates).as_py())
        return {
            "path": rel,
            "dataset": dataset,
            "sha256": sha256_file(path),
            "row_count": meta.num_rows,
            "date_from": lo,
            "date_to": hi,
            "columns": [{"name": f.name, "type": str(f.type)} for f in schema],
        }
