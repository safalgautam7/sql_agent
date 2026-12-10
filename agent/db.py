"""Bounded, read-only warehouse access, independent of the agent SDK."""

import os
from datetime import date, datetime, time
from decimal import Decimal

import psycopg
import sqlglot
from psycopg.rows import dict_row
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

ROW_LIMIT = 100
STATEMENT_TIMEOUT_MS = 10_000
TABLES = {
    ("gold", "fact_sales"), ("gold", "dim_date"), ("gold", "dim_item"),
    ("gold", "dim_location"), ("gold", "dim_customer"), ("etl", "load_runs"),
}
SAFE_FUNCTIONS = {
    "ABS", "AND", "AVG", "CASE", "CAST", "CEIL", "COALESCE", "CONCAT", "COUNT", "CURRENT_DATE",
    "DATE", "DATE_ADD", "DATE_SUB", "DATE_TRUNC", "DENSE_RANK", "EXTRACT",
    "FLOOR", "GREATEST", "IF", "LAG", "LEAD", "LEAST", "LOWER", "MAX", "MIN",
    "NULLIF", "OR", "RANK", "ROUND", "ROW_NUMBER", "SUM", "TIME_TO_STR", "TRIM",
    "TIMESTAMP_TRUNC", "TS_OR_DS_TO_DATE", "UPPER",
}


def validate(sql: str) -> None:
    """Reject non-queries, unknown relations and unsafe SQL before connecting."""
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except sqlglot.errors.ParseError as exc:
        raise ValueError("SQL could not be parsed as PostgreSQL.") from exc
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise ValueError("Only one read-only SELECT query is allowed.")
    tree = statements[0]
    for node in tree.walk():
        if isinstance(node, (exp.DML, exp.DDL, exp.Into, exp.Lock, exp.Command)):
            raise ValueError("Data changes, SELECT INTO and locking are not allowed.")
        if isinstance(node, exp.Func):
            name = node.name.upper() if isinstance(node, exp.Anonymous) else node.sql_name()
            if name not in SAFE_FUNCTIONS or isinstance(node.parent, exp.Dot):
                raise ValueError(f"Function {name} is not allowed.")
        if isinstance(node, exp.Column) and node.name.lower() in {"full_name", "email", "phone"}:
            raise ValueError("Customer personal data cannot be returned.")
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source, exp.Table):
                if source.catalog or (source.db, source.name) not in TABLES:
                    raise ValueError("Use only documented, schema-qualified warehouse tables.")
                if source.name == "dim_customer" and any(
                    isinstance(item, exp.Star) and not isinstance(item.parent, exp.Count)
                    for item in tree.walk()
                ):
                    raise ValueError("Select explicit non-personal customer columns, not *.")


def _json_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    return value


def run(sql: str) -> list[dict]:
    """Execute one SELECT in a read-only transaction and return at most 100 rows.

    DATABASE_URL must also identify a least-privilege, read-only database role.
    A server-side cursor bounds fetching even when the SQL has no LIMIT.
    """
    validate(sql)
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise ValueError("DATABASE_URL is not configured.")
    with psycopg.connect(url, row_factory=dict_row, connect_timeout=5) as conn:
        conn.read_only = True
        conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_MS}ms'")
        conn.execute("SET LOCAL lock_timeout = '2000ms'")
        conn.execute("SET LOCAL search_path = pg_catalog")
        with conn.cursor(name="agent_rows") as cursor:
            cursor.execute(sql)
            return [_json_value(row) for row in cursor.fetchmany(ROW_LIMIT)]
