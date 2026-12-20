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


def test_a_model_file_is_measured_as_itself_and_an_edited_one_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--model-file`` measures the version it names (here a version 2 made with the
    golden maps; the fixture holds no form version 2 adds, so the result is version
    1's), and refuses a file whose configuration no longer hashes to its record."""
    from fu.cli import main as fu_main

    maps = [
        "--sic-map", str(GOLDEN / "siccodes_synthetic.txt"),
        "--industry-map", str(GOLDEN / "industry_map_synthetic.csv"),
    ]  # fmt: skip
    v2 = tmp_path / "v2.json"
    assert fu_main(["--format", "json", "model", "new", "--from", "us_equity_v1@1",
                    "--version", "2", *maps, "--out", str(v2),
                    "--set", "estu.domestic_forms+=10KSB,S-4"]) == 0  # fmt: skip
    capsys.readouterr()
    span = ["--from", OUTPUT_START.isoformat(), "--to", OUTPUT_END.isoformat()]
    assert _module().main(["--fixture", str(GOLDEN), *maps, *span, "--model-file", str(v2)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model"] == "us_equity_v1.2"
    assert out["filer_rule_against_category_rule"]["securities_affected"] == [
        1018,
        1024,
        1025,
        1027,
    ]
    doc = json.loads(v2.read_text())
    doc["config"]["estu"]["domestic_forms"].append("8-K")
    v2.write_text(json.dumps(doc))
    with pytest.raises(Exception, match="edited"):
        _module().main(["--fixture", str(GOLDEN), *maps, *span, "--model-file", str(v2)])
