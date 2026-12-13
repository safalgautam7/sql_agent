"""Bounded, read-only warehouse access, independent of the agent SDK."""

import os
import re
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal

import psycopg
import sqlglot
from psycopg import sql as pg_sql
from psycopg.rows import dict_row
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope
from agent.privacy import PRIVATE_KEYS

ROW_LIMIT = 100
STATEMENT_TIMEOUT_MS = 10_000
SAMPLE_LIMIT = 20
PERSONAL_COLUMNS = set(PRIVATE_KEYS)
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*\Z")
SAFE_FUNCTIONS = {
    "ABS", "AND", "AVG", "CASE", "CAST", "CEIL", "COALESCE", "CONCAT", "COUNT", "CURRENT_DATE",
    "DATE", "DATE_ADD", "DATE_SUB", "DATE_TRUNC", "DENSE_RANK", "EXTRACT",
    "FLOOR", "GREATEST", "IF", "LAG", "LEAD", "LEAST", "LOWER", "MAX", "MIN",
    "NULLIF", "OR", "RANK", "ROUND", "ROW_NUMBER", "STRING_AGG", "SUM", "TIME_TO_STR", "TRIM",
    "TIMESTAMP_TRUNC", "TS_OR_DS_TO_DATE", "UPPER",
}


# Only this fixed adapter query can access metadata. Model-generated SQL cannot.
# Views/foreign tables are excluded: a Gold view could otherwise read raw data.
# Also exclude inheritance trees containing non-Gold or foreign descendants.
CATALOG_SQL = """
WITH RECURSIVE descendants AS (
    SELECT inhparent AS root, inhrelid AS child FROM pg_catalog.pg_inherits
    UNION
    SELECT d.root, i.inhrelid
    FROM descendants d JOIN pg_catalog.pg_inherits i ON i.inhparent = d.child
)
SELECT c.relname AS table_name, a.attname AS column_name,
       pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
       a.attnum AS ordinal_position
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
WHERE n.nspname = 'gold' AND c.relkind IN ('r', 'p')
  AND a.attnum > 0 AND NOT a.attisdropped
  AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
  AND NOT EXISTS (
      SELECT 1 FROM descendants d
      JOIN pg_catalog.pg_class child ON child.oid = d.child
      JOIN pg_catalog.pg_namespace ns ON ns.oid = child.relnamespace
      WHERE d.root = c.oid AND (ns.nspname <> 'gold' OR child.relkind NOT IN ('r', 'p'))
  )
ORDER BY c.relname, a.attnum
"""


def backend() -> str:
    name = os.environ.get("WAREHOUSE_BACKEND", "postgres").strip().lower()
    if name not in {"postgres", "snowflake"}:
        raise ValueError("WAREHOUSE_BACKEND must be postgres or snowflake.")
    return name


def validate(sql: str) -> set[str]:
    """Reject unsafe SQL before connecting; return physical Gold table names."""
    try:
        statements = sqlglot.parse(sql, read=backend())
    except sqlglot.errors.ParseError as exc:
        raise ValueError(f"SQL could not be parsed as {backend()}.") from exc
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
        if isinstance(node, exp.Column) and node.name.lower() in PERSONAL_COLUMNS:
            raise ValueError("Customer personal data cannot be returned.")
        if isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count):
            raise ValueError("Select explicit non-personal columns, not *.")
    tables = set()
    for scope in traverse_scope(tree):
        # PostgreSQL can return an entire row with SELECT alias or CAST(alias AS text).
        # Disallow whole-row references, including aliases of subqueries and CTEs.
        aliases = set(scope.sources)
        for column in scope.columns:
            if column.name in aliases:
                raise ValueError("Whole-row references are not allowed; select explicit columns.")
        for source in scope.sources.values():
            if isinstance(source, exp.Table):
                schema = os.environ.get("SNOWFLAKE_SCHEMA", "GOLD") if backend() == "snowflake" else "gold"
                if source.catalog or source.db.lower() != schema.lower() or not isinstance(source.this, exp.Identifier):
                    raise ValueError("Use only schema-qualified physical Gold tables (gold.table_name).")
                if backend() == "snowflake":
                    for identifier in (source.args.get("db"), source.this):
                        if identifier.args.get("quoted") and identifier.name != identifier.name.upper():
                            raise ValueError("Quoted Snowflake table/schema identifiers must be uppercase.")
                tables.add(source.name)
    if not tables:
        raise ValueError("A data query must read at least one physical Gold table.")
    return tables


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


