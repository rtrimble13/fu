"""The M9 pilot's ESTU attribute measurement runs and finds the planted cases (M4b)."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "measure_estu_attributes.py"


def _module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("measure_estu_attributes", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_rules_disagree_on_exactly_the_planted_filers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    snapshot = tmp_path / "snapshot.parquet"
    pq.write_table(  # 1031 was on another exchange in the snapshot than it is today
        pa.table(
            {
                "security_id": pa.array([1031, 1032], pa.int64()),
                "snapshot_date": pa.array([date(2020, 5, 1)] * 2, pa.date32()),
                "exchange_code": ["AMEX", "NASDAQ"],
                "vendor_category": ["Domestic Common Stock"] * 2,
                "trading_currency": ["USD"] * 2,
                "is_etf": [False, False],
                "is_fund": [False, False],
            }
        ),
        snapshot,
    )
    code = _module().main(
        [
            "--fixture",
            str(GOLDEN),
            "--sic-map",
            str(GOLDEN / "siccodes_synthetic.txt"),
            "--industry-map",
            str(GOLDEN / "industry_map_synthetic.csv"),
            "--from",
            OUTPUT_START.isoformat(),
            "--to",
            OUTPUT_END.isoformat(),
            "--snapshot",
            str(snapshot),
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    rules = out["filer_rule_against_category_rule"]
    # 17 turned foreign, 23 and 26 filed late, 24 is called Canadian today.
    assert rules["securities_affected"] == [1018, 1024, 1025, 1027]
    assert rules["only_in_filer_rule"] > 0 and rules["only_in_category_rule"] > 0
    assert rules["factor_return_difference"]["sessions"] > 0
    snap = out["current_attributes_against_snapshot"]
    assert snap["securities_whose_attributes_changed"] == 1
    assert snap["by_attribute"]["exchange_code"] == 1
    assert snap["estu_security_dates_of_those_securities"] > 0
