"""Strict Pydantic schemas shared by tools, sub-agents and tests.

Every tool returns a ``ToolResult``-shaped dict (``status`` + payload or a
guided ``error_message``) so the LLM always receives a predictable envelope and
can recover from failures without crashing the run.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class ToolStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"
    PENDING_CONFIRMATION = "pending_confirmation"
    BLOCKED_BY_POLICY = "blocked_by_policy"


class ToolResult(BaseModel):
    """Uniform envelope returned by every SchemaDoctor tool."""

    status: ToolStatus
    data: dict[str, Any] | list[Any] | None = None
    error_message: str | None = Field(
        default=None,
        description="Human/LLM readable description of what went wrong AND how to recover.",
    )

    @classmethod
    def ok(cls, data: dict[str, Any] | list[Any]) -> dict[str, Any]:
        return cls(status=ToolStatus.SUCCESS, data=data).model_dump(mode="json")

    @classmethod
    def error(cls, message: str, recovery: str) -> dict[str, Any]:
        return cls(status=ToolStatus.ERROR, error_message=f"{message} Recovery: {recovery}").model_dump(
            mode="json"
        )

    @classmethod
    def blocked(cls, message: str) -> dict[str, Any]:
        return cls(status=ToolStatus.BLOCKED_BY_POLICY, error_message=message).model_dump(mode="json")


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class SchemaFinding(BaseModel):
    """A single schema anti-pattern detected by the deterministic linter."""

    code: Literal[
        "MISSING_PRIMARY_KEY",
        "UNINDEXED_FOREIGN_KEY",
        "TEXT_TYPED_IDENTIFIER",
        "MISSING_TIMESTAMP_INDEX",
        "NULLABLE_FOREIGN_KEY",
        "WIDE_TABLE",
        "DUPLICATE_INDEX",
    ]
    table: str
    column: str | None = None
    severity: Severity
    message: str
    suggested_fix_sql: str | None = None


class SlowQueryEntry(BaseModel):
    """One entry of the (synthetic) slow query log, with literals redacted."""

    query_id: str
    normalized_sql: str
    mean_duration_ms: float = Field(ge=0)
    calls: int = Field(ge=1)
    rows_examined: int = Field(ge=0)


class QueryPlanStep(BaseModel):
    """One row of ``EXPLAIN QUERY PLAN`` output."""

    step_id: int
    parent_id: int
    detail: str


class ExplainResult(BaseModel):
    sql: str
    plan: list[QueryPlanStep]
    uses_full_table_scan: bool
    scanned_tables: list[str]


class IntakeClassification(BaseModel):
    """Structured output of the intake/triage classifier (router model)."""

    intent: Literal[
        "quick_question",  # answerable with a single read-only tool call
        "full_schema_review",  # run the multi-agent review pipeline
        "execute_migration",  # user wants to apply/drop something (HITL)
        "out_of_scope",
    ]
    tables_mentioned: list[str] = Field(default_factory=list)
    rationale: str = Field(max_length=300)


class MigrationReview(BaseModel):
    """Structured verdict produced by the migration critic in the refinement loop."""

    verdict: Literal["approve", "revise"]
    issues: list[str] = Field(default_factory=list)
    revised_sql: str | None = None

    @field_validator("issues")
    @classmethod
    def _issues_required_when_revising(cls, v: list[str], info: Any) -> list[str]:
        if info.data.get("verdict") == "revise" and not v:
            raise ValueError("'issues' must be non-empty when verdict is 'revise'")
        return v
