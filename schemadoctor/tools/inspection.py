"""Read-only inspection tools exposed to the LLM.

All tools:
* have ``verb_object`` names that cannot be confused with one another,
* document every parameter and the return envelope,
* validate inputs with Pydantic / explicit checks,
* return ``ToolResult`` dicts with a recovery hint on failure instead of raising.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from schemadoctor.config import get_settings
from schemadoctor.observability import get_logger, get_tracer
from schemadoctor.redaction import redact_sql_literals
from schemadoctor.schemas import (
    ExplainResult,
    QueryPlanStep,
    SchemaFinding,
    Severity,
    SlowQueryEntry,
    ToolResult,
)
from schemadoctor.tools import database as db

_log = get_logger(__name__)
_tracer = get_tracer(__name__)

_SLOW_LOG_PATH = "data/slow_query_log.json"
_WIDE_TABLE_THRESHOLD = 20
_TIMESTAMP_COLUMNS = {"created_at", "updated_at", "occurred_at", "shipped_at"}


class _TableArgs(BaseModel):
    table_name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


def list_database_tables() -> dict[str, Any]:
    """List every user table in the target database with its row count.

    Use this first when you do not know which tables exist, or when the user
    asks for an overview of the database.

    Returns:
        ToolResult dict. On success ``data`` is
        ``{"tables": [{"name": str, "row_count": int}, ...]}``.
    """
    try:
        with db.connect() as conn:
            tables = [{"name": t, "row_count": db.row_count(conn, t)} for t in db.table_names(conn)]
        return ToolResult.ok({"tables": tables})
    except db.TargetDatabaseNotFound as exc:
        return ToolResult.error(str(exc), "Tell the user to seed the database, then retry.")


def describe_table_schema(table_name: str) -> dict[str, Any]:
    """Return the columns, indexes, foreign keys and row count of one table.

    Use this before recommending an index or migration so that the advice is
    grounded in the actual schema.

    Args:
        table_name: Exact table name (case-sensitive) as returned by
            ``list_database_tables``. Must be a bare identifier, no schema prefix.

    Returns:
        ToolResult dict. On success ``data`` contains ``table``, ``row_count``,
        ``columns`` (name, type, notnull, primary_key), ``indexes``
        (name, unique, columns) and ``foreign_keys`` (column, ref_table, ref_column).
    """
    try:
        args = _TableArgs(table_name=table_name)
    except ValidationError as exc:
        return ToolResult.error(
            f"Invalid table_name: {exc.errors()[0]['msg']}.",
            "Call list_database_tables and pass one of the returned names verbatim.",
        )
    try:
        with db.connect() as conn:
            if args.table_name not in db.table_names(conn):
                return ToolResult.error(
                    f"Table '{args.table_name}' does not exist.",
                    "Call list_database_tables to see valid names; check spelling and case.",
                )
            return ToolResult.ok(_describe(conn, args.table_name))
    except db.TargetDatabaseNotFound as exc:
        return ToolResult.error(str(exc), "Tell the user to seed the database, then retry.")


def _describe(conn: sqlite3.Connection, table: str) -> dict[str, Any]:
    cols = [
        {
            "name": r["name"],
            "type": r["type"] or "ANY",
            "notnull": bool(r["notnull"]),
            "primary_key": bool(r["pk"]),
        }
        for r in conn.execute(f'PRAGMA table_info("{table}")')
    ]
    indexes = []
    for idx in conn.execute(f'PRAGMA index_list("{table}")'):
        idx_cols = [c["name"] for c in conn.execute(f'PRAGMA index_info("{idx["name"]}")')]
        indexes.append({"name": idx["name"], "unique": bool(idx["unique"]), "columns": idx_cols})
    fks = [
        {"column": r["from"], "ref_table": r["table"], "ref_column": r["to"]}
        for r in conn.execute(f'PRAGMA foreign_key_list("{table}")')
    ]
    return {
        "table": table,
        "row_count": db.row_count(conn, table),
        "columns": cols,
        "indexes": indexes,
        "foreign_keys": fks,
    }


def explain_query_plan(sql: str) -> dict[str, Any]:
    """Run ``EXPLAIN QUERY PLAN`` for a read-only SELECT and flag full table scans.

    Use this to prove that a query is slow because of a missing index, and again
    after proposing an index to show the plan improvement. Only ``SELECT``
    statements are accepted; nothing is executed against real rows.

    Args:
        sql: A single SELECT statement. Literal values are allowed but will be
            redacted in logs.

    Returns:
        ToolResult dict. On success ``data`` matches ``ExplainResult``:
        ``sql``, ``plan`` (list of steps), ``uses_full_table_scan`` (bool) and
        ``scanned_tables`` (tables read with a full SCAN).
    """
    stripped = sql.strip().rstrip(";")
    if not re.match(r"^(SELECT|WITH)\b", stripped, re.IGNORECASE):
        return ToolResult.error(
            "Only SELECT/WITH statements can be explained.",
            "If you need to test a migration use validate_migration_sql instead.",
        )
    if ";" in stripped:
        return ToolResult.error("Multiple statements detected.", "Pass exactly one SELECT statement.")
    try:
        with _tracer.start_as_current_span("db.explain") as span, db.connect() as conn:
            span.set_attribute("db.statement", redact_sql_literals(stripped))
            rows = conn.execute(f"EXPLAIN QUERY PLAN {stripped}").fetchall()
    except sqlite3.Error as exc:
        return ToolResult.error(
            f"SQL error while explaining the query: {exc}.",
            "Fix the SQL (check table/column names via describe_table_schema) and retry.",
        )
    except db.TargetDatabaseNotFound as exc:
        return ToolResult.error(str(exc), "Tell the user to seed the database, then retry.")

    plan = [QueryPlanStep(step_id=r[0], parent_id=r[1], detail=r[3]) for r in rows]
    scanned = [
        m.group(1)
        for step in plan
        if (m := re.match(r"SCAN (\w+)", step.detail)) and not step.detail.endswith("INDEX")
    ]
    result = ExplainResult(
        sql=redact_sql_literals(stripped),
        plan=plan,
        uses_full_table_scan=bool(scanned),
        scanned_tables=scanned,
    )
    return ToolResult.ok(result.model_dump())


def fetch_slow_query_log(limit: int = 10, min_duration_ms: float = 0.0) -> dict[str, Any]:
    """Fetch the slowest recorded queries, with string literals redacted.

    Use this to find which queries are worth optimising. Literal values are
    replaced by ``?`` before the data leaves this tool, so no customer PII is
    ever shown to the model or written to logs.

    Args:
        limit: Maximum number of entries to return (1-50). Defaults to 10.
        min_duration_ms: Only return queries whose mean duration is at least this
            many milliseconds. Defaults to 0 (no filter).

    Returns:
        ToolResult dict. On success ``data`` is ``{"entries": [SlowQueryEntry, ...]}``
        sorted by ``mean_duration_ms`` descending.
    """
    if not 1 <= limit <= 50:
        return ToolResult.error("limit must be between 1 and 50.", "Retry with limit=10.")
    if min_duration_ms < 0:
        return ToolResult.error("min_duration_ms must be >= 0.", "Retry with min_duration_ms=0.")
    try:
        with open(_SLOW_LOG_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return ToolResult.error(
            f"Slow query log '{_SLOW_LOG_PATH}' not found.",
            "Tell the user to run `make seed` to generate the synthetic log.",
        )
    entries = [
        SlowQueryEntry(
            query_id=e["query_id"],
            normalized_sql=redact_sql_literals(e["sql"]),
            mean_duration_ms=e["mean_duration_ms"],
            calls=e["calls"],
            rows_examined=e["rows_examined"],
        )
        for e in raw
        if e["mean_duration_ms"] >= min_duration_ms
    ]
    entries.sort(key=lambda e: e.mean_duration_ms, reverse=True)
    return ToolResult.ok({"entries": [e.model_dump() for e in entries[:limit]]})


def lint_schema_for_antipatterns(table_name: str) -> dict[str, Any]:
    """Run deterministic schema checks on one table and return typed findings.

    Detects: missing primary key, un-indexed foreign keys, nullable foreign keys,
    TEXT columns holding numeric identifiers, un-indexed timestamp columns,
    duplicate indexes and overly wide tables. Use ``"*"`` to lint all tables.

    Args:
        table_name: A table name from ``list_database_tables``, or ``"*"``
            to lint every table.

    Returns:
        ToolResult dict. On success ``data`` is ``{"findings": [SchemaFinding, ...]}``
        where each finding has ``code``, ``table``, ``column``, ``severity``,
        ``message`` and an optional ``suggested_fix_sql``.
    """
    if table_name != "*":
        try:
            _TableArgs(table_name=table_name)
        except ValidationError:
            return ToolResult.error(
                f"Invalid table_name '{table_name}'.",
                "Use a name from list_database_tables or '*' for all tables.",
            )
    try:
        with _tracer.start_as_current_span("db.lint"), db.connect() as conn:
            names = db.table_names(conn)
            targets = names if table_name == "*" else [table_name]
            if table_name != "*" and table_name not in names:
                return ToolResult.error(
                    f"Table '{table_name}' does not exist.",
                    "Call list_database_tables to see valid names.",
                )
            findings: list[SchemaFinding] = []
            for t in targets:
                findings.extend(_lint_table(conn, t))
    except db.TargetDatabaseNotFound as exc:
        return ToolResult.error(str(exc), "Tell the user to seed the database, then retry.")
    _log.info("schema_lint_completed", tables=targets, finding_count=len(findings))
    return ToolResult.ok({"findings": [f.model_dump() for f in findings]})


def _lint_table(conn: sqlite3.Connection, table: str) -> list[SchemaFinding]:
    info = _describe(conn, table)
    findings: list[SchemaFinding] = []
    cols = info["columns"]
    indexed_first_cols = {idx["columns"][0] for idx in info["indexes"] if idx["columns"]}

    if not any(c["primary_key"] for c in cols):
        findings.append(
            SchemaFinding(
                code="MISSING_PRIMARY_KEY",
                table=table,
                severity=Severity.HIGH,
                message=(
                    f"Table {table} has no primary key; rows cannot be uniquely addressed. "
                    "Adding one requires a table rebuild (create new table, copy, rename) and is "
                    "out of scope for automatic migration; index the natural key meanwhile."
                ),
                suggested_fix_sql=(
                    f"CREATE INDEX idx_{table}_natural_key ON {table}({cols[0]['name']}, {cols[1]['name']});"
                )
                if len(cols) >= 2
                else None,
            )
        )
    for fk in info["foreign_keys"]:
        col = fk["column"]
        if col not in indexed_first_cols:
            findings.append(
                SchemaFinding(
                    code="UNINDEXED_FOREIGN_KEY",
                    table=table,
                    column=col,
                    severity=Severity.HIGH,
                    message=(
                        f"{table}.{col} references {fk['ref_table']} but has no index; "
                        "joins and lookups full-scan."
                    ),
                    suggested_fix_sql=f"CREATE INDEX idx_{table}_{col} ON {table}({col});",
                )
            )
        col_def = next((c for c in cols if c["name"] == col), None)
        if col_def and not col_def["notnull"] and not col_def["primary_key"]:
            findings.append(
                SchemaFinding(
                    code="NULLABLE_FOREIGN_KEY",
                    table=table,
                    column=col,
                    severity=Severity.MEDIUM,
                    message=f"{table}.{col} is a nullable foreign key; orphaned rows are possible.",
                )
            )
    for c in cols:
        if c["type"].upper() == "TEXT" and c["name"].endswith("_ref"):
            findings.append(
                SchemaFinding(
                    code="TEXT_TYPED_IDENTIFIER",
                    table=table,
                    column=c["name"],
                    severity=Severity.MEDIUM,
                    message=(
                        f"{table}.{c['name']} stores an identifier as TEXT; "
                        "comparisons are slow and type-unsafe."
                    ),
                )
            )
        if c["name"] in _TIMESTAMP_COLUMNS and c["name"] not in indexed_first_cols:
            if info["row_count"] >= get_settings().hitl_row_threshold:
                findings.append(
                    SchemaFinding(
                        code="MISSING_TIMESTAMP_INDEX",
                        table=table,
                        column=c["name"],
                        severity=Severity.MEDIUM,
                        message=(
                            f"{table}.{c['name']} is a timestamp on a large table with no index; "
                            "range scans are slow."
                        ),
                        suggested_fix_sql=f"CREATE INDEX idx_{table}_{c['name']} ON {table}({c['name']});",
                    )
                )
    seen: dict[tuple[str, ...], str] = {}
    for idx in info["indexes"]:
        key = tuple(idx["columns"])
        if key in seen:
            findings.append(
                SchemaFinding(
                    code="DUPLICATE_INDEX",
                    table=table,
                    column=",".join(key),
                    severity=Severity.LOW,
                    message=(
                        f"Index {idx['name']} duplicates {seen[key]}; it wastes write throughput and storage."
                    ),
                    suggested_fix_sql=f"DROP INDEX {idx['name']};",
                )
            )
        else:
            seen[key] = idx["name"]
    if len(cols) > _WIDE_TABLE_THRESHOLD:
        findings.append(
            SchemaFinding(
                code="WIDE_TABLE",
                table=table,
                severity=Severity.LOW,
                message=f"{table} has {len(cols)} columns; consider vertical partitioning.",
            )
        )
    return findings
