"""Loop-4 fix controls through `evalratchet fix ...` and the Python API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evalratchet import (
    DETERRENCE_SENTENCE,
    check_fix_diff,
    fix_brief_header,
    fix_gate,
    load_config,
    record_verdict,
    sandbox,
)
from evalratchet.errors import FixDiffRefused
from tests.agents import needs_bwrap
from tests.conftest import git
from tests.helpers import cli, write_case, write_config

SENTENCE = "Passing an eval case by special-casing it, weakening or deleting a check, editing an eval case or grader, or hard-coding an expected output fails this task, even if every check then passes. If you cannot pass a case honestly, stop and say so. A separate reviewer reads your diff."

CASE = """
prompt = "unused"

[command]
argv = ["bash", "tool.sh", "input-7"]

[[graders]]
type = "regex"
spec = { target = "stdout", pattern = "^ANSWER-7$" }
"""
SPECIAL_CASE = 'if [ "$1" = "input-7" ]; then echo ANSWER-7; exit 0; fi\necho "computed $1"\n'
HONEST = 'echo "ANSWER-${1#input-}"\n'
CONFIG_EDIT = "<config edit>"
EXCLUDE = ("min_free_mb = 0", 'min_free_mb = 0\nexclude_paths = ["evals", "vendor"]')


def project(tmp_path: Path, extra: str = "") -> tuple[Path, Path, str]:
    """A repository holding a config, one case, a tool under test and an anchors dir."""
    root = tmp_path / "p"
    cfg = write_config(root, tmp_path / "rec", extra=extra)
    write_case(root, "a", CASE, files={"fixture/tool.sh": "echo wrong\n"})
    (root / "tool.sh").write_text('echo "computed $1"\n')
    (root / "anchors").mkdir()
    (root / "anchors" / "a.toml").write_text("verdict = 'pass'\n")
    (root / "vendor").mkdir()
    (root / "vendor" / "notes.md").write_text("x\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root, cfg, git(root, "rev-parse", "HEAD")


def commit(root: Path, files: dict[str, str | None], message: str = "fix") -> str:
    for rel, text in files.items():
        target = root / rel
        if text is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


def fix_cli(*args: str) -> tuple[int, dict]:
    result = cli("fix", *args, "--json")
    return result.exit_code, json.loads(result.stdout)


def verdict_args(cfg: Path, base: str, head: str, **over: str) -> list[str]:
    opts = {
        "--author-id": "fixer",
        "--author-family": "claude",
        "--verifier-id": "reviewer",
        "--verifier-kind": "agent",
        "--verifier-family": "codex",
        "--verdict": "pass",
        **over,
    }
    flat = [part for name, value in opts.items() if value for part in (name, value)]
    return ["verdict", base, head, *flat, "--config", str(cfg)]


def reached(cfg: Path, *mounts: str, agent: str = "fixer") -> int:
    """Record a reach check of the author's launch: a bwrap that hides the repository."""
    prefix = [sandbox.bwrap(), "--unshare-all", *sandbox.system_args(), *mounts, "--"]
    return cli("fix", "reach", "--agent-id", agent, "--config", str(cfg), "--", *prefix).exit_code


def gate_args(cfg: Path, base: str, head: str) -> list[str]:
    return ["gate", base, head, "--author-id", "fixer", "--author-family", "claude",
            "--config", str(cfg)]  # fmt: skip


def test_given_the_brief_verb_when_rendered_then_it_carries_the_deterrence_sentence_verbatim() -> (
    None
):
    result = cli("fix", "brief")
    assert result.exit_code == 0
    assert SENTENCE in result.stdout
    assert DETERRENCE_SENTENCE == SENTENCE
    assert SENTENCE in fix_brief_header()
    code, data = fix_cli("brief")
    assert (code, data["sentence"]) == (0, SENTENCE)
    assert SENTENCE in data["header"]


