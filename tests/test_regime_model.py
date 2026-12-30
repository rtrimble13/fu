"""Regime model versions: the document, its hash and the model file (ADR 0012,
decisions 17 and 18; EI-14.2).

Each test is written to fail on the defect it names: a parameter that does not reach
the hash, a published file that is rewritten, a publish that runs without the owner's
``--yes``, an edited file that is still used, a document outside fafnir's contract.
The factor models' hashes are held unchanged by ``test_registry.py``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from fu.artifacts import regime_config_hash
from fu.cli import main
from fu.errors import InputError, UsageError
from fu.regime.model import (
    FIRST_DRAFT,
    check_document,
    load_regime_model,
    new_regime_model,
    publish_regime_model,
    switching_options,
)


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any]]:
    code = main(["--format", "json", *argv])
    out = capsys.readouterr().out
    return code, json.loads(out)


def _draft(tmp_path: Path, name: str = "m1.json", **kwargs: Any) -> Path:
    out = tmp_path / name
    new_regime_model(
        out=out,
        version=kwargs.pop("version", "1"),
        source=kwargs.pop("source", None),
        name=kwargs.pop("name", None),
        sets=kwargs.pop("sets", []),
        dry_run=False,
    )
    return out


def test_the_first_draft_is_a_contract_document_on_the_coincident_composite() -> None:
    """Gate B, 2026-12-06: the coincident composite alone, as its monthly log change."""
    check_document(FIRST_DRAFT)
    assert FIRST_DRAFT["input"] == {
        "code": "EI_COINCIDENT",
        "derivation_version": 1,
        "transform": "log_diff",
    }
    options = switching_options(FIRST_DRAFT)
    assert options.min_obs == FIRST_DRAFT["window"]["min_months"]
    assert options.seed == FIRST_DRAFT["starts"]["seed"]


@pytest.mark.parametrize(
    "path",
    [
        ("estimation", "sigma_floor"),
        ("estimation", "gtol"),
        ("estimation", "max_iter"),
        ("starts", "seed"),
        ("starts", "n_random"),
        ("refusal", "grad_tolerance"),
        ("refusal", "min_agreeing_starts"),
        ("window", "min_months"),
        ("input", "derivation_version"),
    ],
)
def test_a_changed_parameter_changes_the_hash(path: tuple[str, str]) -> None:
    changed = copy.deepcopy(FIRST_DRAFT)
    section, key = path
    value = changed[section][key]
    changed[section][key] = value + 1 if isinstance(value, int) else value * 2
    assert regime_config_hash(changed) != regime_config_hash(FIRST_DRAFT)


def test_what_does_not_change_the_hash() -> None:
    """Key order and an integral float are the same document (fafnir's canonical JSON)."""
    reordered = dict(reversed(list(copy.deepcopy(FIRST_DRAFT).items())))
    reordered["estimation"]["max_iter"] = 500.0
    assert regime_config_hash(reordered) == regime_config_hash(FIRST_DRAFT)


def test_new_writes_a_draft_and_publish_publishes_it_once(tmp_path: Path) -> None:
    path = _draft(tmp_path)
    held = load_regime_model(path)
    assert (held.status, held.key) == ("draft", "us_cycle_v1@1")
    assert held.config_hash == regime_config_hash(FIRST_DRAFT)

    result = publish_regime_model(path, dry_run=False)
    assert result["model_status"] == "published"
    published = path.read_bytes()
    assert load_regime_model(path).status == "published"

    # A published file is never rewritten: not by publish, not by new.
    with pytest.raises(InputError, match="already published"):
        publish_regime_model(path, dry_run=False)
    with pytest.raises(InputError, match="never rewritten"):
        new_regime_model(out=path, version="1", source=None, name=None, sets=[], dry_run=False)
    assert path.read_bytes() == published


def test_new_never_writes_over_a_file(tmp_path: Path) -> None:
    path = tmp_path / "taken.json"
    path.write_text("{}")
    with pytest.raises(InputError, match="exists"):
        new_regime_model(out=path, version="1", source=None, name=None, sets=[], dry_run=False)
    assert path.read_text() == "{}"


def test_a_dry_run_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "m.json"
    result = new_regime_model(out=out, version="1", source=None, name=None, sets=[], dry_run=True)
    assert not out.exists() and result["config_hash"] == regime_config_hash(FIRST_DRAFT)
    path = _draft(tmp_path)
    before = path.read_bytes()
    publish_regime_model(path, dry_run=True)
    assert path.read_bytes() == before


def test_a_new_version_from_another_records_its_predecessor(tmp_path: Path) -> None:
    first = _draft(tmp_path)
    second = _draft(
        tmp_path, "m2.json", version="2", source=first, sets=["estimation.sigma_floor=2e-05"]
    )
    held = load_regime_model(second)
    assert held.document["estimation"]["sigma_floor"] == 2e-05
    assert held.predecessor == {
        "name": "us_cycle_v1",
        "version": "1",
        "config_hash": regime_config_hash(FIRST_DRAFT),
    }
    # An optional part the source does not have may be added.
    limit = '{"rule": "limit_to_median_mad", "max_robust_sd": 4}'
    third = _draft(tmp_path, "m5.json", version="5", source=first, sets=[f"outliers={limit}"])
    assert load_regime_model(third).document["outliers"]["max_robust_sd"] == 4
    # A version that changes nothing is refused, and so is the source's own label.
    with pytest.raises(InputError, match="changes nothing"):
        _draft(tmp_path, "m3.json", version="3", source=first)
    with pytest.raises(UsageError, match="new label"):
        _draft(tmp_path, "m4.json", version="1", source=first, sets=["starts.seed=1"])


@pytest.mark.parametrize(
    ("assignment", "error", "match"),
    [
        ("estimation.sigma_flor=1", UsageError, "no such key"),
        ("nothing", UsageError, "KEY=VALUE"),
        ("outlier=1", UsageError, "no such key"),
        ('outliers={"rule": "drop", "max_robust_sd": 4}', InputError, "not a regime model"),
        ("specification.ar_order=1", InputError, "not a regime model document"),
        ("starts.split_quantiles=[0.1,0.1]", InputError, "not a regime model document"),
        ("refusal.min_agreeing_starts=11", InputError, "estimator options are invalid"),
    ],
)
def test_a_document_outside_the_contract_is_refused(
    tmp_path: Path, assignment: str, error: type[Exception], match: str
) -> None:
    with pytest.raises(error, match=match):
        _draft(tmp_path, sets=[assignment])
    assert not (tmp_path / "m1.json").exists()


def test_an_edited_file_is_refused(tmp_path: Path) -> None:
    path = _draft(tmp_path)
    data = json.loads(path.read_text())
    data["document"]["starts"]["seed"] = 1
    path.write_text(json.dumps(data))
    with pytest.raises(InputError, match="was edited"):
        load_regime_model(path)
    data = json.loads(_draft(tmp_path, "m2.json").read_text())
    data["name"] = "other"
    path.write_text(json.dumps(data))
    with pytest.raises(InputError, match="its document"):
        load_regime_model(path)


def test_the_cli_writes_and_publishes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "m.json"
    code, result = _run(capsys, "regime", "new", "--version", "1", "--out", str(out))
    assert code == 0 and result["model"] == "us_cycle_v1@1" and out.exists()

    # Publishing without --yes or --dry-run is a usage error (exit 2), and writes nothing.
    before = out.read_bytes()
    code, result = _run(capsys, "regime", "publish", str(out))
    assert code == 2 and result["error"]["code"] == "usage"
    assert out.read_bytes() == before

    code, result = _run(capsys, "regime", "publish", str(out), "--dry-run")
    assert code == 0 and result["dry_run"] is True and out.read_bytes() == before

    code, result = _run(capsys, "regime", "publish", str(out), "--yes")
    assert code == 0 and load_regime_model(out).status == "published"

    code, result = _run(capsys, "regime", "publish", str(out), "--yes")
    assert code == 3
