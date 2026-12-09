from __future__ import annotations

import json
from pathlib import Path

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from evalratchet import __version__, load_config, run_suite, verify_run
from evalratchet.records import KEY_FIELDS
from evalratchet.store import Store
from tests.helpers import cli, write_case, write_config

PROMPT_MARKER = "PROMPT-MARKER-DO-NOT-LOG"
PASSING = f"""
prompt = "echo {PROMPT_MARKER}"

[[graders]]
type = "exit_code"
spec = {{ equals = 0 }}
"""
FAILING = PASSING.replace("equals = 0", "equals = 3")

_EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def tracer_provider() -> None:
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
    trace.set_tracer_provider(provider)


def project(tmp_path: Path, *cases: tuple[str, str], extra: str = "") -> Path:
    root = tmp_path / "p"
    cfg = write_config(root, tmp_path / "rec", extra=extra)
    for case_id, body in cases:
        write_case(root, case_id, body)
    return cfg


def test_given_the_cli_when_version_is_asked_then_it_prints_the_version_and_exits_0() -> None:
    result = cli("--version")
    assert result.exit_code == 0
    assert result.stdout.strip() == f"evalratchet {__version__}"


def test_given_an_empty_directory_when_init_then_validate_run_report_and_verify_succeed(
    tmp_path: Path, isolated_home: Path
) -> None:
    work = tmp_path / "empty"
    work.mkdir()
    assert cli("init", str(work)).exit_code == 0
    cfg = str(work / "evalratchet.toml")
    assert cli("validate", "--config", cfg).exit_code == 0
    run = cli("run", "--suite", "example", "--config", cfg)
    assert run.exit_code == 0, run.stderr
    run_id = run.stdout.strip()
    assert run_id.startswith("example-example-")
    assert (isolated_home / ".local/state/evalratchet/example/runs" / run_id).is_dir()
    report = cli("report", run_id, "--config", cfg)
    assert report.exit_code == 0 and "3/3 passed" in report.stdout
    assert cli("verify", run_id, "--config", cfg).exit_code == 0


def test_given_an_existing_config_when_init_then_refused_with_exit_2(tmp_path: Path) -> None:
    (tmp_path / "evalratchet.toml").write_text("x")
    assert cli("init", str(tmp_path)).exit_code == 2


def test_given_k_trials_when_a_suite_runs_then_one_record_per_case_per_trial_and_one_membership(
    tmp_path: Path,
) -> None:
    cfg = project(tmp_path, ("a", PASSING), ("b", PASSING))
    result = cli("run", "--suite", "s", "--trials", "3", "--config", str(cfg), "--json")
    assert result.exit_code == 0, result.stderr
    run = json.loads(result.stdout)["run"]
    store = Store(tmp_path / "rec")
    records = store.read_records(run["run_id"])
    pairs = sorted((r.case_id, r.trial) for r in records)
    assert pairs == [(c, t) for c in ("a", "b") for t in (1, 2, 3)]
    assert run["member_record_ids"] == [r.record_id for r in records]
    assert len(set(run["member_record_ids"])) == 6
    assert run["state"] == "complete" and run["trial_count"] == 3
    assert sorted(r.dependence.order_index for r in records) == list(range(6))


def test_given_a_run_when_records_are_read_then_the_comparability_key_is_fully_populated(
    tmp_path: Path,
) -> None:
    cfg = project(tmp_path, ("a", PASSING))
    result = cli(
        "run", "--suite", "s", "--artifact-digest", "f" * 64, "--config", str(cfg), "--json"
    )
    run = json.loads(result.stdout)["run"]
    rec = Store(tmp_path / "rec").read_records(run["run_id"])[0]
    key = rec.comparability_key.model_dump()
    assert set(key) == set(KEY_FIELDS)
    assert key["artifact_digest"] == "f" * 64
    assert key["seal_tier"] == "score" == rec.seal_tier
    assert key["case_set_sha256"] == run["case_set_sha256"]
    assert key["resource_limits"]["runner"].startswith("command@")
    nullable = {
        "agent_model",
        "effort",
        "context_generation",
        "judge_id",
        "anchor_set_version",
        "harness_commit",
    }
    assert {k for k, v in key.items() if v is None} <= nullable
    assert all(
        getattr(rec.dependence, n) is not None
        for n in ("seed", "order_index", "host", "time_bucket", "process_id")
    )


