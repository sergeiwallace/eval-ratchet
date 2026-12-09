"""The commands behind the CLI and the MCP tools: one implementation, two front ends.

Each command takes a loaded config and returns `(payload, text, exit_code)`: the payload is what
`--json` prints and what the MCP tool returns, the text what the CLI prints without `--json`.
`invoke` turns an exception into the contract's `{error, exit_code}` payload, so both front ends
report a refusal the same way.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from evalratchet import logging as elog
from evalratchet import telemetry
from evalratchet.config import Config, load_config
from evalratchet.errors import EvalratchetError

EXIT_OK, EXIT_INTERNAL, EXIT_REFUSAL, EXIT_FAILING = 0, 1, 2, 5
NOT_IMPLEMENTED = "not implemented in this version"

Outcome = tuple[Any, str, int]


def load(config: Path | None) -> Config:
    """Read the config at call time and apply its logging and telemetry sections."""
    cfg = load_config(config)
    elog.configure(cfg.logging.format, cfg.logging.level)
    telemetry.configure(cfg.telemetry.enabled, cfg.telemetry.otlp_endpoint, elog.get_logger())
    return cfg


def invoke(fn: Callable[[], Outcome]) -> tuple[Outcome, bool]:
    """Run a command; return its outcome and whether it failed with an error payload."""
    try:
        return fn(), False
    except EvalratchetError as exc:
        return _error(str(exc), exc.exit_code, exc.details), True
    except NotImplementedError as exc:
        return _error(str(exc) or NOT_IMPLEMENTED, EXIT_INTERNAL), True
    except Exception as exc:  # contract: anything unexpected is exit 1
        return _error(f"internal error: {type(exc).__name__}: {exc}", EXIT_INTERNAL), True
    finally:
        telemetry.flush()


def _error(message: str, code: int, details: dict[str, Any] | None = None) -> Outcome:
    return {"error": message, "exit_code": code, **(details or {})}, message, code


def list_suites(cfg: Config) -> Outcome:
    suites = [s.model_dump(mode="json") for s in cfg.suites]
    text = "\n".join(f"{s['name']}  kind={s['kind']} runner={s['runner']}" for s in suites)
    return {"suites": suites}, text, EXIT_OK


def validate(cfg: Config) -> Outcome:
    from evalratchet.admission import validate as run_validate

    result = run_validate(cfg)
    if not result["ok"]:
        return result, "", EXIT_REFUSAL
    counts = ", ".join(f"{s}: {n} case(s)" for s, n in result["suites"].items())
    return result, f"ok ({counts})", EXIT_OK


def run(
    cfg: Config,
    suite: str,
    arm: str = "baseline",
    candidate_dimension: str | None = None,
    trials: int | None = None,
    case_ids: list[str] | None = None,
    artifact_digest: str | None = None,
    commit: str | None = None,
) -> Outcome:
    """Run a suite. The payload is the SuiteRun as written to the store, plus outcome totals."""
    from evalratchet.engine import run_suite
    from evalratchet.store import Store

    result = run_suite(
        cfg,
        suite,
        arm=arm,
        candidate_dimension=candidate_dimension,
        trials=trials,
        case_ids=case_ids or None,
        artifact_digest=artifact_digest,
        commit=commit,
    )
    store = Store(cfg.records_path)

    def totals_of(run_id: str) -> dict[str, int]:
        records = store.read_records(run_id)
        return {o: sum(1 for r in records if r.outcome == o) for o in ("pass", "fail", "error")}

    totals = totals_of(result.run_id)
    payload: dict[str, Any] = {"run": result.model_dump(mode="json"), "totals": totals}
    failing = totals["fail"] + totals["error"]
    if result.negative_control_run_id:
        control = totals_of(result.negative_control_run_id)
        payload["negative_control"] = {"run_id": result.negative_control_run_id, "totals": control}
        failing += control["fail"] + control["error"]
    return payload, result.run_id, EXIT_OK if failing == 0 else EXIT_FAILING


def report_text(data: dict[str, Any], summary: bool) -> str:
    totals = data["totals"]
    head = (
        f"{data['run']['run_id']}  suite={data['run']['suite']}  arm={data['run']['arm']}  "
        f"pass={totals['pass']} fail={totals['fail']} error={totals['error']}"
    )
    if summary:
        return head
    lines = [head]
    for entry in data["cases"]:
        if entry["label"] == "independent":
            bound = (
                f"failure rate <= {entry['failure_rate_upper_bound']:.3f} "
                f"at {entry['confidence']:.0%} (one-sided)"
            )
        else:
            bound = "correlated, no nominal bound: " + ", ".join(entry["correlation"])
        lines.append(f"  {entry['case_id']}: {entry['passes']}/{entry['trials']} passed; {bound}")
    return "\n".join(lines)


def report(cfg: Config, run_id: str, summary: bool = False) -> Outcome:
    from evalratchet.engine import report as build_report

    data = build_report(cfg, run_id)
    return data, report_text(data, summary), EXIT_OK


def report_comparison(cfg: Config, comparison_id: str, fmt: str = "text") -> Outcome:
    """A comparison's standing record; `markdown` is the advisory report for a pull request."""
    from evalratchet.report import payload
    from evalratchet.store import Store

    data = payload(Store(cfg.records_path), comparison_id)
    if fmt == "markdown":
        return data, data["markdown"].rstrip("\n"), EXIT_OK
    if "comparison" in data:
        return data, compare_text(data["comparison"]), EXIT_OK
    refusal = data["refusal"]
    return data, f"{comparison_id}: refused (exit {refusal['exit_code']})", EXIT_OK


