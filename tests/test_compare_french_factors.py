"""The French-factor comparison for the M9 pilot review (scripts/compare_french_factors.py).

What could silently mislead the review: French's percent read as decimals, his missing
marker read as a return, a monthly figure compounded over sessions only one series has,
or a sign convention lost (fu's size is long large caps, SMB long small ones).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import macro_support as ms
from fu.errors import InputError
from fu.macro import factor_returns_from_artifacts

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare_french_factors.py"


def _module() -> Any:
    spec = importlib.util.spec_from_file_location("compare_french_factors", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cf = _module()


def _french_file(path: Path, columns: list[str], rows: list[tuple[date, list[float]]]) -> Path:
    lines = [
        "This file was created by CMPT_ME_BEME_RETS_DAILY using the 202511 CRSP database.",
        "The 1-month TBill return is from Ibbotson and Associates, Inc.",
        "",
        "," + ",".join(columns),
    ]
    for d, values in rows:
        lines.append(d.strftime("%Y%m%d") + "," + ",".join(f"{v:8.4f}" for v in values))
    lines += ["", "Copyright 2025 Kenneth R. French", ""]
    path.write_text("\r\n".join(lines), encoding="latin-1")
    return path


def test_french_files_are_read_in_decimals_with_missing_values_left_out(tmp_path: Path) -> None:
    f = _french_file(
        tmp_path / "ff.csv",
        ["Mkt-RF", "SMB", "HML", "RF"],
        [
            (date(2020, 1, 2), [0.86, -0.97, -0.34, 0.006]),
            (date(2020, 1, 3), [-0.67, 0.30, -99.99, 0.006]),
        ],
    )
    read = cf.read_french(f)
    assert list(read.frame.columns) == ["Mkt-RF", "SMB", "HML", "RF"]
    assert read.frame.loc[date(2020, 1, 2), "Mkt-RF"] == pytest.approx(0.0086)
    assert np.isnan(read.frame.loc[date(2020, 1, 3), "HML"])
    assert read.missing == {"HML": 1}


def test_a_file_with_an_annual_section_is_refused(tmp_path: Path) -> None:
    f = tmp_path / "monthly.csv"
    f.write_text(",Mkt-RF\n20200102,1.0\n\n Annual Factors\n,Mkt-RF\n20200102,1.0\n")
    with pytest.raises(InputError, match="second section"):
        cf.read_french(f)


def test_signs_slopes_and_monthly_compounding_over_common_sessions() -> None:
    days = pd.bdate_range("2020-01-01", "2020-03-31").date
    rng = np.random.default_rng(7)
    smb = rng.normal(0, 0.005, len(days))
    hml = rng.normal(0, 0.005, len(days))
    french = pd.DataFrame({"SMB": smb, "HML": hml}, index=pd.Index(days, name="date"))
    french.iloc[5, 1] = np.nan  # a missing HML day: left out of value's pair only
    fu_daily = pd.concat(
        [
            pd.DataFrame({"date": days, "factor_code": "size", "factor_return": -2.0 * smb}),
            pd.DataFrame({"date": days, "factor_code": "value", "factor_return": 0.5 * hml}),
        ]
    )
    size, value = cf.compare(fu_daily, french, [("size", "SMB", -1), ("value", "HML", 1)])
    assert size["daily_correlation"] == pytest.approx(-1.0)
    assert size["slope_fu_on_french"] == pytest.approx(-2.0)
    assert size["sign_as_expected"] is True and size["expected_sign"] == "-"
    assert size["sessions"] == len(days) and size["months"] == 3
    assert value["sessions"] == len(days) - 1 and value["fu_only_sessions"] == 1
    assert value["slope_fu_on_french"] == pytest.approx(0.5)
    # Monthly: each month compounded over the sessions both series have.
    jan = [i for i, d in enumerate(days) if d.month == 1 and i != 5]
    fu_jan = np.prod(1 + 0.5 * hml[jan]) - 1
    fr_jan = np.prod(1 + hml[jan]) - 1
    monthly = cf._monthly(
        pd.DataFrame({"fu": 0.5 * hml[jan], "french": hml[jan]}, index=[days[i] for i in jan])
    )
    assert monthly.iloc[0]["fu"] == pytest.approx(fu_jan)
    assert monthly.iloc[0]["french"] == pytest.approx(fr_jan)
    assert size["annualised_volatility"]["fu"] == pytest.approx(
        2 * size["annualised_volatility"]["french"]
    )


def test_an_unknown_pair_is_refused() -> None:
    days = pd.bdate_range("2020-01-01", "2020-01-31").date
    french = pd.DataFrame({"SMB": np.zeros(len(days))}, index=pd.Index(days, name="date"))
    fu_daily = pd.DataFrame({"date": days, "factor_code": "size", "factor_return": 0.0})
    with pytest.raises(InputError, match="no column 'HML'"):
        cf.compare(fu_daily, french, [("size", "HML", 1)])
    with pytest.raises(InputError, match="no factor 'value'"):
        cf.compare(fu_daily, french, [("value", "SMB", 1)])
    with pytest.raises(InputError, match="FU:FRENCH"):
        cf.parse_pair("size:SMB")


def test_end_to_end_on_run_artifacts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ms.build(tmp_path / "fx")
    runs = sorted(str(p) for p in (tmp_path / "fx" / "runs").iterdir())
    start, end = date(2013, 10, 1), date(2014, 3, 31)  # across the two runs
    fr = factor_returns_from_artifacts(runs, start, end).daily
    wide = fr.pivot(index="date", columns="factor_code", values="factor_return")
    rows = [(d, [-100 * wide.loc[d, "F_A"], 100 * wide.loc[d, "F_B"]]) for d in wide.index]
    french = _french_file(tmp_path / "ff.csv", ["SMB", "HML"], rows)
    code = cf.main(
        [
            "--artifact",
            *runs,
            "--french",
            str(french),
            "--from",
            start.isoformat(),
            "--to",
            end.isoformat(),
            "--pair",
            "F_A:SMB:-",
            "--pair",
            "F_B:HML:+",
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    a, b = out["pairs"]
    # French's file holds four decimals of percent: equal to about 1e-6.
    assert a["daily_correlation"] == pytest.approx(-1.0, abs=1e-6)
    assert b["daily_correlation"] == pytest.approx(1.0, abs=1e-6)
    assert a["sessions"] == len(wide) and a["months"] == 6
    assert len(out["fu_returns"]["runs"]) == 2 and out["skipped"] == []


def test_the_default_list_leaves_out_momentum_without_its_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    days = list(pd.bdate_range("2020-01-01", "2020-01-31").date)
    rng = np.random.default_rng(3)
    data = {c: rng.normal(0, 0.01, len(days)) for c in ("market", "size", "value", "momentum")}
    daily = pd.concat(
        pd.DataFrame({"date": days, "factor_code": c, "factor_return": v}) for c, v in data.items()
    )
    seen: dict[str, Any] = {}

    def returns(args: Any) -> Any:
        seen["pairs"] = list(args.pairs)
        return type("R", (), {"daily": daily, "provenance": {"source": "test"}})()

    monkeypatch.setattr(cf, "_returns", returns)
    rows = [
        (d, [100 * data["market"][i], -100 * data["size"][i], 100 * data["value"][i], 0.01])
        for i, d in enumerate(days)
    ]
    french = _french_file(tmp_path / "ff.csv", ["Mkt-RF", "SMB", "HML", "RF"], rows)
    assert cf.main(["--french", str(french), "--from", "2020-01-01", "--to", "2020-01-31"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [p["fu"] for p in out["pairs"]] == ["market", "size", "value"]
    assert all(p["sign_as_expected"] for p in out["pairs"])
    assert out["skipped"][0]["fu"] == "momentum"
    assert ("momentum", "Mom", 1) not in seen["pairs"]