def test_given_a_failing_case_when_run_then_exit_5_and_the_run_id_is_still_printed(
    tmp_path: Path,
) -> None:
    cfg = project(tmp_path, ("bad", FAILING))
    result = cli("run", "--suite", "s", "--config", str(cfg))
    assert result.exit_code == 5
    assert result.stdout.strip().startswith("t-s-")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--arm", "candidate"], "must declare --candidate-dimension"),
        (["--candidate-dimension", "colour"], "not a comparability-key field"),
        (["--case", "nope"], "unknown case id"),
    ],
)
def test_given_a_bad_run_request_when_run_then_refused_with_exit_2(
    tmp_path: Path, args: list[str], message: str
) -> None:
    cfg = project(tmp_path, ("a", PASSING))
    result = cli("run", "--suite", "s", *args, "--config", str(cfg))
    assert result.exit_code == 2
    assert message in result.stderr


def test_given_a_tampered_record_when_verified_then_exit_2(tmp_path: Path) -> None:
    cfg = project(tmp_path, ("a", PASSING))
    run_id = cli("run", "--suite", "s", "--config", str(cfg)).stdout.strip()
    path = Store(tmp_path / "rec").records_path(run_id)
    path.write_text(path.read_text().replace('"outcome":"pass"', '"outcome":"fail"'))
    result = cli("verify", run_id, "--config", str(cfg), "--json")
    assert result.exit_code == 2
    assert "payload digest changed" in json.loads(result.stdout)["error"]


@pytest.mark.parametrize("command", [["compare", "a", "b"], ["mcp"], ["verify", "x", "--rerun"]])
def test_given_a_command_not_built_in_this_version_when_called_then_exit_1(
    tmp_path: Path, command: list[str]
) -> None:
    cfg = project(tmp_path, ("a", PASSING))
    result = cli(*command, "--config", str(cfg))
    assert result.exit_code == 1
    assert "not implemented in this version" in result.stderr


def test_given_a_run_when_it_completes_then_each_trial_leaves_one_log_event_with_bound_ids(
    tmp_path: Path,
) -> None:
    cfg = project(tmp_path, ("a", PASSING))
    result = cli("run", "--suite", "s", "--trials", "2", "--config", str(cfg))
    run_id = result.stdout.strip()
    log_file = Store(tmp_path / "rec").log_path(run_id)
    events = [json.loads(line) for line in log_file.read_text().splitlines()]
    finished = [e for e in events if e["event"] == "trial.finished"]
    assert sorted(e["trial"] for e in finished) == [1, 2]
    assert all(e["run_id"] == run_id and e["case_id"] == "a" for e in finished)
    stderr_events = [
        json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")
    ]
    assert sum(e["event"] == "trial.finished" for e in stderr_events) == 2
    assert PROMPT_MARKER not in log_file.read_text() + result.stderr


def test_given_console_log_format_when_run_then_stderr_is_not_json(tmp_path: Path) -> None:
    cfg = project(tmp_path, ("a", PASSING), extra='\n[logging]\nformat = "console"\n')
    result = cli("run", "--suite", "s", "--config", str(cfg))
    assert result.exit_code == 0
    assert "trial.finished" in result.stderr
    assert not any(line.startswith("{") for line in result.stderr.splitlines())


def test_given_an_sdk_provider_when_a_suite_runs_then_run_trial_and_grade_spans_are_created(
    tmp_path: Path,
) -> None:
    _EXPORTER.clear()
    cfg = project(tmp_path, ("a", PASSING))
    run = run_suite(load_config(cfg), "s")
    spans = {s.name: s for s in _EXPORTER.get_finished_spans()}
    assert {"evalratchet.run", "evalratchet.trial", "evalratchet.grade"} <= set(spans)
    assert spans["evalratchet.run"].attributes["evalratchet.run_id"] == run.run_id
    assert spans["evalratchet.run"].attributes["evalratchet.arm"] == "baseline"
    assert spans["evalratchet.trial"].attributes["evalratchet.case_id"] == "a"
    assert spans["evalratchet.grade"].attributes["evalratchet.grader.type"] == "exit_code"
    assert verify_run(load_config(cfg), run.run_id)["chain"] == "ok"


def test_given_telemetry_disabled_when_a_suite_runs_then_no_spans_are_created(
    tmp_path: Path,
) -> None:
    _EXPORTER.clear()
    cfg = project(tmp_path, ("a", PASSING), extra="\n[telemetry]\nenabled = false\n")
    assert cli("run", "--suite", "s", "--config", str(cfg)).exit_code == 0
    assert _EXPORTER.get_finished_spans() == ()


def test_given_an_otlp_endpoint_when_run_then_the_run_completes_and_logs_one_warning(
    tmp_path: Path,
) -> None:
    cfg = project(
        tmp_path, ("a", PASSING), extra='\n[telemetry]\notlp_endpoint = "http://127.0.0.1:9"\n'
    )
    result = cli("run", "--suite", "s", "--config", str(cfg))
    assert result.exit_code == 0
    warnings = [line for line in result.stderr.splitlines() if '"level": "warning"' in line]
    assert len(warnings) == 1 and "telemetry.export_unavailable" in warnings[0]
