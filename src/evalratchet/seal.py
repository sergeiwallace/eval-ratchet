"""Sealed trial workspaces at the `score` tier (contract section 6).

A trial gets a fresh clone of one pinned commit in a new directory outside every repository. The
clone has no refs but a detached HEAD, holds no other commit, and has `seal.exclude_paths` removed
from the work tree, the index and the object store, so `git show HEAD:evals/...` cannot read a
case. A run fetches each pinned commit once into a sealed template (`SealStore`) and gives each
trial its own copy of it, checked again before the trial starts. The `block` tier's process
sandbox is not built here.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from evalratchet.config import git_toplevel
from evalratchet.errors import EnvironmentRefused, SealRefused

_FULL_SHA = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
# Trial-visible names stay neutral (vocabulary blinding): no engine name, no measuring words.
TRIAL_DIR_PATTERN = "w-xxxxxxxx"
CLONE_DIR = "repo"
HOME_DIR = "home"
PARALLEL_CHECKOUT = "checkout.workers=0"  # one worker per core: halves writing a large tree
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


def _local_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for git work on a repository the engine made: no global config either, so
    the host's hooks, templates and filters never run in or change a fixture or a trial clone."""
    return _git_env({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **(extra or {})})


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
    env = _local_env(FIXTURE_IDENTITY)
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
    exclude_paths: tuple[str, ...] = ()
    purged: tuple[str, ...] = ()


def _tree_objects(clone: Path, *paths: str) -> dict[str, str]:
    out = git(clone, "ls-tree", "-r", "-t", "HEAD", "--", *paths)
    objects = {}
    for line in out.splitlines():
        meta, _, path = line.partition("\t")
        objects[path] = meta.split()[2]
    return objects


