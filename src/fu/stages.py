"""Where a run's time and memory go: optional stage logging to stderr (fu#45).

Off by default. ``fu --log-stages ...`` (or ``FU_LOG_STAGES=1`` in the environment)
turns it on for one process: each stage then writes one line to stderr when it ends,

    fu-stage {"stage": "run/chunk/fundamentals", "seconds": 9.5, "rss_mb": 2524, ...}

``stage`` is the path of nested stages, ``seconds`` the wall time, ``rss_mb`` the
resident memory as the stage ended, ``peak_rss_mb`` the highest resident memory seen
while it ran (sampled every :data:`SAMPLE_SECONDS` and at its start and end, so a
spike shorter than that can be missed), ``start_rss_mb`` the memory it started with,
``arrow_mb`` the bytes Arrow holds allocated as it ended, and ``hwm_mb`` the process's
peak so far (``VmHWM``). A stage can add fields of its own (a read's rows, a chunk's
dates). A line starting ``fu-stage`` is easy to pull out of the log; a stage that
fails logs ``"failed": true``.

Nothing here reaches a computed value, an artifact, a manifest or stdout: a run
with stage logging on publishes the same bytes as one with it off
(``tests/test_stages.py``). The measurement is for the operator's timing runs on the
host, whose memory is capped by the service unit, so that the next run says which
stage the time and the memory went to (performance budgets).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import IO, Any

#: The environment variable that turns stage logging on, as ``--log-stages`` does.
ENV = "FU_LOG_STAGES"

#: How often a background thread samples resident memory while a stage runs.
SAMPLE_SECONDS = 0.1

PREFIX = "fu-stage "


def _status_mb(key: str) -> float | None:
    """A ``/proc/self/status`` memory line in MB (Linux), or None."""
    try:
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith(key + ":"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        return None
    return None


def rss_mb() -> float | None:
    """The process's resident memory now, in MB (``VmRSS``)."""
    return _status_mb("VmRSS")


def _arrow_mb() -> float | None:
    try:
        import pyarrow as pa
    except ImportError:  # pragma: no cover - pyarrow is a dependency
        return None
    return float(pa.total_allocated_bytes()) / 1e6


class _Open:
    """A stage that has started and not ended."""

    __slots__ = ("name", "started", "start_rss", "peak")

    def __init__(self, name: str, start_rss: float) -> None:
        self.name = name
        self.started = time.perf_counter()
        self.start_rss = start_rss
        self.peak = start_rss


class _Log:
    def __init__(self) -> None:
        self.stream: IO[str] | None = None
        self.open: list[_Open] = []
        self.lock = threading.Lock()
        self.sampler: threading.Thread | None = None

    def sample(self) -> float:
        now = rss_mb() or 0.0
        with self.lock:
            for s in self.open:
                if now > s.peak:
                    s.peak = now
        return now

    def run_sampler(self) -> None:
        while True:
            time.sleep(SAMPLE_SECONDS)
            if self.open:
                self.sample()


_LOG = _Log()


def enable(stream: IO[str] | None = None) -> None:
    """Log every stage from now on, to ``stream`` (stderr by default)."""
    _LOG.stream = stream if stream is not None else sys.stderr
    if _LOG.sampler is None:
        _LOG.sampler = threading.Thread(target=_LOG.run_sampler, name="fu-stages", daemon=True)
        _LOG.sampler.start()


def disable() -> None:
    """Stop logging (the sampler thread idles)."""
    _LOG.stream = None


def enabled() -> bool:
    return _LOG.stream is not None


def enable_from_environment() -> None:
    """Turn logging on if ``FU_LOG_STAGES`` is set to anything but empty or ``0``."""
    if os.environ.get(ENV, "") not in ("", "0"):
        enable()


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _emit(record: dict[str, Any]) -> None:
    stream = _LOG.stream
    if stream is None:
        return
    stream.write(PREFIX + json.dumps(record, sort_keys=False, default=str) + "\n")
    stream.flush()


@contextmanager
def stage(name: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """Time the block and log its memory, if logging is on; a no-op otherwise.

    Yields a dict the block may add fields to (a read's row count, say), which are
    logged with the stage. Stages nest: the logged name is the path of open stages.
    """
    extra: dict[str, Any] = dict(fields)
    if _LOG.stream is None:
        yield extra
        return
    start = _LOG.sample()
    path = f"{_LOG.open[-1].name}/{name}" if _LOG.open else name
    entry = _Open(path, start)
    with _LOG.lock:
        _LOG.open.append(entry)
    failed = False
    try:
        yield extra
    except BaseException:
        failed = True
        raise
    finally:
        end = _LOG.sample()
        with _LOG.lock:
            if entry in _LOG.open:
                _LOG.open.remove(entry)
        record: dict[str, Any] = {
            "stage": path,
            "seconds": round(time.perf_counter() - entry.started, 2),
            "rss_mb": _round(end),
            "peak_rss_mb": _round(max(entry.peak, end)),
            "start_rss_mb": _round(start),
            "arrow_mb": _round(_arrow_mb()),
            "hwm_mb": _round(_status_mb("VmHWM")),
        }
        record.update(extra)
        if failed:
            record["failed"] = True
        _emit(record)


def table_fields(table: Any) -> dict[str, Any]:
    """A read's size for its stage line: rows and Arrow bytes, in MB."""
    return {"rows": int(table.num_rows), "table_mb": round(table.nbytes / 1e6, 1)}
