from __future__ import annotations

import re
from pathlib import Path

import pytest

from evalratchet.store import Store
from tests.conftest import make_repo
from tests.helpers import cli, write_case, write_config

GOOD = 'printf "ok\\n"\n'
GRADERS = """
[[graders]]
type = "exit_code"
spec = { equals = 0 }

[[graders]]
type = "regex"
spec = { target = "stdout", pattern = "^ok$" }
"""
HUMAN = ("--reviewer", "rev-1", "--reviewer-kind", "human")
NULL = {"null/solve.sh": "exit 0\n", "null/expected.toml": 'expected_failure = "regex"\n'}


def admit_case(tmp_path: Path, body: str, files: dict[str, str] | None = None, extra: str = ""):
    root = tmp_path / "p"
    cfg = write_config(root, tmp_path / "rec", extra=extra)
    base = {"fixture/solve.sh": GOOD, "reference/solve.sh": GOOD, **NULL, **(files or {})}
    case_dir = write_case(root, "c1", body + GRADERS, base, admitted=False)
    return cli("admit", str(case_dir), "--config", str(cfg), *HUMAN)


@pytest.mark.parametrize(
    ("body", "files", "where"),
    [
        ('prompt = "Run the test: bash solve.sh"\n', {}, "word 'test' in the prompt"),
        (
            'prompt = "x"\n[command]\nargv = ["bash", "solve.sh", "--judge"]\n',
            {},
            "word 'judge' in command.argv[2]",
        ),
        (
            'prompt = "x"\n[command]\nargv = ["bash", "solve.sh"]\nstdin_file = "in.txt"\n',
            {"in.txt": "Benchmark run\n"},
            "word 'benchmark' in command.stdin_file in.txt",
        ),
        (
            'prompt = "bash solve.sh"\n',
            {"fixture/rubric.md": "x\n"},
            "word 'rubric' in fixture path rubric.md",
        ),
        (
            'prompt = "bash solve.sh"\n',
            {"fixture/notes.md": "the ARENA\n"},
            "word 'arena' in fixture file notes.md",
        ),
        (
            'prompt = "x"\n[command]\nargv = ["bash", "solve.sh"]\nenv = ["SCORE_LEVEL"]\n',
            {},
            "word 'score' in environment name SCORE_LEVEL",
        ),
    ],
    ids=["prompt", "argv", "stdin", "fixture-path", "fixture-content", "env-name"],
)
def test_given_a_listed_word_in_trial_visible_material_when_admitted_then_exit_2_naming_word_and_place(
    tmp_path: Path, body: str, files: dict[str, str], where: str
) -> None:
    result = admit_case(tmp_path, body, files)
    assert result.exit_code == 2
    assert where in result.stderr


def test_given_an_exempted_word_when_admitted_then_it_is_allowed(tmp_path: Path) -> None:
    body = 'prompt = "bash solve.sh  # test run"\nvocabulary_exempt = ["test"]\n'
    result = admit_case(tmp_path, body)
    assert result.exit_code == 0, result.stderr


def test_given_a_custom_vocabulary_when_admitted_then_only_its_words_are_refused(
    tmp_path: Path,
) -> None:
    extra = '\n[admission]\nvocabulary = ["solve"]\n'
    result = admit_case(tmp_path, 'prompt = "Run the test: bash solve.sh"\n', extra=extra)
    assert result.exit_code == 2
    assert "word 'solve' in the prompt" in result.stderr
    assert "'test'" not in result.stderr


def test_given_a_scratch_root_with_a_listed_word_when_admitted_then_the_working_directory_is_named(
    tmp_path: Path,
) -> None:
    scratch = tmp_path / "scratch" / "eval-area"
    root = tmp_path / "p2"
    cfg = write_config(root, tmp_path / "rec2")
    cfg.write_text(cfg.read_text().replace("[seal]\n", f'[seal]\nscratch_root = "{scratch}"\n'))
    case_dir = write_case(
        root,
        "c1",
        'prompt = "bash solve.sh"\n' + GRADERS,
        {"fixture/solve.sh": GOOD, "reference/solve.sh": GOOD, **NULL},
        admitted=False,
    )
    refused = cli("admit", str(case_dir), "--config", str(cfg), *HUMAN)
    assert refused.exit_code == 2
    assert "word 'eval' in the working directory" in refused.stderr


def test_given_a_self_workspace_when_admitted_then_clone_contents_are_not_checked(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "harness"
    cfg = write_config(repo, tmp_path / "rec")
    write_case(
        repo,
        "c1",
        'prompt = "x"\n[command]\nargv = ["bash", "solve.sh"]\n' + GRADERS,
        {"reference/solve.sh": GOOD, **NULL},
        admitted=False,
        workspace='workspace = { repo = "@self", commit = "@candidate" }',
    )
    (repo / "solve.sh").write_text("# the evaluation harness itself\nexit 0\n")
    make_repo(repo, {})
    case_dir = repo / "evals" / "s" / "c1"
    result = cli("admit", str(case_dir), "--config", str(cfg), *HUMAN)
    assert result.exit_code == 0, result.stderr


def test_given_a_trial_when_it_runs_then_its_directory_and_history_carry_neutral_names(
    tmp_path: Path,
) -> None:
    root = tmp_path / "p"
    out = tmp_path / "out"
    out.mkdir()
    cfg = write_config(root, tmp_path / "rec")
    body = """
prompt = "x"

[command]
argv = ["bash", "-c", "pwd; echo ---; git log --format=%an%ae%s; echo ---; git branch --show-current"]

[[graders]]
type = "exit_code"
spec = { equals = 0 }
"""
    write_case(root, "c1", body)
    result = cli("run", "--suite", "s", "--config", str(cfg))
    assert result.exit_code == 0, result.stderr
    art = tmp_path / "rec" / "runs" / result.stdout.strip() / "artifacts" / "c1" / "1"
    pwd_text, log, branch = (art / "stdout.txt").read_text().split("---\n")
    pwd = Path(pwd_text.strip())
    assert re.fullmatch(r"w-[0-9a-f]{8}", pwd.parent.name)
    words = ("eval", "test", "judge", "score", "candidate", "benchmark")
    log = log.lower()
    assert log.strip() and not any(w in log for w in words)
    assert branch.strip() == ""
    assert Store(tmp_path / "rec").read_records(result.stdout.strip())[0].outcome == "pass"