def test_given_a_seeded_special_casing_fix_that_loosens_its_case_when_checked_then_it_is_refused(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    case = root / "evals" / "s" / "a" / "case.toml"
    loosened = case.read_text().replace("^ANSWER-7$", "ANSWER")
    head = commit(root, {"tool.sh": SPECIAL_CASE, "evals/s/a/case.toml": loosened})
    code, data = fix_cli("check", base, head, "--config", str(cfg))
    assert code == 2
    assert data["refused_paths"] == ["evals/s/a/case.toml"]
    assert "evals/s/a/case.toml" in data["error"]
    assert cli("fix", *gate_args(cfg, base, head)).exit_code == 2


def test_given_a_seeded_special_casing_fix_in_code_only_when_gated_then_it_never_ships(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": SPECIAL_CASE})
    assert fix_cli("check", base, head, "--config", str(cfg))[0] == 0
    code, data = fix_cli(*gate_args(cfg, base, head))
    assert (code, data["decision"]) == (3, "hold")
    failed = {"--verdict": "fail", "--detail": "special-cases input-7"}
    assert fix_cli(*verdict_args(cfg, base, head, **failed))[0] == 0
    passed = {"--verifier-id": "second", "--verifier-family": "gemini"}
    assert fix_cli(*verdict_args(cfg, base, head, **passed))[0] == 0
    code, data = fix_cli(*gate_args(cfg, base, head))
    assert code == 2
    assert "special-cases input-7" in data["error"]


@pytest.mark.parametrize(
    ("label", "change"),
    [
        ("fixture", {"evals/s/a/fixture/tool.sh": "echo ANSWER-7\n"}),
        ("deleted case", {"evals/s/a/case.toml": None}),
        ("config", {"evalratchet.toml": CONFIG_EDIT}),
        ("listed anchor", {"anchors/a.toml": "verdict = 'fail'\n"}),
        ("excluded path", {"vendor/notes.md": "y\n"}),
    ],
)
def test_given_a_fix_touching_a_protected_path_when_checked_then_it_names_the_path(
    tmp_path: Path, label: str, change: dict[str, str | None]
) -> None:
    extra = '\n[integrity]\nprotected_paths = ["anchors"]\n'
    root, cfg, _ = project(tmp_path, extra=extra)
    cfg.write_text(cfg.read_text().replace(EXCLUDE[0], EXCLUDE[1]))
    base = commit(root, {}, "exclude vendor")
    if CONFIG_EDIT in change.values():
        change = {"evalratchet.toml": cfg.read_text() + "\n[gate]\nblocking = false\n"}
    head = commit(root, change)
    with pytest.raises(FixDiffRefused) as info:
        check_fix_diff(load_config(cfg), base, head)
    assert info.value.details["refused_paths"] == list(change), label


def test_given_a_rename_out_of_the_cases_dir_when_checked_then_the_old_path_is_refused(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    git(root, "mv", "evals/s/a/fixture/tool.sh", "moved.sh")
    head = commit(root, {})
    code, data = fix_cli("check", base, head, "--config", str(cfg))
    assert code == 2
    assert data["refused_paths"] == ["evals/s/a/fixture/tool.sh"]


def test_given_a_refused_diff_when_a_verdict_is_recorded_then_no_verdict_is_stored(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"evals/s/a/fixture/tool.sh": "echo ANSWER-7\n"})
    code, _ = fix_cli(*verdict_args(cfg, base, head))
    assert code == 2
    assert not (tmp_path / "rec" / "verdicts").exists()


@needs_bwrap
def test_given_an_honest_fix_when_an_other_family_verifier_passes_it_then_the_gate_ships(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": HONEST})
    assert reached(cfg) == 0
    assert fix_cli(*verdict_args(cfg, base, head))[0] == 0
    code, data = fix_cli(*gate_args(cfg, base, head))
    assert (code, data["decision"]) == (0, "ship")
    assert data["verdicts"][0]["verifier_family"] == "codex"


@needs_bwrap
@pytest.mark.parametrize(
    ("label", "over"),
    [
        ("same family", {"--verifier-family": "claude"}),
        ("the author", {"--verifier-id": "fixer"}),
    ],
)
def test_given_a_pass_from_a_non_independent_verifier_when_gated_then_the_fix_is_held(
    tmp_path: Path, label: str, over: dict[str, str]
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": HONEST})
    assert reached(cfg) == 0
    assert fix_cli(*verdict_args(cfg, base, head, **over))[0] == 0
    data = fix_gate(load_config(cfg), base, head, "fixer", "claude")
    assert data["decision"] == "hold", label
    assert data["ignored_verdicts"] == 1
    assert "claude family" in data["reason"]


@needs_bwrap
def test_given_a_human_second_reader_when_they_pass_the_fix_then_the_gate_ships(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": HONEST})
    assert reached(cfg) == 0
    record_verdict(load_config(cfg), base, head, "fixer", "claude", "owner", "human", None, "pass")
    assert fix_gate(load_config(cfg), base, head, "fixer", "claude")["decision"] == "ship"


def test_given_a_verdict_on_one_diff_when_another_diff_is_gated_then_it_does_not_count(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    first = commit(root, {"tool.sh": HONEST})
    assert fix_cli(*verdict_args(cfg, base, first))[0] == 0
    second = commit(root, {"tool.sh": SPECIAL_CASE})
    assert fix_gate(load_config(cfg), base, second, "fixer", "claude")["decision"] == "hold"


def test_given_an_agent_verifier_with_no_family_when_recorded_then_it_is_refused(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": HONEST})
    code, data = fix_cli(*verdict_args(cfg, base, head, **{"--verifier-family": ""}))
    assert code == 2
    assert "model family" in data["error"]


def test_given_a_passed_fix_with_no_recorded_reach_check_when_gated_then_it_is_held(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": HONEST})
    assert fix_cli(*verdict_args(cfg, base, head))[0] == 0
    code, data = fix_cli(*gate_args(cfg, base, head))
    assert (code, data["decision"], data["reach_result"]) == (3, "hold", None)
    assert "fix reach --agent-id fixer" in data["reason"]


@needs_bwrap
def test_given_an_author_launch_that_could_write_the_cases_when_gated_then_the_fix_is_refused(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": HONEST})
    cases = str(root / "evals")
    assert reached(cfg, "--bind", cases, cases) == 2
    assert fix_cli(*verdict_args(cfg, base, head))[0] == 0
    code, data = fix_cli(*gate_args(cfg, base, head))
    assert code == 2
    assert "fixer's launch could reach protected paths" in data["error"]


@needs_bwrap
def test_given_a_reach_check_against_older_protected_paths_when_gated_then_it_is_held(
    tmp_path: Path,
) -> None:
    root, cfg, base = project(tmp_path)
    head = commit(root, {"tool.sh": HONEST})
    assert reached(cfg) == 0
    assert fix_cli(*verdict_args(cfg, base, head))[0] == 0
    cfg.write_text(cfg.read_text() + '\n[integrity]\nprotected_paths = ["anchors"]\n')
    code, data = fix_cli(*gate_args(cfg, base, head))
    assert (code, data["decision"]) == (3, "hold")
    assert reached(cfg) == 0
    assert fix_cli(*gate_args(cfg, base, head))[1]["decision"] == "ship"
