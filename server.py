"""Production HTTP entrypoint (Cloud Run).

Wraps ADK's FastAPI app with the project's persistent session store, memory
service and Cloud Trace export. Equivalent to::

    adk api_server --session_service_uri=$SCHEMADOCTOR_SESSION_DB_URL \
        --trace_to_cloud --with_ui .

but with Secret Manager resolution for the session URL and no CLI flags to
forget. Run locally with ``make serve`` and open http://localhost:8080/dev-ui/.
"""

from __future__ import annotations

import os
from pathlib import Path

import uvicorn
from google.adk.cli.fast_api import get_fast_api_app

from schemadoctor.config import get_settings
from schemadoctor.observability import setup_observability
from schemadoctor.services import session_db_url

setup_observability()
settings = get_settings()

AGENTS_DIR = str(Path(__file__).resolve().parent)

memory_uri = f"agentengine://{settings.agent_engine_id}" if settings.agent_engine_id else None

app = get_fast_api_app(
    agents_dir=AGENTS_DIR,
    session_service_uri=session_db_url(),
    memory_service_uri=memory_uri,
    web=True,
    trace_to_cloud=settings.export_traces_to_cloud,
    otel_to_cloud=settings.export_traces_to_cloud,
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8080")),
    allow_origins=["*"],
)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
