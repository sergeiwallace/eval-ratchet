"""Vocabulary blinding at admission (design D-15).

A trial should not be able to tell it is being measured. Admission refuses a case whose
trial-visible material contains a word from `[admission].vocabulary` that the case does not
exempt: the prompt, the command argv and stdin, the fixture's file paths and contents, the
working-directory path and the environment variable names the trial receives. The contents of a
`{repo, commit}` or `@self` clone are the system under test and are not checked.
"""

from __future__ import annotations

from pathlib import Path

from evalratchet.cases import LoadedCase
from evalratchet.config import Config
from evalratchet.runners.command import BASE_ENV
from evalratchet.seal import CLONE_DIR, TRIAL_DIR_PATTERN, scratch_base


def _hits(words: list[str], text: str, where: str) -> list[str]:
    low = text.lower()
    return [f"word {w!r} in {where}" for w in words if w.lower() in low]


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
