"""The built-in `command` runner: one subprocess per trial in the sealed clone."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from evalratchet import __version__
from evalratchet.protocols import RunnerIdentity, TrialResult, TrialSpec, TrialWorkspace
from evalratchet.records import EvalCase

BASE_ENV = ("PATH", "LANG")


class CommandSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeout_s: float = Field(default=120, gt=0)


def trial_env(names: tuple[str, ...], home: Path) -> dict[str, str]:
    """PATH and LANG, HOME set to the trial's own directory, and the case's named variables."""
    env = {name: os.environ[name] for name in BASE_ENV if name in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    for name in names:
        if name in os.environ:
            env[name] = os.environ[name]
    env["HOME"] = str(home)
    return env


def trial_argv(case: EvalCase) -> list[str]:
    if case.command is not None:
        return list(case.command.argv)
    return ["bash", "-c", case.prompt]


def run_process(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    stdout_path: Path,
    stderr_path: Path,
    timeout_s: float,
    stdin_path: Path | None = None,
) -> tuple[str, int | None, int | None]:
    """Run argv in its own process group; return (exit_state, exit_code, pid)."""
    stdin = stdin_path.open("rb") if stdin_path else subprocess.DEVNULL
    try:
        with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdin=stdin,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
            except OSError as exc:
                err.write(f"evalratchet: could not start {argv[0]!r}: {exc.strerror}\n".encode())
                return "error", None, None
            try:
                code = proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                return "timeout", None, proc.pid
            return "completed", code, proc.pid
    finally:
        if stdin_path:
            stdin.close()


class CommandRunner:
    name = "command"

    def __init__(self, settings: dict[str, Any]) -> None:
        self.settings = CommandSettings.model_validate(settings)

    def identity(self) -> RunnerIdentity:
        return RunnerIdentity(
            agent_model=None,
            effort=None,
            runner_version=__version__,
            resource_limits={"timeout_s": self.settings.timeout_s},
        )

    def run_trial(self, case: EvalCase, workspace: TrialWorkspace, trial: TrialSpec) -> TrialResult:
        cmd = case.command
        cwd = workspace.path / cmd.cwd if cmd and cmd.cwd else workspace.path
        stdin = workspace.case_dir / cmd.stdin_file if cmd and cmd.stdin_file else None
        stdout_path = workspace.artifacts_dir / "stdout.txt"
        stderr_path = workspace.artifacts_dir / "stderr.txt"
        started = datetime.now(UTC)
        env = trial_env(workspace.env, workspace.home)
        required = cmd.requires if cmd else []
        missing = [n for n in required if shutil.which(n, path=env.get("PATH")) is None]
        if missing:
            reason = f"required executable(s) missing from PATH: {', '.join(missing)}"
            stderr_path.write_text(reason + "\n", encoding="utf-8")
            return TrialResult(
                exit_state="error",
                exit_code=None,
                stdout_path=None,
                stderr_path=stderr_path,
                transcript_path=None,
                started_at=started,
                ended_at=datetime.now(UTC),
                refusal=reason,
            )
        state, code, pid = run_process(
            trial_argv(case),
            cwd,
            env,
            stdout_path,
            stderr_path,
            self.settings.timeout_s,
            stdin,
        )
        return TrialResult(
            exit_state=state,
            exit_code=code,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            transcript_path=None,
            started_at=started,
            ended_at=datetime.now(UTC),
            usage={"process_id": pid},
        )
