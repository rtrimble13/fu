"""Unbuilt functionality raises, naming its milestone. Nothing returns a default."""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from pathlib import Path

import pytest

STUB_MODULES = [
    "fu.data",
    "fu.universe",
    "fu.descriptors",
    "fu.exposures",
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
