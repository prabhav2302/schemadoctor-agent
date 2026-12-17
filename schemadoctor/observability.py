"""Structured JSON logging and OpenTelemetry tracing setup.

* Logging: ``structlog`` rendering JSON lines to stdout (Cloud Run / Cloud
  Logging ingest these as structured ``jsonPayload``). Every record passes
  through a PII-redaction processor before it is rendered.
* Tracing: ADK already creates OpenTelemetry spans for every agent, model and
  tool call. ``configure_tracing`` installs a ``TracerProvider`` that exports
  those spans (plus our own custom spans around database calls) to Cloud Trace
  when ``SCHEMADOCTOR_TRACE_TO_CLOUD=true``.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from opentelemetry import trace
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from schemadoctor.config import get_settings
from schemadoctor.redaction import redact_obj

SERVICE = "schemadoctor-agent"
_configured = False


def _redact_processor(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """structlog processor: scrub PII from every field before rendering."""
    return redact_obj(event_dict)


def _add_trace_context(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """Correlate log lines with the active trace/span (Cloud Logging format)."""
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if ctx and ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
        project = get_settings().google_cloud_project
        if project:
            event_dict["logging.googleapis.com/trace"] = f"projects/{project}/traces/{event_dict['trace_id']}"
    return event_dict


class _DynamicStdoutLogger:
    """Writes to whatever ``sys.stdout`` is *at call time* (test-capture safe)."""

    def msg(self, message: str) -> None:
        print(message, file=sys.stdout, flush=True)

    log = debug = info = warning = error = critical = exception = fatal = msg


def configure_logging() -> None:
    settings = get_settings()
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=settings.log_level.upper())
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_trace_context,
            _redact_processor,
            structlog.processors.EventRenamer("message"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(settings.log_level.upper())),
        logger_factory=lambda *_: _DynamicStdoutLogger(),
        cache_logger_on_first_use=False,
    )


def configure_tracing() -> None:
    """Install a TracerProvider; export to Cloud Trace when enabled."""
    settings = get_settings()
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: SERVICE}))
    if settings.export_traces_to_cloud and settings.google_cloud_project:
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        provider.add_span_processor(
            BatchSpanProcessor(CloudTraceSpanExporter(project_id=settings.google_cloud_project))
        )
    trace.set_tracer_provider(provider)


def setup_observability() -> None:
    """Idempotent one-shot initialisation; call from the app entrypoint."""
    global _configured
    if _configured:
        return
    configure_logging()
    configure_tracing()
    _configured = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)


def get_tracer(name: str) -> trace.Tracer:
    return trace.get_tracer(name)
