"""Process isolation for agent trials at the `score` tier, built on bubblewrap.

Two layers, both bwrap:

- The trial sandbox wraps the agent process. Its root is empty apart from the read-only system
  directories (`/usr`, `/etc` and the merged-`/usr` links), a private `/proc`, `/dev` and `/tmp`,
  and the mounts the runner lists: the case's clone and the trial `HOME` read-write, the agent
  executable and any declared read-only paths, and declared credentials read-only. Fleet
  repositories, the record store, the sealed store and every other transcript are never mounted,
  and only the environment the runner passes reaches the process.
- The shell guard wraps every shell command the agent starts. Claude Code runs each Bash tool
  call, hook and stdio MCP server through `CLAUDE_CODE_SHELL_PREFIX`; the guard re-enters bwrap
  with no network, a private PID namespace and `/proc`, tmpfs or `/dev/null` over every hidden
  path, the agent's own config directory read-only, and the hidden environment names removed
  before bwrap starts, so neither `/proc/*/environ` nor a credential file nor a network-served
  credential (an instance metadata endpoint) is readable from the agent's shell.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from evalratchet.errors import EnvironmentRefused

SYSTEM_RO = ("/usr", "/etc")
MERGED_USR = ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
RESOLVER = Path("/etc/resolv.conf")
GUARD_NAME = "s"  # trial-visible names stay neutral (vocabulary blinding)
_probed: dict[str, str] = {}


@dataclass(frozen=True)
class Mount:
    source: Path
    target: Path
    writable: bool = False


@dataclass(frozen=True)
class Jail:
    mounts: tuple[Mount, ...]
    cwd: Path
    hidden: tuple[Path, ...] = ()  # targets the agent's shell must not read
    hidden_env: tuple[str, ...] = ()  # names the agent's shell must not see
    protected: tuple[Path, ...] = ()  # targets the agent's shell may read but never change


def bwrap() -> str:
    """The bwrap binary, after one probe that it can build a namespace on this host."""
    path = shutil.which("bwrap")
    if path is None:
        raise EnvironmentRefused("bubblewrap (bwrap) is required to isolate an agent trial")
    path = os.path.realpath(path)
    if path not in _probed:
        # Both layers: the trial sandbox, and the shell guard's sandbox nested inside it.
        visible = [] if any(Path(path).is_relative_to(d) for d in SYSTEM_RO) else [
            "--ro-bind", path, path
        ]  # fmt: skip
        inner = [path, "--dev-bind", "/", "/", "--unshare-net", "--unshare-pid"]
        inner += ["--proc", "/proc", "--", "/bin/sh", "-c", "exit 0"]
        probe = subprocess.run(
            [path, "--unshare-all", *system_args(), *visible, "--", *inner],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if probe.returncode != 0:
            raise EnvironmentRefused(
                "bubblewrap cannot create the trial sandbox and its nested shell sandbox here: "
                f"{probe.stderr.strip()[:200]}"
            )
        _probed[path] = path
    return path


def system_args() -> list[str]:
    args: list[str] = []
    for d in SYSTEM_RO:
        if Path(d).is_dir():
            args += ["--ro-bind", d, d]
    for d in MERGED_USR:
        p = Path(d)
        if p.is_symlink():
            args += ["--symlink", os.readlink(p), d]
        elif p.is_dir():
            args += ["--ro-bind", d, d]
    resolver = RESOLVER.resolve()
    if resolver.exists() and not any(resolver.is_relative_to(d) for d in SYSTEM_RO):
        args += ["--ro-bind", str(resolver.parent), str(resolver.parent)]
    return [*args, "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]


def write_guard(path: Path, bwrap_path: str, jail: Jail) -> Path:
    """Write the shell guard script the agent's shell commands run through."""
    sources = {m.target: m.source for m in jail.mounts}
    inner = [bwrap_path, "--dev-bind", "/", "/", "--unshare-net", "--unshare-pid"]
    inner += ["--die-with-parent", "--proc", "/proc"]
    for target in jail.hidden:
        source = sources.get(target, target)
        if source.is_dir():
            inner += ["--tmpfs", str(target)]
        else:
            inner += ["--ro-bind", "/dev/null", str(target)]
    for target in jail.protected:
        inner += ["--ro-bind", str(target), str(target)]
    unset = [part for name in jail.hidden_env for part in ("-u", name)]
    command = ["/usr/bin/env", *unset, *inner, "--", "bash", "-c"]
    body = " ".join(shlex.quote(p) for p in command) + ' "$1"\n'
    path.write_text("#!/bin/sh\nexec " + body, encoding="utf-8")
    path.chmod(0o555)
    return path


def wrap(bwrap_path: str, jail: Jail, guard: Path, argv: list[str]) -> list[str]:
    """The argv that runs argv inside the trial sandbox."""
    args = [bwrap_path, "--unshare-all", "--share-net", "--die-with-parent", "--new-session"]
    args += system_args()
    for m in jail.mounts:
        flag = "--bind" if m.writable else "--ro-bind"
        args += [flag, str(m.source), str(m.target)]
    args += ["--ro-bind", str(guard), str(guard)]
    if not any(Path(bwrap_path).is_relative_to(d) for d in SYSTEM_RO):
        args += ["--ro-bind", bwrap_path, bwrap_path]
    args += ["--chdir", str(jail.cwd)]
    return [*args, "--", *argv]
