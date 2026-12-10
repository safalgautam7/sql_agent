"""Generate SQL, execute it, then answer using warehouse results."""

import asyncio
import json
import os
from collections.abc import AsyncIterator

from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query

from agent import db
from agent.prompts import build_system_prompt
from agent.reply import SqlReply
from app.contract import Answer

CREDENTIALS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
RETRIES = 3


async def _request(prompt: str, options: ClaudeAgentOptions) -> ResultMessage:
    """Drain the SDK stream before checking errors so cleanup can finish."""
    result = None
    failed = False
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage) and message.error:
            failed = True
        elif isinstance(message, ResultMessage):
            result = message
            failed = failed or message.is_error
    if failed or result is None:
        raise RuntimeError("Claude did not complete the request.")
    options.resume = result.session_id
    return result


def _check_credentials() -> bool:
    """Drop blank credentials and report whether a usable one is left.
    option to chosee between api key and oauth token --> by default api key 
    """
    for name in CREDENTIALS:
        if not os.environ.get(name, "").strip():
            os.environ.pop(name, None)
    return any(name in os.environ for name in CREDENTIALS)
        

async def answer(question: str, chat_id: str, user: str) -> AsyncIterator[Answer]:
    """Retry failed SQL in the same session, then summarize the returned rows."""
    turn = Answer()
    if not _check_credentials():
        yield Answer(text="No Claude credential found. Set ANTHROPIC_API_KEY or "
                          "CLAUDE_CODE_OAUTH_TOKEN in `.env`.")
        return

    options = ClaudeAgentOptions(
        model=os.environ.get("CLAUDE_MODEL") or None,  # unset: the SDK's default model
        tools=[],  # chat only: no file, shell or web tools
        permission_mode="dontAsk",
        strict_mcp_config=True,  # no MCP servers from local config
        setting_sources=[],  # ignore local Claude settings and CLAUDE.md
        max_budget_usd=0.50,
        output_format={"type": "json_schema", "schema": SqlReply.model_json_schema()},
    )

    try:
        schema = await asyncio.to_thread(db.schema_context) if db.is_snowflake() else None
        options.system_prompt = build_system_prompt(schema)
        prompt = question
        # Initial attempt plus up to RETRIES repairs.
        for _ in range(RETRIES + 1):
            result = await _request(prompt, options)
            if result.structured_output is None:
                raise RuntimeError("Claude did not return structured output.")
            out = SqlReply.model_validate(result.structured_output)
            if not out.sql:
                turn.text = out.reply or "Claude returned an empty answer. Please try again."
                break
            if not options.resume:
                raise RuntimeError("Claude did not return a session ID.")
            try:
                rows = await asyncio.to_thread(db.run, out.sql)
            except db.DATABASE_ERRORS as exc:
                error = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                prompt = (
                    f"The query failed with this database error:\n{error}\n"
                    "Fix the SQL for the original question. Return the structured "
                    "SQL reply again, not a plain-text explanation."
                )
                continue
            turn.sql, turn.rows = out.sql, rows
            options.output_format = None
            prompt = (
                "The query returned these rows (at most 100):\n"
                f"{json.dumps(rows)}\n"
                "Answer the original question in one to three sentences, using only "
                "these numbers. State the period used. Do not invent missing values "
                "or infer totals from truncated results. Reply in plain text."
            )
            result = await _request(prompt, options)
            turn.text = result.result or ""
            if not turn.text:
                raise RuntimeError("Claude returned an empty summary.")
            break
        else:
            turn.text = (
                f"The query still failed after {RETRIES} retries. "
                "Please rephrase the question or check the warehouse schema and permissions."
            )
    except Exception as exc:  # show a readable reply instead of crashing the chat
        print(f"Claude request failed: {exc!r}", flush=True)
        turn.text = (
            "Couldn't finish this answer. Check Claude credentials, Snowflake "
            "connection settings and permissions, and the server logs."
        )
    yield turn
