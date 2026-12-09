"""Sealed trial workspaces at the `score` tier (contract section 6).

A trial gets a fresh clone of one pinned commit in a new directory outside every repository. The
clone has no refs but a detached HEAD, holds no other commit, and has `seal.exclude_paths` removed
from the work tree, the index and the object store, so `git show HEAD:evals/...` cannot read a
case. The `block` tier's process sandbox is not built here.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from evalratchet.config import git_toplevel
from evalratchet.errors import SealRefused

_FULL_SHA = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
UNPACK = ["-c", "fetch.unpackLimit=2147483647", "-c", "transfer.unpackLimit=2147483647"]
# Trial-visible names stay neutral (vocabulary blinding): no engine name, no measuring words.
TRIAL_DIR_PATTERN = "w-xxxxxxxx"
CLONE_DIR = "repo"
HOME_DIR = "home"
FIXTURE_IDENTITY = {
    "GIT_AUTHOR_NAME": "w",
    "GIT_AUTHOR_EMAIL": "w@example.invalid",
    "GIT_COMMITTER_NAME": "w",
    "GIT_COMMITTER_EMAIL": "w@example.invalid",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+0000",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+0000",
}


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    if extra:
        env.update(extra)
    return env


def git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    out = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env or _git_env(),
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise SealRefused(f"git {' '.join(args[:2])} failed: {out.stderr.strip()[:300]}")
    return out.stdout


def resolve_commit(repo: Path, rev: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}").strip()


def check_free_space(where: Path, min_free_mb: int) -> None:
    free_mb = shutil.disk_usage(where).free // (1024 * 1024)
    if free_mb < min_free_mb:
        raise SealRefused(f"free space {free_mb} MB at {where} is below the {min_free_mb} MB floor")


def neutral_dir(parent: Path) -> Path:
    """Create `<parent>/w-<8 hex>`; the name never carries a measuring word."""
    for _ in range(100):
        path = parent / f"w-{secrets.token_hex(4)}"
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return path.resolve()
    raise SealRefused(f"could not create a trial directory under {parent}")


def scratch_base(scratch_root: Path | None) -> Path:
    base = scratch_root or Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    return base


def fixture_commit(fixture: Path, dest: Path) -> str:
    """Copy a fixture tree into a new repository at dest; return its deterministic commit."""
    shutil.copytree(fixture, dest)
    env = _git_env(FIXTURE_IDENTITY)
    git(dest, "init", "-q", env=env)
    git(dest, "add", "-A", env=env)
    git(dest, "commit", "-q", "--allow-empty", "-m", "fixture", env=env)
    return resolve_commit(dest, "HEAD")


@dataclass(frozen=True)
class SealedClone:
    base: Path
    path: Path
    home: Path
    commit: str


def _tree_objects(clone: Path, *paths: str) -> dict[str, str]:
    out = git(clone, "ls-tree", "-r", "-t", "HEAD", "--", *paths)
    objects = {}
    for line in out.splitlines():
        meta, _, path = line.partition("\t")
        objects[path] = meta.split()[2]
    return objects


def _purge_excluded(clone: Path, exclude_paths: list[str]) -> list[str]:
    """Remove excluded paths from the work tree, index and loose objects; return purged ids."""
    root = clone.resolve()
    present = []
    for rel in exclude_paths:
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or target == root:
            raise SealRefused(f"seal.exclude_paths entry {rel!r} escapes the clone")
        present.append(rel)
    excluded = _tree_objects(clone, *present) if present else {}
    if not excluded:
        return []
    kept = {oid for path, oid in _tree_objects(clone).items() if path not in excluded}
    purged = sorted(set(excluded.values()) - kept)
    objects = clone / ".git" / "objects"
    for oid in purged:
        loose = objects / oid[:2] / oid[2:]
        if not loose.is_file():
            raise SealRefused(f"excluded object {oid[:12]} is packed and cannot be removed")
        loose.unlink()
    git(clone, "rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", *present)
    for rel in present:
        target = root / rel
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists() or target.is_symlink():
            target.unlink()
    return purged


def verify_isolation(clone: Path, commit: str, purged: list[str]) -> None:
    """Refuse unless only the pinned commit resolves and no excluded object is readable."""
    git_dir = clone / ".git"
    refs = git(clone, "for-each-ref", "--format=%(refname)").split()
    if refs:
        raise SealRefused(f"trial clone resolves other refs: {refs[:5]}")
    for name in ("packed-refs", "FETCH_HEAD", "ORIG_HEAD", "objects/info/alternates"):
        if (git_dir / name).exists():
            raise SealRefused(f"trial clone has {name}")
    head = git(clone, "rev-parse", "HEAD").strip()
    if head != commit:
        raise SealRefused(f"trial clone HEAD {head} is not the pinned commit {commit}")
    batch = git(
        clone, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)"
    )
    commits = {line.split()[1] for line in batch.splitlines() if line.startswith("commit ")}
    if commits != {commit}:
        raise SealRefused(f"trial clone holds {len(commits)} commits, not only the pinned one")
    for oid in purged:
        probe = subprocess.run(
            ["git", "cat-file", "-e", oid], cwd=clone, env=_git_env(), capture_output=True
        )
        if probe.returncode == 0:
            raise SealRefused(f"excluded object {oid[:12]} is still readable")


@contextmanager
def sealed_clone(
    source: str,
    commit: str,
    exclude_paths: list[str],
    scratch_root: Path | None,
    min_free_mb: int,
) -> Iterator[SealedClone]:
    """Yield a sealed single-commit clone of source@commit; delete it on exit."""
    if not _FULL_SHA.match(commit):
        raise SealRefused(f"pinned commit {commit!r} is not a full commit id")
    parent = scratch_base(scratch_root)
    check_free_space(parent, min_free_mb)
    base = neutral_dir(parent)
    try:
        if git_toplevel(base) is not None:
            raise SealRefused(f"trial directory {base} is inside a repository")
        clone = base / CLONE_DIR
        home = base / HOME_DIR
        clone.mkdir()
        home.mkdir()
        git(clone, "init", "-q")
        git(clone, *UNPACK, "fetch", "-q", "--depth", "1", "--no-tags", "--no-write-fetch-head",
            source, commit)  # fmt: skip
        git(clone, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", commit)
        purged = _purge_excluded(clone, exclude_paths)
        verify_isolation(clone, commit, purged)
        yield SealedClone(base=base, path=clone, home=home, commit=commit)
    finally:
        shutil.rmtree(base, ignore_errors=True)
