#!/usr/bin/env bash
# bootstrap.sh -- a development checkout: a venv at .venv with fu installed editable
# and the dev tools. Linux only. Safe to run again.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

PYTHON="${PYTHON:-python3}"
VENV="${VENV:-.venv}"

"${PYTHON}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || {
    echo "error: fu needs Python 3.11 or later; ${PYTHON} is $("${PYTHON}" --version 2>&1)." >&2
    exit 1
}
[[ -d "${VENV}" ]] || "${PYTHON}" -m venv "${VENV}"
"${VENV}/bin/python" -m pip install --quiet --upgrade pip
"${VENV}/bin/python" -m pip install --quiet -e ".[dev]"
echo "fu $("${VENV}/bin/fu" --version) installed in ${VENV}. Next: make check"
