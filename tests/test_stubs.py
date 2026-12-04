"""Unbuilt functionality raises, naming its milestone. Nothing returns a default."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest


def test_no_library_module_still_holds_a_planned_stub() -> None:
    """Every library module is built (M1 to M8); the CLI's planned commands remain.

    A module that is not built raises through ``fu._planned.planned`` naming its
    milestone; once built, nothing in the library may still call it.
    """
    root = Path(importlib.import_module("fu").__file__).parent  # type: ignore[arg-type]
    for path in root.rglob("*.py"):
        if path.name in ("_planned.py", "cli.py"):
            continue
        text = path.read_text()
        assert "planned(" not in text, path


def test_a_planned_stub_raises_naming_its_milestone() -> None:
    from fu._planned import planned

    with pytest.raises(NotImplementedError, match=r"milestone M\d+"):
        planned("M10", "Something not built")


def test_generic_regression_layer_imports_nothing_from_fu() -> None:
    """ADR 0008: fu.diagnostics.regression can be lifted out as its own package."""
    import fu.diagnostics.regression as generic

    tree = ast.parse(Path(generic.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.split(".")[0] == "fu" for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "fu" and node.level == 0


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
