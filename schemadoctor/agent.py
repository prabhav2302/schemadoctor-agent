"""ADK entrypoint: exposes ``root_agent`` and ``app`` for ``adk web``/``adk eval``.

The ``App`` wires cross-cutting concerns once, for the whole agent tree:

* ``events_compaction_config`` — automatic LLM summarisation of older events so
  long conversations do not blow up the context window.
* plugins — policy guardrails, intent/outcome audit logging, async memory
  consolidation and ADK's ``ReflectAndRetryToolPlugin`` for self-correction
  after tool errors.
"""

from __future__ import annotations

from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App
from google.adk.apps._configs import EventsCompactionConfig
from google.adk.plugins import ReflectAndRetryToolPlugin

from schemadoctor.agents import schemadoctor_coordinator
from schemadoctor.config import get_settings
from schemadoctor.observability import setup_observability
from schemadoctor.plugins import (
    AsyncMemoryConsolidationPlugin,
    IntentOutcomeAuditPlugin,
    SqlPolicyPlugin,
)

setup_observability()
_settings = get_settings()

root_agent = schemadoctor_coordinator

app = App(
    name="schemadoctor",
    root_agent=root_agent,
    events_compaction_config=EventsCompactionConfig(
        compaction_interval=_settings.compaction_interval,
        overlap_size=_settings.compaction_overlap,
        token_threshold=_settings.compaction_token_threshold,
        event_retention_size=_settings.compaction_event_retention,
    ),
    # Gemini context caching: each agent's (instruction + tools) prefix is cached
    # across turns, cutting prompt tokens and latency on long sessions.
    context_cache_config=ContextCacheConfig(cache_intervals=10, ttl_seconds=1800, min_tokens=4096),
    plugins=[
        SqlPolicyPlugin(),
        IntentOutcomeAuditPlugin(),
        AsyncMemoryConsolidationPlugin(),
        ReflectAndRetryToolPlugin(max_retries=2, throw_exception_if_retry_exceeded=False),
    ],
)
