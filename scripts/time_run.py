#!/usr/bin/env python3
"""Time a whole run on a synthetic universe (performance budgets: M5 row, fu#45).

Writes a synthetic fixture in the schemas of fafnir's bulk reads, then runs fu over it
and reports wall time, peak resident memory and the artifact's size as JSON. Not a
test; a measurement for a pull request. Reading from the warehouse is not included
(fafnir's ``scripts/time_panel_reads.py`` measures that on the host).

Two fixtures (``scripts/time_exposures.py``):

- ``--shape uniform`` (the default, the M5 row): ``--securities`` names, every one
  covered, over one year plus the lookback; one ``compute_run`` over the year.
- ``--shape real`` (fu#45): shaped like the warehouse's reads, a wide price read,
  about 6.9 million statement versions and every filing header
  (``write_real_fixture``), over ``--months`` months from January.

``--chunk month|quarter|year`` runs ``fu backfill``'s loop instead, one run per chunk,
as the host does. The allocators are configured as the ``fu`` command configures them
(``fu.memory``) unless ``--default-allocators``. ``--log-stages`` also prints each
stage's line (``fu.stages``) to stderr; the JSON always has each run's time and peak.

    python scripts/time_run.py --securities 5300 --year 2021
    python scripts/time_run.py --shape real --year 2025 --months 3 --chunk month
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import resource
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fu import memory, stages  # noqa: E402
from fu.data import FixtureSource  # noqa: E402
from fu.industries import IndustryMap, load_sic_map  # noqa: E402
from fu.model import US_EQUITY_V1  # noqa: E402
from fu.run import backfill, compute_run  # noqa: E402


def _fixture_module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "time_exposures", ROOT / "scripts" / "time_exposures.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _month_end(year: int, months: int) -> date:
    y, m = year + (months - 1) // 12, (months - 1) % 12 + 1
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--securities", type=int, default=5300)
    parser.add_argument("--year", type=int, default=2021)
    parser.add_argument("--shape", choices=("uniform", "real"), default="uniform")
    parser.add_argument("--months", type=int, default=12, help="output months (--shape real)")
    parser.add_argument("--chunk", choices=("month", "quarter", "year"))
    parser.add_argument("--default-allocators", action="store_true")
    parser.add_argument("--log-stages", action="store_true")
    parser.add_argument("--generate", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.generate:  # the child process: write the fixture and exit
        module = _fixture_module()
        if args.shape == "real":
            counts = module.write_real_fixture(args.generate, args.year, args.months)
            print(json.dumps({"fixture": counts}), file=sys.stderr)
        else:
            module.write_fixture(args.generate, args.securities, args.year)
        return 0
    if not args.default_allocators:
        memory.configure()
    log = io.StringIO()
    stages.enable(_Tee(log, sys.stderr) if args.log_stages else log)
    months = args.months if args.shape == "real" else 12
    start, end = date(args.year, 1, 1), _month_end(args.year, months)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        subprocess.run(  # in a child process, so the peak memory reported is fu's
            [
                sys.executable,
                __file__,
                "--securities",
                str(args.securities),
                "--year",
                str(args.year),
                "--shape",
                args.shape,
                "--months",
                str(months),
                "--generate",
                str(directory),
            ],
            check=True,
        )
        source = FixtureSource(directory, cache=False)
        config = replace(US_EQUITY_V1, start_date=f"{args.year}-01-01")
        maps = (load_sic_map(directory / "sic.txt"), IndustryMap({0: "A", 1: "A", 2: "B", 3: "C"}))
        out, state = directory / "out", directory / "state"
        t0 = time.perf_counter()
        if args.chunk:
            backfill(
                source, config, *maps, start, end, out, state, chunk=args.chunk, allow_dirty=True
            )
        else:
            compute_run(source, config, *maps, start, end, "research", out, state, allow_dirty=True)
        elapsed = time.perf_counter() - t0
        manifests = [json.loads(p.read_text()) for p in sorted(out.glob("*/manifest.json"))]
        rows = sum(m["summary"]["security_dates"] for m in manifests)

        def part(pattern: str) -> int:
            return sum(p.stat().st_size for p in out.glob("*/" + pattern))

        size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
        breakdown = {
            "descriptor_mb": round(part("descriptor/*/*.parquet") / 1e6, 1),
            "exposure_mb": round(part("exposure/*/*/*.parquet") / 1e6, 1),
            "small_files_mb": round(part("*.parquet") / 1e6, 2),
            "descriptor_bytes_per_row": round(part("descriptor/*/*.parquet") / rows, 1),
            "exposure_bytes_per_row": round(part("exposure/*/*/*.parquet") / rows, 1),
        }
        state_mb = sum(p.stat().st_size for p in state.rglob("*") if p.is_file()) / 1e6
    lines = [
        json.loads(line.removeprefix(stages.PREFIX))
        for line in log.getvalue().splitlines()
        if line.startswith(stages.PREFIX)
    ]
    runs = [
        {
            "date_from": line["date_from"],
            "date_to": line["date_to"],
            "seconds": line["seconds"],
            "peak_rss_gb": round(line["peak_rss_mb"] / 1024, 2),
        }
        for line in lines
        if line["stage"] == "run"
    ]
    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                "shape": args.shape,
                "securities": args.securities if args.shape == "uniform" else None,
                "year": args.year,
                "months": months,
                "chunk": args.chunk,
                "allocators": "default" if args.default_allocators else "fu.memory",
                "exposure_rows": rows,
                "run_seconds": round(elapsed, 1),
                "seconds_per_month": round(elapsed / months, 1),
                "peak_rss_gb": round(peak_kb / 1024 / 1024, 2),
                "runs": runs,
                "artifact_mb": round(size / 1e6, 1),
                **breakdown,
                "state_mb": round(state_mb, 2),
            }
        )
    )
    return 0


class _Tee(io.StringIO):
    """Stage lines to the log the report is read from and to stderr."""

    def __init__(self, *streams: Any) -> None:
        super().__init__()
        self.streams = streams

    def write(self, text: str) -> int:
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self) -> None:
        for stream in self.streams:
            stream.flush()


if __name__ == "__main__":
    sys.exit(main())
