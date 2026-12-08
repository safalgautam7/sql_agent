"""Answer one question from the chat with Claude."""

import os
from collections.abc import AsyncIterator

from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query

from agent.prompts import SYSTEM_PROMPT
from agent.reply import SqlReply
from app.contract import Answer

CREDENTIALS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")


def _check_credentials() -> bool:
    """Drop blank credentials and report whether a usable one is left.
    option to chosee between api key and oauth token --> by default api key 
    """
    for name in CREDENTIALS:
        if not os.environ.get(name, "").strip():
            os.environ.pop(name, None)
    return any(name in os.environ for name in CREDENTIALS)
        

async def answer(question: str, chat_id: str, user: str) -> AsyncIterator[Answer]:
    """Write SQL without executing it and yield the formatted final answer."""
    turn = Answer()
    out = SqlReply()
    if not _check_credentials():
        yield Answer(text="No Claude credential found. Set ANTHROPIC_API_KEY or "
                          "CLAUDE_CODE_OAUTH_TOKEN in `.env`.")
        return

    options = ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT,
        model=os.environ.get("CLAUDE_MODEL") or None,  # unset: the SDK's default model
        tools=[],  # chat only: no file, shell or web tools
        permission_mode="dontAsk",
        strict_mcp_config=True,  # no MCP servers from local config
        setting_sources=[],  # ignore local Claude settings and CLAUDE.md
        max_budget_usd=0.50,
        output_format={"type": "json_schema", "schema": SqlReply.model_json_schema()},
    )

    failed = False
    try:
        # Read the stream to the end; leaving the loop early can break SDK cleanup.
        async for message in query(prompt=question, options=options):
            if isinstance(message, AssistantMessage):
                if message.error:
                    failed = True
            elif isinstance(message, ResultMessage):
                if message.is_error:
                    failed = True
                elif message.structured_output is not None:
                    out = SqlReply.model_validate(message.structured_output)
    except Exception as exc:  # show a readable reply instead of crashing the chat
        print(f"Claude request failed: {exc!r}", flush=True)
        failed = True

    if failed:
        turn.text = "Claude couldn't finish this answer. Check your credential in `.env` and the server logs."
    elif out.sql:
        turn.text = f"{out.explanation or ''}\n\n```sql\n{out.sql}\n```".strip()
    else:
        turn.text = out.reply or "Claude returned an empty answer. Please try again."
    yield turn
