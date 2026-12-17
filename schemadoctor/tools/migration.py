"""Migration tools. Everything that mutates the schema is a high-stakes action.

* ``validate_migration_sql`` dry-runs DDL inside a transaction that is always
  rolled back — safe, used by the critic loop.
* ``apply_schema_migration`` and ``drop_database_index`` are wrapped as
  ``FunctionTool(..., require_confirmation=...)`` in :mod:`schemadoctor.agent`
  so the runner **stops and asks the human** before executing. The confirmation
  predicate for ``drop_database_index`` encodes a business rule (only indexes on
  tables above a row threshold need approval); ``apply_schema_migration`` always
  requires approval.
"""

from __future__ import annotations

import re
import sqlite3
import time
from typing import Any

from google.adk.tools import ToolContext

from schemadoctor.config import get_settings
from schemadoctor.observability import get_logger, get_tracer
from schemadoctor.schemas import ToolResult
from schemadoctor.tools import database as db

_log = get_logger(__name__)
_tracer = get_tracer(__name__)

_ALLOWED_DDL = re.compile(r"^\s*(CREATE\s+(UNIQUE\s+)?INDEX|DROP\s+INDEX|ALTER\s+TABLE)\b", re.I)
# Enforced again by SqlPolicyPlugin; defence in depth.
FORBIDDEN_SQL = re.compile(r"\b(DROP\s+TABLE|TRUNCATE|DELETE\s+FROM|PRAGMA\s+writable_schema)\b", re.I)


def _check_ddl(sql: str) -> str | None:
    """Return an error string if ``sql`` is not an allowed single DDL statement."""
    body = sql.strip().rstrip(";")
    if ";" in body:
        return "Multiple statements detected; submit one DDL statement at a time."
    if FORBIDDEN_SQL.search(body):
        return "Destructive statements (DROP TABLE, TRUNCATE, DELETE) are never allowed."
    if not _ALLOWED_DDL.match(body):
        return "Only CREATE INDEX, DROP INDEX and ALTER TABLE statements are supported."
    return None


def validate_migration_sql(sql: str) -> dict[str, Any]:
    """Dry-run a DDL statement in a rolled-back transaction and report the outcome.

    Use this in the review loop to prove a migration is syntactically valid and
    targets existing objects before asking a human to apply it. Nothing is
    persisted: the transaction is always rolled back.

    Args:
        sql: One ``CREATE INDEX`` / ``DROP INDEX`` / ``ALTER TABLE`` statement.

    Returns:
        ToolResult dict. On success ``data`` is
        ``{"valid": true, "statement": str, "dry_run_ms": float}``. On a SQL error
        ``status`` is ``error`` and ``error_message`` explains what to fix.
    """
    if err := _check_ddl(sql):
        return ToolResult.error(err, "Rewrite the statement so it is a single allowed DDL.")
    body = sql.strip().rstrip(";")
    try:
        with _tracer.start_as_current_span("db.validate_migration"), db.connect(readonly=False) as conn:
            start = time.perf_counter()
            conn.execute("BEGIN")
            try:
                conn.execute(body)
            finally:
                conn.execute("ROLLBACK")
            elapsed = (time.perf_counter() - start) * 1000
    except sqlite3.Error as exc:
        return ToolResult.error(
            f"Dry run failed: {exc}.",
            "Check the table/index/column names with describe_table_schema and fix the SQL.",
        )
    except db.TargetDatabaseNotFound as exc:
        return ToolResult.error(str(exc), "Tell the user to seed the database, then retry.")
    return ToolResult.ok({"valid": True, "statement": body, "dry_run_ms": round(elapsed, 2)})


