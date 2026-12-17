"""Central, environment-driven configuration for SchemaDoctor.

All model identifiers, connection strings and feature flags live here so that
nothing is hard-coded in agent or tool modules. Values are read from the
environment (optionally via a local ``.env`` file). Secrets are never stored in
this file; see :mod:`schemadoctor.secrets` for Secret Manager resolution.
"""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the agent, resolved once per process."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Google Cloud / Vertex AI -------------------------------------------
    google_cloud_project: str | None = Field(default=None, alias="GOOGLE_CLOUD_PROJECT")
    google_cloud_location: str = Field(default="global", alias="GOOGLE_CLOUD_LOCATION")
    google_genai_use_vertexai: bool = Field(default=True, alias="GOOGLE_GENAI_USE_VERTEXAI")

    # --- Strategic model routing -------------------------------------------
    # Cheap + fast: intent routing, classification, short structured outputs.
    router_model: str = Field(default="gemini-3.5-flash-lite", alias="SCHEMADOCTOR_ROUTER_MODEL")
    # Balanced: tool-heavy workers (linting, profiling, writing/validating SQL).
    worker_model: str = Field(default="gemini-3.5-flash", alias="SCHEMADOCTOR_WORKER_MODEL")
    # Strongest reasoning: planning, trade-off analysis, final synthesis.
    planner_model: str = Field(default="gemini-3.1-pro-preview", alias="SCHEMADOCTOR_PLANNER_MODEL")

    # --- Persistence --------------------------------------------------------
    # Target database the agent inspects (synthetic toy shop DB by default).
    target_db_path: str = Field(default="data/shop.db", alias="SCHEMADOCTOR_TARGET_DB")
    # ADK session store. SQLite locally; Cloud SQL Postgres in production, e.g.
    # postgresql+asyncpg://user:pass@/db?host=/cloudsql/project:region:instance
    # May be a Secret Manager reference: sm://projects/<p>/secrets/<name>/versions/latest
    session_db_url: str = Field(
        default="sqlite+aiosqlite:///./.schemadoctor_sessions.db",
        alias="SCHEMADOCTOR_SESSION_DB_URL",
    )
    # Vertex AI Agent Engine id enables Memory Bank for long-term memory.
    agent_engine_id: str | None = Field(default=None, alias="SCHEMADOCTOR_AGENT_ENGINE_ID")

    # --- Context management -------------------------------------------------
    compaction_interval: int = Field(default=6, alias="SCHEMADOCTOR_COMPACTION_INTERVAL")
    compaction_overlap: int = Field(default=1, alias="SCHEMADOCTOR_COMPACTION_OVERLAP")
    compaction_token_threshold: int = Field(default=24_000, alias="SCHEMADOCTOR_COMPACTION_TOKENS")
    # Raw events kept un-compacted when the token threshold triggers compaction.
    compaction_event_retention: int = Field(default=8, alias="SCHEMADOCTOR_COMPACTION_RETENTION")

    # --- Observability ------------------------------------------------------
    export_traces_to_cloud: bool = Field(default=False, alias="SCHEMADOCTOR_TRACE_TO_CLOUD")
    log_level: str = Field(default="INFO", alias="SCHEMADOCTOR_LOG_LEVEL")
    # Use Cloud DLP (Sensitive Data Protection) for redaction instead of regex.
    use_cloud_dlp: bool = Field(default=False, alias="SCHEMADOCTOR_USE_CLOUD_DLP")

    # --- Policy -------------------------------------------------------------
    # Row count above which dropping an index requires explicit human approval.
    hitl_row_threshold: int = Field(default=1_000, alias="SCHEMADOCTOR_HITL_ROW_THRESHOLD")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings` singleton.

    The ``google-genai`` client reads its Vertex AI configuration straight from
    the process environment, so values loaded from ``.env`` are exported there
    (without overriding anything already set by the runtime).
    """
    settings = Settings()
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", str(settings.google_genai_use_vertexai).lower())
    os.environ.setdefault("GOOGLE_CLOUD_LOCATION", settings.google_cloud_location)
    if settings.google_cloud_project:
        os.environ.setdefault("GOOGLE_CLOUD_PROJECT", settings.google_cloud_project)
    return settings
