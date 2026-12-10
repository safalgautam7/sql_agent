"""Local SDK tools; database logic can later be hosted by an external MCP server."""

import asyncio
import json

import psycopg
import sqlglot
from claude_agent_sdk import create_sdk_mcp_server, tool
from sqlglot import exp

from agent import db
from app.contract import Answer, Step

RETRIES = 3  # Total SQL attempts per question, including the first attempt.
TOOL_NAME = "mcp__warehouse__run_sql"


def _is_context_query(sql: str) -> bool:
    """Recognize validated load-metadata/constant queries, including CTEs.

    Unqualified CTE references are not physical warehouse tables. A query
    combining load metadata with business tables is a business-data query.
    """
    tree = sqlglot.parse_one(sql, read="postgres")
    tables = {(table.db, table.name) for table in tree.find_all(exp.Table) if table.db}
    return tables <= {("etl", "load_runs")}


def create_tools(turn: Answer):
    """Create isolated per-question tools and capture their activity for the caller."""
    attempts = 0
    has_business_result = False

    @tool(
        "run_sql",
        "Run a read-only PostgreSQL SELECT against the retail warehouse. Returns up to "
        "100 rows; aggregate in SQL and use LIMIT for rankings. Errors may be corrected "
        "within the three-attempt limit. Only documented, schema-qualified tables and "
        "non-personal columns are allowed.",
        {"sql": str},
    )
    async def run_sql(args):
        nonlocal attempts, has_business_result
        sql = args["sql"]
        step = Step(tool="run SQL", input=sql, full_input={"sql": sql})
        turn.steps.append(step)
        if attempts >= RETRIES:
            error = "SQL attempt limit reached. Explain that a working answer could not be obtained."
            step.done(error, ok=False)
            return {"content": [{"type": "text", "text": error}], "is_error": True}
        attempts += 1
        try:
            rows = await asyncio.to_thread(db.run, sql)
        except (psycopg.Error, ValueError) as exc:
            error = str(exc).splitlines()[0]
            step.done(error, ok=False)
            return {
                "content": [{"type": "text", "text": json.dumps({
                    "error": error, "attempts_remaining": RETRIES - attempts,
                })}],
                "is_error": True,
            }
        context_only = _is_context_query(sql)
        if not context_only or not has_business_result:
            turn.sql, turn.rows = sql, rows
        if not context_only:
            has_business_result = True
        payload = {"rows": rows, "row_limit": db.ROW_LIMIT,
                   "possibly_truncated": len(rows) == db.ROW_LIMIT}
        step.done(f"Returned {len(rows)} rows", output=payload)
        return {"content": [{"type": "text", "text": json.dumps(payload, allow_nan=False)}]}

    return create_sdk_mcp_server(name="warehouse", tools=[run_sql])
