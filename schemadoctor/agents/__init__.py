"""Agent graph for SchemaDoctor.

::

    schemadoctor_coordinator (router model)
    ├── [read-only tools for quick questions]
    ├── schema_review_pipeline            SequentialAgent
    │   ├── analysis_fan_out              ParallelAgent
    │   │   ├── schema_linter             worker model  -> state.schema_findings
    │   │   └── slow_query_profiler       worker model  -> state.query_profile
    │   ├── index_advisor                 planner model -> state.migration_plan
    │   ├── migration_refinement_loop     LoopAgent (generator / critic)
    │   │   ├── migration_writer          worker model  -> state.migration_sql
    │   │   ├── migration_critic          worker model  -> state.migration_review
    │   │   └── review_gate               escalates when verdict == approve
    │   └── plan_presenter                worker model  -> final answer
    └── migration_executor                worker model, HITL-gated tools

Model routing is deliberate: the cheapest model routes, Flash does tool-heavy
work, and Pro is reserved for the single planning step.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from google.adk.agents import BaseAgent, LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.adk.tools import FunctionTool
from google.genai import types

from schemadoctor import prompts
from schemadoctor.config import get_settings
from schemadoctor.observability import get_logger
from schemadoctor.schemas import MigrationReview
from schemadoctor.tools import (
    apply_schema_migration,
    describe_table_schema,
    drop_database_index,
    explain_query_plan,
    fetch_slow_query_log,
    index_drop_requires_confirmation,
    lint_schema_for_antipatterns,
    list_database_tables,
    validate_migration_sql,
)

_log = get_logger(__name__)
_settings = get_settings()

# Gemini safety settings applied to every model call (guardrail, not prompt text).
SAFETY_SETTINGS = [
    types.SafetySetting(
        category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
        threshold=types.HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
    ),
    types.SafetySetting(
        category=types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        threshold=types.HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
    ),
]
_GEN_CONFIG = types.GenerateContentConfig(temperature=0.2, safety_settings=SAFETY_SETTINGS)
_JSON_GEN_CONFIG = types.GenerateContentConfig(temperature=0.0, safety_settings=SAFETY_SETTINGS)


class ReviewGate(BaseAgent):
    """Ends the refinement loop once the critic approves the migration."""

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        review = ctx.session.state.get("migration_review") or {}
        verdict = review.get("verdict") if isinstance(review, dict) else None
        approved = verdict == "approve"
        _log.info("migration_review_gate", verdict=verdict, approved=approved)
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            actions=EventActions(escalate=approved),
        )


# --- Analysis workers (run in parallel, no chat history, Flash) ---------------
schema_linter = LlmAgent(
    name="schema_linter",
    model=_settings.worker_model,
    description="Lints every table for schema anti-patterns and summarises findings.",
    instruction=prompts.SCHEMA_LINTER_INSTRUCTION,
    tools=[lint_schema_for_antipatterns],
    include_contents="none",
    output_key="schema_findings",
    generate_content_config=_GEN_CONFIG,
)

slow_query_profiler = LlmAgent(
    name="slow_query_profiler",
    model=_settings.worker_model,
    description="Reads the slow query log and explains each query's plan.",
    instruction=prompts.QUERY_PROFILER_INSTRUCTION,
    tools=[fetch_slow_query_log, explain_query_plan],
    include_contents="none",
    output_key="query_profile",
    generate_content_config=_GEN_CONFIG,
)

analysis_fan_out = ParallelAgent(
    name="analysis_fan_out",
    description="Runs schema linting and slow-query profiling concurrently.",
    sub_agents=[schema_linter, slow_query_profiler],
)

# --- Planner (Pro) ----------------------------------------------------------
index_advisor = LlmAgent(
    name="index_advisor",
    model=_settings.planner_model,
    description="Synthesises lint findings and query profiles into a prioritised migration plan.",
    instruction=prompts.INDEX_ADVISOR_INSTRUCTION,
    tools=[describe_table_schema],
    include_contents="none",
    output_key="migration_plan",
    generate_content_config=_GEN_CONFIG,
)

# --- Generator / critic loop (Flash) ----------------------------------------
migration_writer = LlmAgent(
    name="migration_writer",
    model=_settings.worker_model,
    description="Writes and dry-run validates DDL statements from the plan.",
    instruction=prompts.MIGRATION_WRITER_INSTRUCTION,
    tools=[validate_migration_sql],
    include_contents="none",
    output_key="migration_sql",
    generate_content_config=_GEN_CONFIG,
)

migration_critic = LlmAgent(
    name="migration_critic",
    model=_settings.worker_model,
    description="Reviews proposed DDL and returns a structured approve/revise verdict.",
    instruction=prompts.MIGRATION_CRITIC_INSTRUCTION,
    include_contents="none",
    output_schema=MigrationReview,
    output_key="migration_review",
    generate_content_config=_JSON_GEN_CONFIG,
)

migration_refinement_loop = LoopAgent(
    name="migration_refinement_loop",
    description="Iterates writer -> critic until the migration is approved (max 3 rounds).",
    sub_agents=[migration_writer, migration_critic, ReviewGate(name="review_gate")],
    max_iterations=3,
)

plan_presenter = LlmAgent(
    name="plan_presenter",
    model=_settings.worker_model,
    description="Formats the approved plan and statements into the final user-facing answer.",
    instruction=prompts.PLAN_PRESENTER_INSTRUCTION,
    include_contents="none",
    output_key="review_summary",
    generate_content_config=_GEN_CONFIG,
)

schema_review_pipeline = SequentialAgent(
    name="schema_review_pipeline",
    description=(
        "Full database health review: lints the schema, profiles slow queries, "
        "produces a prioritised, critic-reviewed migration plan. Use when the user "
        "asks to review, audit, optimise or plan fixes for the database."
    ),
    sub_agents=[analysis_fan_out, index_advisor, migration_refinement_loop, plan_presenter],
)

# --- Executor with human-in-the-loop gates ----------------------------------
migration_executor = LlmAgent(
    name="migration_executor",
    model=_settings.worker_model,
    description=(
        "Applies a validated migration or drops an index after explicit human approval. "
        "Use only when the user asks to apply, execute, run or drop something."
    ),
    instruction=prompts.MIGRATION_EXECUTOR_INSTRUCTION,
    tools=[
        validate_migration_sql,
        explain_query_plan,
        describe_table_schema,
        FunctionTool(apply_schema_migration, require_confirmation=True),
        FunctionTool(drop_database_index, require_confirmation=index_drop_requires_confirmation),
    ],
    generate_content_config=_GEN_CONFIG,
)

# --- Coordinator ------------------------------------------------------------
schemadoctor_coordinator = LlmAgent(
    name="schemadoctor_coordinator",
    model=_settings.router_model,
    description="Entry point: answers quick schema questions and routes reviews and migrations.",
    global_instruction=prompts.GLOBAL_CONSTITUTION,
    instruction=prompts.COORDINATOR_INSTRUCTION,
    tools=[
        list_database_tables,
        describe_table_schema,
        explain_query_plan,
        fetch_slow_query_log,
        lint_schema_for_antipatterns,
    ],
    sub_agents=[schema_review_pipeline, migration_executor],
    generate_content_config=_GEN_CONFIG,
)
