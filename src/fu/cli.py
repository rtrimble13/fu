"""The ``fu`` command (ADR 0010).

Every operation is a non-interactive command. With ``--format json`` a command prints
exactly one JSON object to stdout; logs and human text for errors go to stderr. The
exit status follows ``fu.errors.ExitCode``.

Built: ``fu --version`` and ``fu manifest validate`` (M1); ``fu compute``,
``fu backfill``, ``fu run reproduce`` and ``fu registry export`` (M5); ``fu diagnose``
and ``fu factor evaluate`` (M8). Every other
command exists so the interface is fixed, and reports the milestone that delivers it
with exit status 1; none of them pretends to work.

The computing commands read the warehouse through duk over a database connection
(``--dsn``), or a directory of Parquet files in the same schemas (``--fixture``), and
need the industry maps (``--sic-map``, ``--industry-map``; ADR 0004). ``--config`` is a
JSON object of :class:`fu.model.ModelConfig` scalar fields to override (a research
model, a test); every value it sets is in the model's hash.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import fields, replace
from datetime import date
from pathlib import Path
from typing import Any

from fu import __version__
from fu._planned import planned
from fu.artifacts import load_manifest
from fu.errors import ExitCode, FuError, InputError, UsageError

Result = dict[str, Any]
Handler = Callable[[argparse.Namespace], Result]

#: Commands fixed by ADR 0010 and not built yet: (path, milestone, what it will do).
PLANNED_COMMANDS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("factor", "add"), "M10", "Register a factor and backfill its raw descriptor"),
    (("factor", "retire"), "M10", "Soft-retire a factor"),
    (("model", "new"), "M10", "Create a new model version from a configuration"),
    (("index", "rebuild"), "M10", "Rebuild index levels from stored factor returns"),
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


def _config(args: argparse.Namespace) -> Any:
    from fu.model import US_EQUITY_V1, ModelConfig

    config: ModelConfig = US_EQUITY_V1
    if args.config:
        try:
            doc = json.loads(Path(args.config).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InputError(f"cannot read the configuration {args.config}: {exc}") from exc
        if not isinstance(doc, dict):
            raise InputError(f"{args.config}: expected a JSON object")
        scalars = {
            f.name: type(getattr(config, f.name))
            for f in fields(config)
            if isinstance(getattr(config, f.name), (str, int, float))
        }
        unknown = sorted(set(doc) - set(scalars))
        if unknown:
            raise InputError(
                f"{args.config}: not a scalar model setting: {', '.join(unknown)}",
                problems=[f"settable: {', '.join(sorted(scalars))}"],
            )
        try:
            config = replace(config, **{k: scalars[k](v) for k, v in doc.items()})
        except (TypeError, ValueError) as exc:
            raise InputError(f"{args.config}: {exc}") from exc
    return config


def _maps(args: argparse.Namespace) -> tuple[Any, Any]:
    from fu.industries import load_industry_map, load_sic_map

    return load_sic_map(args.sic_map), load_industry_map(args.industry_map)


def _source(args: argparse.Namespace) -> Any:
    from fu.data import DukSource, FixtureSource

    if bool(args.fixture) == bool(args.dsn):
        raise UsageError("give exactly one data source: --fixture DIR or --dsn DSN")
    return FixtureSource(args.fixture) if args.fixture else DukSource(args.dsn)


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise UsageError(f"{text!r} is not a date (YYYY-MM-DD)") from exc


def _compute(args: argparse.Namespace) -> Result:
    from fu.run import compute_run

    sic_map, industry_map = _maps(args)
    result = compute_run(
        _source(args),
        _config(args),
        sic_map,
        industry_map,
        _day(args.date_from),
        _day(args.date_to),
        args.run_type,
        Path(args.out),
        Path(args.state_dir),
        allow_dirty=args.allow_dirty,
        **_diagnostics_kw(args),
    )
    return {
        "run_id": result.run_id,
        "artifact": str(result.artifact),
        "new": result.new,
        "date_from": result.manifest["date_from"],
        "date_to": result.manifest["date_to"],
        "sessions": result.sessions,
        "summary": result.manifest["summary"],
        "state": None if result.state_path is None else str(result.state_path),
    }


def _backfill(args: argparse.Namespace) -> Result:
    from fu.run import backfill

    sic_map, industry_map = _maps(args)
    chunks = backfill(
        _source(args),
        _config(args),
        sic_map,
        industry_map,
        _day(args.date_from),
        _day(args.date_to),
        Path(args.out),
        Path(args.state_dir),
        chunk=args.chunk,
        allow_dirty=args.allow_dirty,
        **_diagnostics_kw(args),
    )
    return {"chunks": chunks}


def _reproduce(args: argparse.Namespace) -> Result:
    from fu.reproduce import reproduce

    sic_map, industry_map = _maps(args)
    return reproduce(
        Path(args.manifest),
        _source(args),
        _config(args),
        sic_map,
        industry_map,
        Path(args.state_dir),
        allow_dirty=args.allow_dirty,
    )


def _registry_export(args: argparse.Namespace) -> Result:
    from fu.run import registry_json

    sic_map, industry_map = _maps(args)
    text = registry_json(_config(args), sic_map, industry_map)
    doc = json.loads(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    model = doc["models"][0]
    return {
        "out": args.out,
        "model": f"{model['name']}.{model['version']}",
        "config_hash": model["config_hash"],
        "factors": len(model["factors"]),
        **({} if args.out else {"registry": doc}),
    }


def _diagnostics_config(path: str | None) -> Any:
    from fu.diagnostics.factor import DiagnosticsConfig

    if not path:
        return None
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return DiagnosticsConfig.from_dict(doc)
    except (OSError, json.JSONDecodeError, TypeError, ValueError, KeyError) as exc:
        raise InputError(f"cannot read the diagnostics configuration {path}: {exc}") from exc


def _diagnostics_kw(args: argparse.Namespace) -> dict[str, Any]:
    config = _diagnostics_config(getattr(args, "diagnostics", None))
    return {} if config is None else {"diagnostics": config}


def _diagnose(args: argparse.Namespace) -> Result:
    from fu.artifacts.reader import RunArtifact
    from fu.diagnostics.factor import (
        DEFAULT_DIAGNOSTICS,
        DiagnosticsConfig,
        breaches,
        rejudge,
        report_markdown,
    )
    from fu.errors import ThresholdBreach

    artifact = RunArtifact.open(args.artifact)
    rows = artifact.diagnostic_rows()
    given = _diagnostics_config(args.diagnostics)
    recorded = artifact.diagnostics_configuration()
    if given is not None:
        config = given
        rows = rejudge(rows, config)
        judged_by = "given"
    elif recorded is not None:
        config = DiagnosticsConfig.from_dict(recorded)
        judged_by = "recorded"
    else:
        config = DEFAULT_DIAGNOSTICS
        rows = rejudge(rows, config)
        judged_by = "default"
    found = breaches(rows)
    if args.report:
        Path(args.report).write_text(report_markdown(artifact.manifest, rows, config), "utf-8")
    result: Result = {
        "run_id": artifact.run_id,
        **artifact.context(),
        "diagnostics_version": config.version,
        "diagnostics_sha256": config.sha256(),
        "thresholds": judged_by,
        "rows": len(rows),
        "breach_count": len(found),
        "breaches": found,
        "report": args.report,
    }
    if found:
        raise ThresholdBreach(
            f"{len(found)} diagnostic threshold(s) breached in run {artifact.run_id}",
            **{k: v for k, v in result.items() if k != "run_id"},
            run=artifact.run_id,
        )
    return result


def _read_candidate(path: str) -> Any:
    import pandas as pd

    p = Path(path)
    try:
        frame = pd.read_parquet(p) if p.suffix == ".parquet" else pd.read_csv(p)
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot read the candidate file {path}: {exc}") from exc
    missing = {"date", "security_id", "value"} - set(frame.columns)
    if missing:
        raise InputError(f"{path}: missing columns {', '.join(sorted(missing))}")
    frame["date"] = pd.to_datetime(frame["date"]).dt.date
    frame["security_id"] = frame["security_id"].astype("int64")
    return frame[["date", "security_id", "value"]]


def _factor_evaluate(args: argparse.Namespace) -> Result:
    from fu.analysis import evaluate_candidate
    from fu.artifacts.reader import RunArtifact

    artifact = RunArtifact.open(args.artifact)
    candidate = _read_candidate(args.candidate)
    exposures = artifact.exposures()
    styles = tuple(
        c
        for c in exposures.columns
        if c
        not in {
            "security_id",
            "date",
            "industry_code",
            "industry_carried_back",
            "in_estu",
            "imputed",
            "total_return",
            "return_imputed",
            "regression_weight",
            "specific_return",
            "specific_risk",
            "specific_risk_structural",
            "covered",
            "run_id",
        }
        and not c.endswith("__transformed")
    )
    try:
        horizons = tuple(int(h) for h in args.horizons.split(","))
    except ValueError as exc:
        raise UsageError(f"--horizons {args.horizons!r}: expected integers like 1,5,21") from exc
    result = evaluate_candidate(
        candidate,
        exposures,
        styles,
        horizons=horizons,
        quantiles=args.quantiles,
        context=artifact.context(),
    )
    if args.report:
        Path(args.report).write_text(_evaluation_markdown(args.candidate, result), "utf-8")
    return {"candidate": args.candidate, "evaluation": result, "report": args.report}


def _evaluation_markdown(name: str, result: dict[str, Any]) -> str:
    def fmt(v: Any) -> str:
        return "–" if v is None else f"{v:.4g}" if isinstance(v, float) else str(v)

    ctx = result["context"]
    lines = [
        f"# Candidate factor: {name}",
        "",
        f"- Model: {ctx.get('model_name')} version {ctx.get('model_version')}; "
        f"run {', '.join(ctx.get('run_ids', []))}",
        f"- Dates evaluated: {result['dates_evaluated']}; ESTU coverage "
        f"{fmt(result['estu_coverage_mean'])}",
        "",
        "| Horizon | IC mean | IC t | Rank IC mean | Rank IC t | n |",
        "|---|---|---|---|---|---|",
    ]
    for h, v in result["ic_by_horizon"].items():
        lines.append(
            f"| {h} | {fmt(v['ic']['mean'])} | {fmt(v['ic']['t_stat'])} | "
            f"{fmt(v['rank_ic']['mean'])} | {fmt(v['rank_ic']['t_stat'])} | {v['ic']['n']} |"
        )
    net = result["return_net_of_model"]
    lines += [
        "",
        f"- Return net of the model: mean {fmt(net['mean'])} (t {fmt(net['t_stat'])}), "
        f"annualized {fmt(net.get('mean_annualized'))}",
        f"- Quantile spread (next session): {fmt(result['quantile_spread']['mean'])}",
        f"- Incremental R-squared: {fmt(result['incremental_r2_mean'])}",
        f"- Variance inflation: {fmt(result['vif_mean'])}",
        f"- Exposure autocorrelation: {fmt(result['exposure_autocorrelation_mean'])}; "
        f"top-quantile turnover {fmt(result['top_quantile_turnover_mean'])}",
        "",
        "## Limitations",
        "",
    ]
    lines += [f"- {x}" for x in result["limitations"]] or ["- none"]
    return "\n".join(lines) + "\n"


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

    def data_args(sub: argparse.ArgumentParser, out: bool = True) -> None:
        sub.add_argument("--fixture", help="read Parquet files in the bulk reads' schemas")
        sub.add_argument("--dsn", help="read the warehouse through duk over this connection")
        sub.add_argument("--sic-map", required=True, help="the SIC to Fama-French 49 file")
        sub.add_argument("--industry-map", required=True, help="Fama-French to model industry")
        sub.add_argument("--config", help="JSON object of model settings to override")
        sub.add_argument("--state-dir", required=True, help="where runs store their state")
        if out:
            sub.add_argument("--out", required=True, help="directory artifacts are published in")
        sub.add_argument(
            "--allow-dirty",
            action="store_true",
            help="run from a checkout with uncommitted changes (research only)",
        )
        if out:
            sub.add_argument(
                "--diagnostics",
                help="diagnostics configuration (JSON) to judge the run's diagnostics by",
            )

    compute = top.add_parser("compute", help="Compute a date range for a model version")
    compute.add_argument("--from", dest="date_from", required=True, help="first date")
    compute.add_argument("--to", dest="date_to", required=True, help="last date")
    compute.add_argument("--run-type", choices=("daily", "backfill", "research"), default="daily")
    data_args(compute)
    compute.set_defaults(handler=_compute, name="compute")

    back = top.add_parser("backfill", help="Compute a long range in resumable chunks")
    back.add_argument("--from", dest="date_from", required=True, help="first date")
    back.add_argument("--to", dest="date_to", required=True, help="last date")
    back.add_argument("--chunk", choices=("month", "quarter", "year"), default="year")
    data_args(back)
    back.set_defaults(handler=_backfill, name="backfill")

    group_help = {
        "factor": "The factor library",
        "model": "Model versions",
        "index": "Factor-mimicking indices",
        "run": "Runs",
    }
    rep = group("run", group_help["run"]).add_parser(
        "reproduce", help="Re-run a manifest and compare with the original"
    )
    rep.add_argument("manifest", help="the original run's manifest.json")
    data_args(rep, out=False)
    rep.set_defaults(handler=_reproduce, name="run reproduce")

    reg = group("registry", "The factor registry file fafnir reads").add_parser(
        "export", help="Write the registry file for this model (fafnir factor registry sync)"
    )
    reg.add_argument("--sic-map", required=True)
    reg.add_argument("--industry-map", required=True)
    reg.add_argument("--config", help="JSON object of model settings to override")
    reg.add_argument("--out", help="file to write; without it the document is printed")
    reg.set_defaults(handler=_registry_export, name="registry export")

    diag = top.add_parser(
        "diagnose", help="Report a run's diagnostics and breaches (exit 5 on a breach)"
    )
    diag.add_argument("artifact", help="a run artifact's directory (or its manifest.json)")
    diag.add_argument(
        "--diagnostics", help="judge with this diagnostics configuration (JSON) instead"
    )
    diag.add_argument("--report", help="also write a Markdown report here")
    diag.set_defaults(handler=_diagnose, name="diagnose")

    evaluate = group("factor", group_help["factor"]).add_parser(
        "evaluate", help="Run the research path for a candidate factor against a run"
    )
    evaluate.add_argument(
        "--candidate", required=True, help="Parquet or CSV: date, security_id, value"
    )
    evaluate.add_argument("--artifact", required=True, help="the run artifact to evaluate against")
    evaluate.add_argument("--horizons", default="1,5,21", help="forward horizons in sessions")
    evaluate.add_argument("--quantiles", type=int, default=5)
    evaluate.add_argument("--report", help="also write a Markdown report here")
    evaluate.set_defaults(handler=_factor_evaluate, name="factor evaluate")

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
