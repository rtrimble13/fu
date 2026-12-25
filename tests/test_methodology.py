"""The methodology's tables say what the model file says (docs/methodology.md).

A wrong weight or a missing industry in the guide would pass unread: nothing computes
from it. These tests hold its three tables to the newest published version's model file,
the industry map and the published hashes.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs" / "methodology.md").read_text(encoding="utf-8")
FILES = {
    path.stem.rpartition("-")[2]: json.loads(path.read_text(encoding="utf-8"))
    for path in (ROOT / "models").glob("us_equity_v1-*.json")
    if not path.name.endswith(".registry.json")
}
PUBLISHED = {v: doc for v, doc in FILES.items() if doc["status"] == "published"}
NEWEST = max(PUBLISHED, key=int)


def _rows(header: str) -> list[list[str]]:
    """The body cells of the one table whose header row is ``header``."""
    _, found, after = GUIDE.partition(f"\n{header}\n")
    assert found, f"no table headed {header!r}"
    lines = after.partition("\n\n")[0].splitlines()[1:]
    return [[cell.strip().strip("`") for cell in line.strip("|").split("|")] for line in lines]


def test_the_style_table_is_the_published_models():
    assert f"`us_equity_v1` version {NEWEST};" in GUIDE
    documented: dict[str, list[tuple[str, float]]] = {}
    style = ""
    for name, descriptor, weight, definition in _rows(
        "| Style | Descriptor | Weight | Definition |"
    ):
        style = name or style
        assert definition
        documented.setdefault(style, []).append((descriptor, float(weight)))
    model = {
        s["code"]: [(code, weight) for code, weight in s["descriptors"]]
        for s in PUBLISHED[NEWEST]["config"]["styles"]
    }
    assert documented == model


def test_the_industry_list_is_the_maps():
    with (ROOT / "maps" / "industry_map.csv").open(encoding="utf-8", newline="") as f:
        mapped = {row["model_industry"] for row in csv.DictReader(f)}
    text = GUIDE.partition("**The industries.** ")[2].partition(". The factor codes")[0]
    listed = [" ".join(name.split()) for name in text.split(";")]
    assert listed == sorted(mapped)
    count = re.search(r"\*\*Industries\*\* \((\d+)\)", GUIDE)
    assert count is not None and int(count[1]) == len(mapped)


def test_the_version_table_is_the_published_versions():
    table = {
        row[0]: row[1].rstrip("…")
        for row in _rows("| Version | Configuration hash | What it changed |")
    }
    hashes = {version: doc["config_hash"] for version, doc in PUBLISHED.items()}
    hashes["1"] = PUBLISHED["2"]["predecessor"]["config_hash"]  # built in: it has no file
    assert table == {version: value[:8] for version, value in hashes.items()}
