"""The industry census and the industry-map build (ADR 0004; fu.census).

What can silently go wrong here: a census count that is not the ESTU a run would see
(the map would then be built on the wrong numbers), a coverage share measured on the
classified ESTU (100% by construction, so the M0b gate could never fail), and a
neighbour file written for another numbering of the 49 industries.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pytest

from fu import census as cen
from fu.cli import main
from fu.data import Read
from fu.errors import InputError
from fu.industries import SicMap, load_industry_map, load_sic_map
from fu.model import US_EQUITY_V1
from fu.run import industry_map_sha256
from golden_support import GOLDEN, OUTPUT_END, OUTPUT_START, golden_rows, golden_source

SIC = GOLDEN / "siccodes_synthetic.txt"


def _census(source: Any = None) -> cen.Census:
    return cen.industry_census(
        source or golden_source(), US_EQUITY_V1, load_sic_map(SIC), OUTPUT_START, OUTPUT_END
    )


class _Unclassified:
    """The golden source with some securities' SIC history removed."""

    def __init__(self, inner: Any, drop: set[int]) -> None:
        self._inner = inner
        self._drop = pa.array(sorted(drop), pa.int64())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def classification(self) -> Read:
        read = self._inner.classification()
        keep = pc.invert(pc.is_in(read.table["security_id"], value_set=self._drop))
        return Read(read.table.filter(keep), read.lineage)


def test_counts_are_the_engines_estu_on_every_review_date() -> None:
    census = _census()
    rows = golden_rows()
    imap = load_industry_map(GOLDEN / "industry_map_synthetic.csv")
    counts = census.counts.assign(model_industry=census.counts["ff_code"].map(imap.model_industry))
    by_model = counts.groupby(["date", "model_industry"])["estu_names"].sum()
    estu = rows[rows["in_estu"]]
    engine = estu.groupby([estu["date"].dt.strftime("%Y-%m-%d"), "industry"]).size()
    reviews = sorted(census.coverage["date"])
    assert reviews == ["2020-03-31", "2020-04-30", "2020-05-29"]
    for day in reviews:
        assert by_model.loc[day].to_dict() == engine.loc[day].to_dict(), day
        # Every Fama-French industry and the unmapped bucket has a row each date.
        assert sorted(census.counts[census.counts["date"] == day]["ff_code"]) == [0, 1, 2, 3]


def test_coverage_is_measured_without_the_classification_condition() -> None:
    full = _census()
    # Remove the SIC history of the two largest ESTU names on the first review date.
    rows = golden_rows()
    first = rows[(rows["date"] == "2020-03-31") & rows["in_estu"]]
    drop = set(first.nlargest(2, "cap")["security_id"].astype(int))
    cut = _census(_Unclassified(golden_source(), drop))
    a = full.coverage.set_index("date").loc["2020-03-31"]
    b = cut.coverage.set_index("date").loc["2020-03-31"]
    # The universe the gate is judged on does not depend on classification at all: it
    # keeps them, unclassified. (The model's ESTU drops them, ADR 0004 decision 7, and
    # its size rule then admits others in their place.)
    assert (b["names"], b["cap"]) == (a["names"], a["cap"])
    assert b["classified_names"] == b["names"] - 2
    dropped_cap = float(first[first["security_id"].isin(drop)]["cap"].sum())
    assert b["cap"] - b["classified_cap"] == pytest.approx(dropped_cap, rel=1e-12)
    assert b["classified_cap_share"] < 1.0
    gate = cen.gate(cut.coverage, date(2020, 1, 1), share=0.999999)
    assert gate["passed"] is False
    assert gate["dates_below"][0]["date"] == "2020-03-31"


def test_gate_judges_only_dates_from_its_start() -> None:
    cov = pd.DataFrame(
        {
            "date": ["1998-12-31", "1999-01-29", "1999-02-26"],
            "classified_cap_share": [0.5, 0.96, 0.97],
            "carried_back_cap_share": [0.1, 0.1, 0.0],
        }
    )
    g = cen.gate(cov, date(1999, 1, 1))
    assert g["passed"] is True and g["dates"] == 2
    assert g["lowest"] == {"date": "1999-01-29", "classified_cap_share": 0.96}
    assert cen.gate(cov, date(1998, 1, 1))["passed"] is False


