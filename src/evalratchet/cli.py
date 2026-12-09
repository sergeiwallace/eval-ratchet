"""The `evalratchet` command (contract section 7). Exit codes are fixed by the contract."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable
from importlib.resources import as_file, files
from pathlib import Path
from typing import Annotated, Any

import typer

from evalratchet import __version__, telemetry
from evalratchet import logging as elog
from evalratchet.config import CONFIG_NAME, Config, load_config
from evalratchet.errors import EvalratchetError, Refusal

EXIT_OK, EXIT_INTERNAL, EXIT_REFUSAL, EXIT_FAILING = 0, 1, 2, 5
NOT_IMPLEMENTED = "not implemented in this version"

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Keep a harness change only when no reliable eval case got worse.",
)

ConfigOpt = Annotated[
    Path | None,
    typer.Option("--config", help=f"Path to {CONFIG_NAME} (default: search upward from here)."),
]
JsonOpt = Annotated[
    bool, typer.Option("--json", help="Machine-readable output on stdout; logs go to stderr.")
]


def _emit(as_json: bool, payload: Any, text: str) -> None:
    if as_json:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
    elif text:
        typer.echo(text)


def _execute(as_json: bool, fn: Callable[[], tuple[Any, str, int]]) -> None:
    elog.configure()
    try:
        payload, text, code = fn()
    except EvalratchetError as exc:
        _fail(as_json, str(exc), exc.exit_code)
    except NotImplementedError as exc:
        _fail(as_json, str(exc) or NOT_IMPLEMENTED, EXIT_INTERNAL)
    except Exception as exc:  # contract: anything unexpected is exit 1
        _fail(as_json, f"internal error: {type(exc).__name__}: {exc}", EXIT_INTERNAL)
    else:
        _emit(as_json, payload, text)
        raise typer.Exit(code)


def _fail(as_json: bool, message: str, code: int) -> None:
    if as_json:
        typer.echo(json.dumps({"error": message, "exit_code": code}, indent=2))
    typer.echo(f"evalratchet: {message}", err=True)
    raise typer.Exit(code)


def _load(config: Path | None) -> Config:
    cfg = load_config(config)
    elog.configure(cfg.logging.format, cfg.logging.level)
    telemetry.configure(cfg.telemetry.enabled, cfg.telemetry.otlp_endpoint, elog.get_logger())
    return cfg


def _version(value: bool) -> None:
    if value:
        typer.echo(f"evalratchet {__version__}")
        raise typer.Exit(EXIT_OK)


@app.callback()
def root(
    version: Annotated[
        bool | None,
        typer.Option("--version", callback=_version, is_eager=True, help="Print the version."),
    ] = None,
) -> None:
    """evalratchet: paired, bounded and hash-chained eval rounds for agent harness changes."""


@app.command()
def init(
    directory: Annotated[Path, typer.Argument(help="Where to write the template.")] = Path("."),
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Write a template evalratchet.toml and an example suite."""

    def go() -> tuple[Any, str, int]:
        target_cfg = config or directory / CONFIG_NAME
        target_dir = target_cfg.parent.resolve()
        cases_dir = target_dir / "evals"
        if target_cfg.exists():
            raise Refusal(f"{target_cfg} already exists")
        if (cases_dir / "example").exists():
            raise Refusal(f"{cases_dir / 'example'} already exists")
        target_dir.mkdir(parents=True, exist_ok=True)
        with as_file(files("evalratchet") / "templates") as tpl:
            shutil.copyfile(tpl / CONFIG_NAME, target_cfg)
            shutil.copytree(tpl / "evals", cases_dir, dirs_exist_ok=True)
        payload = {"config": str(target_cfg.resolve()), "cases_dir": str(cases_dir)}
        return payload, f"wrote {target_cfg} and {cases_dir}/example", EXIT_OK

    _execute(as_json, go)


