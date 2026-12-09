"""A command trial runs an interpreter installed outside the system directories.

The interpreter fixture is built once per session from the test runner's own Python: its binary,
shared library and standard library are copied into a fresh prefix under the session's tmp dir,
so the tests need no network and no interpreter but the one running them.
"""

from __future__ import annotations

import json
import os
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


def run_argv(
    tmp_path: Path,
    path_dir: Path,
    argv: list[str],
    records: Path | None = None,
    env: dict[str, str] | None = None,
):
    root = tmp_path / "p"
    records = records or tmp_path / "rec"
    cfg = write_config(root, records)
    body = (
        f'prompt = "x"\n[command]\nargv = {json.dumps(argv)}\n'
        '[[graders]]\ntype = "exit_code"\nspec = { equals = 0 }\n'
    )
    write_case(root, "c1", body)
    env = {"PATH": f"{path_dir}:/usr/bin:/bin", **(env or {})}
    result = cli("run", "--suite", "s", "--config", str(cfg), env=env)
    records_list = (
        Store(records).read_records(result.stdout.strip()) if result.exit_code == 0 else []
    )
    return result, records_list


def run_python(tmp_path: Path, path_dir: Path, code: str, **kwargs):
    return run_argv(tmp_path, path_dir, ["python3", "-c", code], **kwargs)


def hidden(*paths: Path) -> str:
    """Trial code that exits non-zero when any of paths is visible inside the sandbox."""
    names = [str(p) for p in paths]
    return f"import os, sys; sys.exit(any(os.path.exists(p) for p in {names!r}))"


def assert_passed(result, records) -> None:
    assert result.exit_code == 0, result.stdout + result.stderr
    assert [r.outcome for r in records] == ["pass"]


def launcher_dir(root: Path, prefix: Path, landmark: bool) -> Path:
    """root/bin/python3 links to the real interpreter; root holds a secret beside it, and with
    landmark a regular lib/python3.N/os.py, so root itself looks like an interpreter prefix."""
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "python3").symlink_to(prefix / "bin" / VERSION)
    (root / "secret").write_text("s", encoding="utf-8")
    if landmark:
        (root / "lib" / VERSION).mkdir(parents=True)
        (root / "lib" / VERSION / "os.py").write_text("", encoding="utf-8")
    return root


def stray_landmark(root: Path, kind: str, elsewhere: Path) -> None:
    stdlib = root / "lib" / VERSION
    cfg = root / "pyvenv.cfg"
    if kind == "os_py_directory":
        (stdlib / "os.py").mkdir(parents=True)
    elif kind == "os_py_dangling_symlink":
        stdlib.mkdir(parents=True)
        (stdlib / "os.py").symlink_to(root / "missing.py")
    elif kind == "os_py_symlink":
        stdlib.mkdir(parents=True)
        (stdlib / "os.py").symlink_to(elsewhere / "lib" / VERSION / "os.py")
    elif kind == "pyvenv_cfg_symlink":
        real = root.parent / "real.cfg"
        real.write_text(f"home = {elsewhere / 'bin'}\n", encoding="utf-8")
        cfg.symlink_to(real)
    elif kind == "pyvenv_cfg_without_home":
        cfg.write_text("include-system-site-packages = false\n", encoding="utf-8")
    elif kind == "pyvenv_cfg_relative_home":
        cfg.write_text("home = bin\n", encoding="utf-8")
    elif kind == "pyvenv_cfg_two_homes":
        cfg.write_text(f"home = {elsewhere / 'bin'}\nhome = {elsewhere / 'bin'}\n", "utf-8")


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
        for name in ("python3", VERSION):
            shutil.copy2(prefix / "bin" / VERSION, venv / "bin" / name)
    else:
        (venv / "bin" / "python3").symlink_to(prefix / "bin" / VERSION)
    code = (
        f"import json, sys; sys.exit(sys.prefix != {str(venv)!r} "
        f"or sys.base_prefix != {str(prefix)!r})"
    )
    result, records = run_python(tmp_path, venv / "bin", code)
    assert result.exit_code == 0, result.stdout + result.stderr
    assert [r.outcome for r in records] == ["pass"]