def _neighbours(tmp: Path, text: str) -> Path:
    p = tmp / "neighbours.csv"
    p.write_text(text, encoding="utf-8")
    return p


GOOD = "ff_code,ff_name,neighbours\n0,Unmapped,1\n1,Alpha,2\n2,Beta,3 1\n3,Gamma,2\n"


def test_neighbour_file_is_checked_against_the_sic_map(tmp_path: Path) -> None:
    sic = load_sic_map(SIC)
    assert cen.load_neighbours(_neighbours(tmp_path, GOOD), sic).order[2] == (3, 1)
    wrong_name = GOOD.replace("3,Gamma", "3,Delta")
    with pytest.raises(InputError, match="'Gamma' in the SIC map"):
        cen.load_neighbours(_neighbours(tmp_path, wrong_name), sic)
    with pytest.raises(InputError, match=r"no neighbour order for industry\(ies\) \[3\]"):
        cen.load_neighbours(_neighbours(tmp_path, GOOD.replace("3,Gamma,2\n", "")), sic)
    with pytest.raises(InputError, match="not usable"):
        cen.load_neighbours(_neighbours(tmp_path, GOOD.replace("1,Alpha,2", "1,Alpha,1")), sic)
    with pytest.raises(InputError, match="not usable"):
        cen.load_neighbours(_neighbours(tmp_path, GOOD.replace("1,Alpha,2", "1,Alpha,7")), sic)


def test_build_merges_by_the_order_and_round_trips(tmp_path: Path) -> None:
    sic = load_sic_map(SIC)
    counts = {
        0: np.array([1.0, 2, 1]),
        1: np.array([30.0, 31, 29]),
        2: np.array([25.0, 18, 26]),  # under 20 on a third of dates: thin
        3: np.array([40.0, 41, 42]),
    }
    imap = cen.build_from_census(counts, cen.load_neighbours(_neighbours(tmp_path, GOOD), sic), sic)
    # Unmapped (thinnest) goes to Alpha first, then Beta to Gamma (its first neighbour).
    assert imap.merges == ((0, 1), (2, 3))
    assert imap.model_industry == {0: "Alpha", 1: "Alpha", 2: "Gamma", 3: "Gamma"}
    out = tmp_path / "industry_map.csv"
    cen.write_industry_map(imap, out)
    assert load_industry_map(out).model_industry == imap.model_industry
    merged = cen.merged_counts(counts, imap).set_index("model_industry")
    assert merged.loc["Gamma", "min_names"] == 59.0
    assert (merged["share_under_min"] == 0).all()


LABELLED = (
    'ff_code,ff_name,neighbours,label\n0,Unmapped,1,\n1,Alpha,2,"Alpha, Ltd & Co"\n'
    "2,Beta,3 1,Beta Group\n3,Gamma,2,Gamma Group\n"
)


def test_a_group_takes_its_standing_industrys_label(tmp_path: Path) -> None:
    sic = load_sic_map(SIC)
    order = cen.load_neighbours(_neighbours(tmp_path, LABELLED), sic)
    assert order.labels == {1: "Alpha, Ltd & Co", 2: "Beta Group", 3: "Gamma Group"}
    counts = {
        0: np.array([1.0, 2, 1]),
        1: np.array([30.0, 31, 29]),
        2: np.array([25.0, 18, 26]),
        3: np.array([40.0, 41, 42]),
    }
    imap = cen.build_from_census(counts, order, sic)
    # The same merges as without labels; each group is named by its standing industry's
    # label, and Beta's own label goes unused because Beta merged away.
    assert imap.merges == ((0, 1), (2, 3))
    assert imap.model_industry == {
        0: "Alpha, Ltd & Co",
        1: "Alpha, Ltd & Co",
        2: "Gamma Group",
        3: "Gamma Group",
    }
    # A name with a comma is quoted on the way out and read back whole.
    out = tmp_path / "industry_map.csv"
    cen.write_industry_map(imap, out)
    assert '1,"Alpha, Ltd & Co"' in out.read_text(encoding="utf-8")
    assert load_industry_map(out).model_industry == imap.model_industry


