#!/usr/bin/env bash
# install.sh -- install fu for use (not development) into its own venv, and link the
# `fu` command. Linux only. Safe to run again: it upgrades in place.
#
#   scripts/install.sh                       from this checkout, into /opt/fu
#   PREFIX=~/.local/fu scripts/install.sh    somewhere else
#   LINK_DIR=~/.local/bin scripts/install.sh where the `fu` link goes
#                                            (default /usr/local/bin; "" for none)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PYTHON="${PYTHON:-python3}"
PREFIX="${PREFIX:-/opt/fu}"
LINK_DIR="${LINK_DIR-/usr/local/bin}"

[[ "$(uname -s)" == "Linux" ]] || { echo "error: fu supports Linux only." >&2; exit 1; }
"${PYTHON}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || {
    echo "error: fu needs Python 3.11 or later." >&2
    exit 1
}
[[ -d "${PREFIX}" ]] || "${PYTHON}" -m venv "${PREFIX}"
"${PREFIX}/bin/python" -m pip install --quiet --upgrade pip
"${PREFIX}/bin/python" -m pip install --quiet --upgrade "${ROOT}"
if [[ -n "${LINK_DIR}" ]]; then
    mkdir -p "${LINK_DIR}"
    ln -sf "${PREFIX}/bin/fu" "${LINK_DIR}/fu"
fi
echo "fu $("${PREFIX}/bin/fu" --version) installed in ${PREFIX}."
