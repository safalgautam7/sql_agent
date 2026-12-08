"""Answer one question from the chat with Claude."""

import os
from collections.abc import AsyncIterator

from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock, query
from claude_agent_sdk.types import StreamEvent

from app.contract import Answer

# SYSTEM_PROMPT = "You are a helpful assistant. Answer the user's question clearly and concisely."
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
    """Yield the answer as it grows; the UI redraws on every yield."""
    if not _check_credentials():
        yield Answer(text="No Claude credential found. Set ANTHROPIC_API_KEY or "
                          "CLAUDE_CODE_OAUTH_TOKEN in `.env`.")
        return

    options = ClaudeAgentOptions(
        # system_prompt=SYSTEM_PROMPT,
        model=os.environ.get("CLAUDE_MODEL") or None,  # unset: the SDK's default model
        tools=[],  # chat only: no file, shell or web tools
        strict_mcp_config=True,  # no MCP servers from local config
        setting_sources=[],  # ignore local Claude settings and CLAUDE.md
        max_turns=1,
        include_partial_messages=True,  # needed for token-by-token streaming
    )

    text = ""
    streamed = False
    failed = False
    try:
        # Read the stream to the end; leaving the loop early can break SDK cleanup.
        async for message in query(prompt=question, options=options):
            if isinstance(message, StreamEvent):
                event = message.event
                if event.get("type") == "content_block_delta" and event["delta"].get("type") == "text_delta":
                    text += event["delta"]["text"]
                    streamed = True
                    yield Answer(text=text)
            elif isinstance(message, AssistantMessage):
                if message.error:
                    failed = True
                elif not streamed:  # fallback if no partial events arrived
                    text += "".join(b.text for b in message.content if isinstance(b, TextBlock))
                    if text:
                        yield Answer(text=text)
            elif isinstance(message, ResultMessage) and message.is_error:
                failed = True
    except Exception as exc:  # show a readable reply instead of crashing the chat
        print(f"Claude request failed: {exc!r}", flush=True)
        failed = True

    if failed:
        notice = "Claude couldn't finish this answer. Check your credential in `.env` and the server logs."
        yield Answer(text=f"{text}\n\n{notice}" if text else notice)
    elif not text:
        yield Answer(text="Claude returned an empty answer. Please try again.")