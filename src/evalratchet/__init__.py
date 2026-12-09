"""evalratchet: keep a harness change only when no reliable eval case got worse.

Python API (contract section 9)::

    from evalratchet import load_config, run_suite, compare_runs, report, verify_run

    cfg = load_config("evalratchet.toml")
    run = run_suite(cfg, suite="example", arm="baseline")
    cmp = compare_runs(cfg, "latest", candidate_run_id)
"""

from __future__ import annotations

from typing import Any

__version__ = "0.2.2"

_API = {
    "load_config": "evalratchet.config",
    "run_suite": "evalratchet.engine",
    "report": "evalratchet.engine",
    "verify_run": "evalratchet.engine",
    "compare_runs": "evalratchet.compare",
    "rerun_comparison": "evalratchet.compare",
    "require_promotable": "evalratchet.records",
    "useful_rounds": "evalratchet.rounds",
    "mark_useful": "evalratchet.rounds",
    "DETERRENCE_SENTENCE": "evalratchet.integrity",
    "fix_brief_header": "evalratchet.integrity",
    "check_fix_diff": "evalratchet.integrity",
    "record_verdict": "evalratchet.integrity",
    "fix_gate": "evalratchet.integrity",
    "judge_id": "evalratchet.judges",
    "approve_policy": "evalratchet.judges",
    "load_label_set": "evalratchet.calibrate",
    "calibrate_judge": "evalratchet.calibrate",
    "review_revert": "evalratchet.rounds",
}

__all__ = ["__version__", *_API]


def __getattr__(name: str) -> Any:
    if name in _API:
        from importlib import import_module

        return getattr(import_module(_API[name]), name)
    raise AttributeError(f"module 'evalratchet' has no attribute {name!r}")
