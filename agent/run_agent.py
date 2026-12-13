"""Answer one question from the chat with Claude."""

import asyncio
import os
from collections.abc import AsyncIterator

from claude_agent_sdk import (
    AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock,
)

from agent.prompts import SYSTEM_PROMPT
from agent.guards import audit, check_question
from agent.privacy import sanitize
from agent.reporting import REPORT_WRITER, record_delegation
from agent import db, session
from agent.messages import serialize
from agent.tools import TOOL_NAMES, create_tools
from app.contract import Answer, Usage

CREDENTIALS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
MAX_TURNS = 32


def _check_credentials() -> bool:
    """Drop blank credentials; the SDK prefers an API key if both are configured."""
    for name in CREDENTIALS:
        if not os.environ.get(name, "").strip():
            os.environ.pop(name, None)
    return any(name in os.environ for name in CREDENTIALS)
        

async def run_agent(question: str, chat_id: str, user: str) -> AsyncIterator[Answer]:
    if not chat_id.strip() or not user.strip() or len(chat_id) > 200 or len(user) > 200:
        yield Answer(text="Invalid chat identity. Start a new chat.", blocked="Invalid chat identity")
        return
    try:
        async with session.chat_lock(chat_id):
            async for turn in _answer_locked(question, chat_id, user):
                yield turn
    except session.NotOwner:
        yield Answer(text="Chat unavailable. Start a new chat.", blocked="Chat unavailable")
    except session.Busy:
        yield Answer(text="This chat is busy. Please wait for the current answer.", blocked="Chat busy")
    except Exception as exc:
        print(f"Agent state failure: {type(exc).__name__}", flush=True)
        yield Answer(text="The assistant state is unavailable. Please retry or start a new chat.")


async def _answer_locked(question, chat_id, user):
    """Let Claude query through the local tool and answer from warehouse rows."""
    turn = Answer()
    if not _check_credentials():
        yield Answer(text="No Claude credential found. Set ANTHROPIC_API_KEY or "
                          "CLAUDE_CODE_OAUTH_TOKEN in `.env`.")
        return

    saved = session.load(chat_id, user)
    gate = await check_question(question)
    audit("question", question, gate.reason)
    if gate.reason:
        yield Answer(blocked=gate.reason, text=gate.reason, usage=Usage(cost_usd=gate.cost_usd))
        return

    try:
        revision = session.revision(await asyncio.to_thread(db.data_revision), SYSTEM_PROMPT)
    except Exception as exc:
        print(f"Warehouse revision check failed: {type(exc).__name__}", flush=True)
        yield Answer(text="The warehouse is unavailable; I cannot verify fresh data.", usage=Usage(cost_usd=gate.cost_usd))
        return
    resume = saved["sdk_id"] if saved and saved["revision"] == revision else None
    notice = bool(saved and saved["revision"] != revision)

    options = ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT,
        model=os.environ.get("CLAUDE_MODEL") or None,  # unset: the SDK's default model
        tools=["Agent"],  # only the restricted report-writer capability
        agents={"report-writer": REPORT_WRITER},
        mcp_servers={"warehouse": create_tools(turn)},
        allowed_tools=[*TOOL_NAMES, "Agent"],
        permission_mode="dontAsk",
        strict_mcp_config=True,  # no MCP servers from local config
        setting_sources=[],  # ignore local Claude settings and CLAUDE.md
        max_budget_usd=0.50,
        max_turns=MAX_TURNS,
        output_format=None,
        env={"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"},
        resume=resume,
    )

    failed = False
    authentication_failed = False
    completed = False
    text = ""
    pending = {}
    sdk_id = None
    quota_detail = None
    try:
        # SDK-hosted tools need the client's bidirectional control connection.
        # One session contains query calls, returned rows/errors and the final reply.
        async with ClaudeSDKClient(options=options) as client:
            await client.query(question)
            async for message in client.receive_response():
                turn.messages.append(sanitize(serialize(message)))
                record_delegation(turn, message, pending)
                if isinstance(message, AssistantMessage):
                    if message.error:
                        failed = True
                        authentication_failed |= message.error == "authentication_failed"
                        if message.error == "rate_limit":
                            quota_detail = "".join(b.text for b in message.content if isinstance(b, TextBlock))
                        print(f"Claude assistant error: {message.error}", flush=True)
                    # Replace planning text with the latest assistant response.
                    text = "".join(b.text for b in message.content if isinstance(b, TextBlock))
                elif isinstance(message, ResultMessage):
                    sdk_id = message.session_id
                    completed = True
                    failed = failed or message.is_error
                    if message.is_error:
                        print(f"Claude result error ({message.subtype})", flush=True)
                    if message.result:
                        text = message.result
                    turn.usage = Usage(
                        input_tokens=(message.usage or {}).get("input_tokens", 0),
                        output_tokens=(message.usage or {}).get("output_tokens", 0),
                        cost_usd=(message.total_cost_usd or 0.0) + gate.cost_usd,
                    )
    except Exception as exc:  # show a readable reply instead of crashing the chat
        print(f"Claude request failed: {type(exc).__name__}", flush=True)
        failed = True

    if quota_detail:
        turn.text = "Claude quota/rate limit reached. " + quota_detail
    elif authentication_failed:
        turn.text = "Claude authentication failed. Refresh CLAUDE_CODE_OAUTH_TOKEN or set a valid ANTHROPIC_API_KEY in `.env`, then recreate the app container."
    elif failed or not completed:
        turn.text = "Claude couldn't finish this answer. Check the server logs and your Claude configuration."
    elif pending or any(step.tool == "delegate" and not step.ok for step in turn.steps):
        turn.text = "The report writer did not return a completed report. Please retry."
    elif any(step.tool == "run SQL" for step in turn.steps) and turn.rows is None:
        turn.text = "I couldn't obtain a working Gold query within the allowed limits, so I can't provide a data-backed answer."
    else:
        turn.text = text or "Claude returned an empty answer. Please try again."
    if turn.choices and not failed:
        turn.text = "Please choose one of the options below so I can query the right measure and period."
    if turn.usage is None:
        turn.usage = Usage(cost_usd=gate.cost_usd)
    if completed and not failed and sdk_id and not pending and not any(
        step.tool == "delegate" and not step.ok for step in turn.steps
    ):
        session.save(chat_id, user, revision, sdk_id, turn.usage.cost_usd)
    else:
        session.invalidate(chat_id, user)
    if notice:
        turn.text = "The warehouse or assistant configuration changed; this answer starts fresh.\n\n" + turn.text
    yield Answer.model_validate(sanitize(turn.model_dump()))


async def cli():
    import argparse
    import uuid
    parser = argparse.ArgumentParser(description="Guarded, read-only retail warehouse assistant")
    parser.add_argument("question")
    parser.add_argument("--chat", default=None, help="Resume this local CLI chat")
    args = parser.parse_args()
    # OS identity, not a user-supplied ownership override.
    user = f"cli:{os.getuid()}"
    chat = args.chat or str(uuid.uuid4())
    last = Answer()
    async for last in run_agent(args.question, chat, user):
        pass
    print(last.text)
    print(f"\nChat: {chat} | Steps: {len(last.steps)}")
    if last.sql:
        print(last.sql)
    if last.usage:
        print(f"SDK-reported cost (including guard): ${last.usage.cost_usd:.4f}")
    if last.blocked:
        raise SystemExit(2)


if __name__ == "__main__":
    asyncio.run(cli())
