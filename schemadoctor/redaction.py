"""PII redaction applied before anything is logged, traced or stored in memory.

Two backends:

* ``RegexRedactor`` (default) — zero-dependency scrubbing of emails, phone
  numbers, credit-card-like numbers and SQL string literals that look like PII.
* ``CloudDlpRedactor`` — Google Cloud Sensitive Data Protection
  ``deidentify_content`` with ``ReplaceWithInfoTypeConfig``; enabled with
  ``SCHEMADOCTOR_USE_CLOUD_DLP=true``.

The same ``redact_text`` / ``redact_obj`` entry points are used by the structlog
processor, the intent/outcome audit plugin and the memory consolidation plugin,
so there is a single choke-point for sensitive data.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from schemadoctor.config import get_settings

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)\+?\d{1,2}[\s.-]?(?:\(?\d{3}\)?[\s.-]?)?\d{3,4}[\s.-]\d{4}(?!\d)")
_CARD = re.compile(r"\b(?:\d[ -]?){13,16}\b")
_SQL_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")

REDACTED_KEYS = {"email", "phone", "full_name", "password", "token", "api_key", "secret"}


class Redactor(Protocol):
    def redact(self, text: str) -> str: ...


class RegexRedactor:
    """Fast local redactor. Good enough for logs; DLP is preferred in prod."""

    def redact(self, text: str) -> str:
        text = _EMAIL.sub("[EMAIL]", text)
        text = _CARD.sub("[CARD_NUMBER]", text)
        text = _PHONE.sub("[PHONE]", text)
        return text


class CloudDlpRedactor:
    """Redacts with Cloud DLP; falls back to regex if the API call fails."""

    INFO_TYPES = ("EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD_NUMBER", "PERSON_NAME")

    def __init__(self, project: str) -> None:
        from google.cloud import dlp_v2  # imported lazily; optional dependency path

        self._client = dlp_v2.DlpServiceClient()
        self._parent = f"projects/{project}"
        self._fallback = RegexRedactor()

    def redact(self, text: str) -> str:
        try:
            response = self._client.deidentify_content(
                request={
                    "parent": self._parent,
                    "inspect_config": {"info_types": [{"name": t} for t in self.INFO_TYPES]},
                    "deidentify_config": {
                        "info_type_transformations": {
                            "transformations": [
                                {"primitive_transformation": {"replace_with_info_type_config": {}}}
                            ]
                        }
                    },
                    "item": {"value": text},
                }
            )
            return response.item.value
        except Exception:  # noqa: BLE001 - never let redaction failures break the agent
            return self._fallback.redact(text)


_redactor: Redactor | None = None


def get_redactor() -> Redactor:
    global _redactor
    if _redactor is None:
        settings = get_settings()
        if settings.use_cloud_dlp and settings.google_cloud_project:
            _redactor = CloudDlpRedactor(settings.google_cloud_project)
        else:
            _redactor = RegexRedactor()
    return _redactor


def redact_text(text: str) -> str:
    """Redact PII from a free-text string."""
    return get_redactor().redact(text)


def redact_sql_literals(sql: str) -> str:
    """Replace every SQL string literal with ``?`` so query logs never leak values."""
    return _SQL_STRING_LITERAL.sub("?", sql)


def redact_obj(obj: Any) -> Any:
    """Recursively redact strings inside dicts/lists; mask known sensitive keys."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in REDACTED_KEYS else redact_obj(v)) for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj
