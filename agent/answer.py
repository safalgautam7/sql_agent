"""Chat compatibility adapter; all callers use the same guarded execution path."""

from collections.abc import AsyncIterator

from agent.run_agent import run_agent
from app.contract import Answer


async def answer(question: str, chat_id: str, user: str) -> AsyncIterator[Answer]:
    async for turn in run_agent(question, chat_id, user):
        yield turn
