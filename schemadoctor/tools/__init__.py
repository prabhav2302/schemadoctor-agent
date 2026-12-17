"""Tool package for SchemaDoctor."""

from schemadoctor.tools.inspection import (
    describe_table_schema,
    explain_query_plan,
    fetch_slow_query_log,
    lint_schema_for_antipatterns,
    list_database_tables,
)
from schemadoctor.tools.migration import (
    apply_schema_migration,
    drop_database_index,
    index_drop_requires_confirmation,
    validate_migration_sql,
)

__all__ = [
    "apply_schema_migration",
    "describe_table_schema",
    "drop_database_index",
    "explain_query_plan",
    "fetch_slow_query_log",
    "index_drop_requires_confirmation",
    "lint_schema_for_antipatterns",
    "list_database_tables",
    "validate_migration_sql",
]
