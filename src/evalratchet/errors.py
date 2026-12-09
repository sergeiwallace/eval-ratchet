"""Exceptions that map to the CLI's fixed exit codes (contract section 7)."""

from __future__ import annotations

from pydantic import ValidationError


def describe(prefix: str, exc: ValidationError) -> str:
    """One `<prefix>: <field path>: <problem>` line per pydantic error; unknown keys named."""
    lines = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "<root>"
        msg = "unknown key" if err["type"] == "extra_forbidden" else err["msg"]
        lines.append(f"{prefix}: {loc}: {msg}")
    return "\n".join(lines)


class EvalratchetError(Exception):
    exit_code = 1


class Refusal(EvalratchetError):
    """Invalid config or case, admission refused, budget refused, key mismatch: exit 2."""

    exit_code = 2


class ConfigError(Refusal):
    pass


class CaseError(Refusal):
    pass


class AdmissionRefused(Refusal):
    pass


class SealRefused(Refusal):
    pass


class ChainBroken(Refusal):
    pass
