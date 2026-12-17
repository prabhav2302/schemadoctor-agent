"""Minimal local chat loop using the persistent session service.

Usage::

    uv run python -m scripts.chat "Which tables exist?"
    uv run python -m scripts.chat            # interactive

Tool confirmations (human-in-the-loop) are answered on the terminal.
"""

from __future__ import annotations

import asyncio
import sys
import uuid

from google.adk.runners import Runner
from google.adk.tools.tool_confirmation import ToolConfirmation
from google.adk.utils._function_call_names import REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
from google.genai import types

from schemadoctor.agent import app
from schemadoctor.services import build_memory_service, build_session_service

USER_ID = "local-dev"


async def _handle_confirmations(event) -> list[types.Part]:
    """Ask the human to approve pending tool calls; return confirmation parts.

    ADK emits an ``adk_request_confirmation`` function call whose args carry the
    original tool call; the reply must be a FunctionResponse with *that* call's
    id and a ``ToolConfirmation`` payload.
    """
    parts: list[types.Part] = []
    for fc in event.get_function_calls():
        if fc.name != REQUEST_CONFIRMATION_FUNCTION_CALL_NAME:
            continue
        original = (fc.args or {}).get("originalFunctionCall", {})
        print(f"\n⚠️  APPROVAL REQUIRED: {original.get('name')}({original.get('args')})")
        answer = input("Approve? (y/N): ").strip().lower() == "y"
        parts.append(
            types.Part(
                function_response=types.FunctionResponse(
                    id=fc.id,
                    name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                    response=ToolConfirmation(confirmed=answer).model_dump(mode="json"),
                )
            )
        )
    return parts


async def _send(runner: Runner, session_id: str, content: types.Content) -> None:
    pending: list[types.Part] = []
    async for event in runner.run_async(user_id=USER_ID, session_id=session_id, new_message=content):
        if any(fc.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME for fc in event.get_function_calls()):
            pending.extend(await _handle_confirmations(event))
        if event.content and event.content.parts and event.author != "user":
            for part in event.content.parts:
                if part.text and event.is_final_response():
                    print(f"\n[{event.author}] {part.text}")
    if pending:
        await _send(runner, session_id, types.Content(role="user", parts=pending))


async def main() -> None:
    session_service = build_session_service()
    runner = Runner(app=app, session_service=session_service, memory_service=build_memory_service())
    session = await session_service.create_session(
        app_name=app.name, user_id=USER_ID, session_id=str(uuid.uuid4())
    )
    print(f"session {session.id} (type 'exit' to quit)")
    if len(sys.argv) > 1:
        await _send(
            runner, session.id, types.Content(role="user", parts=[types.Part(text=" ".join(sys.argv[1:]))])
        )
        return
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in {"exit", "quit"}:
            break
        if text:
            await _send(runner, session.id, types.Content(role="user", parts=[types.Part(text=text)]))


if __name__ == "__main__":
    asyncio.run(main())
