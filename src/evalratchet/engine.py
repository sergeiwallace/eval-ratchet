"""One suite round: sealed trials, graders and hash-chained records."""

from __future__ import annotations

import hashlib
import platform
import random
import secrets
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from evalratchet import plugins, telemetry
from evalratchet.budget import UNRESOLVED, Ledger, require_limits, trial_reservation_usd
from evalratchet.cases import CANDIDATE_COMMIT, SELF_REPO, LoadedCase, case_set_sha256, load_suite
from evalratchet.config import Config
from evalratchet.errors import (
    BudgetExceeded,
    BudgetRefused,
    ConfigError,
    EnvironmentRefused,
    Refusal,
    SealRefused,
    describe,
)
from evalratchet.integrity import protected_targets
from evalratchet.logging import bind_contextvars, get_logger, unbind_contextvars
from evalratchet.protocols import Runner, RunnerIdentity, TrialResult, TrialSpec, TrialWorkspace
from evalratchet.records import (
    ADMISSION_OUTPUT_MAX,
    KEY_FIELDS,
    AdmissionReading,
    GraderResult,
    RoundRecord,
    SuiteRun,
    canonical_json,
    sha256_text,
)
from evalratchet.seal import (
    fixture_commit,
    neutral_dir,
    resolve_commit,
    scratch_base,
    sealed_clone,
)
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
    admission: AdmissionReading | None = None
    stop: Refusal | None = None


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
        base = neutral_dir(scratch_base(cfg.scratch_path))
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


def read_admission(cfg: Config) -> AdmissionReading | None:
    """Run the admission command; return its exit code and combined output, or None if unset."""
    argv = cfg.admission.command
    if not argv:
        return None
    try:
        out = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SealRefused(f"admission command could not run: {exc}") from exc
    text = out.stdout.decode("utf-8", "replace")[:ADMISSION_OUTPUT_MAX]
    return AdmissionReading(exit_code=out.returncode, output=text)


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


def reserve(ledger: Ledger, runner: Runner, identity: RunnerIdentity, spec: TrialSpec) -> str:
    """Reserve a trial before it launches and return its ledger entry id.

    A batch runner launches every trial of a case at once, so the launch reserves all of them;
    a later trial whose result the runner already holds settles the reservation made then.
    """
    if not identity.batch_trials:
        entry_id = f"{spec.case_id}--{spec.trial}--{uuid.uuid4().hex[:8]}"
        ledger.reserve_trial(entry_id, identity)
        return entry_id
    prefix = f"{spec.case_id}--{spec.trial}--batch-"
    if runner.holds_result(spec):  # type: ignore[attr-defined]
        held = [
            e.call_or_trial_id
            for e in ledger.read().entries
            if e.state == UNRESOLVED and e.call_or_trial_id.startswith(prefix)
        ]
        if not held:
            raise BudgetRefused(f"{spec.case_id} trial {spec.trial} has no open reservation")
        return held[-1]
    batch = uuid.uuid4().hex[:8]
    ids = {t: f"{spec.case_id}--{t}--batch-{batch}" for t in range(1, spec.trials + 1)}
    for trial_id in ids.values():
        ledger.reserve_trial(trial_id, identity)
    return ids[spec.trial]


def execute_trial(
    cfg: Config,
    case: LoadedCase,
    runner: Runner,
    spec: TrialSpec,
    artifacts_dir: Path,
    harness_commit: str | None,
    overlay: Path | None = None,
    model: str | None = None,
    ledger: Ledger | None = None,
) -> TrialOutcome:
    """Reserve, admit, seal, run and grade one trial. Refusals become an `error` outcome.

    A spending runner's trial launches only after the ledger reserved it: a refused reservation
    raises BudgetRefused before anything starts. The outcome's `stop` carries what must end the
    round once the caller has recorded the trial: an overshoot, unresolved usage, or a host
    refusal such as an expired credential.
    """
    identity = runner.identity()
    entry_id = ""
    if identity.spends:
        if ledger is None:
            raise BudgetRefused(f"runner for {spec.case_id} can spend money and has no ledger")
        entry_id = reserve(ledger, runner, identity, spec)
    readings: list[AdmissionReading | None] = []
    stop: Refusal | None = None
    result: TrialResult | None = None
    commit: str | None = None
    grades: list[GraderResult] = []
    detail = ""
    try:
        result, commit, grades = _run_sealed(
            cfg, case, runner, spec, artifacts_dir, harness_commit, overlay, model, readings
        )
    except Refusal as exc:
        detail = str(exc)[:300]
        if isinstance(exc, EnvironmentRefused):
            stop = exc
    reading = readings[0] if readings else None
    if identity.spends and ledger is not None:
        try:
            ledger.settle(entry_id, result.cost_usd if result is not None else 0.0)
        except BudgetExceeded as exc:
            stop = exc
    if result is None:
        return TrialOutcome("error", [], None, None, detail=detail, admission=reading, stop=stop)
    if result.refusal:
        refused = EnvironmentRefused(f"{spec.case_id} trial {spec.trial}: {result.refusal}")
        return TrialOutcome(
            "error", [], result, commit, str(refused)[:300], reading, stop or refused
        )
    return TrialOutcome(
        decide(result, grades), grades, result, commit, admission=reading, stop=stop
    )