def test_labels_that_would_share_a_factor_code_are_refused(tmp_path: Path) -> None:
    sic = load_sic_map(SIC)
    # "Gamma Group" and "gamma-group" are one factor code, ind_gamma_group.
    clash = LABELLED.replace("2,Beta,3 1,Beta Group", "2,Beta,3 1,gamma-group")
    with pytest.raises(InputError, match="ind_gamma_group"):
        cen.load_neighbours(_neighbours(tmp_path, clash), sic)
    # A label equal to an unlabelled row's French name clashes too.
    with pytest.raises(InputError, match="ind_unmapped"):
        cen.load_neighbours(_neighbours(tmp_path, LABELLED.replace("Gamma Group", "UNMAPPED")), sic)


def test_an_industry_map_naming_a_code_twice_is_refused(tmp_path: Path) -> None:
    out = tmp_path / "industry_map.csv"
    out.write_text("ff_code,model_industry\n0,A\n1,A\n1,B\n", encoding="utf-8")
    with pytest.raises(InputError, match="appears twice"):
        load_industry_map(out)


def test_cli_census_then_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "census"
    common = ["--format", "json", "industries"]
    assert (
        main(
            [
                *common,
                "census",
                "--fixture",
                str(GOLDEN),
                "--sic-map",
                str(SIC),
                "--from",
                "2020-03-25",
                "--to",
                "2020-06-16",
                "--out",
                str(out),
                "--allow-dirty",
            ]
        )
        == 0
    )
    doc = json.loads(capsys.readouterr().out)
    assert doc["review_dates"] == 3 and doc["gate"]["passed"] is True
    record = json.loads((out / "census.json").read_text())
    assert record["sic_map_sha256"] == load_sic_map(SIC).sha256
    assert record["estu_rule"]["min_median_price"] == US_EQUITY_V1.estu.min_median_price

    # A second census into the same directory is refused, before anything is read.
    again = [*common, "census", "--fixture", str(GOLDEN), "--sic-map", str(SIC)]
    again += ["--from", "2020-03-25", "--to", "2020-06-16", "--out", str(out), "--allow-dirty"]
    assert main(again) == 3
    capsys.readouterr()

    nb = _neighbours(tmp_path, GOOD)
    target = tmp_path / "map.csv"
    build = [*common, "build", "--census", str(out), "--neighbours", str(nb)]
    build += ["--sic-map", str(SIC), "--out", str(target)]
    assert main([*build, "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert not target.exists()
    # The fixture's industries are all thin (it has about 30 ESTU names): the build
    # merges down to one, by the order, and names every merge.
    assert dry["model_industries"] == 1 and len(dry["merges"]) == 3
    assert main(build) == 0
    capsys.readouterr()
    assert set(load_industry_map(target).model_industry) == {0, 1, 2, 3}


def test_build_refuses_a_census_taken_with_another_sic_map(tmp_path: Path) -> None:
    out = tmp_path / "census"
    census = _census()
    cen.write_census(
        census,
        out,
        sic_map=load_sic_map(SIC),
        config=US_EQUITY_V1,
        start=OUTPUT_START,
        end=OUTPUT_END,
        code={"fu_version": "test", "fu_git_sha": "0" * 40},
    )
    other = tmp_path / "other.txt"
    other.write_bytes(SIC.read_bytes() + b"\n")
    with pytest.raises(InputError, match="taken with SIC map"):
        cen.read_census(out, load_sic_map(other))
    counts, doc = cen.read_census(out, load_sic_map(SIC))
    assert sorted(counts) == [0, 1, 2, 3] and doc["review_dates"] == 3


#: Kenneth French's 49 industries as fafnir's ``ff49-v1`` (his ``Siccodes49.txt``) names
#: them, read through duk on 2026-12-13.
FF49 = [
    "Agric",
    "Food",
    "Soda",
    "Beer",
    "Smoke",
    "Toys",
    "Fun",
    "Books",
    "Hshld",
    "Clths",
    "Hlth",
    "MedEq",
    "Drugs",
    "Chems",
    "Rubbr",
    "Txtls",
    "BldMt",
    "Cnstr",
    "Steel",
    "FabPr",
    "Mach",
    "ElcEq",
    "Autos",
    "Aero",
    "Ships",
    "Guns",
    "Gold",
    "Mines",
    "Coal",
    "Oil",
    "Util",
    "Telcm",
    "PerSv",
    "BusSv",
    "Hardw",
    "Softw",
    "Chips",
    "LabEq",
    "Paper",
    "Boxes",
    "Trans",
    "Whlsl",
    "Rtail",
    "Meals",
    "Banks",
    "Insur",
    "RlEst",
    "Fin",
    "Other",
]


def test_the_committed_neighbour_order_names_every_industry() -> None:
    sic = SicMap((), {i + 1: n for i, n in enumerate(FF49)}, "published")
    order = cen.load_neighbours(Path(__file__).parents[1] / "maps" / "ff49_neighbours.csv", sic)
    assert sorted(order.order) == list(range(50))
    # Every industry has a fallback, so a merge never stops for want of one.
    assert all(len(v) >= 2 for v in order.order.values())


#: The sha256 of French's ``Siccodes49.txt`` as downloaded on 2026-12-11, the file fafnir
#: loaded as ``ff49-v1`` and the census read on the host (``maps/README.md``).
FF49_SHA256 = "5d0c29b0325078ac3a51829840569af2d12eaed537328f979b6c56447c24827f"


def test_the_committed_sic_map_is_frenchs_file() -> None:
    maps = Path(__file__).parents[1] / "maps"
    sic = load_sic_map(maps / "siccodes49.txt")
    # Byte for byte: a checkout that rewrote its CRLF line endings would change the hash
    # every manifest of a model built on it records (.gitattributes keeps it -text).
    assert sic.sha256 == FF49_SHA256
    assert [sic.names[i] for i in range(1, 50)] == FF49
    assert sum(high - low + 1 for low, high, _ in sic.ranges) == 5054
    order = cen.load_neighbours(maps / "ff49_neighbours.csv", sic)
    assert sorted(order.order) == list(range(50))


#: ``industry_map_sha256`` of ``maps/industry_map.csv`` (``maps/README.md``), the value a
#: model's configuration records. A different map is a new model version.
INDUSTRY_MAP_SHA256 = "a5cfec7f2ee44532152bb80518de62dbc81c31644da77a200e673034304c5c1e"


def test_the_committed_industry_map_is_the_one_built() -> None:
    maps = Path(__file__).parents[1] / "maps"
    imap = load_industry_map(maps / "industry_map.csv")
    assert industry_map_sha256(imap) == INDUSTRY_MAP_SHA256
    assert sorted(imap.model_industry) == list(range(50))
    assert len(imap.industries) == 26
    # Each model industry is the label of exactly one industry of its own group, the one
    # the group stands on (ADR 0004, amendment 2026-12-18).
    sic = SicMap((), {i + 1: n for i, n in enumerate(FF49)}, "published")
    labels = cen.load_neighbours(maps / "ff49_neighbours.csv", sic).labels
    for name in imap.industries:
        members = [c for c, n in imap.model_industry.items() if n == name]
        assert [c for c in members if labels.get(c) == name] != [], name
        assert len([c for c in members if labels.get(c) == name]) == 1, name
    # The owner's decisions of 2026-12-16 and 17 (ADR 0004): Other into Util, the
    # unmapped bucket into BusSv; and the groups the 2026-12-18 labels describe.
    assert imap.model_industry[49] == imap.model_industry[31] == "Utilities"
    assert imap.model_industry[0] == imap.model_industry[34] == "Business Services"
    assert {imap.model_industry[c] for c in (19, 27, 28, 29)} == {"Metals & Mining"}
    assert {imap.model_industry[c] for c in (1, 2, 3, 4, 5)} == {"Food, Beverages & Tobacco"}
