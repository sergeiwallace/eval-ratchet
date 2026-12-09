"""One suite round: sealed trials, graders and hash-chained records."""

from __future__ import annotations

import hashlib
import platform
import random
import secrets
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from evalratchet import plugins, telemetry
from evalratchet.cases import CANDIDATE_COMMIT, SELF_REPO, LoadedCase, case_set_sha256, load_suite
from evalratchet.config import Config
from evalratchet.errors import ConfigError, Refusal, SealRefused, describe
from evalratchet.logging import bind_contextvars, get_logger, unbind_contextvars
from evalratchet.protocols import Runner, RunnerIdentity, TrialResult, TrialSpec, TrialWorkspace
from evalratchet.records import (
    KEY_FIELDS,
    GraderResult,
    SuiteRun,
    canonical_json,
    sha256_text,
)
from evalratchet.seal import fixture_commit, resolve_commit, scratch_base, sealed_clone
from evalratchet.store import Store, new_run_id

ADMIT, HOLD = 0, 2
OVERLAY_IGNORE = "expected.toml"  # a solution's declared failure, never copied into the clone


@dataclass(frozen=True)
class TrialOutcome:
    outcome: str
    grader_results: list[GraderResult]
    result: TrialResult | None
    commit: str | None
    detail: str = ""


def build_runner(cfg: Config, name: str) -> Runner:
    cls = plugins.runner_class(name)
    try:
        return cls(cfg.runners.get(name, {}))
    except ValidationError as exc:
        raise ConfigError(describe(f"{cfg.path}: runners.{name}", exc)) from exc


def resolve_harness_commit(cfg: Config, commit: str | None) -> str | None:
    """The commit under test: --commit, else HEAD of the config's repository, else None."""
    if cfg.repo_root is None:
        if commit:
            raise Refusal(f"--commit given but {cfg.root} is not inside a git repository")
        return None
    try:
        return resolve_commit(cfg.repo_root, commit or "HEAD")
    except SealRefused:
        if commit:
            raise Refusal(f"--commit {commit!r} does not resolve in {cfg.repo_root}") from None
        return None


@contextmanager
def workspace_source(
    cfg: Config, case: LoadedCase, harness_commit: str | None
) -> Iterator[tuple[str, str]]:
    """Yield (clone source, pinned commit) for a case's workspace."""
    ws = case.record.workspace
    if ws.fixture is not None:
        base = Path(
            tempfile.mkdtemp(prefix="evalratchet-fixture-", dir=scratch_base(cfg.scratch_path))
        )
        try:
            src = base / "src"
            sha = fixture_commit(case.case_dir / ws.fixture, src)
            yield str(src), sha
        finally:
            shutil.rmtree(base, ignore_errors=True)
        return
    if ws.repo == SELF_REPO:
        if cfg.repo_root is None:
            raise Refusal(f"case {case.case_id}: @self needs the config inside a git repository")
        if ws.commit == CANDIDATE_COMMIT:
            if harness_commit is None:
                raise Refusal(f"case {case.case_id}: @candidate has no commit to resolve")
            yield str(cfg.repo_root), harness_commit
        else:
            yield str(cfg.repo_root), resolve_commit(cfg.repo_root, ws.commit or "")
        return
    if ws.commit == CANDIDATE_COMMIT:
        raise Refusal(f'case {case.case_id}: @candidate is only valid with repo = "@self"')
    repo = ws.repo or ""
    if "://" not in repo and not repo.startswith("git@"):
        repo = str((cfg.root / repo).resolve())
    yield repo, ws.commit or ""


def run_admission_command(cfg: Config, log: Any) -> None:
    argv = cfg.admission.command
    if not argv:
        return
    try:
        code = subprocess.run(argv, capture_output=True, timeout=300).returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SealRefused(f"admission command could not run: {exc}") from exc
    if code == ADMIT:
        return
    if code == HOLD:
        log.info("admission.hold", detail="trials run one at a time")
        return
    raise SealRefused(f"admission command refused the trial (exit {code})")


def _grade(case: LoadedCase, result: TrialResult, ws: TrialWorkspace) -> list[GraderResult]:
    results = []
    for g in case.record.graders:
        grader = plugins.grader(g.type)
        with telemetry.grade_span(g.type):
            try:
                res = grader.grade(case.record, g.spec, result, ws)
            except Exception as exc:  # a grader crash is indeterminate, never a pass
                res = GraderResult(
                    type=g.type,
                    passed=None,
                    blocking=True,
                    detail=f"grader error: {type(exc).__name__}",
                )
        authority = bool(getattr(grader, "deterministic", False))
        results.append(res.model_copy(update={"blocking": g.blocking and authority}))
    return results


