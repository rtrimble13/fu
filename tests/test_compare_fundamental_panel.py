"""The screening-panel cross-check runs on fixtures (the warehouse run is an open item)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import numpy as np
import pandas as pd

from golden_support import golden_rows

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "compare_fundamental_panel", SCRIPTS / "compare_fundamental_panel.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _panel(rows: pd.DataFrame, noise: float, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    month_ends = rows.groupby(rows["date"].dt.to_period("M"))["date"].transform("max")
    sample = rows[rows["date"] == month_ends]
    out = pd.DataFrame(
        {"security_id": sample["security_id"], "as_of_date": sample["date"].dt.date.astype(str)}
    )
    script = _script()
    for theirs, ours, _ in script.PAIRS:
        out[theirs] = sample[ours] * (1 + rng.normal(0, noise, len(sample)))
    return out


def test_agreement_passes_and_disagreement_fails(tmp_path: Path) -> None:
    rows = golden_rows()
    fu_path = tmp_path / "fu.parquet"
    rows.to_parquet(fu_path)
    script = _script()
    close = tmp_path / "close.csv"
    _panel(rows, 0.001, 1).to_csv(close, index=False)
    assert script.main(["--fu", str(fu_path), "--panel", str(close)]) == 0
    far = tmp_path / "far.csv"
    _panel(rows, 0.5, 2).to_csv(far, index=False)
    assert script.main(["--fu", str(fu_path), "--panel", str(far)]) == 1
