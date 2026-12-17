"""Factories for persistent session and memory services.

* Sessions: ``DatabaseSessionService`` backed by SQLite locally and Cloud SQL
  for PostgreSQL in production (URL provisioned by Terraform and injected via
  Secret Manager). Conversation history therefore survives process restarts
  and scales across Cloud Run instances.
* Memory: Vertex AI Memory Bank when an Agent Engine id is configured,
  otherwise an in-memory service for local development and tests.
"""

from __future__ import annotations

from google.adk.memory import BaseMemoryService, InMemoryMemoryService, VertexAiMemoryBankService
from google.adk.sessions import BaseSessionService, DatabaseSessionService

from schemadoctor.config import get_settings
from schemadoctor.observability import get_logger
from schemadoctor.secrets import resolve_secret

_log = get_logger(__name__)


def session_db_url() -> str:
    """Resolve the (possibly Secret Manager backed) session database URL."""
    return resolve_secret(get_settings().session_db_url)


def build_session_service() -> BaseSessionService:
    url = session_db_url()
    _log.info("session_service_configured", backend=url.split(":", 1)[0])
    return DatabaseSessionService(db_url=url)


def build_memory_service() -> BaseMemoryService:
    settings = get_settings()
    if settings.agent_engine_id and settings.google_cloud_project:
        _log.info("memory_service_configured", backend="vertex_ai_memory_bank")
        return VertexAiMemoryBankService(
            project=settings.google_cloud_project,
            location="us-central1",
            agent_engine_id=settings.agent_engine_id,
        )
    _log.info("memory_service_configured", backend="in_memory")
    return InMemoryMemoryService()
