#!/usr/bin/env python3
"""Refuse tracked files that leak private material.

Checks every file `git ls-files` lists for private-key headers, cloud access-key ids, absolute
home-directory paths, and any extra names listed one per line in an optional, gitignored
`.hygiene-denylist` at the repository root. Prints `path:line: reason` for each hit and exits 1
when there is any.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key header", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("cloud access key id", re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{16}\b")),
    ("absolute home path", re.compile(r"(?:/home|/Users)/[A-Za-z_][A-Za-z0-9._-]*/")),
]
DENYLIST_FILE = ".hygiene-denylist"


def repo_root(start: Path) -> Path:
    out = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(out.stdout.strip())


def tracked_files(root: Path) -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
    )
    return [root / p for p in out.stdout.decode().split("\0") if p]


def load_denylist(root: Path) -> list[str]:
    path = root / DENYLIST_FILE
    if not path.is_file():
        return []
    names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            names.append(line)
    return names


def scan(root: Path) -> list[str]:
    denied = [(name, re.compile(re.escape(name), re.IGNORECASE)) for name in load_denylist(root)]
    hits: list[str] = []
    for path in tracked_files(root):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(root)
        for lineno, line in enumerate(text.splitlines(), start=1):
            for reason, pattern in PATTERNS:
                if pattern.search(line):
                    hits.append(f"{rel}:{lineno}: {reason}")
            for _name, pattern in denied:
                if pattern.search(line):
                    hits.append(f"{rel}:{lineno}: denylisted name")
    return hits


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = repo_root(Path(args[0]) if args else Path.cwd())
    hits = scan(root)
    for hit in hits:
        print(hit)
    if hits:
        print(f"hygiene: {len(hits)} finding(s)", file=sys.stderr)
        return 1
    print("hygiene: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
