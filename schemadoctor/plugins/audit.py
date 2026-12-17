"""Intent-vs-outcome audit logging for every tool call.

``before_tool_callback`` records the *intended* action (tool + redacted args)
and stamps a correlation id; ``after_tool_callback`` / ``on_tool_error_callback``
record the *actual* outcome (status, latency, error) under the same id. Logs are
structured JSON (see :mod:`schemadoctor.observability`) so they can be queried
in Cloud Logging, e.g. ``jsonPayload.event="tool_outcome" AND jsonPayload.status="error"``.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from google.adk.plugins import BasePlugin
from google.adk.tools import BaseTool, ToolContext

from schemadoctor.observability import get_logger
from schemadoctor.redaction import redact_obj

_log = get_logger("schemadoctor.audit")
_STATE_KEY = "_audit_inflight"


class IntentOutcomeAuditPlugin(BasePlugin):
    """Logs planned tool calls before execution and their results after."""

    def __init__(self) -> None:
        super().__init__(name="intent_outcome_audit_plugin")
        self._inflight: dict[str, tuple[str, float]] = {}

    def _key(self, tool_context: ToolContext) -> str:
        return tool_context.function_call_id or f"{tool_context.invocation_id}:{id(tool_context)}"

    async def before_tool_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext
    ) -> dict[str, Any] | None:
        correlation_id = str(uuid.uuid4())
        self._inflight[self._key(tool_context)] = (correlation_id, time.perf_counter())
        _log.info(
            "tool_intent",
            correlation_id=correlation_id,
            tool=tool.name,
            args=redact_obj(tool_args),
            agent=tool_context.agent_name,
            invocation_id=tool_context.invocation_id,
            session_id=tool_context.session.id,
            user_id=tool_context.user_id,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        correlation_id, started = self._inflight.pop(
            self._key(tool_context), ("unknown", time.perf_counter())
        )
        status = result.get("status", "unknown") if isinstance(result, dict) else "unknown"
        _log.info(
            "tool_outcome",
            correlation_id=correlation_id,
            tool=tool.name,
            status=status,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            error_message=result.get("error_message") if isinstance(result, dict) else None,
            agent=tool_context.agent_name,
            invocation_id=tool_context.invocation_id,
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        correlation_id, started = self._inflight.pop(
            self._key(tool_context), ("unknown", time.perf_counter())
        )
        _log.error(
            "tool_outcome",
            correlation_id=correlation_id,
            tool=tool.name,
            status="exception",
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            error_type=type(error).__name__,
            error_message=str(error),
            agent=tool_context.agent_name,
            invocation_id=tool_context.invocation_id,
        )
        # Convert the crash into a guided error so the LLM can recover.
        return {
            "status": "error",
            "error_message": f"{tool.name} raised {type(error).__name__}: {error}. "
            "Recovery: check the arguments against the tool description and retry once; "
            "if it fails again, tell the user what you tried.",
        }
