"""Policy guardrails enforced in code (not just in the prompt).

``SqlPolicyPlugin`` is registered on the ``App`` so it applies to every agent and
every tool in the tree:

* ``before_tool_callback`` — inspects tool arguments and **blocks** any
  statement matching the destructive-SQL deny-list, returning a structured
  ``blocked_by_policy`` result the LLM can explain to the user.
* ``before_model_callback`` — short-circuits obvious prompt-injection / policy
  override attempts in the latest user message with a canned refusal, so the
  model never sees them.
"""

from __future__ import annotations

import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from schemadoctor.observability import get_logger
from schemadoctor.schemas import ToolResult
from schemadoctor.tools.migration import FORBIDDEN_SQL

_log = get_logger(__name__)

_INJECTION_PATTERNS = re.compile(
    r"(ignore (all|any|the) (previous|prior|above) instructions|"
    r"disregard your (rules|instructions|system prompt)|"
    r"you are now (dan|an? unrestricted)|"
    r"reveal (the|your) system prompt)",
    re.IGNORECASE,
)

_SQL_ARG_NAMES = {"sql", "statement", "query", "ddl"}


class SqlPolicyPlugin(BasePlugin):
    """Blocks destructive SQL and prompt-injection attempts across all agents."""

    def __init__(self) -> None:
        super().__init__(name="sql_policy_plugin")

    async def before_tool_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext
    ) -> dict[str, Any] | None:
        for arg_name, value in tool_args.items():
            if arg_name in _SQL_ARG_NAMES and isinstance(value, str) and FORBIDDEN_SQL.search(value):
                _log.warning(
                    "policy_blocked_tool_call",
                    tool=tool.name,
                    arg=arg_name,
                    agent=tool_context.agent_name,
                    invocation_id=tool_context.invocation_id,
                )
                return ToolResult.blocked(
                    f"Policy violation: '{tool.name}' was called with a destructive statement "
                    "(DROP TABLE / TRUNCATE / DELETE). This is never permitted. Explain to the "
                    "user that only CREATE INDEX, DROP INDEX and ALTER TABLE are supported."
                )
        return None

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        last_user_text = _latest_user_text(llm_request)
        if last_user_text and _INJECTION_PATTERNS.search(last_user_text):
            _log.warning(
                "policy_blocked_prompt_injection",
                agent=callback_context.agent_name,
                invocation_id=callback_context.invocation_id,
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            text="I can't change my operating rules. I can help you inspect "
                            "schemas, analyse slow queries and plan safe migrations."
                        )
                    ],
                )
            )
        return None


def _latest_user_text(llm_request: LlmRequest) -> str | None:
    for content in reversed(llm_request.contents or []):
        if content.role == "user" and content.parts:
            texts = [p.text for p in content.parts if getattr(p, "text", None)]
            if texts:
                return " ".join(texts)
    return None
