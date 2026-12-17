"""Unit tests for the deterministic tool layer (no LLM calls)."""

from __future__ import annotations

from types import SimpleNamespace

from schemadoctor.schemas import ToolStatus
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


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(state={})


def test_list_database_tables_returns_row_counts():
    result = list_database_tables()
    assert result["status"] == ToolStatus.SUCCESS.value
    names = {t["name"]: t["row_count"] for t in result["data"]["tables"]}
    assert names["orders"] == 50_000
    assert "customers" in names


def test_describe_table_schema_includes_indexes_and_fks():
    data = describe_table_schema("orders")["data"]
    assert any(c["name"] == "customer_id" for c in data["columns"])
    assert data["foreign_keys"][0]["ref_table"] == "customers"


def test_describe_unknown_table_returns_guided_error():
    result = describe_table_schema("does_not_exist")
    assert result["status"] == ToolStatus.ERROR.value
    assert "list_database_tables" in result["error_message"]


def test_describe_rejects_injection_like_identifier():
    result = describe_table_schema('orders"; DROP TABLE orders; --')
    assert result["status"] == ToolStatus.ERROR.value


def test_explain_query_plan_detects_full_scan():
    data = explain_query_plan("SELECT * FROM orders WHERE customer_id = 1")["data"]
    assert data["uses_full_table_scan"] is True
    assert data["scanned_tables"] == ["orders"]


def test_explain_query_plan_redacts_literals_and_rejects_writes():
    data = explain_query_plan("SELECT id FROM customers WHERE email = 'a@b.com'")["data"]
    assert "a@b.com" not in data["sql"]
    assert explain_query_plan("DELETE FROM orders")["status"] == ToolStatus.ERROR.value


def test_fetch_slow_query_log_redacts_pii():
    entries = fetch_slow_query_log(limit=10)["data"]["entries"]
    joined = " ".join(e["normalized_sql"] for e in entries)
    assert "@example.com" not in joined
    assert "+1-555" not in joined
    assert entries[0]["mean_duration_ms"] >= entries[-1]["mean_duration_ms"]


def test_fetch_slow_query_log_validates_limit():
    assert fetch_slow_query_log(limit=0)["status"] == ToolStatus.ERROR.value


def test_lint_finds_seeded_antipatterns():
    findings = lint_schema_for_antipatterns("*")["data"]["findings"]
    codes = {(f["code"], f["table"]) for f in findings}
    assert ("UNINDEXED_FOREIGN_KEY", "orders") in codes
    assert ("MISSING_PRIMARY_KEY", "order_items") in codes
    assert ("DUPLICATE_INDEX", "products") in codes
    assert ("TEXT_TYPED_IDENTIFIER", "shipments") in codes
    assert ("WIDE_TABLE", "audit_log") in codes


def test_validate_migration_sql_dry_run_does_not_persist():
    sql = "CREATE INDEX idx_orders_customer_id ON orders(customer_id)"
    assert validate_migration_sql(sql)["data"]["valid"] is True
    # second dry run must still succeed => first one was rolled back
    assert validate_migration_sql(sql)["data"]["valid"] is True


def test_validate_migration_sql_blocks_destructive_statements():
    for sql in ("DROP TABLE orders", "DELETE FROM orders", "TRUNCATE orders"):
        assert validate_migration_sql(sql)["status"] == ToolStatus.ERROR.value


def test_apply_schema_migration_records_audit_trail(fresh_target_db):
    ctx = _ctx()
    result = apply_schema_migration(
        "CREATE INDEX idx_orders_customer_id ON orders(customer_id)", "speed up lookups", ctx
    )
    assert result["status"] == ToolStatus.SUCCESS.value
    assert ctx.state["applied_migrations"][0]["reason"] == "speed up lookups"
    plan = explain_query_plan("SELECT * FROM orders WHERE customer_id = 1")["data"]
    assert plan["uses_full_table_scan"] is False


def test_apply_schema_migration_is_blocked_for_destructive_sql():
    assert apply_schema_migration("DROP TABLE orders", "x", _ctx())["status"] == (
        ToolStatus.BLOCKED_BY_POLICY.value
    )


def test_drop_index_confirmation_predicate_depends_on_table_size():
    assert index_drop_requires_confirmation("idx_products_sku_dup", "dup") is False  # 500 rows
    assert index_drop_requires_confirmation("idx_order_items_order", "x") is True  # 120k rows
    assert index_drop_requires_confirmation("missing_index", "x") is True  # fail closed


def test_drop_database_index_unknown_name_is_guided_error():
    result = drop_database_index("nope_idx", "test", _ctx())
    assert result["status"] == ToolStatus.ERROR.value
    assert "describe_table_schema" in result["error_message"]
