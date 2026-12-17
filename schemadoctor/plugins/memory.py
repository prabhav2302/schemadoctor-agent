"""Asynchronous, PII-safe memory consolidation.

After every invocation the plugin schedules ``memory_service.add_session_to_memory``
as a background ``asyncio`` task so the user never waits on memory generation.
The session is deep-copied and redacted before it is handed to the memory
service, so long-term memory (Vertex AI Memory Bank in production) never
contains customer PII.
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.plugins import BasePlugin
from google.adk.sessions import Session

from schemadoctor.observability import get_logger
from schemadoctor.redaction import redact_text

_log = get_logger(__name__)


def redact_session(session: Session) -> Session:
    """Return a deep copy of ``session`` with all text parts redacted."""
    clone = session.model_copy(deep=True)
    for event in clone.events:
        if event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None):
                    part.text = redact_text(part.text)
    return clone


class AsyncMemoryConsolidationPlugin(BasePlugin):
    """Fire-and-forget memory ingestion at the end of each run."""

    def __init__(self) -> None:
        super().__init__(name="async_memory_consolidation_plugin")
        self._tasks: set[asyncio.Task[Any]] = set()

    async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
        memory_service = invocation_context.memory_service
        if memory_service is None:
            return
        session = redact_session(invocation_context.session)
        task = asyncio.create_task(self._consolidate(memory_service, session))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _consolidate(self, memory_service: Any, session: Session) -> None:
        try:
            await memory_service.add_session_to_memory(session)
            _log.info("memory_consolidated", session_id=session.id, event_count=len(session.events))
        except Exception as exc:  # noqa: BLE001 - background failures must not surface to the user
            _log.warning("memory_consolidation_failed", session_id=session.id, error=str(exc))

    async def close(self) -> None:
        """Drain outstanding consolidation tasks on shutdown."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
