"""Unbuilt functionality raises, naming its milestone. Nothing returns a default."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

#: The stubs still planned, each by its file and milestone: ``fu macro premia
#: --regime-artifact`` waits on the regime model (EI-14; ADR 0011, amendment for EI-7.5
#: and 7.6). Nothing else may call ``planned``.
STILL_PLANNED = {("macro.py", "EI-14")}


def _planned_calls(path: Path) -> list[str]:
    """The milestone of every ``planned(...)`` call in a file."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "planned"
        ):
            first = node.args[0] if node.args else None
            found.append(first.value if isinstance(first, ast.Constant) else repr(first))
    return found


def test_no_library_module_still_holds_a_planned_stub() -> None:
    """Every module and command is built (M1 to M10, EI-7), but for what
    ``STILL_PLANNED`` names.

    A module that is not built raises through ``fu._planned.planned`` naming its
    milestone; once built, nothing in the package may still call it.
    """
    root = Path(importlib.import_module("fu").__file__).parent  # type: ignore[arg-type]
    seen = set()
    for path in root.rglob("*.py"):
        if path.name == "_planned.py":
            continue
        for milestone in _planned_calls(path):
            assert (path.name, milestone) in STILL_PLANNED, (path, milestone)
            seen.add((path.name, milestone))
    assert seen == STILL_PLANNED  # an entry built since is taken off the list


def test_a_planned_stub_raises_naming_its_milestone() -> None:
    from fu._planned import planned

    with pytest.raises(NotImplementedError, match=r"milestone M\d+"):
        planned("M10", "Something not built")


def _imports_of(path: Path) -> list[tuple[str, int]]:
    """Every module a file imports, with its relative level (0 for an absolute import)."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.extend((a.name, 0) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.append((node.module or "", node.level))
    return found


@pytest.mark.parametrize(
    "module",
    ["fu.diagnostics.regression", "fu.diagnostics.timeseries", "fu.regime.switching"],
)
def test_generic_diagnostics_layers_import_nothing_from_fu(module: str) -> None:
    """ADR 0008, ADR 0011 decision 1 and ADR 0012 decision 7: the generic layers and the
    regime estimator can be lifted out as their own package. No import of fu, and no
    relative import either (a table a layer needs is held in the layer itself)."""
    generic = importlib.import_module(module)
    for name, level in _imports_of(Path(generic.__file__)):  # type: ignore[arg-type]
        assert name.split(".")[0] != "fu" and level == 0, (module, name)


def test_the_isolation_check_catches_an_import_of_fu(tmp_path: Path) -> None:
    """The check above fails on the imports it forbids."""
    for line in ("import fu.model", "from fu import errors", "from . import regression"):
        path = tmp_path / "layer.py"
        path.write_text(f"import numpy as np\n{line}\n")
        assert any(name.split(".")[0] == "fu" or level for name, level in _imports_of(path))


def test_no_module_under_src_imports_statsmodels() -> None:
    """ADR 0011 decision 2 (Gate B, 2026-12-06): statsmodels is a test-only reference;
    the runtime is numpy and scipy."""
    root = Path(importlib.import_module("fu").__file__).parent  # type: ignore[arg-type]
    for path in root.rglob("*.py"):
        for name, _ in _imports_of(path):
            assert name.split(".")[0] != "statsmodels", (path, name)


def test_only_fu_data_imports_duk() -> None:
    """ADR 0006: the warehouse is read through duk, and only in fu.data."""
    root = Path(importlib.import_module("fu").__file__).parent  # type: ignore[arg-type]
    for path in root.rglob("*.py"):
        if path.name == "data.py" and path.parent == root:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                assert name.split(".")[0] not in {"duk", "fafnir", "psycopg"}, (path, name)
