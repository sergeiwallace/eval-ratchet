"""OpenTelemetry spans for run, trial and grade (contract section 10).

Only `opentelemetry-api` is used here, so spans are no-ops until the host process installs an SDK
tracer provider. Export from evalratchet itself (`telemetry.otlp_endpoint`) is not built in this
version; when an endpoint is configured the run logs one warning and continues.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace

from evalratchet import __version__

_settings: dict[str, Any] = {"enabled": True}


def configure(enabled: bool, otlp_endpoint: str, log: Any) -> None:
    _settings["enabled"] = enabled
    if enabled and otlp_endpoint:
        log.warning(
            "telemetry.export_unavailable",
            reason="OTLP export is not implemented in this version; spans are not exported",
        )


def _tracer() -> trace.Tracer:
    if not _settings["enabled"]:
        return trace.NoOpTracer()
    return trace.get_tracer("evalratchet", __version__)


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[trace.Span]:
    attrs = {k: v for k, v in attributes.items() if v is not None}
    with _tracer().start_as_current_span(name, attributes=attrs) as current:
        yield current


def run_span(run_id: str, suite: str, arm: str) -> Any:
    return span(
        "evalratchet.run",
        **{"evalratchet.run_id": run_id, "evalratchet.suite": suite, "evalratchet.arm": arm},
    )


def trial_span(case_id: str, trial: int, model: str | None) -> Any:
    return span(
        "evalratchet.trial",
        **{
            "evalratchet.case_id": case_id,
            "evalratchet.trial": trial,
            "gen_ai.request.model": model,
        },
    )


def grade_span(grader_type: str) -> Any:
    return span("evalratchet.grade", **{"evalratchet.grader.type": grader_type})