def compare_text(data: dict[str, Any]) -> str:
    lines = [f"{data['comparison_id']}: {data['verdict']} (promotable={data['promotable']})"]
    for name in ("regressions", "improvements", "changed_not_decisive"):
        for c in data[name]:
            status = f" [{c['status']}]" if c.get("status") else ""
            lines.append(
                f"  {name}: {c['case_id']} baseline {c['baseline_passes']}/"
                f"{c['baseline_trials']}, candidate {c['candidate_passes']}/"
                f"{c['candidate_trials']}{status}"
            )
    plan = data.get("confirmation_plan")
    if plan:
        lines.append(
            f"  confirmation: {len(data['confirmation_attempts'])} of {plan['max_attempts']} "
            f"attempt(s) used; false-confirmation bound per case {1 - plan['confidence']:.4f}"
        )
    lines.extend(f"  refused: {r}" for r in data.get("refusals", []))
    return "\n".join(lines)


def compare(
    cfg: Config, baseline_run_id: str, candidate_run_id: str, confirm: bool = False
) -> Outcome:
    """Compare a candidate with its baseline; the exit code follows the verdict (contract 7)."""
    from evalratchet.compare import VERDICT_EXIT, compare_runs

    cmp = compare_runs(cfg, baseline_run_id, candidate_run_id, confirm=confirm)
    data = cmp.model_dump(mode="json")
    return data, compare_text(data), VERDICT_EXIT[cmp.verdict]


def rounds(cfg: Config) -> Outcome:
    """The useful-round count that gates the nightly job (design T-2.3)."""
    from evalratchet.rounds import useful_rounds

    data = useful_rounds(cfg)
    state = "allowed" if data["nightly_allowed"] else "not allowed"
    text = (
        f"{data['useful']} of {data['rounds']} round(s) useful; nightly job {state} "
        f"(needs {data['required']})"
    )
    return data, text, EXIT_OK


def mark_useful(cfg: Config, comparison_id: str, by: str, reason: str) -> Outcome:
    from evalratchet.rounds import mark_useful as mark

    cmp = mark(cfg, comparison_id, by, reason)
    return cmp.model_dump(mode="json"), f"{comparison_id}: marked useful by {by}", EXIT_OK


def verify(cfg: Config, run_id: str, rerun: bool = False) -> Outcome:
    from evalratchet.engine import verify_run

    if rerun:
        raise NotImplementedError(f"verify --rerun is {NOT_IMPLEMENTED}")
    data = verify_run(cfg, run_id)
    return data, f"{run_id}: chain ok ({data['records']} records)", EXIT_OK
