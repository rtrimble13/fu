"""The ``fu`` command (ADR 0010).

Every operation is a non-interactive command. With ``--format json`` a command prints
exactly one JSON object to stdout; logs and human text for errors go to stderr. The
exit status follows ``fu.errors.ExitCode``.

Built: ``fu --version`` and ``fu manifest validate`` (M1); ``fu compute``,
``fu backfill``, ``fu run reproduce`` and ``fu registry export`` (M5); ``fu diagnose``
and ``fu factor evaluate`` (M8); the factor lifecycle, ``fu factor add``,
``fu factor retire``, ``fu model new``, ``fu model publish`` and ``fu index rebuild``
(M10; ADR 0009, amendment). Every command that writes takes ``--dry-run``. The
``fu macro`` group, ``series``, ``betas``, ``predict`` and ``premia`` (ADR 0011,
amendment for EI-7.5 and 7.6), writes research outputs to an empty ``--out``
directory; it never writes a run artifact. ``fu regime new`` and ``fu regime publish``
(EI-14.2; ADR 0012, decision 18) write and publish regime model files.

The computing commands read the warehouse through duk over a database connection
(``--dsn``), or a directory of Parquet files in the same schemas (``--fixture``), and
need the industry maps (``--sic-map``, ``--industry-map``; ADR 0004). The model is
``us_equity_v1`` version 1 unless ``--model-file`` names a version ``fu model new``
made. ``--config`` is a JSON object of :class:`fu.model.ModelConfig` scalar fields to
override (a research model, a test); every value it sets is in the model's hash, and it
is refused with ``--model-file``: a version's settings are changed by a new version.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import fields, replace
from datetime import date
from pathlib import Path
from typing import Any

from fu import __version__, memory, stages
from fu.artifacts import load_manifest
from fu.errors import ExitCode, FuError, InputError, UsageError

Result = dict[str, Any]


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


#: ``--model-file`` on the run commands and the registry export.
MODEL_FILE_HELP = (
    "a model version: a file fu model new made, or NAME@VERSION of a built-in one (published)"
)


def _model_file(args: argparse.Namespace) -> Any:
    """The model version ``--model-file`` names, or None: a model file, or
    ``NAME@VERSION`` of a built-in version, which is published (ADR 0009, amendment of
    2026-12-19). So ``fu registry export --model-file us_equity_v1@1`` gives the
    registry file that publishes version 1 in fafnir; without ``--model-file`` the
    export stays ``draft``."""
    from fu.library import resolve_model

    spec = getattr(args, "model_file", None)
    return None if not spec else resolve_model(spec)


def _config(args: argparse.Namespace) -> Any:
    from fu.model import US_EQUITY_V1, ModelConfig

    config: ModelConfig = US_EQUITY_V1
    held = _model_file(args)
    if held is not None:
        from fu.library import check_model_hash

        if args.config:
            raise UsageError(
                "--config with --model-file: a model version's settings are not overridden; "
                "make a new version (fu model new --set)"
            )
        check_model_hash(held, *_maps(args))
        return held.config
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
        recompute=args.recompute,
        **_diagnostics_kw(args),
    )
    return {"chunks": chunks}


def _reproduce(args: argparse.Namespace) -> Result:
    from fu.reproduce import reproduce

    try:
        kind = json.loads(Path(args.manifest).read_text(encoding="utf-8")).get("kind")
    except (OSError, json.JSONDecodeError, AttributeError) as exc:
        raise InputError(f"cannot read the manifest {args.manifest}: {exc}") from exc
    if kind == "regime":
        from fu.regime.run import reproduce_regime

        return reproduce_regime(Path(args.manifest), _source(args), allow_dirty=args.allow_dirty)
    if not (args.sic_map and args.industry_map and args.state_dir):
        raise UsageError(
            "a factor run's reproduction needs --sic-map, --industry-map and --state-dir"
        )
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
    held = _model_file(args)
    extra: dict[str, Any] = {}
    if held is not None:
        extra = {
            "model_status": held.status,
            "factor_status": held.registry_statuses(),
            "factor_rows": held.factor_rows,
        }
    config = _config(args)
    measured: dict[str, Any] | None = None
    if args.runs:
        from fu.library import measure_first_observed, model_hash

        measured = measure_first_observed(
            [Path(p) for p in args.runs], config, model_hash(config, sic_map, industry_map)
        )
        extra["first_observed"] = measured["first_observed"]
    text = registry_json(config, sic_map, industry_map, **extra)
    doc = json.loads(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    model = doc["models"][0]
    return {
        "out": args.out,
        "model": f"{model['name']}.{model['version']}",
        "config_hash": model["config_hash"],
        "factors": len(model["factors"]),
        **({} if measured is None else {"measured": measured}),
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


# ---------------------------------------------------------------------------
# The factor lifecycle (M10; ADR 0009)
# ---------------------------------------------------------------------------
def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _factor_add(args: argparse.Namespace) -> Result:
    from fu.library import add_factor, check_model_hash, resolve_model

    base = resolve_model(args.base_model)
    compute: dict[str, Any] | None = None
    if args.date_from or args.date_to:
        if not (args.date_from and args.date_to):
            raise UsageError("give both --from and --to to compute the factor's history")
        if not (args.sic_map and args.industry_map):
            raise UsageError("computing the history needs --sic-map and --industry-map")
        sic_map, industry_map = _maps(args)
        check_model_hash(base, sic_map, industry_map)
        compute = {
            "source": _source(args),
            "sic_map": sic_map,
            "industry_map": industry_map,
            "start": _day(args.date_from),
            "end": _day(args.date_to),
        }
    elif args.fixture or args.dsn:
        raise UsageError("a data source without --from/--to computes nothing")
    return add_factor(
        args.code,
        descriptors=args.descriptor,
        family=args.family,
        name=args.factor_name or args.code.replace("_", " ").title(),
        out_dir=Path(args.out),
        module_path=None if not args.from_module else Path(args.from_module),
        description=args.description,
        orthogonalize_against=tuple(args.orthogonalize_against),
        base=base.config,
        compute=compute,
        dry_run=args.dry_run,
    )


def _factor_retire(args: argparse.Namespace) -> Result:
    from fu.library import resolve_model, retire_factor

    if args.purge:
        raise UsageError(
            "fu never purges: a hard purge is fafnir's and the owner's",
            problems=[
                "fafnir keeps every factor's registry row; a sync never deletes one",
                "a superseded model version's files: fafnir factor purge --model M "
                "--version V --dry-run, then --yes, run by the operator",
                "see docs/runbooks/retire-factor.md, 'Hard purge'",
            ],
        )
    replacement = None if not args.replacement_model else resolve_model(args.replacement_model)
    result = retire_factor(
        args.code,
        registry_path=Path(args.registry),
        status=args.status,
        production=resolve_model(args.production_model),
        replacement=replacement,
    )
    doc = result.pop("registry")
    if args.out and not args.dry_run:
        _write_json(Path(args.out), doc)
    return {
        **result,
        "out": args.out,
        "dry_run": args.dry_run,
        **({} if args.out else {"registry": doc}),
    }


def _model_new(args: argparse.Namespace) -> Result:
    from fu.estimation import model_factors
    from fu.library import check_model_hash, new_model, resolve_model
    from fu.run import bind_maps, registry_document

    sic_map, industry_map = _maps(args)
    out = Path(args.out)
    source = resolve_model(args.source)
    check_model_hash(source, sic_map, industry_map)
    made, result = new_model(
        source,
        version=args.model_version,
        name=args.model_name,
        add=[Path(p) for p in args.add],
        remove=list(args.remove),
        sets=list(args.set),
        restyle=list(args.style),
        sic_map=sic_map,
        industry_map=industry_map,
        out=out,
        dry_run=True,  # written below, once the registry file is built and checked
    )
    bound = bind_maps(made.config, sic_map, industry_map)
    doc = registry_document(
        bound,
        model_factors(bound, industry_map.industries),
        model_status="draft",
        factor_status=made.registry_statuses(),
        factor_rows=made.factor_rows,
    )
    registry_out = (
        Path(args.registry_out) if args.registry_out else out.with_suffix(".registry.json")
    )
    if not args.dry_run:
        made.write(out)
        _write_json(registry_out, doc)
    return {**result, "dry_run": args.dry_run, "registry": str(registry_out)}


def _model_publish(args: argparse.Namespace) -> Result:
    from fu.library import publish_model

    if not args.dry_run and not args.yes:
        raise UsageError(
            "publishing a model version is the owner's decision and is never undone: "
            "run with --dry-run, then with --yes once the owner has approved"
        )
    return publish_model(Path(args.path), dry_run=args.dry_run)


def _regime_new(args: argparse.Namespace) -> Result:
    from fu.regime.model import new_regime_model

    return new_regime_model(
        out=Path(args.out),
        version=args.model_version,
        source=Path(args.source) if args.source else None,
        name=args.model_name,
        sets=list(args.set),
        dry_run=args.dry_run,
    )


def _regime_publish(args: argparse.Namespace) -> Result:
    from fu.regime.model import publish_regime_model

    if not args.dry_run and not args.yes:
        raise UsageError(
            "publishing a regime model version is the owner's decision and is never undone: "
            "run with --dry-run, then with --yes once the owner has approved"
        )
    return publish_regime_model(Path(args.path), dry_run=args.dry_run)


def _regime_model(args: argparse.Namespace) -> Any:
    from fu.regime.model import load_regime_model

    return load_regime_model(args.model_file)


def _regime_compute(args: argparse.Namespace) -> Result:
    from fu.regime.run import compute_regime

    result = compute_regime(
        _source(args),
        _regime_model(args),
        _day(args.as_of),
        args.run_type,
        Path(args.out),
        include_lag_rule=args.include_lag_rule,
        allow_dirty=args.allow_dirty,
    )
    m = result.manifest
    probability = {
        state: p
        for state, p in zip(
            m["model"]["document"]["specification"]["states"],
            _probabilities(result.artifact),
            strict=True,
        )
    }
    return {
        "run_id": result.run_id,
        "artifact": str(result.artifact),
        "new": result.new,
        "as_of": m["as_of"],
        "reference_month": m["reference_month"],
        "reference_age_months": m["reference_age_months"],
        "filtered_probability": probability,
        "label": "filtered probability; not a forecast",
        "window_months": m["window"]["months"],
        "agreeing_starts": m["convergence"]["agreeing_starts"],
    }


def _probabilities(artifact: Path) -> list[float]:
    import pyarrow.parquet as pq

    return [float(x) for x in pq.read_table(artifact / "probability.parquet")["probability"]]


def _regime_backfill(args: argparse.Namespace) -> Result:
    from fu.regime.run import backfill_regime

    return backfill_regime(
        _source(args),
        _regime_model(args),
        _day(args.date_from),
        _day(args.date_to),
        args.run_type,
        Path(args.out),
        include_lag_rule=args.include_lag_rule,
        allow_dirty=args.allow_dirty,
    )


def _regime_evaluate(args: argparse.Namespace) -> Result:
    from fu.regime.evaluate import evaluate

    return evaluate(
        _source(args),
        _regime_model(args),
        args.runs,
        nber=args.nber,
        level=args.level,
        confirm_months=args.confirm_months,
        out=args.out,
        report=args.report,
        dry_run=args.dry_run,
    )


def _index_rebuild(args: argparse.Namespace) -> Result:
    from fu.library import rebuild_indices

    return rebuild_indices([Path(p) for p in args.artifacts])


# ---------------------------------------------------------------------------
# fu macro (ADR 0011, amendment EI-7.5 and 7.6): the math is fu.diagnostics.macro,
# the reads and outputs fu.macro; nothing here computes.
# ---------------------------------------------------------------------------
def _macro_common(args: argparse.Namespace) -> dict[str, Any]:
    from fu import macro

    return {
        "start": _day(args.date_from),
        "end": _day(args.date_to),
        "include_lag_rule": args.include_lag_rule,
        "out": args.out,
        "report": args.report,
        "dry_run": args.dry_run,
        "specs": macro.indicators(args.indicators) if getattr(args, "indicators", None) else (),
    }


def _macro_returns(args: argparse.Namespace) -> dict[str, Any]:
    from fu import macro

    factors = [f for f in (args.factors or "").split(",") if f] or None
    return {
        "lags": macro.parse_lags(args.lags),
        "artifacts": args.artifact,
        "model": args.model,
        "factors": factors,
        "boot": macro.bootstrap(args.seed, args.block_length, args.n_boot),
    }


def _macro_series(args: argparse.Namespace) -> Result:
    from fu import macro

    common = _macro_common(args)
    specs = common.pop("specs")
    mode = "as_of" if args.as_of else ("latest" if args.latest else "real_time")
    as_of = _day(args.as_of) if args.as_of else None
    return macro.series(_source(args), specs, mode=mode, as_of=as_of, nber=args.nber, **common)


def _macro_betas(args: argparse.Namespace) -> Result:
    from fu import macro

    common = _macro_common(args)
    specs = common.pop("specs")
    if args.window < 3:
        raise UsageError("--window is at least 3 months")
    return macro.betas(
        _source(args),
        specs,
        window=args.window,
        securities=args.securities,
        **common,
        **_macro_returns(args),
    )


def _macro_predict(args: argparse.Namespace) -> Result:
    from fu import macro

    common = _macro_common(args)
    specs = common.pop("specs")
    if args.min_window < 3:
        raise UsageError("--min-window is at least 3 months")
    return macro.predict(
        _source(args),
        specs,
        horizons=macro.parse_horizons(args.horizons),
        se_method=args.se,
        min_window=args.min_window,
        compare_revised=args.compare_revised,
        **common,
        **_macro_returns(args),
    )


def _macro_premia(args: argparse.Namespace) -> Result:
    from fu import macro

    common = _macro_common(args)
    common.pop("specs")
    return macro.premia(
        _source(args),
        label_rule=args.label_rule,
        regime_artifacts=args.regime_artifact,
        nber=args.nber,
        **common,
        **_macro_returns(args),
    )


def _industries_census(args: argparse.Namespace) -> Result:
    from fu import census as cen
    from fu.industries import load_sic_map
    from fu.run import code_version

    sic_map = load_sic_map(args.sic_map)
    config = _config(args)
    start, end = _day(args.date_from), _day(args.date_to)
    gate_from = _day(args.gate_from) if args.gate_from else date.fromisoformat(config.start_date)
    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        raise InputError(f"{out} is not empty: the census writes to an empty directory")
    fu_version, git_sha = code_version(args.allow_dirty)
    result = cen.industry_census(_source(args), config, sic_map, start, end)
    files = cen.write_census(
        result,
        out,
        sic_map=sic_map,
        config=config,
        start=start,
        end=end,
        code={"fu_version": fu_version, "fu_git_sha": git_sha},
    )
    thin = cen.thin_table(result.counts)
    return {
        "out": str(out),
        "files": files,
        "review_dates": int(len(result.coverage)),
        "gate": cen.gate(result.coverage, gate_from),
        "thin_industries": thin[thin["thin"]].drop(columns="thin").to_dict("records"),
    }


def _industries_build(args: argparse.Namespace) -> Result:
    from fu import census as cen
    from fu.industries import load_sic_map

    sic_map = load_sic_map(args.sic_map)
    counts, doc = cen.read_census(args.census, sic_map)
    neighbours = cen.load_neighbours(args.neighbours, sic_map)
    industry_map = cen.build_from_census(counts, neighbours, sic_map)
    names = {0: "Unmapped", **sic_map.names}
    if not args.dry_run:
        cen.write_industry_map(industry_map, Path(args.out))
    return {
        "out": args.out,
        "dry_run": args.dry_run,
        "census": {k: doc.get(k) for k in ("date_from", "date_to", "review_dates", "model")},
        "model_industries": len(industry_map.industries),
        "merges": [
            {"thin": f"{a} {names[a]}", "into": f"{b} {names[b]}"} for a, b in industry_map.merges
        ],
        "industries": cen.merged_counts(counts, industry_map).to_dict("records"),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fu",
        description="Barra-style cross-sectional equity factor modelling on fafnir data.",
        epilog=(
            "Exit status: 0 ok; 1 unexpected error; 2 usage; "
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
    parser.add_argument(
        "--log-stages",
        action="store_true",
        help=(
            "log each stage's wall time and memory to stderr, one 'fu-stage' JSON line "
            "each (also FU_LOG_STAGES=1); outputs are unchanged"
        ),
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
        sub.add_argument("--model-file", help=MODEL_FILE_HELP)
        sub.add_argument("--state-dir", required=True, help="where runs store their state")
        if out:
            sub.add_argument("--out", required=True, help="directory artifacts are published in")
        sub.add_argument(
            "--allow-dirty",
            action="store_true",
            help="run from a checkout with uncommitted changes: research runs only; a "
            "daily or backfill run refuses it (exit 3)",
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
    back.add_argument(
        "--recompute",
        action="store_true",
        help="compute every chunk again, though it is done, into a new generation of "
        "states from --from on (after a repair of the input data); nothing stored is "
        "changed. To resume it, run the same command without --recompute",
    )
    data_args(back)
    back.set_defaults(handler=_backfill, name="backfill")

    group_help = {
        "factor": "The factor library",
        "model": "Model versions",
        "index": "Factor-mimicking indices",
        "run": "Runs",
    }
    rep = group("run", group_help["run"]).add_parser(
        "reproduce",
        help="Re-run a manifest (a factor or a regime run) and compare with the original",
    )
    rep.add_argument("manifest", help="the original run's manifest.json")
    rep.add_argument("--fixture", help="read Parquet files in the bulk reads' schemas")
    rep.add_argument("--dsn", help="read the warehouse through duk over this connection")
    rep.add_argument("--sic-map", help="the SIC to Fama-French 49 file (a factor run)")
    rep.add_argument("--industry-map", help="Fama-French to model industry (a factor run)")
    rep.add_argument("--config", help="JSON object of model settings to override")
    rep.add_argument("--model-file", help=MODEL_FILE_HELP)
    rep.add_argument("--state-dir", help="where runs store their state (a factor run)")
    rep.add_argument(
        "--allow-dirty",
        action="store_true",
        help="reproduce from a checkout with uncommitted changes (a reproduction "
        "publishes nothing)",
    )
    rep.set_defaults(handler=_reproduce, name="run reproduce")

    reg = group("registry", "The factor registry file fafnir reads").add_parser(
        "export", help="Write the registry file for this model (fafnir factor registry sync)"
    )
    reg.add_argument("--sic-map", required=True)
    reg.add_argument("--industry-map", required=True)
    reg.add_argument("--config", help="JSON object of model settings to override")
    reg.add_argument("--model-file", help=MODEL_FILE_HELP)
    reg.add_argument(
        "--runs",
        nargs="+",
        help="the model's run artifacts from its start date on: measure each style's first "
        "fully observed date from them and record it (null without this option)",
    )
    reg.add_argument("--out", help="file to write; without it the document is printed")
    reg.set_defaults(handler=_registry_export, name="registry export")

    ind_help = "The model's industry map, built from ESTU counts (ADR 0004)"
    census = group("industries", ind_help).add_parser(
        "census",
        help="Count ESTU names per Fama-French industry on every review date, and the "
        "classification coverage of ESTU cap (the M0b gate)",
    )
    census.add_argument("--from", dest="date_from", required=True, help="first date")
    census.add_argument("--to", dest="date_to", required=True, help="last date")
    census.add_argument("--fixture", help="read Parquet files in the bulk reads' schemas")
    census.add_argument("--dsn", help="read the warehouse through duk over this connection")
    census.add_argument("--sic-map", required=True, help="the SIC to Fama-French 49 file")
    census.add_argument("--config", help="JSON object of model settings to override")
    census.add_argument(
        "--gate-from", help="judge the coverage gate from this date (default: the model's start)"
    )
    census.add_argument("--out", required=True, help="an empty directory for the census")
    census.add_argument(
        "--allow-dirty",
        action="store_true",
        help="run from a checkout with uncommitted changes (research only)",
    )
    census.set_defaults(handler=_industries_census, name="industries census")

    ibuild = group("industries", ind_help).add_parser(
        "build", help="Merge thin industries by the neighbour order; write the industry map"
    )
    ibuild.add_argument("--census", required=True, help="a directory fu industries census wrote")
    ibuild.add_argument("--neighbours", required=True, help="the model's neighbour order (CSV)")
    ibuild.add_argument("--sic-map", required=True, help="the SIC map the census was taken with")
    ibuild.add_argument("--out", required=True, help="the industry map file to write")
    ibuild.add_argument("--dry-run", action="store_true", help="report the merges; write nothing")
    ibuild.set_defaults(handler=_industries_build, name="industries build")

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

    add = group("factor", group_help["factor"]).add_parser(
        "add", help="Define a research factor; optionally compute its history (no model changes)"
    )
    add.add_argument("code", help="the factor's code (lower case, digits, _)")
    add.add_argument(
        "--descriptor",
        action="append",
        default=[],
        required=True,
        help="CODE[:WEIGHT], repeated; weights equal when none is given, else summing to 1",
    )
    add.add_argument("--from-module", help="a Python file registering the new descriptors")
    add.add_argument("--family", choices=("style", "technical", "fundamental"), default="style")
    add.add_argument("--name", dest="factor_name", help="display name (default: from the code)")
    add.add_argument("--description")
    add.add_argument(
        "--orthogonalize-against", action="append", default=[], help="a style, repeated"
    )
    add.add_argument(
        "--base-model",
        default="us_equity_v1@1",
        help="the model whose ESTU and styles the history is computed with (NAME@VERSION "
        "or a model file); only read",
    )
    add.add_argument("--out", required=True, help="directory for the definition and files")
    add.add_argument("--from", dest="date_from", help="first date of the history to compute")
    add.add_argument("--to", dest="date_to", help="last date of the history to compute")
    add.add_argument("--fixture", help="read Parquet files in the bulk reads' schemas")
    add.add_argument("--dsn", help="read the warehouse through duk over this connection")
    add.add_argument("--sic-map", help="the SIC to Fama-French 49 file")
    add.add_argument("--industry-map", help="Fama-French to model industry")
    add.add_argument("--dry-run", action="store_true", help="check and compute; write nothing")
    add.set_defaults(handler=_factor_add, name="factor add")

    retire = group("factor", group_help["factor"]).add_parser(
        "retire", help="Soft-retire a factor: the registry change, lineage kept"
    )
    retire.add_argument("code")
    retire.add_argument(
        "--registry", required=True, help="a registry file holding the factor's row"
    )
    retire.add_argument("--status", required=True, choices=("deprecated", "retired"))
    retire.add_argument(
        "--production-model",
        required=True,
        help="the production model version (duk factor models): NAME@VERSION or a model file",
    )
    retire.add_argument(
        "--replacement-model", help="the new version without the factor (fu model new --remove)"
    )
    retire.add_argument("--out", help="registry file to write; without it the change is printed")
    retire.add_argument("--purge", action="store_true", help="refused: says how a purge is done")
    retire.add_argument("--dry-run", action="store_true", help="check; write nothing")
    retire.set_defaults(handler=_factor_retire, name="factor retire")

    new = group("model", group_help["model"]).add_parser(
        "new", help="Make a new draft model version from an existing one"
    )
    new.add_argument("--from", dest="source", required=True, help="NAME@VERSION or a model file")
    new.add_argument("--version", dest="model_version", required=True, help="the new version")
    new.add_argument("--name", dest="model_name", help="the new name (default: the source's)")
    new.add_argument(
        "--add", action="append", default=[], help="a factor.json from fu factor add, repeated"
    )
    new.add_argument("--remove", action="append", default=[], help="a style code, repeated")
    new.add_argument(
        "--style",
        action="append",
        default=[],
        help="CODE=DESCRIPTOR:WEIGHT,...: new descriptors for a style of the source, "
        "in place; repeated",
    )
    new.add_argument(
        "--set",
        action="append",
        default=[],
        help="PARAM=VALUE (or estu.PARAM=VALUE), repeated; a list setting takes A,B,C, "
        "or PARAM+=A,B to append to the source's",
    )
    new.add_argument("--sic-map", required=True)
    new.add_argument("--industry-map", required=True)
    new.add_argument("--out", required=True, help="the model file to write")
    new.add_argument(
        "--registry-out", help="the registry file to write (default: OUT with .registry.json)"
    )
    new.add_argument("--dry-run", action="store_true", help="check and hash; write nothing")
    new.set_defaults(handler=_model_new, name="model new")

    pub = group("model", group_help["model"]).add_parser(
        "publish", help="Mark a draft model file published (the owner's decision)"
    )
    pub.add_argument("path", help="the model file")
    pub.add_argument("--dry-run", action="store_true")
    pub.add_argument("--yes", action="store_true", help="publish it: the owner has approved")
    pub.set_defaults(handler=_model_publish, name="model publish")

    regime_help = "The business-cycle regime model (ADR 0012)"
    rnew = group("regime", regime_help).add_parser(
        "new",
        help="Write a draft regime model file: the first version's proposal, or a version "
        "made from another with --set",
    )
    rnew.add_argument("--from", dest="source", help="the regime model file to start from")
    rnew.add_argument("--version", dest="model_version", required=True, help="the version label")
    rnew.add_argument("--name", dest="model_name", help="the model's name (default: the source's)")
    rnew.add_argument(
        "--set",
        action="append",
        default=[],
        help="KEY=VALUE, KEY a dotted path in the document (estimation.sigma_floor=1e-5)",
    )
    rnew.add_argument("--out", required=True, help="the model file to write (never overwritten)")
    rnew.add_argument("--dry-run", action="store_true", help="check and hash; write nothing")
    rnew.set_defaults(handler=_regime_new, name="regime new")

    rpub = group("regime", regime_help).add_parser(
        "publish", help="Mark a draft regime model file published (the owner's decision)"
    )
    rpub.add_argument("path", help="the regime model file")
    rpub.add_argument("--dry-run", action="store_true")
    rpub.add_argument("--yes", action="store_true", help="publish it: the owner has approved")
    rpub.set_defaults(handler=_regime_publish, name="regime publish")

    def regime_run_args(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--model-file", required=True, help="the regime model file")
        sub.add_argument("--fixture", help="read Parquet files in the bulk reads' schemas")
        sub.add_argument("--dsn", help="read the warehouse through duk over this connection")
        sub.add_argument(
            "--run-type",
            required=True,
            choices=("daily", "backfill", "research"),
            help="a draft model runs only as research",
        )
        sub.add_argument("--out", required=True, help="directory artifacts are published in")
        sub.add_argument(
            "--include-lag-rule",
            action="store_true",
            help="research only: read lag_rule values before their realtime_start "
            "(fafnir's dated mode); the manifest marks the run",
        )
        sub.add_argument(
            "--allow-dirty",
            action="store_true",
            help="run from a checkout with uncommitted changes (research only)",
        )

    rcompute = group("regime", regime_help).add_parser(
        "compute",
        help="One run as of a date: the reference month's filtered probabilities "
        "(exit 4 and no artifact on a refused estimate)",
    )
    rcompute.add_argument("--as-of", required=True, help="T: every value known before it")
    regime_run_args(rcompute)
    rcompute.set_defaults(handler=_regime_compute, name="regime compute")

    rback = group("regime", regime_help).add_parser(
        "backfill",
        help="One run per as-of date at which the input's usable vintage changed; resumable",
    )
    rback.add_argument("--from", dest="date_from", required=True)
    rback.add_argument("--to", dest="date_to", required=True)
    regime_run_args(rback)
    rback.set_defaults(handler=_regime_backfill, name="regime backfill")

    reval = group("regime", regime_help).add_parser(
        "evaluate",
        help="The review report: the runs' real-time path against NBER's dates (labels "
        "only), turning points, false signals, scores, the parameters' path, and the "
        "smoothed probabilities, labelled; research outputs in an empty --out",
    )
    reval.add_argument(
        "--runs", nargs="+", required=True, help="run artifacts, or directories of them"
    )
    reval.add_argument("--model-file", required=True, help="the regime model file")
    reval.add_argument("--fixture", help="read Parquet files in the bulk reads' schemas")
    reval.add_argument("--dsn", help="read the warehouse through duk over this connection")
    reval.add_argument(
        "--nber", required=True, choices=("USREC", "USRECM"), help="NBER's label (ex post)"
    )
    reval.add_argument(
        "--level",
        required=True,
        type=float,
        help="P(contraction) at or above it is the model's contraction state",
    )
    reval.add_argument(
        "--confirm-months",
        type=int,
        default=1,
        metavar="N",
        help="the state is contraction only from the Nth consecutive month at or above "
        "--level (default 1: the month alone)",
    )
    reval.add_argument("--out", required=True, help="an empty directory for the outputs")
    reval.add_argument("--report", help="also write a Markdown report here")
    reval.add_argument("--dry-run", action="store_true", help="compute; publish nothing")
    reval.set_defaults(handler=_regime_evaluate, name="regime evaluate")

    rebuild = group("index", group_help["index"]).add_parser(
        "rebuild",
        help="Rechain index levels from the runs' factor returns and compare (exit 4 on a "
        "difference); writes nothing",
    )
    rebuild.add_argument("artifacts", nargs="+", help="run artifacts of one model version")
    rebuild.set_defaults(handler=_index_rebuild, name="index rebuild")

    macro_help = "Macro diagnostics: indicators against factor returns (research outputs)"

    def macro_args(sub: argparse.ArgumentParser, indicators: bool = True) -> None:
        sub.add_argument("--fixture", help="read Parquet files in the bulk reads' schemas")
        sub.add_argument("--dsn", help="read the warehouse through duk over this connection")
        if indicators:
            sub.add_argument(
                "--indicators",
                required=True,
                help="CODE:TRANSFORM,... (transform level, diff, pct, log_diff or yoy; "
                "stated, never defaulted)",
            )
        sub.add_argument("--from", dest="date_from", required=True, help="first date")
        sub.add_argument("--to", dest="date_to", required=True, help="last date")
        sub.add_argument(
            "--include-lag-rule",
            action="store_true",
            help="use lag_rule values before their realtime_start (dated_by_rule; marked)",
        )
        sub.add_argument("--out", required=True, help="an empty directory for the outputs")
        sub.add_argument("--report", help="also write a Markdown report here")
        sub.add_argument("--dry-run", action="store_true", help="compute everything, write nothing")

    def returns_args(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--artifact",
            nargs="+",
            help="run artifacts of one model version whose ranges do not overlap",
        )
        sub.add_argument("--model", help="NAME@VERSION: read stored factor returns through duk")
        sub.add_argument("--factors", help="FACTOR,...: only these factors")
        sub.add_argument("--lags", required=True, help="Newey-West lags: an integer or nw1994")
        sub.add_argument("--seed", type=int, required=True, help="the bootstrap's seed")
        sub.add_argument(
            "--block-length",
            type=float,
            required=True,
            help="the stationary bootstrap's mean block length, in months",
        )
        sub.add_argument("--n-boot", type=int, required=True, help="bootstrap resamples (>= 99)")

    mseries = group("macro", macro_help).add_parser(
        "series",
        help="The indicators' own properties: ADF, KPSS, half-life, breaks, NBER concordance",
    )
    macro_args(mseries)
    when = mseries.add_mutually_exclusive_group(required=True)
    when.add_argument("--real-time", action="store_true", help="each month as known at its end")
    when.add_argument("--latest", action="store_true", help="the revised history (hindsight)")
    when.add_argument("--as-of", help="every value as known on this date (native grid)")
    mseries.add_argument(
        "--nber",
        choices=("USREC", "USRECM"),
        help="concordance with NBER's recession months (ex post)",
    )
    mseries.set_defaults(handler=_macro_series, name="macro series")

    mbetas = group("macro", macro_help).add_parser(
        "betas", help="Factor (and with --securities, security) betas on indicators"
    )
    macro_args(mbetas)
    returns_args(mbetas)
    mbetas.add_argument("--window", type=int, required=True, help="rolling window, in months")
    mbetas.add_argument(
        "--securities",
        action="store_true",
        help="also security-level betas over the ESTU (needs --artifact)",
    )
    mbetas.set_defaults(handler=_macro_betas, name="macro betas")

    mpredict = group("macro", macro_help).add_parser(
        "predict", help="Predictive regressions of factor returns, in and out of sample"
    )
    macro_args(mpredict)
    returns_args(mpredict)
    mpredict.add_argument("--horizons", required=True, help="months ahead, like 1,3,12")
    mpredict.add_argument(
        "--se", required=True, choices=("newey-west", "hodrick"), help="standard errors"
    )
    mpredict.add_argument(
        "--min-window",
        type=int,
        required=True,
        help="months in the first expanding-window fit out of sample",
    )
    mpredict.add_argument(
        "--compare-revised",
        action="store_true",
        help="rerun on latest (revised) values and report the differences",
    )
    mpredict.set_defaults(handler=_macro_predict, name="macro predict")

    mpremia = group("macro", macro_help).add_parser(
        "premia", help="Mean factor returns by state, with a difference test"
    )
    macro_args(mpremia, indicators=False)
    returns_args(mpremia)
    mpremia.add_argument(
        "--label-rule", help="a TOML rule: name, code, transform, comparison, threshold"
    )
    mpremia.add_argument(
        "--regime-artifact",
        nargs="+",
        help="the regime model's runs (EI-14; not built: exit 1, not_implemented)",
    )
    mpremia.add_argument(
        "--nber", choices=("USREC", "USRECM"), help="NBER recession months (ex post)"
    )
    mpremia.set_defaults(handler=_macro_premia, name="macro premia")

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
    args = parser.parse_args(argv)  # exits 2 on a usage error
    if args.log_stages:
        stages.enable()
    else:
        stages.enable_from_environment()
    memory.configure()  # freed memory goes back to the system (fu#45); no value changes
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
    clash = sorted(set(result) & {"command", "fu_version", "status", "error"})
    if clash:  # a handler's key would overwrite the envelope's: a defect, never emitted
        error = {"code": "output_invariant", "message": f"result keys {clash} are reserved"}
        _emit(args.format, {**base, "status": "error", "error": error})
        return int(ExitCode.OUTPUT_INVALID)
    _emit(args.format, {**base, "status": "ok", **result})
    return int(ExitCode.OK)


if __name__ == "__main__":
    sys.exit(main())
