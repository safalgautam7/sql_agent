import asyncio
import tempfile
import unittest
from unittest.mock import patch

from agent import session
from app.identity import browser_owner


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        environment = patch.dict("os.environ", {"AGENT_STATE_DIR": self.root.name})
        environment.start()
        self.addCleanup(environment.stop)

    async def test_ownership_revision_and_cost(self):
        self.assertIsNone(session.load("chat", "alice"))
        session.save("chat", "alice", "v1", "sdk-1", 0.01)
        self.assertEqual(session.load("chat", "alice")["sdk_id"], "sdk-1")
        with self.assertRaises(session.NotOwner):
            session.load("chat", "bob")
        with self.assertRaises(session.NotOwner):
            session.save("chat", "bob", "v2", "sdk-2", 10)
        session.save("chat", "alice", "v2", "sdk-2", 0.02)
        self.assertAlmostEqual(session.load("chat", "alice")["cost_usd"], 0.03)
        session.invalidate("chat", "alice")
        self.assertIsNone(session.load("chat", "alice")["sdk_id"])

    async def test_same_chat_serialized_and_other_chat_independent(self):
        async with session.chat_lock("one"):
            async with session.chat_lock("two", timeout=0):
                pass
            with self.assertRaises(session.Busy):
                async with session.chat_lock("one", timeout=0):
                    self.fail("overlapping chat acquired lock")
        async with session.chat_lock("one", timeout=0):
            pass

    async def test_lock_released_on_cancellation(self):
        ready = asyncio.Event()
        async def hold():
            async with session.chat_lock("chat"):
                ready.set()
                await asyncio.Event().wait()
        task = asyncio.create_task(hold())
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        async with session.chat_lock("chat", timeout=0):
            pass

    async def test_signed_identity_and_tampering(self):
        owner, cookie = browser_owner(None)
        self.assertEqual(browser_owner(cookie), (owner, cookie))
        other, _ = browser_owner(cookie[:-1] + ("0" if cookie[-1] != "0" else "1"))
        self.assertNotEqual(owner, other)

    async def test_prompt_and_publication_revision_changes(self):
        first = session.revision("data1", "prompt")
        self.assertNotEqual(first, session.revision("data2", "prompt"))
        self.assertNotEqual(first, session.revision("data1", "new prompt"))
