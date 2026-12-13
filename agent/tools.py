"""In-process MCP tools for live, strictly Gold-only warehouse access."""

import asyncio
import json
from typing import Annotated

import psycopg
from snowflake.connector.errors import Error as SnowflakeError
from claude_agent_sdk import ToolAnnotations, create_sdk_mcp_server, tool

from agent import db
from agent.privacy import redact_text, sanitize
from app.contract import Answer, Step

MAX_TOOL_CALLS = 40
MAX_SQL_FAILURES = 5
TOOL_NAME = "mcp__warehouse__run_sql"
TOOL_NAMES = [
    "mcp__warehouse__describe_table",
    "mcp__warehouse__sample_values",
    TOOL_NAME,
    "mcp__warehouse__ask_user",
]
READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)


def classify_error(exc):
    code, state = getattr(exc, "errno", None), str(getattr(exc, "sqlstate", "") or "")
    if isinstance(exc, ValueError):
        return "validation", "Use approved tables, explicit non-personal columns and one SELECT."
    if code == 604 or state == "57014":
        return "timeout", "Narrow the period or aggregate more; do not repeat the same costly query."
    if code == 2003 or state == "42501":
        return "access_or_missing_object", "Check live object names and role grants; do not bypass permissions."
    if state.startswith("08"):
        return "connection", "Warehouse connection unavailable; check configuration or retry later."
    return "database", "Inspect live columns and correct SQL within the failure allowance."


def create_tools(turn: Answer):
    """Create isolated counters and tools; successful lookups do not use retries."""
    calls = 0
    sql_failures = 0
    lock = asyncio.Lock()

    async def invoke(name, args, operation):
        nonlocal calls, sql_failures
        # Serialize tool activity so parallel model calls cannot exceed budgets.
        async with lock:
            safe_args = sanitize(args)
            step = Step(tool=name, input=safe_args.get("sql") or ", ".join(safe_args.values()),
                        full_input=safe_args)
            turn.steps.append(step)
            try:
                if turn.choices:
                    raise ValueError("Clarification is pending. End the turn and wait for the user's choice.")
                if calls >= MAX_TOOL_CALLS:
                    raise ValueError("Tool call limit reached. Explain which work could not be completed.")
                calls += 1
                if name == "run SQL" and sql_failures >= MAX_SQL_FAILURES:
                    raise ValueError("SQL failure limit reached. Do not invent a data-backed answer.")
                try:
                    result = await asyncio.to_thread(operation)
                except (psycopg.Error, SnowflakeError, ValueError):
                    if name == "run SQL":
                        sql_failures += 1
                    raise
            except (psycopg.Error, SnowflakeError, ValueError) as exc:
                summary = redact_text((str(exc).splitlines() or [type(exc).__name__])[0])
                kind, hint = classify_error(exc)
                payload = {
                    "error": summary,
                    "kind": kind, "hint": hint,
                    "sql_failures_remaining": max(0, MAX_SQL_FAILURES - sql_failures),
                    "tool_calls_remaining": max(0, MAX_TOOL_CALLS - calls),
                }
                step.done(summary, output=payload, ok=False)
                return _response(summary, payload, error=True)

            result = sanitize(result)
            if name == "run SQL":
                turn.sql, turn.rows = safe_args["sql"], result
                payload = {"rows": result, "row_limit": db.ROW_LIMIT,
                           "possibly_truncated": len(result) == db.ROW_LIMIT}
                summary = f"Returned {len(result)} rows from Gold"
            elif name == "describe_table":
                payload = result
                summary = (f"{len(result['columns'])} non-personal columns in {result['table']}"
                           if "columns" in result else f"{len(result['tables'])} physical Gold tables")
            else:
                payload = result
                summary = f"{len(result['values'])} distinct values from {result['table']}.{result['column']}"
            step.done(summary, output=payload)
            return _response(summary, payload)

    @tool(
        "describe_table",
        "Inspect the live Gold schema before writing SQL. With no table, list accessible "
        "physical Gold tables; with a table, return its non-personal columns and warehouse "
        "types. Views, foreign tables, raw/staging/ingestion tables are never exposed.",
        {"type": "object", "properties": {
            "table": {"type": "string", "description": "Optional schema-qualified table; use the exact name from discovery"},
        }, "additionalProperties": False},
        READ_ONLY,
    )
    async def describe_table(args):
        return await invoke("describe_table", args, lambda: db.describe_table(args.get("table")))

    @tool(
        "sample_values",
        "Check actual label spellings before filtering Gold data. Return up to 20 distinct "
        "non-null values of one non-personal column. Accepts plain identifiers only. "
        "Sampling does not replace an aggregate query or overwrite its selected result.",
        {
            "table": Annotated[str, "A schema-qualified physical Gold table returned by describe_table"],
            "column": Annotated[str, "One plain non-personal column in that table, for example department"],
        },
        READ_ONLY,
    )
    async def sample_values(args):
        return await invoke("sample_values", args, lambda: db.sample_values(args["table"], args["column"]))

    @tool(
        "run_sql",
        "Run one read-only warehouse SELECT using only physical Gold tables discovered "
        "with describe_table. Returns at most 100 rows. Aggregate and calculate final metrics "
        "in SQL, using CTEs for consolidated results. Use explicit non-personal columns. "
        "Multiple successful queries are allowed; errors can be corrected within five SQL "
        "failures and forty total tool calls. Never query raw, staging, ingestion or ETL tables.",
        {"sql": Annotated[str, "One SELECT in the configured warehouse dialect with Gold-qualified tables"]},
        READ_ONLY,
    )
    async def run_sql(args):
        return await invoke("run SQL", args, lambda: db.run(args["sql"]))

    @tool(
        "ask_user",
        "Ask a clarifying question with two or three standalone choices, then end this turn.",
        {"type": "object", "properties": {
            "question": {"type": "string", "minLength": 1, "maxLength": 300},
            "choices": {"type": "array", "minItems": 2, "maxItems": 3,
                        "items": {"type": "string", "minLength": 1, "maxLength": 500}},
        }, "required": ["question", "choices"], "additionalProperties": False},
        READ_ONLY,
    )
    async def ask_user(args):
        nonlocal calls
        args = sanitize(args)
        async with lock:
            if calls >= MAX_TOOL_CALLS:
                return _response("Tool call limit reached", {}, error=True)
            calls += 1
            turn.choices = list(args["choices"])
            step = Step(tool="ask_user", input=args["question"], full_input=args)
            step.done("Clarification requested", output={"choices": turn.choices})
            turn.steps.append(step)
            return _response("Choices shown", {"instruction": "End the turn and wait for a choice."})

    return create_sdk_mcp_server(name="warehouse", tools=[describe_table, sample_values, run_sql, ask_user])


def _response(summary: str, payload: dict, error: bool = False) -> dict:
    """Every model-visible tool output starts with a readable one-line summary."""
    result = {"content": [{"type": "text", "text": summary + "\n" + json.dumps(payload, allow_nan=False)}]}
    if error:
        result["is_error"] = True
    return result
