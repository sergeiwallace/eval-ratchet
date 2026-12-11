"""eval-ratchet: keep a harness change only when no reliable eval case got worse.

Python API (contract section 9)::

    from eval_ratchet import load_config, run_suite, compare_runs, report, verify_run

    cfg = load_config("eval-ratchet.toml")
    run = run_suite(cfg, suite="example", arm="baseline")
    cmp = compare_runs(cfg, "latest", candidate_run_id)
"""

from __future__ import annotations

from typing import Any

__version__ = "0.3.0"

_API = {
    "load_config": "eval_ratchet.config",
    "run_suite": "eval_ratchet.engine",
    "report": "eval_ratchet.engine",
    "verify_run": "eval_ratchet.engine",
    "compare_runs": "eval_ratchet.compare",
    "rerun_comparison": "eval_ratchet.compare",
    "require_promotable": "eval_ratchet.records",
    "useful_rounds": "eval_ratchet.rounds",
    "mark_useful": "eval_ratchet.rounds",
    "DETERRENCE_SENTENCE": "eval_ratchet.integrity",
    "fix_brief_header": "eval_ratchet.integrity",
    "check_fix_diff": "eval_ratchet.integrity",
    "record_verdict": "eval_ratchet.integrity",
    "fix_gate": "eval_ratchet.integrity",
    "judge_id": "eval_ratchet.judges",
    "approve_policy": "eval_ratchet.judges",
    "load_label_set": "eval_ratchet.calibrate",
    "calibrate_judge": "eval_ratchet.calibrate",
    "review_revert": "eval_ratchet.rounds",
}

__all__ = ["__version__", *_API]


def __getattr__(name: str) -> Any:
    if name in _API:
        from importlib import import_module

        return getattr(import_module(_API[name]), name)
    raise AttributeError(f"module 'eval_ratchet' has no attribute {name!r}")
