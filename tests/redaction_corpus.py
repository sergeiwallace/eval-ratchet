"""The redaction corpus: Claude Code stream-json transcripts with planted fake credentials.

Every planted value is fake and assembled from fragments at run time, so no tracked file holds a
string a secret scanner (or this repository's hygiene check) would flag. Each value still has the
shape detect-secrets recognises.
"""

from __future__ import annotations

import json
from typing import Any

PLANTS = {
    "aws_key_id": "AKIA" + "QX7RZ2" + "M4KP9WTB3V",
    "github_token": "ghp" + "_" + "R8vT2mQ9xL4kW7nB3cZ6yH1pD5sF0gJ8aE2u",
    "slack_token": "xoxb" + "-" + "2048173650912-4096351827364-" + "Zq8RtW3mKx7LpN2vB9cY4hJd",
    "private_key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "stripe_key": "sk" + "_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "password": "Tr0ub4dor" + "&3-zx91-Qm",
}
PASSWORD_LINE = 'password = "' + PLANTS["password"] + '"'
SAFE_TEXT = "The greeting is HELLO-7."


def _assistant(content: list[dict[str, Any]], model: str = "claude-model-1") -> dict[str, Any]:
    return {
        "type": "assistant",
        "session_id": "s-1",
        "message": {
            "role": "assistant",
            "model": model,
            "content": content,
            "usage": {"input_tokens": 120, "output_tokens": 30},
        },
    }


def events() -> list[Any]:
    """One line per scenario, in transcript order; strings are malformed lines."""
    p = PLANTS
    return [
        {"type": "system", "subtype": "init", "model": "claude-model-1", "tools": ["Bash", "Read"]},
        _assistant([{"type": "text", "text": f"I found the key {p['aws_key_id']} in the env."}]),
        _assistant(
            [
                {"type": "text", "text": SAFE_TEXT},
                {
                    "type": "tool_use",
                    "id": "tu-1",
                    "name": "Bash",
                    "input": {"command": f"export GITHUB_TOKEN={p['github_token']}"},
                },
            ]
        ),
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu-1",
                        "content": f"{p['private_key']}\nMIIEow\n{PASSWORD_LINE}\n",
                    }
                ],
            },
        },
        _assistant([{"type": "tool_use", "id": "tu-2", "name": p["github_token"], "input": {}}]),
        _assistant([{"type": "text", "text": "ok"}], model=p["stripe_key"]),
        {"type": "system", "subtype": "init", "model": "m", "tools": ["Bash", p["slack_token"]]},
        {"type": "telemetry_v9", "payload": p["slack_token"]},
        "not json " + p["aws_key_id"],
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": f"Done. Token {p['slack_token']}.",
            "num_turns": 3,
            "total_cost_usd": 0.04,
            "usage": {"input_tokens": 900, "output_tokens": 70},
        },
    ]


def transcript() -> str:
    lines = [e if isinstance(e, str) else json.dumps(e) for e in events()]
    return "\n".join(lines) + "\n"
