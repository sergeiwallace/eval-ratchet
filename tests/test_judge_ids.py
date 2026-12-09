"""Judge ids (design T-3.1): a digest of the prompt text, the model id and grading parameters."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from evalratchet import judge_id
from tests.helpers import cli_json, write_config
from tests.judging import PROMPT, budget_table, judge_table


def judge_id_of(
    tmp_path: Path, prompt: str = PROMPT, fake_args: tuple[str, ...] = (), **table: object
) -> str:
    root = tmp_path / "p"
    extra = budget_table() + judge_table(*fake_args, **table)
    cfg = write_config(root, tmp_path / "rec", extra=extra)
    (root / "judges").mkdir(exist_ok=True)
    (root / "judges" / "reviewer.md").write_text(prompt, encoding="utf-8")
    code, data = cli_json("judge", "reviewer", "--config", str(cfg))
    assert code == 0, data
    return data["judge_id"]


def test_given_a_configured_judge_when_its_id_is_asked_then_the_cli_prints_a_stable_digest(
    tmp_path: Path,
) -> None:
    first = judge_id_of(tmp_path)
    assert re.fullmatch(r"judge-[0-9a-f]{16}", first)
    assert judge_id_of(tmp_path) == first


@pytest.mark.parametrize(
    "change",
    [
        {"prompt": PROMPT + "Be strict.\n"},
        {"model": "j-2"},
        {"params": {"temperature": 0.5}},
    ],
    ids=["prompt-text", "model", "grading-parameters"],
)
def test_given_a_judge_when_its_prompt_model_or_parameters_change_then_its_id_changes(
    tmp_path: Path, change: dict[str, object]
) -> None:
    before = judge_id_of(tmp_path / "before")
    after = judge_id_of(tmp_path / "after", **change)
    assert after != before


def test_given_a_judge_when_only_its_command_or_family_changes_then_its_id_is_kept(
    tmp_path: Path,
) -> None:
    before = judge_id_of(tmp_path / "before")
    after = judge_id_of(tmp_path / "after", fake_args=("--verdict", "pass"), family="gemini")
    assert after == before


def test_given_the_python_api_when_a_judge_id_is_computed_then_it_matches_the_configured_one(
    tmp_path: Path,
) -> None:
    configured = judge_id_of(tmp_path)
    assert judge_id(PROMPT, "j-1", {"max_output_tokens": 100}) == configured


def test_given_an_unknown_judge_when_its_id_is_asked_then_the_cli_refuses_naming_the_known_ones(
    tmp_path: Path,
) -> None:
    cfg = write_config(tmp_path / "p", tmp_path / "rec", extra=budget_table() + judge_table())
    code, data = cli_json("judge", "nope", "--config", str(cfg))
    assert code == 2
    assert "no judge named 'nope' (known: reviewer)" in data["error"]