def apply_schema_migration(sql: str, reason: str, tool_context: ToolContext) -> dict[str, Any]:
    """Apply ONE validated DDL statement to the live database. Requires human approval.

    Only call this after ``validate_migration_sql`` succeeded and the user has
    explicitly asked to apply the change. The runtime pauses for confirmation
    before this function body executes.

    Args:
        sql: The exact statement that passed ``validate_migration_sql``.
        reason: One sentence explaining the expected benefit; stored in the audit trail.
        tool_context: Injected by ADK; used to record the change in session state.

    Returns:
        ToolResult dict. On success ``data`` is
        ``{"applied": true, "statement": str, "reason": str}``.
    """
    if err := _check_ddl(sql):
        return ToolResult.blocked(err)
    body = sql.strip().rstrip(";")
    try:
        with _tracer.start_as_current_span("db.apply_migration"), db.connect(readonly=False) as conn:
            conn.execute(body)
            conn.commit()
    except sqlite3.Error as exc:
        return ToolResult.error(
            f"Migration failed and was rolled back: {exc}.",
            "Run validate_migration_sql on a corrected statement before retrying.",
        )
    except db.TargetDatabaseNotFound as exc:
        return ToolResult.error(str(exc), "Tell the user to seed the database, then retry.")
    applied = list(tool_context.state.get("applied_migrations", []))
    applied.append({"sql": body, "reason": reason})
    tool_context.state["applied_migrations"] = applied
    _log.info("migration_applied", statement=body, reason=reason)
    return ToolResult.ok({"applied": True, "statement": body, "reason": reason})


def drop_database_index(index_name: str, reason: str, tool_context: ToolContext) -> dict[str, Any]:
    """Drop an index by name. Requires human approval on large tables.

    Use only for indexes the linter flagged as ``DUPLICATE_INDEX`` or that the user
    explicitly asked to remove. Approval is requested automatically when the
    owning table has more rows than the configured threshold.

    Args:
        index_name: Exact index name as shown by ``describe_table_schema``.
        reason: Why the index is safe to drop (e.g. "duplicate of idx_products_sku").
        tool_context: Injected by ADK; used to record the change in session state.

    Returns:
        ToolResult dict. On success ``data`` is ``{"dropped": true, "index_name": str}``.
    """
    if not db.is_identifier(index_name):
        return ToolResult.error(
            f"'{index_name}' is not a valid index identifier.",
            "Use an index name from describe_table_schema verbatim.",
        )
    try:
        with _tracer.start_as_current_span("db.drop_index"), db.connect(readonly=False) as conn:
            row = conn.execute(
                "SELECT tbl_name FROM sqlite_master WHERE type='index' AND name=?", (index_name,)
            ).fetchone()
            if row is None:
                return ToolResult.error(
                    f"Index '{index_name}' does not exist.",
                    "Call describe_table_schema on the table to list its indexes.",
                )
            conn.execute(f'DROP INDEX "{index_name}"')
            conn.commit()
    except sqlite3.Error as exc:
        return ToolResult.error(f"Could not drop index: {exc}.", "Check the name and retry once.")
    except db.TargetDatabaseNotFound as exc:
        return ToolResult.error(str(exc), "Tell the user to seed the database, then retry.")
    applied = list(tool_context.state.get("applied_migrations", []))
    applied.append({"sql": f"DROP INDEX {index_name}", "reason": reason})
    tool_context.state["applied_migrations"] = applied
    _log.info("index_dropped", index_name=index_name, table=row["tbl_name"], reason=reason)
    return ToolResult.ok({"dropped": True, "index_name": index_name, "table": row["tbl_name"]})


def index_drop_requires_confirmation(index_name: str, reason: str, **_: Any) -> bool:
    """Confirmation predicate: ask a human when the index's table is large.

    Small tables can be modified autonomously; anything at or above
    ``SCHEMADOCTOR_HITL_ROW_THRESHOLD`` rows pauses for approval. Unknown indexes
    default to requiring confirmation (fail closed).
    """
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT tbl_name FROM sqlite_master WHERE type='index' AND name=?", (index_name,)
            ).fetchone()
            if row is None:
                return True
            return db.row_count(conn, row["tbl_name"]) >= get_settings().hitl_row_threshold
    except Exception:  # noqa: BLE001 - fail closed
        return True
