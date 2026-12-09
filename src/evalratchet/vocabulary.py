"""Vocabulary blinding at admission (design D-15).

A trial should not be able to tell it is being measured. Admission refuses a case whose
trial-visible material contains a word from `[admission].vocabulary` that the case does not
exempt: the prompt, the command argv and stdin, the fixture's file paths and contents, the
working-directory path and the environment variable names the trial receives. The contents of a
`{repo, commit}` or `@self` clone are the system under test and are not checked.

Matching is by token, not substring: `latest` does not contain the word `test`. Text splits into
tokens at every character that is not an ASCII letter or digit (spaces, punctuation, `_`, `-`,
`/`, `.`), at a lower-to-upper case change (`TestRunner`), before the last capital of a capital
run followed by a lower-case letter (`HTTPTest`), and between letters and digits. A token matches
a word when it is the word or one of its simple inflections (`INFLECTIONS`, with a final `e`
dropped before a vowel ending: `scoring`); a word of several tokens (`red-team`) matches those
tokens in a row.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from evalratchet.cases import LoadedCase
from evalratchet.config import Config
from evalratchet.runners.command import BASE_ENV
from evalratchet.seal import CLONE_DIR, TRIAL_DIR_PATTERN, scratch_base

_TOKEN = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
INFLECTIONS = ("", "s", "es", "d", "ed", "ing", "r", "er", "rs", "ers")


def tokens(text: str) -> list[str]:
    """The lower-cased tokens of text, split at separators, case changes and digits."""
    return [t.lower() for t in _TOKEN.findall(text)]


@cache
def _forms(token: str) -> frozenset[str]:
    stems = {token, token[:-1]} if token.endswith("e") else {token}
    return frozenset(
        stem + end
        for stem in stems
        for end in INFLECTIONS
        if stem == token or end[:1] in ("e", "i")
    )


def _carries(want: list[str], have: list[str]) -> bool:
    n = len(want)
    if not n:
        return False
    last = _forms(want[-1])
    return any(
        have[i : i + n - 1] == want[:-1] and have[i + n - 1] in last
        for i in range(len(have) - n + 1)
    )


def _hits(words: list[str], text: str, where: str) -> list[str]:
    have = tokens(text)
    return [f"word {w!r} in {where}" for w in words if _carries(tokens(w), have)]


def vocabulary_hits(cfg: Config, case: LoadedCase) -> list[str]:
    exempt = {w.lower() for w in case.record.vocabulary_exempt}
    words = [w for w in cfg.admission.vocabulary if w.lower() not in exempt]
    if not words:
        return []
    rec = case.record
    hits = _hits(words, rec.prompt, "the prompt")
    cmd = rec.command
    if cmd is not None:
        for i, arg in enumerate(cmd.argv):
            hits += _hits(words, arg, f"command.argv[{i}]")
        if cmd.stdin_file:
            stdin = (case.case_dir / cmd.stdin_file).read_bytes().decode("utf-8", "replace")
            hits += _hits(words, stdin, f"command.stdin_file {cmd.stdin_file}")
    if rec.workspace.fixture is not None:
        fixture = case.case_dir / rec.workspace.fixture
        for path in sorted(p for p in fixture.rglob("*")):
            rel = path.relative_to(fixture).as_posix()
            hits += _hits(words, rel, f"fixture path {rel}")
            if path.is_file():
                text = path.read_bytes().decode("utf-8", "replace")
                hits += _hits(words, text, f"fixture file {rel}")
    cwd = Path(str(scratch_base(cfg.scratch_path)), TRIAL_DIR_PATTERN, CLONE_DIR)
    if cmd is not None and cmd.cwd:
        cwd = cwd / cmd.cwd
    hits += _hits(words, str(cwd), f"the working directory {cwd}")
    names = [*BASE_ENV, "HOME", *(cmd.env if cmd else [])]
    for name in names:
        hits += _hits(words, name, f"environment name {name}")
    return hits