def _run_sealed(
    cfg: Config,
    case: LoadedCase,
    runner: Runner,
    spec: TrialSpec,
    artifacts_dir: Path,
    harness_commit: str | None,
    overlay: Path | None,
    model: str | None,
    readings: list[AdmissionReading | None],
) -> tuple[TrialResult, str, list[GraderResult]]:
    log = get_logger()
    reading = read_admission(cfg)
    readings.append(reading)
    if reading is not None and reading.exit_code == HOLD:
        log.info("admission.hold", detail="trials run one at a time")
    elif reading is not None and reading.exit_code != ADMIT:
        raise SealRefused(f"admission command refused the trial (exit {reading.exit_code})")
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
            protected=protected_targets(cfg, case.case_dir),
        )
        with telemetry.trial_span(case.case_id, spec.trial, model):
            result = runner.run_trial(case.record, ws, spec)
            gradable = result.exit_state == "completed" and not result.refusal
            grades = _grade(case, result, ws) if gradable else []
    return result, commit, grades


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


def solved_rates(records: list[RoundRecord]) -> dict[str, Any]:
    """Solved cases (every trial passed) and cost and wall time per solved case."""
    by_case: dict[str, list[RoundRecord]] = {}
    for rec in records:
        by_case.setdefault(rec.case_id, []).append(rec)
    solved = sum(all(r.outcome == "pass" for r in recs) for recs in by_case.values())
    costs = [r.cost_usd for r in records]
    known_cost = None if any(c is None for c in costs) else sum(c for c in costs if c is not None)
    wall = sum(r.wall_seconds for r in records)
    return {
        "solved_cases": solved,
        "cost_per_solved_case_usd": known_cost / solved
        if solved and known_cost is not None
        else None,
        "wall_seconds_per_solved_case": wall / solved if solved else None,
    }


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
    spending = [i for i in identities.values() if i.spends]
    if spending:
        require_limits(cfg.budget)
        for identity in spending:
            trial_reservation_usd(cfg.budget, identity)
    if suite_cfg.blocking and any(i.spends and i.per_trial_cap_usd is None for i in spending):
        raise Refusal(
            f"suite {suite!r} is blocking and includes a runner with no per-trial cost cap; "
            "run it in an advisory suite"
        )
    plugin_arms = {i.plugin_arm for i in identities.values()}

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
    store.signer()  # the key exists before the first trial, so its reach check covers it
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
        plugin_arm=plugin_arms.pop() if len(plugin_arms) == 1 else None,
        state="running",
        started_at=started,
    )
    store.write_suite_run(run)
    ledger = Ledger(store.ledger_path(run_id), cfg.budget, run_id) if spending else None
    open_run_log(store.log_path(run_id))
    bind_contextvars(run_id=run_id)
    log = get_logger()
    rng = random.Random(secrets.randbits(64))
    order = [(c, t) for c in cases for t in range(1, k + 1)]
    rng.shuffle(order)
    members: list[str] = []
    written: list[RoundRecord] = []
    try:
        with telemetry.run_span(run_id, suite, arm):
            log.info("run.started", suite=suite, arm=arm, cases=len(cases), trials=k)
            for index, (case, t) in enumerate(order):
                bind_contextvars(case_id=case.case_id, trial=t)
                spec = TrialSpec(run_id, case.case_id, t, rng.randrange(2**31), index, trials=k)
                identity = identities[case.runner]
                out = execute_trial(
                    cfg,
                    case,
                    runners[case.runner],
                    spec,
                    store.artifacts_dir(run_id, case.case_id, t),
                    harness_commit,
                    model=identity.agent_model,
                    ledger=ledger,
                )
                if not isinstance(out.stop, EnvironmentRefused):
                    record = store.append_record(
                        run_id,
                        _record_fields(run, case, spec, out, keys[case.case_id], identity),
                    )
                    members.append(record.record_id)
                    written.append(record)
                log.info("trial.finished", outcome=out.outcome, detail=out.detail or None)
                if out.stop is not None:
                    raise out.stop
            unbind_contextvars("case_id", "trial")
            run = run.model_copy(
                update={
                    "member_record_ids": members,
                    "state": "complete",
                    "ended_at": datetime.now(UTC),
                    **solved_rates(written),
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
    identity: RunnerIdentity,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    result = out.result
    started = result.started_at if result else now
    usage = result.usage if result else {}
    return {
        "record_id": f"{spec.case_id}--{spec.trial}--{uuid.uuid4().hex[:8]}",
        "arm": run.arm,
        "plugin_arm": identity.plugin_arm,
        "case_id": spec.case_id,
        "trial": spec.trial,
        "invocation_id": uuid.uuid4().hex,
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
        "cost_usd": (result.cost_usd if result else 0.0) if identity.spends else None,
        "wall_seconds": (result.ended_at - result.started_at).total_seconds() if result else 0.0,
        "admission": out.admission.model_dump() if out.admission else None,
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
