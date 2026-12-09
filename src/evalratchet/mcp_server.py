"""`evalratchet mcp`: the contract section 8 tools over stdio, on the official MCP Python SDK.

Each tool calls the same `evalratchet.commands` function as its CLI command and returns the
payload `--json` prints, as JSON text and as structured content. A refusal or error returns the
CLI's `{error, exit_code}` payload with `is_error` set. The config is read at every call, from
the `--config` the server was started with or by searching upward from its working directory.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    from mcp.server import MCPServer
    from mcp.types import CallToolResult, TextContent
except ImportError as exc:  # the optional extra
    raise ImportError(
        "the MCP server needs the mcp extra: uv tool install 'evalratchet[mcp]'"
    ) from exc

from evalratchet import __version__, commands
from evalratchet.commands import Outcome

INSTRUCTIONS = (
    "evalratchet runs a repository's recorded agent eval suites and keeps hash-chained records. "
    "Call validate before run_suite, report to read a run's pass counts and bounds, compare to "
    "keep or revert a candidate run against its baseline, rounds to count the useful rounds, "
    "and verify to check a run's record chain."
)


def _result(fn: Callable[[], Outcome]) -> CallToolResult:
    (payload, _text, _code), failed = commands.invoke(fn)
    text = json.dumps(payload, indent=2, sort_keys=True, default=str)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=json.loads(text),
        is_error=failed,
    )


def build_server(config: Path | None = None) -> MCPServer:
    server = MCPServer("evalratchet", version=__version__, instructions=INSTRUCTIONS)

    def load() -> Any:
        return commands.load(config)

    @server.tool(description="List the suites the config declares, with their settings.")
    def list_suites() -> CallToolResult:
        return _result(lambda: commands.list_suites(load()))

    @server.tool(description="Check the config and every case; same JSON as `validate --json`.")
    def validate() -> CallToolResult:
        return _result(lambda: commands.validate(load()))

    @server.tool(
        description=(
            "Run a suite and return its SuiteRun and outcome totals, as `run --json` prints. "
            "arm is baseline or candidate; a candidate run names candidate_dimension."
        )
    )
    def run_suite(
        suite: str,
        arm: str = "baseline",
        trials: int | None = None,
        cases: list[str] | None = None,
        candidate_dimension: str | None = None,
        artifact_digest: str | None = None,
        commit: str | None = None,
    ) -> CallToolResult:
        return _result(
            lambda: commands.run(
                load(),
                suite,
                arm=arm,
                candidate_dimension=candidate_dimension,
                trials=trials,
                case_ids=cases,
                artifact_digest=artifact_digest,
                commit=commit,
            )
        )

    @server.tool(description="A run's per-case pass counts with their failure-rate bounds.")
    def report(run_id: str) -> CallToolResult:
        return _result(lambda: commands.report(load(), run_id))

    @server.tool(
        description=(
            "Keep or revert: compare a candidate run with its baseline case by case and return "
            "the Comparison, as `compare --json` prints. baseline_run_id may be `latest`. "
            "confirm launches the fresh confirmation run of both arms a suspected regression "
            "needs. A key mismatch is an error naming each difference."
        )
    )
    def compare(
        baseline_run_id: str, candidate_run_id: str, confirm: bool = False
    ) -> CallToolResult:
        return _result(lambda: commands.compare(load(), baseline_run_id, candidate_run_id, confirm))

    @server.tool(
        description=(
            "Count the useful rounds (a confirmed regression or improvement, or a human's mark) "
            "and say whether the nightly job may be enabled; it needs two."
        )
    )
    def rounds() -> CallToolResult:
        return _result(lambda: commands.rounds(load()))

    @server.tool(description="Recompute a run's hash chain; an error names the first break.")
    def verify(run_id: str) -> CallToolResult:
        return _result(lambda: commands.verify(load(), run_id))

    return server


def serve(config: Path | None = None) -> None:
    build_server(config).run()