def decide(result: TrialResult | None, grades: list[GraderResult]) -> str:
    if result is None or result.exit_state != "completed":
        return "error"
    blocking = [g for g in grades if g.blocking]
    if any(g.passed is not True for g in blocking):
        return "fail"
    return "pass"


def execute_trial(
    cfg: Config,
    case: LoadedCase,
    runner: Runner,
    spec: TrialSpec,
    artifacts_dir: Path,
    harness_commit: str | None,
    overlay: Path | None = None,
    model: str | None = None,
) -> TrialOutcome:
    """Admit, seal, run and grade one trial. Refusals become an `error` outcome."""
    log = get_logger()
    try:
        run_admission_command(cfg, log)
        with (
            workspace_source(cfg, case, harness_commit) as (source, commit),
            sealed_clone(
                source, commit, cfg.seal.exclude_paths, cfg.scratch_path, cfg.seal.min_free_mb
            ) as clone,
        ):
            if overlay is not None:
                shutil.copytree(
                    overlay,
                    clone.path,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(OVERLAY_IGNORE),
                )
            env = tuple(case.record.command.env) if case.record.command else ()
            ws = TrialWorkspace(
                path=clone.path,
                artifacts_dir=artifacts_dir,
                env=env,
                commit=commit,
                home=clone.home,
                case_dir=case.case_dir,
            )
            with telemetry.trial_span(case.case_id, spec.trial, model):
                result = runner.run_trial(case.record, ws, spec)
                grades = _grade(case, result, ws) if result.exit_state == "completed" else []
    except Refusal as exc:
        return TrialOutcome("error", [], None, None, detail=str(exc)[:300])
    return TrialOutcome(decide(result, grades), grades, result, commit)


def comparability_key(
    identity: RunnerIdentity,
    runner_name: str,
    case: LoadedCase,
    case_set: str,
    harness_commit: str | None,
    artifact_digest: str | None,
    seal_tier: str,
) -> dict[str, Any]:
    return {
        "agent_model": identity.agent_model,
        "effort": identity.effort,
        "harness_commit": harness_commit,
        "context_generation": None,
        "artifact_digest": artifact_digest,
        "grants_digest": sha256_text(canonical_json(sorted(case.record.grants))),
        "resource_limits": {
            "runner": f"{runner_name}@{identity.runner_version}",
            **identity.resource_limits,
        },
        "judge_id": None,
        "case_set_sha256": case_set,
        "anchor_set_version": None,
        "seal_tier": seal_tier,
    }


def normalized_key(keys: dict[str, dict[str, Any]], dimension: str | None) -> str:
    stripped = {cid: {k: v for k, v in key.items() if k != dimension} for cid, key in keys.items()}
    return sha256_text(canonical_json(stripped))


def _host_id() -> str:
    return "host-" + hashlib.sha256(platform.node().encode()).hexdigest()[:12]