def _drop_objects(clone: Path, purged: list[str]) -> None:
    """Rewrite the object store as one pack of every object but the purged ones.

    The fetch leaves the pinned commit's objects packed (or loose, for a small fetch). Writing
    one new pack from the kept ids and deleting the old packs and loose objects removes the
    purged objects without unpacking tens of thousands of files first.
    """
    objects = clone / ".git" / "objects"
    listing = git(clone, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    drop = set(purged)
    keep = [oid for oid in listing.split() if oid not in drop]
    old_packs = sorted((objects / "pack").glob("pack-*"))
    out = subprocess.run(
        ["git", "pack-objects", "-q", str(objects / "pack" / "pack")],
        cwd=clone,
        env=_git_env(),
        input="\n".join(keep) + "\n",
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise SealRefused(f"git pack-objects failed: {out.stderr.strip()[:300]}")
    new_pack = {f"pack-{out.stdout.strip()}.{ext}" for ext in ("pack", "idx", "rev")}
    for path in old_packs:
        if path.name not in new_pack:
            path.unlink()
    for loose_dir in objects.glob("[0-9a-f][0-9a-f]"):
        shutil.rmtree(loose_dir)


def _purge_excluded(clone: Path, exclude_paths: list[str]) -> list[str]:
    """Remove excluded paths from the work tree, index and object store; return purged ids."""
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
    _drop_objects(clone, purged)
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
    if purged:
        probe = subprocess.run(
            ["git", "cat-file", "--batch-check=%(objectname)"],
            cwd=clone,
            env=_git_env(),
            input="\n".join(purged) + "\n",
            capture_output=True,
            text=True,
        )
        readable = [line for line in probe.stdout.splitlines() if not line.endswith(" missing")]
        if probe.returncode != 0 or readable:
            first = readable[0][:12] if readable else "?"
            raise SealRefused(f"excluded object {first} is still readable")


def _unlock(path: Path) -> None:
    """Give back the owner's read, write and search bits a trial may have taken off a directory."""
    if path.is_symlink() or not path.is_dir():
        return
    try:
        path.chmod(stat.S_IRWXU)
        entries = list(path.iterdir())
    except OSError:
        return
    for entry in entries:
        _unlock(entry)


def remove_tree(path: Path) -> None:
    """Delete path, restoring directory permissions between attempts; refuse when it stays.

    A trial can chmod a directory in its copy, and an I/O error can stop a delete part way, so a
    path still on disk after three attempts raises EnvironmentRefused naming it.
    """
    for _ in range(3):
        if not path.exists() and not path.is_symlink():
            return
        shutil.rmtree(path, ignore_errors=True)
        _unlock(path)
    if path.exists() or path.is_symlink():
        raise EnvironmentRefused(f"could not delete {path}: it is still on disk")


def _new_base(scratch_root: Path | None, min_free_mb: int) -> Path:
    parent = scratch_base(scratch_root)
    check_free_space(parent, min_free_mb)
    base = neutral_dir(parent)
    if git_toplevel(base) is not None:
        remove_tree(base)
        raise SealRefused(f"trial directory {base} is inside a repository")
    return base


def check_copy(clone: SealedClone) -> None:
    """Refuse a trial copy unless it still holds only the pinned commit and no excluded path.

    Run before the trial sees the copy, and again after anything (an overlay) writes into it.
    """
    _check_excluded_absent(clone.path, clone.exclude_paths)
    check_git_dir(clone.path)
    verify_isolation(clone.path, clone.commit, list(clone.purged))


def _check_excluded_absent(clone: Path, exclude_paths: tuple[str, ...]) -> None:
    for rel in exclude_paths:
        target = clone / rel
        if target.exists() or target.is_symlink():
            raise SealRefused(f"trial copy still holds the excluded path {rel!r}")


def _inodes(root: Path) -> set[tuple[int, int]]:
    found = set()
    for dirpath, _, names in os.walk(root):
        for name in names:
            st = (Path(dirpath) / name).lstat()
            found.add((st.st_dev, st.st_ino))
    return found


def check_git_dir(clone: Path, template: Path | None = None) -> None:
    """Refuse a clone whose git directory could reach anything outside itself.

    It must be a real directory holding no symlink, no `objects/info/alternates`, no `commondir`
    or `gitdir` file and, for a copy, no file that shares an inode with its template's.
    """
    git_dir = clone / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir():
        raise SealRefused(f"{git_dir} is not a plain git directory")
    for rel in ("objects/info/alternates", "commondir", "gitdir"):
        if (git_dir / rel).exists() or (git_dir / rel).is_symlink():
            raise SealRefused(f"{git_dir} holds {rel}, which points outside the clone")
    shared = _inodes(template / ".git") if template is not None else set()
    for dirpath, dirnames, names in os.walk(git_dir):
        for name in [*dirnames, *names]:
            path = Path(dirpath) / name
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                raise SealRefused(f"{git_dir} holds a symlink: {path.relative_to(git_dir)}")
            if not stat.S_ISDIR(st.st_mode) and (st.st_dev, st.st_ino) in shared:
                raise SealRefused(
                    f"{git_dir} shares a file with its template: {path.relative_to(git_dir)}"
                )


def _copy_template(src: Path, dest: Path) -> None:
    """Give dest its own copy of a sealed template: its `.git`, then the work tree written from it.

    Only the template's git directory is copied (a few files, one pack), never a hard link or an
    alternate, so nothing the trial writes reaches the template. Git then writes the work tree
    from the copied index, which holds the pinned commit less the purged paths. Measured on a
    34,000-file checkout this takes seconds where copying the work tree file by file took minutes.
    """
    check_git_dir(src)
    dest.mkdir()
    try:
        shutil.copytree(src / ".git", dest / ".git", symlinks=False)
    except (OSError, shutil.Error) as exc:
        raise SealRefused(f"copying the sealed template failed: {exc}") from exc
    check_git_dir(dest, template=src)
    git(dest, "-c", PARALLEL_CHECKOUT, "checkout-index", "--all", "--index", "--quiet",
        env=_local_env())  # fmt: skip


@dataclass(frozen=True)
class SealTemplate:
    """One sealed checkout of source@commit, prepared once per run and copied for each trial."""

    base: Path
    path: Path
    commit: str
    exclude_paths: tuple[str, ...]
    purged: tuple[str, ...]


class SealStore:
    """A run's sealed templates, one per (source, commit, exclude_paths), and its fixture repos.

    Each template is fetched, checked out, purged and verified once; every trial then gets its own
    copy (`trial`), verified again before the trial sees it and deleted after. The templates stay
    readable by the engine until `close`, which deletes them; they live in their own neutral
    directories beside the trial directories, never inside a trial's mounts.
    """

    def __init__(self) -> None:
        self._templates: dict[tuple[str, str, tuple[str, ...]], SealTemplate] = {}
        self._fixtures: dict[Path, tuple[str, str]] = {}
        self._dirs: list[Path] = []

    @property
    def paths(self) -> tuple[Path, ...]:
        """Every directory the store holds: its templates and fixture repositories."""
        return tuple(self._dirs)

    def fixture(self, fixture: Path, scratch_root: Path | None) -> tuple[str, str]:
        """(source, commit) of a fixture tree, committed once per run."""
        key = fixture.resolve()
        if key not in self._fixtures:
            base = neutral_dir(scratch_base(scratch_root))
            self._dirs.append(base)
            src = base / "src"
            self._fixtures[key] = (str(src), fixture_commit(fixture, src))
        return self._fixtures[key]

    def template(
        self,
        source: str,
        commit: str,
        exclude_paths: list[str],
        scratch_root: Path | None,
        min_free_mb: int,
    ) -> SealTemplate:
        if not _FULL_SHA.match(commit):
            raise SealRefused(f"pinned commit {commit!r} is not a full commit id")
        key = (source, commit, tuple(exclude_paths))
        if key in self._templates:
            return self._templates[key]
        base = _new_base(scratch_root, min_free_mb)
        try:
            clone = base / CLONE_DIR
            clone.mkdir()
            git(clone, "init", "-q", env=_local_env())
            git(clone, "fetch", "-q", "--depth", "1", "--no-tags", "--no-write-fetch-head",
                source, commit)  # fmt: skip
            git(clone, "-c", PARALLEL_CHECKOUT, "-c", "advice.detachedHead=false", "checkout", "-q",
                "--detach", commit, env=_local_env())  # fmt: skip
            purged = _purge_excluded(clone, exclude_paths)
            check_git_dir(clone)
            verify_isolation(clone, commit, purged)
        except BaseException:
            remove_tree(base)
            raise
        self._dirs.append(base)
        made = SealTemplate(base, clone, commit, key[2], tuple(purged))
        self._templates[key] = made
        return made

    @contextmanager
    def trial(
        self,
        source: str,
        commit: str,
        exclude_paths: list[str],
        scratch_root: Path | None,
        min_free_mb: int,
    ) -> Iterator[SealedClone]:
        """Yield the trial's own verified copy of the template; delete it on exit."""
        tmpl = self.template(source, commit, exclude_paths, scratch_root, min_free_mb)
        base = _new_base(scratch_root, min_free_mb)
        try:
            clone = base / CLONE_DIR
            home = base / HOME_DIR
            _copy_template(tmpl.path, clone)
            home.mkdir()
            made = SealedClone(base, clone, home, commit, tmpl.exclude_paths, tmpl.purged)
            check_copy(made)
            yield made
        finally:
            remove_tree(base)

    def close(self) -> None:
        """Delete every template and fixture repository; refuse naming any that stays."""
        left = []
        while self._dirs:
            path = self._dirs.pop()
            try:
                remove_tree(path)
            except EnvironmentRefused:
                left.append(str(path))
        self._templates.clear()
        self._fixtures.clear()
        if left:
            raise EnvironmentRefused(f"could not delete the run's sealed templates: {left}")


@contextmanager
def seal_store() -> Iterator[SealStore]:
    """A run-scoped SealStore whose templates are deleted when the block exits, error or not."""
    store = SealStore()
    try:
        yield store
    finally:
        store.close()


@contextmanager
def sealed_clone(
    source: str,
    commit: str,
    exclude_paths: list[str],
    scratch_root: Path | None,
    min_free_mb: int,
) -> Iterator[SealedClone]:
    """Yield one sealed single-commit clone of source@commit; delete it on exit."""
    with (
        seal_store() as store,
        store.trial(source, commit, exclude_paths, scratch_root, min_free_mb) as clone,
    ):
        yield clone
