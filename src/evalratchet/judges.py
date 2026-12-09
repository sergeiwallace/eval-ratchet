"""Model judges: judge ids (design T-3.1).

A judge id is a digest of what decides a judge's verdicts: its prompt text, its model id and its
grading parameters, together with the framing text the engine wraps around every prompt. Change
any of them and the id changes, so a calibration or a comparison never carries over to a judge
that is not the one measured. The command that reaches the model, its family and its limits do
not enter the id.
"""

from __future__ import annotations

from typing import Any

from evalratchet.config import Config
from evalratchet.errors import ConfigError
from evalratchet.records import canonical_json, sha256_text

JUDGE_TYPE = "llm"
POINTWISE = (
    "{instructions}\n\nCriterion: {criterion}\n\nResponse:\n<<<\n{first}\n>>>\n\n"
    "Does the response meet the criterion? Reply with the verdict pass or fail.\n"
)
PAIRWISE = (
    "{instructions}\n\nCriterion: {criterion}\n\nResponse 1:\n<<<\n{first}\n>>>\n\n"
    "Response 2:\n<<<\n{second}\n>>>\n\n"
    "Which response meets the criterion better? Reply with the verdict first or second.\n"
)


def judge_id(prompt: str, model: str, params: dict[str, Any] | None = None) -> str:
    """`judge-<16 hex>` over the prompt text, the model id, the grading parameters and the
    engine's framing templates."""
    body = {
        "prompt": prompt,
        "model": model,
        "params": params or {},
        "templates": [POINTWISE, PAIRWISE],
    }
    return "judge-" + sha256_text(canonical_json(body))[:16]


def prompt_text(cfg: Config, name: str) -> str:
    path = cfg.judge_prompt_path(name)
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"judge {name!r}: prompt_file {path} cannot be read: {exc}") from exc


def configured_id(cfg: Config, name: str) -> str:
    """The judge id of a configured judge, from its prompt file as it reads now."""
    judge = cfg.judge(name)
    params = {**judge.params, "max_output_tokens": judge.max_output_tokens}
    return judge_id(prompt_text(cfg, name), judge.model, params)
