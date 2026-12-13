"""Bounded Snowflake access to physical Gold tables only."""

import os
import re
from contextlib import contextmanager

import snowflake.connector
from snowflake.connector import DictCursor

from agent import db

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _identifier(value):
    if not IDENTIFIER.fullmatch(value):
        raise ValueError("Expected a plain Snowflake identifier.")
    return '"' + value + '"'


@contextmanager
def connection():
    settings = {}
    for key in ("account", "user", "password", "role", "warehouse", "database", "schema"):
        value = os.environ.get("SNOWFLAKE_" + key.upper(), "").strip()
        if not value:
            raise ValueError(f"SNOWFLAKE_{key.upper()} is not configured.")
        settings[key] = value
    _identifier(settings["schema"])
    with snowflake.connector.connect(
        **settings, login_timeout=15, network_timeout=30,
        enable_server_session_keep_alive_auto_detection=False,
        session_parameters={"STATEMENT_TIMEOUT_IN_SECONDS": 10,
                            "STATEMENT_QUEUED_TIMEOUT_IN_SECONDS": 10,
                            "QUERY_TAG": "retail-agent-gold-only"},
    ) as conn:
        yield conn


def _rows(conn, sql, params=None, limit=None):
    with conn.cursor(DictCursor) as cursor:
        cursor.execute(sql, params)
        rows = cursor.fetchmany(limit) if limit else cursor.fetchall()
        return [{key.lower(): db._json_value(value) for key, value in row.items()} for row in rows]


def _catalog(conn):
    database = _identifier(os.environ["SNOWFLAKE_DATABASE"])
    rows = _rows(conn, f"""
        SELECT c.table_name, c.column_name, c.data_type
        FROM {database}.information_schema.columns c
        JOIN {database}.information_schema.tables t
          ON c.table_catalog=t.table_catalog AND c.table_schema=t.table_schema
         AND c.table_name=t.table_name
        WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE'
        ORDER BY c.table_name, c.ordinal_position
    """, (os.environ["SNOWFLAKE_SCHEMA"],))
    tables = {}
    for row in rows:
        tables.setdefault(row["table_name"], []).append(
            {"name": row["column_name"], "type": row["data_type"]})
    return tables


def _table(table, catalog):
    parts = table.split(".")
    if len(parts) != 2 or parts[0].upper() != os.environ["SNOWFLAKE_SCHEMA"].upper() or not IDENTIFIER.fullmatch(parts[1]):
        raise ValueError("Use a plain table name qualified with the configured Gold schema.")
    name = parts[1].upper()
    if name not in catalog:
        raise ValueError("Table is not an accessible physical Gold table.")
    return name


def describe_table(table=None):
    with connection() as conn:
        catalog = _catalog(conn)
    if table is None:
        return {"tables": [f"{os.environ['SNOWFLAKE_SCHEMA']}.{name}" for name in catalog]}
    name = _table(table, catalog)
    return {"table": table, "columns": [
        col for col in catalog[name] if col["name"].lower() not in db.PERSONAL_COLUMNS]}


def sample_values(table, column):
    if not IDENTIFIER.fullmatch(column) or column.lower() in db.PERSONAL_COLUMNS:
        raise ValueError("Use a plain, non-personal column name.")
    with connection() as conn:
        catalog = _catalog(conn)
        name = _table(table, catalog)
        column = column.upper()
        if column not in {col["name"] for col in catalog[name]}:
            raise ValueError("Column is not available in physical Gold tables.")
        quoted = _identifier(column)
        schema = _identifier(os.environ["SNOWFLAKE_SCHEMA"])
        rows = _rows(conn, f'SELECT DISTINCT {quoted} AS value FROM {schema}.{_identifier(name)} '
                     f'WHERE {quoted} IS NOT NULL ORDER BY {quoted} LIMIT {db.SAMPLE_LIMIT}')
    return {"table": table, "column": column, "values": [row["value"] for row in rows],
            "value_limit": db.SAMPLE_LIMIT, "possibly_truncated": len(rows) == db.SAMPLE_LIMIT}


def run(sql, tables):
    with connection() as conn:
        catalog = _catalog(conn)
        if not {name.upper() for name in tables} <= catalog.keys():
            raise ValueError("Only accessible physical Gold tables are allowed, not views.")
        return _rows(conn, sql, limit=db.ROW_LIMIT)


def data_revision():
    """Internal Gold-only fingerprint for cache invalidation, never business evidence.

    HASH_AGG detects updates/deletes as well as inserts. It is not cryptographic;
    WAREHOUSE_DATA_VERSION can force invalidation after an approved publication.
    """
    with connection() as conn:
        tables = _catalog(conn)
        if not tables:
            raise ValueError("No accessible physical tables in the configured Gold schema.")
        schema = _identifier(os.environ["SNOWFLAKE_SCHEMA"])
        queries = [f"SELECT '{name}' AS name, COUNT(*) AS n, HASH_AGG(*) AS fingerprint "
                   f"FROM {schema}.{_identifier(name)}" for name in tables]
        return sorted(_rows(conn, " UNION ALL ".join(queries)), key=lambda row: row["name"])
