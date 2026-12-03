"""Unbuilt functionality raises, naming its milestone. Nothing returns a default."""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from pathlib import Path

import pytest

STUB_MODULES = [
    "fu.estimation",
    "fu.risk",
    "fu.indices",
    "fu.analysis",
    "fu.diagnostics.regression",
    "fu.diagnostics.factor",
]


def _public_functions(module_name: str) -> list[tuple[str, object]]:
    module = importlib.import_module(module_name)
    return [
        (name, fn)
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if fn.__module__ == module_name and not name.startswith("_")
    ]


@pytest.mark.parametrize("module_name", STUB_MODULES)
def test_every_planned_function_raises_naming_its_milestone(module_name: str) -> None:
    functions = _public_functions(module_name)
    assert functions, f"{module_name} declares nothing"
    for name, fn in functions:
        params = inspect.signature(fn).parameters  # type: ignore[arg-type]
        with pytest.raises(NotImplementedError, match=r"milestone M\d+"):
            fn(*["x"] * len(params))  # type: ignore[operator]
        assert re.search(r"M\d+", fn.__doc__ or ""), name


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
