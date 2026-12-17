"""Secure secret resolution.

No credential is ever hard-coded. Model access uses Application Default
Credentials (Vertex AI). Connection strings may be given either directly via
environment variables (local development with ``.env``) or as a Secret Manager
reference ``sm://projects/<project>/secrets/<name>[/versions/<v>]`` which is
resolved at start-up with the runtime service account's identity.
"""

from __future__ import annotations

from functools import lru_cache

_SM_PREFIX = "sm://"


@lru_cache(maxsize=16)
def resolve_secret(value: str) -> str:
    """Return ``value`` itself, or the Secret Manager payload it points to."""
    if not value.startswith(_SM_PREFIX):
        return value
    from google.cloud import secretmanager  # lazy: only needed in cloud deployments

    name = value[len(_SM_PREFIX) :]
    if "/versions/" not in name:
        name = f"{name}/versions/latest"
    client = secretmanager.SecretManagerServiceClient()
    response = client.access_secret_version(request={"name": name})
    return response.payload.data.decode("utf-8")
