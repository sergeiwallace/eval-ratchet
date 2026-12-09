"""A command trial runs an interpreter installed outside the system directories.

The interpreter fixture is built once per session from the test runner's own Python: its binary,
shared library and standard library are copied into a fresh prefix under the session's tmp dir,
so the tests need no network and no interpreter but the one running them.
"""

from __future__ import annotations

import json
import shutil
import sys
import sysconfig
from pathlib import Path

import pytest

from evalratchet.store import Store
from tests.agents import needs_bwrap
from tests.helpers import cli, write_case, write_config

VERSION = f"python{sys.version_info.major}.{sys.version_info.minor}"
SKIP = ("site-packages", "dist-packages", "__pycache__", "test", "idlelib", "tkinter", "turtledemo")


@pytest.fixture(scope="session")
def prefix(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A python-build-standalone style installation: bin/python3.N beside lib/python3.N."""
    root = tmp_path_factory.mktemp("interp") / "install"
    base = Path(sys.base_prefix)
    (root / "bin").mkdir(parents=True)
    shutil.copy2(base / "bin" / VERSION, root / "bin" / VERSION)
    (root / "lib").mkdir()
    for lib in (base / "lib").glob("libpython3*.so*"):
        shutil.copy2(lib, root / "lib" / lib.name)
    shutil.copytree(
        Path(sysconfig.get_path("stdlib")),
        root / "lib" / VERSION,
        ignore=shutil.ignore_patterns(*SKIP),
        dirs_exist_ok=True,
    )
    (root / "bin" / "python3").symlink_to(VERSION)
    return root


def run_python(tmp_path: Path, path_dir: Path, code: str, records: Path | None = None):
    root = tmp_path / "p"
    records = records or tmp_path / "rec"
    cfg = write_config(root, records)
    body = (
        f'prompt = "x"\n[command]\nargv = {json.dumps(["python3", "-c", code])}\n'
        '[[graders]]\ntype = "exit_code"\nspec = { equals = 0 }\n'
    )
    write_case(root, "c1", body)
    result = cli(
        "run", "--suite", "s", "--config", str(cfg), env={"PATH": f"{path_dir}:/usr/bin:/bin"}
    )
    records_list = (
        Store(records).read_records(result.stdout.strip()) if result.exit_code == 0 else []
    )
    return result, records_list


@needs_bwrap
def test_given_an_interpreter_from_a_non_system_prefix_when_a_command_trial_runs_then_it_finds_its_stdlib(
    tmp_path: Path, prefix: Path
) -> None:
    code = f"import json, sys; sys.exit(sys.prefix != {str(prefix)!r})"
    result, records = run_python(tmp_path, prefix / "bin", code)
    assert result.exit_code == 0, result.stdout + result.stderr
    assert [r.outcome for r in records] == ["pass"]


@needs_bwrap
def test_given_a_launcher_in_a_home_level_bin_when_a_command_trial_runs_then_its_parent_stays_unmounted(
    tmp_path: Path, prefix: Path
) -> None:
    local = tmp_path / "h" / ".local"
    (local / "bin").mkdir(parents=True)
    (local / "bin" / "python3").symlink_to(prefix / "bin" / VERSION)
    records = local / "state" / "rec"
    code = f"import os, sys; sys.exit(os.path.exists({str(local / 'state')!r}))"
    result, records_list = run_python(tmp_path, local / "bin", code, records=records)
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "could reach protected paths" not in result.stdout + result.stderr
    assert [r.outcome for r in records_list] == ["pass"]


@needs_bwrap
@pytest.mark.parametrize("copies", [False, True], ids=["symlinked", "copied"])
def test_given_a_venv_interpreter_when_a_command_trial_runs_then_it_runs_inside_its_venv(
    tmp_path: Path, prefix: Path, copies: bool
) -> None:
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {prefix / 'bin'}\ninclude-system-site-packages = false\n", encoding="utf-8"
    )
    if copies:
        shutil.copy2(prefix / "bin" / VERSION, venv / "bin" / "python3")
    else:
        (venv / "bin" / "python3").symlink_to(prefix / "bin" / VERSION)
    code = (
        f"import json, sys; sys.exit(sys.prefix != {str(venv)!r} "
        f"or sys.base_prefix != {str(prefix)!r})"
    )
    result, records = run_python(tmp_path, venv / "bin", code)
    assert result.exit_code == 0, result.stdout + result.stderr
    assert [r.outcome for r in records] == ["pass"]
