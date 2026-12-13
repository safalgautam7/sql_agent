import json
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.server import app
from app.contract import Answer


class HttpTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        environment = patch.dict("os.environ", {"AGENT_STATE_DIR": root.name})
        environment.start()
        self.addCleanup(environment.stop)

    def test_ui_sse_identity_and_done_frame(self):
        owners = []
        async def fake_answer(question, chat, owner):
            owners.append(owner)
            yield Answer(text="Verified", rows=[{"n": 12}])
        with patch("app.server.answer", fake_answer), TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            for forged in ("alice", "bob"):
                response = client.post("/api/ask", json={"question": "Count", "chat_id": "chat", "user": forged})
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/event-stream", response.headers["content-type"])
                self.assertIn("event: done", response.text)
                self.assertEqual(json.loads(response.text.splitlines()[0][6:])["rows"], [{"n": 12}])
            self.assertEqual(owners[0], owners[1])
            self.assertTrue(owners[0].startswith("browser:"))
            with TestClient(app) as stranger:
                stranger.post("/api/ask", json={"question": "Count", "chat_id": "chat", "user": "alice"})
            self.assertNotEqual(owners[0], owners[-1])

    def test_request_limits(self):
        with TestClient(app) as client:
            response = client.post("/api/ask", json={"question": "", "chat_id": "chat"})
            self.assertEqual(response.status_code, 422)
            response = client.post("/api/ask", json={"question": "x" * 8001, "chat_id": "chat"})
            self.assertEqual(response.status_code, 422)
