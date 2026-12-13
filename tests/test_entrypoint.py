import unittest
from unittest.mock import patch

from agent.answer import answer
from app.contract import Answer


class EntrypointTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_adapter_uses_shared_runner(self):
        seen = []
        async def fake(question, chat, user):
            seen.append((question, chat, user))
            yield Answer(text="shared path")
        with patch("agent.answer.run_agent", fake):
            results = [turn async for turn in answer("count", "chat", "owner")]
        self.assertEqual(results[-1].text, "shared path")
        self.assertEqual(seen, [("count", "chat", "owner")])