@contextmanager
def _connection():
    """Use least-privilege credentials plus bounded, read-only transactions."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise ValueError("DATABASE_URL is not configured.")
    with psycopg.connect(url, row_factory=dict_row, connect_timeout=5) as conn:
        conn.read_only = True
        conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_MS}ms'")
        conn.execute("SET LOCAL lock_timeout = '2000ms'")
        conn.execute("SET LOCAL search_path = pg_catalog")
        yield conn


def _catalog(conn) -> dict[str, list[dict]]:
    tables = {}
    for row in conn.execute(CATALOG_SQL).fetchall():
        tables.setdefault(row["table_name"], []).append({
            "name": row["column_name"],
            "type": row["data_type"],
        })
    return tables


def _table_name(table: str) -> str:
    parts = table.split(".")
    if len(parts) != 2 or parts[0] != "gold" or not IDENTIFIER.fullmatch(parts[1]):
        raise ValueError("Use a plain, schema-qualified Gold table name, for example gold.dim_item.")
    return parts[1]


def describe_table(table: str | None = None) -> dict:
    """Read current physical Gold tables/columns; never return personal columns."""
    if backend() == "snowflake":
        from agent import snowflake_db
        return snowflake_db.describe_table(table)
    name = _table_name(table) if table is not None else None
    with _connection() as conn:
        tables = _catalog(conn)
    if name is None:
        return {"tables": [f"gold.{name}" for name in tables]}
    if name not in tables:
        raise ValueError("Table is not an accessible physical Gold table.")
    return {
        "table": table,
        "columns": [column for column in tables[name] if column["name"].lower() not in PERSONAL_COLUMNS],
    }


def sample_values(table: str, column: str) -> dict:
    """Return up to 20 distinct, non-null values using safely quoted identifiers."""
    if backend() == "snowflake":
        from agent import snowflake_db
        return snowflake_db.sample_values(table, column)
    name = _table_name(table)
    if not IDENTIFIER.fullmatch(column) or column.lower() in PERSONAL_COLUMNS:
        raise ValueError("Use a plain, non-personal column name.")
    with _connection() as conn:
        tables = _catalog(conn)
        if name not in tables or column not in {item["name"] for item in tables[name]}:
            raise ValueError("Table or column is not available in physical Gold tables.")
        query = pg_sql.SQL(
            "SELECT DISTINCT {column} AS value FROM {table} "
            "WHERE {column} IS NOT NULL ORDER BY {column} LIMIT %s"
        ).format(column=pg_sql.Identifier(column), table=pg_sql.Identifier("gold", name))
        values = [_json_value(row["value"]) for row in conn.execute(query, (SAMPLE_LIMIT,)).fetchall()]
    return {"table": table, "column": column, "values": values, "value_limit": SAMPLE_LIMIT,
            "possibly_truncated": len(values) == SAMPLE_LIMIT}


def run(sql: str) -> list[dict]:
    """Execute one validated SELECT using only live physical Gold tables."""
    from agent.guards import audit
    try:
        tables = validate(sql)
    except ValueError:
        audit("sql", sql, "SQL policy rejected the query")
        raise
    audit("sql", sql)
    if backend() == "snowflake":
        from agent import snowflake_db
        return snowflake_db.run(sql, tables)
    with _connection() as conn:
        if not tables <= _catalog(conn).keys():
            raise ValueError("Use describe_table: only accessible physical Gold tables are allowed, not views.")
        with conn.cursor(name="agent_rows") as cursor:
            cursor.execute(sql)
            return [_json_value(row) for row in cursor.fetchmany(ROW_LIMIT)]


def data_revision():
    """Fixed internal curated-data fingerprint; never exposed as answer rows."""
    if backend() == "snowflake":
        from agent.snowflake_db import data_revision as snowflake_revision
        return snowflake_revision()
    with _connection() as conn:
        result = []
        for name in sorted(_catalog(conn)):
            query = pg_sql.SQL(
                "SELECT COUNT(*) AS n, COALESCE(SUM(hashtextextended(t::text, 0)::numeric), 0) AS fingerprint "
                "FROM {} AS t"
            ).format(pg_sql.Identifier("gold", name))
            result.append({"name": name, **_json_value(conn.execute(query).fetchone())})
        return result
