"""The `evalratchet` command (contract section 7). Exit codes are fixed by the contract.

Every command but `init`, `admit` and `mcp` is a thin front end over `evalratchet.commands`,
which the MCP tools call too, so `--json` and a tool call return the same payload.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable
from importlib.resources import as_file, files
from pathlib import Path
from typing import Annotated

import typer

from evalratchet import __version__, commands
from evalratchet import logging as elog
from evalratchet.commands import EXIT_OK, EXIT_REFUSAL, Outcome
from evalratchet.config import CONFIG_NAME, Config
from evalratchet.errors import Refusal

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


def _execute(as_json: bool, fn: Callable[[], Outcome]) -> None:
    elog.configure()
    (payload, text, code), failed = commands.invoke(fn)
    if failed:
        if as_json:
            typer.echo(json.dumps(payload, indent=2))
        typer.echo(f"evalratchet: {text}", err=True)
    elif as_json:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
    elif text:
        typer.echo(text)
    raise typer.Exit(code)


def _load(config: Path | None) -> Config:
    return commands.load(config)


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

    def go() -> Outcome:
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

    def go() -> Outcome:
        payload, text, code = commands.validate(_load(config))
        if code == EXIT_REFUSAL:
            for problem in payload["problems"]:
                typer.echo(problem, err=True)
        return payload, text, code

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

    def go() -> Outcome:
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

    def go() -> Outcome:
        payload, text, code = commands.run(
            _load(config),
            suite,
            arm=arm,
            candidate_dimension=candidate_dimension,
            trials=trials,
            case_ids=case,
            artifact_digest=artifact_digest,
            commit=commit,
        )
        totals = payload["totals"]
        typer.echo(
            f"{text}: {totals['pass']} pass, {totals['fail']} fail, {totals['error']} error",
            err=True,
        )
        return payload, text, code

    _execute(as_json, go)


@app.command()
def report(
    run_id: Annotated[str | None, typer.Argument(help="The run id.")] = None,
    summary: Annotated[bool, typer.Option("--summary", help="Totals only.")] = False,
    compare_id: Annotated[
        str | None,
        typer.Option("--compare", help="Report a comparison (<baseline>__<candidate>) instead."),
    ] = None,
    fmt: Annotated[
        str, typer.Option("--format", help="text, or markdown for a comparison.")
    ] = "text",
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """A run's pass counts with their bounds, or with --compare a comparison's report."""

    def go() -> Outcome:
        if fmt not in ("text", "markdown"):
            raise Refusal(f"--format must be text or markdown, not {fmt!r}")
        if (run_id is None) == (compare_id is None):
            raise Refusal("give either a RUN_ID or --compare COMPARISON_ID")
        if compare_id is not None:
            return commands.report_comparison(_load(config), compare_id, fmt)
        if fmt == "markdown":
            raise Refusal("--format markdown needs --compare")
        return commands.report(_load(config), run_id or "", summary)

    _execute(as_json, go)


@app.command()
def compare(
    baseline_run_id: Annotated[
        str, typer.Argument(help="The baseline run id, or `latest` for the most recent kept one.")
    ],
    candidate_run_id: Annotated[str, typer.Argument(help="The candidate run id.")],
    confirm: Annotated[
        bool,
        typer.Option(
            "--confirm", help="Launch the fresh confirmation run of both arms this verdict needs."
        ),
    ] = False,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Keep or revert: exit 0 keep, 3 hold or waiver pending, 4 revert, 2 refused."""
    _execute(
        as_json,
        lambda: commands.compare(_load(config), baseline_run_id, candidate_run_id, confirm),
    )


@app.command()
def rounds(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Count the useful rounds; the nightly job needs two."""
    _execute(as_json, lambda: commands.rounds(_load(config)))


@app.command("mark-useful")
def mark_useful(
    comparison_id: Annotated[str, typer.Argument(help="The round's comparison id.")],
    by: Annotated[str, typer.Option("--by", help="A human listed in [waivers] authorities.")],
    reason: Annotated[str, typer.Option("--reason", help="The decision this round informed.")],
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Record that a round informed a decision, so it counts as useful."""
    _execute(as_json, lambda: commands.mark_useful(_load(config), comparison_id, by, reason))


@app.command()
def verify(
    run_id: Annotated[str, typer.Argument(help="The run id.")],
    rerun: Annotated[bool, typer.Option("--rerun", help="Re-execute from pinned commits.")] = False,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Recompute a run's hash chain; exit 2 on any break."""
    _execute(as_json, lambda: commands.verify(_load(config), run_id, rerun))


@app.command()
def mcp(config: ConfigOpt = None) -> None:
    """Serve the MCP tools over stdio (needs the mcp extra)."""
    try:
        from evalratchet.mcp_server import serve
    except ImportError as exc:
        typer.echo(f"evalratchet: {exc}", err=True)
        raise typer.Exit(EXIT_REFUSAL) from None
    serve(config)


def main() -> None:
    app(prog_name="evalratchet")


if __name__ == "__main__":
    sys.exit(main())
