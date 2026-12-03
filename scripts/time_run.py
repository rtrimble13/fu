#!/usr/bin/env python3
"""Time one year of a whole run on a synthetic universe (performance budgets, M5 row).

Writes the synthetic fixture of ``scripts/time_exposures.py`` (``--securities`` names
over one year plus the lookback, in the schemas of fafnir's bulk reads), then runs
``fu.run.compute_run`` over the year: exposures, the daily regressions, the risk model,
the indices and the artifact, written to a scratch directory. Reports wall time, peak
resident memory and the artifact's size as JSON. Not a test; a measurement for the pull
request that closes M5. Reading from the warehouse is not included (fafnir's
``scripts/time_panel_reads.py`` measures that on the host).

    python scripts/time_run.py --securities 5300 --year 2021
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import resource
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fu.data import FixtureSource  # noqa: E402
from fu.industries import IndustryMap, load_sic_map  # noqa: E402
from fu.model import US_EQUITY_V1  # noqa: E402
from fu.run import compute_run  # noqa: E402


def _fixture_writer():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "time_exposures", ROOT / "scripts" / "time_exposures.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.write_fixture


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--securities", type=int, default=5300)
    parser.add_argument("--year", type=int, default=2021)
    parser.add_argument("--generate", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.generate:  # the child process: write the fixture and exit
        _fixture_writer()(args.generate, args.securities, args.year)
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        subprocess.run(
            [
                sys.executable,
                __file__,
                "--securities",
                str(args.securities),
                "--year",
                str(args.year),
                "--generate",
                str(directory),
            ],
            check=True,
        )
        source = FixtureSource(directory, cache=False)
        config = replace(US_EQUITY_V1, start_date=f"{args.year}-01-01")
        t0 = time.perf_counter()
        result = compute_run(
            source,
            config,
            load_sic_map(directory / "sic.txt"),
            IndustryMap({0: "A", 1: "A", 2: "B", 3: "C"}),
            date(args.year, 1, 1),
            date(args.year, 12, 31),
            "research",
            directory / "out",
            directory / "state",
            allow_dirty=True,
        )
        elapsed = time.perf_counter() - t0
        size = sum(p.stat().st_size for p in result.artifact.rglob("*") if p.is_file())

        def part(pattern: str) -> int:
            return sum(p.stat().st_size for p in result.artifact.glob(pattern))

        rows = result.manifest["summary"]["security_dates"]
        breakdown = {
            "descriptor_mb": round(part("descriptor/*/*.parquet") / 1e6, 1),
            "exposure_mb": round(part("exposure/*/*/*.parquet") / 1e6, 1),
            "small_files_mb": round(part("*.parquet") / 1e6, 2),
            "descriptor_bytes_per_row": round(part("descriptor/*/*.parquet") / rows, 1),
            "exposure_bytes_per_row": round(part("exposure/*/*/*.parquet") / rows, 1),
        }
        state = sum(p.stat().st_size for p in (directory / "state").rglob("*") if p.is_file())
    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                "securities": args.securities,
                "year": args.year,
                "sessions": result.sessions,
                "exposure_rows": result.manifest["summary"]["security_dates"],
                "run_seconds": round(elapsed, 1),
                "peak_rss_gb": round(peak_kb / 1024 / 1024, 2),
                "artifact_mb": round(size / 1e6, 1),
                **breakdown,
                "state_mb": round(state / 1e6, 2),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