def run_suite(
    cfg: Config,
    suite: str,
    arm: str = "baseline",
    candidate_dimension: str | None = None,
    trials: int | None = None,
    case_ids: list[str] | None = None,
    artifact_digest: str | None = None,
    commit: str | None = None,
) -> SuiteRun:
    """Run every trial of a suite and return the completed SuiteRun."""
    from evalratchet.admission import require_admitted
    from evalratchet.logging import close_run_log, open_run_log

    if arm not in ("baseline", "candidate"):
        raise Refusal(f"arm must be baseline or candidate, not {arm!r}")
    if candidate_dimension is not None and candidate_dimension not in KEY_FIELDS:
        raise Refusal(
            f"candidate dimension {candidate_dimension!r} is not a comparability-key field"
        )
    if arm == "candidate" and candidate_dimension is None:
        raise Refusal("a candidate run must declare --candidate-dimension")
    if cfg.seal.tier != "score":
        raise Refusal("seal tier 'block' is not available in this version; use 'score'")
    suite_cfg = cfg.suite(suite)
    cases = load_suite(cfg, suite, case_ids)
    for case in cases:
        require_admitted(case)
    runners: dict[str, Runner] = {}
    identities: dict[str, RunnerIdentity] = {}
    for case in cases:
        if case.runner not in runners:
            runners[case.runner] = build_runner(cfg, case.runner)
            identities[case.runner] = runners[case.runner].identity()
    if any(i.spends for i in identities.values()) and not cfg.budget.limit_source:
        raise Refusal("a runner in this suite can spend money and budget.limit_source is empty")

    k = trials or suite_cfg.trials
    if k < 1:
        raise Refusal("--trials must be at least 1")
    harness_commit = resolve_harness_commit(cfg, commit)
    case_set = case_set_sha256(cases)
    keys = {
        c.case_id: comparability_key(
            identities[c.runner],
            c.runner,
            c,
            case_set,
            harness_commit,
            artifact_digest,
            cfg.seal.tier,
        )  # fmt: skip
        for c in cases
    }

    store = Store(cfg.records_dir())
    run_id = new_run_id(cfg.project.name, suite)
    started = datetime.now(UTC)
    run = SuiteRun(
        run_id=run_id,
        suite=suite,
        arm=arm,
        split=suite_cfg.split,
        candidate_dimension=candidate_dimension,
        case_set_sha256=case_set,
        trial_count=k,
        member_record_ids=[],
        normalized_key_sha256=normalized_key(keys, candidate_dimension),
        state="running",
        started_at=started,
    )
    store.write_suite_run(run)
    open_run_log(store.log_path(run_id))
    bind_contextvars(run_id=run_id)
    log = get_logger()
    rng = random.Random(secrets.randbits(64))
    order = [(c, t) for c in cases for t in range(1, k + 1)]
    rng.shuffle(order)
    members: list[str] = []
    try:
        with telemetry.run_span(run_id, suite, arm):
            log.info("run.started", suite=suite, arm=arm, cases=len(cases), trials=k)
            for index, (case, t) in enumerate(order):
                bind_contextvars(case_id=case.case_id, trial=t)
                spec = TrialSpec(run_id, case.case_id, t, rng.randrange(2**31), index)
                identity = identities[case.runner]
                out = execute_trial(
                    cfg,
                    case,
                    runners[case.runner],
                    spec,
                    store.artifacts_dir(run_id, case.case_id, t),
                    harness_commit,
                    model=identity.agent_model,
                )
                record = store.append_record(
                    run_id, _record_fields(run, case, spec, out, keys[case.case_id], started)
                )
                members.append(record.record_id)
                log.info("trial.finished", outcome=out.outcome, detail=out.detail or None)
            unbind_contextvars("case_id", "trial")
            run = run.model_copy(
                update={
                    "member_record_ids": members,
                    "state": "complete",
                    "ended_at": datetime.now(UTC),
                }
            )
            store.write_suite_run(run)
            log.info("run.finished", records=len(members))
    except BaseException:
        invalid = run.model_copy(
            update={"member_record_ids": members, "state": "invalid", "ended_at": datetime.now(UTC)}
        )
        store.write_suite_run(invalid)
        log.error("run.invalid", records=len(members))
        raise
    finally:
        unbind_contextvars("run_id", "case_id", "trial")
        close_run_log()
    return run


def _record_fields(
    run: SuiteRun,
    case: LoadedCase,
    spec: TrialSpec,
    out: TrialOutcome,
    key: dict[str, Any],
    run_started: datetime,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    result = out.result
    started = result.started_at if result else now
    usage = result.usage if result else {}
    return {
        "record_id": f"{spec.case_id}--{spec.trial}--{uuid.uuid4().hex[:8]}",
        "arm": run.arm,
        "plugin_arm": run.plugin_arm,
        "case_id": spec.case_id,
        "trial": spec.trial,
        "invocation_id": uuid.uuid4().hex,
        "writer_id": None,
        "author_family": case.record.author.family,
        "seal_tier": key["seal_tier"],
        "dependence": {
            "seed": spec.seed,
            "order_index": spec.order_index,
            "host": _host_id(),
            "time_bucket": started.strftime("%Y-%m-%dT%H"),
            "provider_cache_state": usage.get("provider_cache_state", "none"),
            "process_id": usage.get("process_id"),
            "dependent_group": None,
        },
        "comparability_key": key,
        "outcome": out.outcome,
        "grader_results": [g.model_dump() for g in out.grader_results],
        "trace_ref": f"runs/{run.run_id}/artifacts/{spec.case_id}/{spec.trial}",
        "cost_usd": result.cost_usd if result else 0.0,
        "started_at": started,
        "ended_at": result.ended_at if result else now,
    }


def report(cfg: Config, run_id: str) -> dict[str, Any]:
    """The run, each case's pass count with the bound it supports, and the outcome totals."""
    from evalratchet.bounds import check_report, report_entries

    store = Store(cfg.records_path)
    run = store.read_suite_run(run_id)
    records = store.read_records(run_id)
    entries = report_entries(records)
    check_report(entries)
    totals = {o: sum(1 for r in records if r.outcome == o) for o in ("pass", "fail", "error")}
    return {"run": run.model_dump(mode="json"), "cases": entries, "totals": totals}


def verify_run(cfg: Config, run_id: str) -> dict[str, Any]:
    result = Store(cfg.records_path).verify(run_id)
    return {
        "run_id": result.run_id,
        "records": result.records,
        "state": result.state,
        "chain": "ok",
    }


def compare_runs(cfg: Config, baseline_run_id: str, candidate_run_id: str) -> Any:
    raise NotImplementedError("compare is not implemented in this version")
