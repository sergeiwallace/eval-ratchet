"""Exceptions that map to the CLI's fixed exit codes (contract section 7)."""

from __future__ import annotations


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