@app.command()
def validate(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Check the config and every case."""
    from evalratchet.admission import validate as run_validate

    def go() -> tuple[Any, str, int]:
        result = run_validate(_load(config))
        if not result["ok"]:
            for problem in result["problems"]:
                typer.echo(problem, err=True)
            return result, "", EXIT_REFUSAL
        counts = ", ".join(f"{s}: {n} case(s)" for s, n in result["suites"].items())
        return result, f"ok ({counts})", EXIT_OK

    _execute(as_json, go)


@app.command()
def admit(
    case_dir: Annotated[Path, typer.Argument(help="The case directory to admit.")],
    reviewer: Annotated[str | None, typer.Option(help="Task-validity reviewer id.")] = None,
    reviewer_kind: Annotated[str | None, typer.Option(help="human or agent.")] = None,
    reviewer_family: Annotated[str | None, typer.Option(help="Model family of an agent.")] = None,
    rubric_version: Annotated[str, typer.Option(help="Review rubric version.")] = "1",
    found_unstated_requirement: Annotated[
        bool, typer.Option(help="The reviewer found an unstated requirement.")
    ] = False,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Run admission (reference, null, adversarial) and write the validation table."""
    from evalratchet.admission import admit as run_admit
    from evalratchet.admission import review_from_args

    def go() -> tuple[Any, str, int]:
        cfg = _load(config)
        review = review_from_args(
            reviewer, reviewer_kind, reviewer_family, rubric_version, not found_unstated_requirement
        )
        validation = run_admit(cfg, case_dir, review)
        return validation.model_dump(mode="json"), f"admitted {case_dir.resolve().name}", EXIT_OK

    _execute(as_json, go)


@app.command()
def run(
    suite: Annotated[str, typer.Option("--suite", help="Suite name.")],
    arm: Annotated[str, typer.Option(help="baseline or candidate.")] = "baseline",
    candidate_dimension: Annotated[
        str | None, typer.Option(help="The one comparability-key field under test.")
    ] = None,
    trials: Annotated[
        int | None, typer.Option(help="Trials per case (default: the suite's).")
    ] = None,
    case: Annotated[list[str] | None, typer.Option("--case", help="Run only this case id.")] = None,
    artifact_digest: Annotated[
        str | None, typer.Option(help="Digest of the artifact under test.")
    ] = None,
    commit: Annotated[str | None, typer.Option(help="Commit for @candidate workspaces.")] = None,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Run a suite; print the run id. Exit 5 when any trial failed or errored."""
    from evalratchet.engine import run_suite
    from evalratchet.store import Store

    def go() -> tuple[Any, str, int]:
        cfg = _load(config)
        result = run_suite(
            cfg,
            suite,
            arm=arm,
            candidate_dimension=candidate_dimension,
            trials=trials,
            case_ids=case or None,
            artifact_digest=artifact_digest,
            commit=commit,
        )
        records = Store(cfg.records_path).read_records(result.run_id)
        totals = {o: sum(1 for r in records if r.outcome == o) for o in ("pass", "fail", "error")}
        typer.echo(
            f"{result.run_id}: {totals['pass']} pass, {totals['fail']} fail, "
            f"{totals['error']} error",
            err=True,
        )
        code = EXIT_OK if totals["fail"] == totals["error"] == 0 else EXIT_FAILING
        payload = {"run": result.model_dump(mode="json"), "totals": totals}
        return payload, result.run_id, code

    _execute(as_json, go)


def _report_text(data: dict[str, Any], summary: bool) -> str:
    totals = data["totals"]
    head = (
        f"{data['run']['run_id']}  suite={data['run']['suite']}  arm={data['run']['arm']}  "
        f"pass={totals['pass']} fail={totals['fail']} error={totals['error']}"
    )
    if summary:
        return head
    lines = [head]
    for entry in data["cases"]:
        if entry["label"] == "independent":
            bound = (
                f"failure rate <= {entry['failure_rate_upper_bound']:.3f} "
                f"at {entry['confidence']:.0%} (one-sided)"
            )
        else:
            bound = "correlated, no nominal bound: " + ", ".join(entry["correlation"])
        lines.append(f"  {entry['case_id']}: {entry['passes']}/{entry['trials']} passed; {bound}")
    return "\n".join(lines)


@app.command()
def report(
    run_id: Annotated[str, typer.Argument(help="The run id.")],
    summary: Annotated[bool, typer.Option("--summary", help="Totals only.")] = False,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Each case's pass count with the failure-rate bound it supports."""
    from evalratchet.engine import report as build_report

    def go() -> tuple[Any, str, int]:
        data = build_report(_load(config), run_id)
        return data, _report_text(data, summary), EXIT_OK

    _execute(as_json, go)


@app.command()
def compare(
    baseline_run_id: Annotated[str, typer.Argument()],
    candidate_run_id: Annotated[str, typer.Argument()],
    confirm: Annotated[bool, typer.Option("--confirm")] = False,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Compare two runs case by case (not implemented in this version)."""

    def go() -> tuple[Any, str, int]:
        raise NotImplementedError(f"compare is {NOT_IMPLEMENTED}")

    _execute(as_json, go)


@app.command()
def verify(
    run_id: Annotated[str, typer.Argument(help="The run id.")],
    rerun: Annotated[bool, typer.Option("--rerun", help="Re-execute from pinned commits.")] = False,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Recompute a run's hash chain; exit 2 on any break."""
    from evalratchet.engine import verify_run

    def go() -> tuple[Any, str, int]:
        cfg = _load(config)
        if rerun:
            raise NotImplementedError(f"verify --rerun is {NOT_IMPLEMENTED}")
        data = verify_run(cfg, run_id)
        return data, f"{run_id}: chain ok ({data['records']} records)", EXIT_OK

    _execute(as_json, go)


@app.command()
def mcp(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Serve the MCP tools over stdio (not implemented in this version)."""

    def go() -> tuple[Any, str, int]:
        raise NotImplementedError(f"mcp is {NOT_IMPLEMENTED}")

    _execute(as_json, go)


def main() -> None:
    app(prog_name="evalratchet")


if __name__ == "__main__":
    sys.exit(main())
