"""Fixture SuiteRuns and RoundRecords written straight into a store, for comparison tests."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from evalratchet.engine import normalized_key
from evalratchet.records import SuiteRun
from evalratchet.store import Store
from tests.factories import DIGEST, NOW, key, round_fields
from tests.helpers import cli_json, write_config

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def fixture_run(
    store: Store,
    run_id: str,
    outcomes: dict[str, str],
    *,
    arm: str = "baseline",
    dimension: str | None = None,
    state: str = "complete",
    minute: int = 0,
    suite: str = "s",
    split: str = "development",
    case_set: str = DIGEST,
    key_overrides: dict[str, Any] | None = None,
    case_keys: dict[str, dict[str, Any]] | None = None,
    plugin_arm: str | None = None,
    purpose: str = "round",
    trial_count: int | None = None,
    cost_usd: float | None = None,
    wall_seconds: float = 0.5,
    extra_trials: list[tuple[str, int, str]] | None = None,
    **run_fields: Any,
) -> SuiteRun:
    """Write a finished run whose case `c` has one trial per letter of `outcomes[c]`.

    Letters: p pass, f fail, e error. A candidate run defaults to dimension harness_commit and
    commit B; a baseline run to commit A.
    """
    if arm == "candidate" and dimension is None:
        dimension = "harness_commit"
    commit = COMMIT_B if arm == "candidate" else COMMIT_A
    k = trial_count or max(len(v) for v in outcomes.values())
    started = NOW + timedelta(minutes=minute)
    keys: dict[str, dict[str, Any]] = {}
    for case_id in outcomes:
        keys[case_id] = key(
            **{
                "harness_commit": commit,
                "case_set_sha256": case_set,
                **(key_overrides or {}),
                **(case_keys or {}).get(case_id, {}),
            }
        )
    run = SuiteRun(
        run_id=run_id,
        suite=suite,
        arm=arm,
        plugin_arm=plugin_arm,
        split=split,
        candidate_dimension=dimension,
        case_set_sha256=case_set,
        trial_count=k,
        member_record_ids=[],
        normalized_key_sha256=normalized_key(keys, dimension),
        state="running",
        started_at=started,
        purpose=purpose,
        **run_fields,
    )
    store.write_suite_run(run)
    letters = {"p": "pass", "f": "fail", "e": "error"}
    trials = [
        (case_id, t, letters[ch])
        for case_id, seq in outcomes.items()
        for t, ch in enumerate(seq, start=1)
    ]
    members = []
    for case_id, t, outcome in trials + (extra_trials or []):
        fields = round_fields(record_id=f"{run_id}-{case_id}-{t}-{len(members)}", case_id=case_id)
        fields.update(
            arm=arm,
            plugin_arm=plugin_arm,
            trial=t,
            outcome=outcome,
            comparability_key=keys[case_id],
            cost_usd=cost_usd,
            wall_seconds=wall_seconds,
            grader_results=[]
            if outcome == "error"
            else [{"type": "exit_code", "passed": outcome == "pass", "blocking": True}],
        )
        members.append(store.append_record(run_id, fields).record_id)
    done = run.model_copy(
        update={
            "member_record_ids": members,
            "state": state,
            "ended_at": started + timedelta(seconds=30),
        }
    )
    store.write_suite_run(done)
    return done


def compare_project(tmp_path: Path, extra: str = "") -> tuple[Path, Store]:
    cfg = write_config(tmp_path / "p", tmp_path / "rec", extra=extra)
    return cfg, Store(tmp_path / "rec")


def compare(cfg: Path, *args: str) -> tuple[int, Any]:
    return cli_json("compare", *args, "--config", str(cfg))