STRAY = [
    "os_py_directory",
    "os_py_dangling_symlink",
    "os_py_symlink",
    "pyvenv_cfg_symlink",
    "pyvenv_cfg_without_home",
    "pyvenv_cfg_relative_home",
    "pyvenv_cfg_two_homes",
]


@needs_bwrap
@pytest.mark.parametrize("kind", STRAY)
def test_given_a_bin_whose_parent_holds_only_a_stray_landmark_when_a_command_trial_runs_then_the_parent_stays_unmounted(
    tmp_path: Path, prefix: Path, kind: str
) -> None:
    root = launcher_dir(tmp_path / "x", prefix, landmark=False)
    stray_landmark(root, kind, prefix)
    assert_passed(*run_python(tmp_path, root / "bin", hidden(root / "secret")))


@needs_bwrap
@pytest.mark.parametrize("depth", ["home", "ancestor_of_home"])
def test_given_a_prefix_that_holds_the_users_home_when_a_command_trial_runs_then_it_is_not_mounted_whole(
    tmp_path: Path, prefix: Path, depth: str
) -> None:
    root = launcher_dir(tmp_path / "x", prefix, landmark=True)
    home = root if depth == "home" else root / "user"
    home.mkdir(exist_ok=True)
    result = run_python(tmp_path, root / "bin", hidden(root / "secret"), env={"HOME": str(home)})
    assert_passed(*result)


@needs_bwrap
def test_given_a_prefix_that_holds_the_record_store_when_a_command_trial_runs_then_it_is_not_mounted_whole(
    tmp_path: Path, prefix: Path
) -> None:
    root = launcher_dir(tmp_path / "x", prefix, landmark=True)
    result = run_python(tmp_path, root / "bin", hidden(root / "secret"), records=root / "rec")
    assert "could reach protected paths" not in result[0].stdout + result[0].stderr
    assert_passed(*result)


@needs_bwrap
def test_given_a_venv_whose_home_is_not_its_interpreters_base_when_a_command_trial_runs_then_that_home_is_not_mounted(
    tmp_path: Path, prefix: Path
) -> None:
    other = tmp_path / "other"  # a complete installation the venv's interpreter does not come from
    shutil.copytree(prefix, other, symlinks=True, copy_function=os.link)
    (other / "secret").write_text("other-installation-secret", encoding="utf-8")
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(f"home = {other / 'bin'}\n", encoding="utf-8")
    (venv / "bin" / "python3").symlink_to(prefix / "bin" / VERSION)
    code = f"print(open({str(other / 'secret')!r}).read())"
    run_python(tmp_path, venv / "bin", code)
    (run,) = (tmp_path / "rec" / "runs").iterdir()
    stdout = (run / "artifacts" / "c1" / "1" / "stdout.txt").read_text(encoding="utf-8")
    assert "other-installation-secret" not in stdout


@needs_bwrap
def test_given_a_venv_whose_pyvenv_cfg_is_not_utf8_when_a_command_trial_runs_then_it_runs_without_a_base(
    tmp_path: Path, prefix: Path
) -> None:
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_bytes(b"home = \xff\xfe\n")
    (venv / "bin" / "python3").symlink_to(prefix / "bin" / VERSION)
    assert_passed(*run_python(tmp_path, venv / "bin", "import json"))


@needs_bwrap
def test_given_a_non_interpreter_executable_in_an_interpreter_prefix_when_a_command_trial_runs_then_only_its_bin_is_mounted(
    tmp_path: Path, prefix: Path
) -> None:
    root = launcher_dir(tmp_path / "x", prefix, landmark=True)
    tool = root / "bin" / "tool"
    tool.write_text(f"#!/bin/sh\ntest ! -e {root / 'secret'}\n", encoding="utf-8")
    tool.chmod(0o755)
    assert_passed(*run_argv(tmp_path, root / "bin", ["tool"]))
