"""Every example in ``docs/guides`` and the README runs as written (M12, R10).

The guides' ``bash`` and ``python`` blocks are joined, in the guides' order, into one
shell script, because the later guides continue from the runs the first one makes. The
Python blocks of a guide are one session. A line marked ``# exits N`` must exit N; any
other command that fails stops the script. ``sh`` blocks are for the warehouse host and
are not run.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ROOT / "docs" / "guides"
#: The order the guides' index tells the reader to follow.
ORDER = ("running.md", "diagnostics.md", "analysis.md")


def _blocks(path: Path) -> list[tuple[str, str]]:
    found = re.findall(r"^```(bash|python)\n(.*?)^```$", path.read_text("utf-8"), re.M | re.S)
    return [(language, body) for language, body in found]


def _script(path: Path) -> str:
    """The page's blocks as shell. Its Python blocks run as one session, where the last
    of them stands, so a page does not go back to shell after them for their results."""
    shell: list[str] = []
    python: list[str] = []
    for language, body in _blocks(path):
        if language == "python":
            python.append(body)
            continue
        for line in body.splitlines():
            marked = re.fullmatch(r"(.*\S)\s+# exits (\d+)", line)
            if marked:
                command, code = marked.groups()
                line = f"code=0; {command} || code=$?; test $code -eq {code}"
            shell.append(line)
    if python:
        shell += ["python - <<'PYTHON_BLOCKS'", *python, "PYTHON_BLOCKS"]
    return "\n".join(shell) + "\n"


def _run(script: str, tmp_path: Path) -> None:
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    done = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT,
        env={**os.environ, "PATH": path, "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, f"{done.stdout[-3000:]}\n{done.stderr[-3000:]}"


def test_the_index_lists_every_guide_in_the_order_they_run() -> None:
    linked = re.findall(r"^\| \[[^\]]+\]\((\w+\.md)\)", (GUIDES / "README.md").read_text(), re.M)
    assert tuple(linked) == ORDER
    assert {p.name for p in GUIDES.glob("*.md")} == {*ORDER, "README.md"}


def test_the_guides_run_as_written(tmp_path: Path) -> None:
    _run("\n".join(_script(GUIDES / name) for name in ORDER), tmp_path)


def test_the_readmes_example_runs_as_written(tmp_path: Path) -> None:
    text = (ROOT / "README.md").read_text("utf-8")
    use = text[text.index("## Use") : text.index("## Releases")]
    page = tmp_path / "use.md"
    page.write_text(use, "utf-8")
    assert _blocks(page)
    _run(_script(page), tmp_path)


@pytest.mark.parametrize("code", [0, 5])
def test_a_wrong_exit_code_fails_the_script(tmp_path: Path, code: int) -> None:
    """The harness itself: a marked line that exits otherwise is not passed over."""
    page = tmp_path / "page.md"
    page.write_text(f"```bash\n(exit {code})  # exits 3\n```\n", "utf-8")
    with pytest.raises(AssertionError):
        _run(_script(page), tmp_path)
