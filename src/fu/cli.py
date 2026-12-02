"""The ``fu`` command (ADR 0010).

Every operation is a non-interactive command. With ``--format json`` a command prints
exactly one JSON object to stdout; logs and human text for errors go to stderr. The
exit status follows ``fu.errors.ExitCode``.

Built in M1: ``fu --version`` and ``fu manifest validate``. Every other command exists
so the interface is fixed, and reports the milestone that delivers it with exit
status 1; none of them pretends to work.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from typing import Any

from fu import __version__
from fu._planned import planned
from fu.artifacts import load_manifest
from fu.errors import ExitCode, FuError

Result = dict[str, Any]
Handler = Callable[[argparse.Namespace], Result]

#: Commands fixed by ADR 0010 and not built yet: (path, milestone, what it will do).
PLANNED_COMMANDS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("compute",), "M5", "Compute a date or date range for a model version"),
    (("backfill",), "M5", "Compute a long range in resumable date chunks"),
    (("diagnose",), "M8", "Compute diagnostics for a run"),
    (("factor", "add"), "M10", "Register a factor and backfill its raw descriptor"),
    (("factor", "evaluate"), "M8", "Run the research path for a candidate factor"),
    (("factor", "retire"), "M10", "Soft-retire a factor"),
    (("model", "new"), "M10", "Create a new model version from a configuration"),
    (("index", "rebuild"), "M10", "Rebuild index levels from stored factor returns"),
    (("run", "reproduce"), "M9", "Re-run a manifest and compare with the original"),
)


def _manifest_validate(args: argparse.Namespace) -> Result:
    manifest = load_manifest(args.path)
    return {
        "manifest": str(args.path),
        "contract_version": manifest["contract_version"],
        "run_id": manifest["run_id"],
        "run_type": manifest["run_type"],
        "date_from": manifest["date_from"],
        "date_to": manifest["date_to"],
        "outputs": len(manifest["outputs"]),
        "rows": sum(o["row_count"] for o in manifest["outputs"]),
    }


def _planned_handler(milestone: str, what: str) -> Handler:
    def handler(args: argparse.Namespace) -> Result:
        planned(milestone, what)

    return handler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fu",
        description="Barra-style cross-sectional equity factor modelling on fafnir data.",
        epilog=(
            "Exit status: 0 ok; 1 unexpected error or command not built; 2 usage; "
            "3 input unavailable or invalid; 4 output invariant failed; "
            "5 diagnostic threshold breached; 6 reproduction mismatch."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="text (default) or json: one JSON object on stdout",
    )
    groups: dict[str, Any] = {}
    top = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def group(name: str, help_text: str) -> Any:
        if name not in groups:
            g = top.add_parser(name, help=help_text)
            groups[name] = g.add_subparsers(dest="subcommand", metavar="SUBCOMMAND", required=True)
        return groups[name]

    validate = group("manifest", "Run manifests").add_parser(
        "validate", help="Check a manifest.json against the artifact contract"
    )
    validate.add_argument("path", help="path to a manifest.json")
    validate.set_defaults(handler=_manifest_validate, name="manifest validate")

    group_help = {
        "factor": "The factor library",
        "model": "Model versions",
        "index": "Factor-mimicking indices",
        "run": "Runs",
    }
    for path, milestone, what in PLANNED_COMMANDS:
        text = f"{what} (not built: milestone {milestone})"
        if len(path) == 1:
            sub = top.add_parser(path[0], help=text)
        else:
            sub = group(path[0], group_help[path[0]]).add_parser(path[1], help=text)
        # Arguments are defined with the command, in its milestone; accept anything
        # now so that a caller gets "not built" and not a misleading usage error.
        sub.set_defaults(
            handler=_planned_handler(milestone, what), name=" ".join(path), planned=True
        )
    return parser


def _emit(fmt: str, payload: Result) -> None:
    if fmt == "json":
        sys.stdout.write(json.dumps(payload, sort_keys=True) + "\n")
        return
    if payload["status"] == "ok":
        for key, value in payload.items():
            if key not in ("status", "command", "fu_version"):
                sys.stdout.write(f"{key}: {value}\n")
        return
    error = payload["error"]
    sys.stderr.write(f"fu: error: {error['message']}\n")
    for problem in error.get("problems", []):
        sys.stderr.write(f"  - {problem}\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``fu``; return the exit status."""
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)  # exits 2 on a usage error
    if extra and not getattr(args, "planned", False):
        parser.error("unrecognized arguments: " + " ".join(extra))
    base: Result = {"command": args.name, "fu_version": __version__}
    try:
        result = args.handler(args)
    except FuError as exc:
        error: Result = {"code": exc.code, "message": exc.message, **exc.context}
        _emit(args.format, {**base, "status": "error", "error": error})
        return int(exc.exit_code)
    except NotImplementedError as exc:
        error = {"code": "not_implemented", "message": str(exc)}
        _emit(args.format, {**base, "status": "error", "error": error})
        return int(ExitCode.ERROR)
    _emit(args.format, {**base, "status": "ok", **result})
    return int(ExitCode.OK)


if __name__ == "__main__":
    sys.exit(main())
