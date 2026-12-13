import unittest
from unittest.mock import patch

from agent import db
from agent.privacy import sanitize
from app.contract import Answer
from test_agent import local_tools, payload


class PrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_values_and_numbers(self):
        raw = [{"FULL_NAME": "Synthetic Person", "notes": "test@example.com +977 9801234567",
                "email": "secret@example.com", "amount": 9801234567.12, "date": "2026-12-13"}]
        safe = sanitize(raw)
        self.assertEqual(safe[0]["FULL_NAME"], "[PRIVATE]")
        self.assertEqual(safe[0]["notes"], "[EMAIL] [PHONE]")
        self.assertEqual(safe[0]["amount"], raw[0]["amount"])
        self.assertEqual(safe[0]["date"], "2026-12-13")
        self.assertEqual(raw[0]["FULL_NAME"], "Synthetic Person")

    async def test_no_pii_in_rows_steps_or_mcp_payload(self):
        turn = Answer()
        handler = local_tools(turn)["run_sql"].handler
        with patch("agent.tools.db.run", return_value=[{"notes": "test@example.com", "phone_number": "9801234567"}]):
            result = await handler({"sql": "SELECT notes FROM gold.fact_sales"})
        for rendered in (str(result), turn.model_dump_json()):
            self.assertNotIn("test@example.com", rendered)
            self.assertNotIn("9801234567", rendered)
        self.assertEqual(payload(result)["rows"][0]["phone_number"], "[PRIVATE]")

    async def test_sampling_and_errors_are_sanitized(self):
        turn = Answer()
        tools = local_tools(turn)
        with patch("agent.tools.db.sample_values", return_value={"table": "gold.fact_sales", "column": "notes",
                                                                "values": ["test@example.com"]}):
            result = await tools["sample_values"].handler({"table": "gold.fact_sales", "column": "notes"})
            self.assertNotIn("test@example.com", str(result))
        with patch("agent.tools.db.run", side_effect=ValueError("bad test@example.com")):
            result = await tools["run_sql"].handler({"sql": "SELECT notes FROM gold.fact_sales"})
            self.assertNotIn("test@example.com", str(result))

    async def test_personal_columns_rejected_with_aliases(self):
        for column in ("customer_name", "email_address", "mobile_number", "password"):
            with self.subTest(column=column), self.assertRaises(ValueError):
                db.validate(f"SELECT {column} AS harmless FROM gold.fact_sales")
