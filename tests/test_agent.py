"""Agent/tool tests without API calls or a running warehouse."""

import json
import unittest
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import patch

import psycopg
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from agent.answer import answer
from agent.db import _json_value, run, validate
from agent.tools import RETRIES, TOOL_NAME, create_tools
from app.contract import Answer


def local_tool(turn):
    with patch("agent.tools.create_sdk_mcp_server", side_effect=lambda **kw: kw):
        return create_tools(turn)["tools"][0].handler


class DatabaseTests(unittest.TestCase):
    def test_accepts_selects_ctes_and_metrics(self):
        for sql in (
            "SELECT SUM(gross_sales_amount - discount_amount) FROM gold.fact_sales",
            "WITH days AS (SELECT calendar_date FROM gold.dim_date) SELECT * FROM days",
            "SELECT date_trunc('month', MAX(loaded_at)) FROM etl.load_runs",
            "SELECT COUNT(*) FROM gold.dim_customer",
            "SELECT SUM(units) FROM gold.fact_sales WHERE date_key > 20260101 AND units < 0",
        ):
            with self.subTest(sql=sql):
                validate(sql)

    def test_rejects_unsafe_queries_before_connecting(self):
        for sql in (
            "DELETE FROM gold.fact_sales",
            "SELECT 1; SELECT 2",
            "SELECT 1 INTO gold.new_table",
            "WITH gone AS (DELETE FROM gold.fact_sales RETURNING *) SELECT * FROM gone",
            "SELECT * FROM gold.fact_sales FOR UPDATE",
            "SELECT * FROM pg_catalog.pg_authid",
            "SELECT pg_sleep(10)",
            "SELECT pg_catalog.sum(units) FROM gold.fact_sales",
            "SELECT email FROM gold.dim_customer",
            "SELECT c.* FROM gold.dim_customer c",
        ):
            with self.subTest(sql=sql), patch("agent.db.psycopg.connect") as connect:
                with self.assertRaises(ValueError):
                    run(sql)
                connect.assert_not_called()

    def test_json_values(self):
        self.assertEqual(_json_value({
            "amount": Decimal("123.45"), "date": date(2026, 7, 1),
            "time": time(12, 30), "nested": [datetime(2026, 7, 1, 12, 30)],
        }), {"amount": 123.45, "date": "2026-07-01", "time": "12:30:00",
             "nested": ["2026-07-01T12:30:00"]})

    def test_read_only_timeout_and_bounded_fetch(self):
        with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                patch("agent.db.psycopg.connect") as connect:
            conn = connect.return_value.__enter__.return_value
            cursor = conn.cursor.return_value.__enter__.return_value
            cursor.fetchmany.return_value = [{"amount": Decimal("12.5")}]
            self.assertEqual(run("SELECT 1"), [{"amount": 12.5}])
            self.assertTrue(conn.read_only)
            cursor.fetchmany.assert_called_once_with(100)
            self.assertTrue(any("statement_timeout" in str(c) for c in conn.execute.call_args_list))


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_result_selection(self):
        business = "SELECT SUM(units) AS units FROM gold.fact_sales"
        newer = "SELECT SUM(units) AS units FROM gold.fact_sales WHERE date_key > 20260101"
        metadata = "SELECT MAX(loaded_at) AS last_load FROM etl.load_runs"
        metadata_cte = "WITH loads AS (SELECT loaded_at FROM etl.load_runs) SELECT MAX(loaded_at) FROM loads"
        mixed = "SELECT SUM(units), (SELECT MAX(loaded_at) FROM etl.load_runs) FROM gold.fact_sales"
        for queries, selected in (
            ([business, metadata], 0),
            ([business, metadata_cte], 0),
            ([business, "SELECT CURRENT_DATE"], 0),
            ([metadata, business], 1),
            ([metadata], 0),
            ([business, newer], 1),
            ([business, mixed], 1),
        ):
            with self.subTest(queries=queries):
                turn = Answer()
                handler = local_tool(turn)
                rows = [[{"result": index}] for index in range(len(queries))]
                with patch("agent.tools.db.run", side_effect=rows):
                    for index, sql in enumerate(queries):
                        result = await handler({"sql": sql})
                        self.assertEqual(json.loads(result["content"][0]["text"])["rows"], rows[index])
                self.assertEqual(turn.sql, queries[selected])
                self.assertEqual(turn.rows, rows[selected])
                self.assertEqual(len(turn.steps), len(queries))

    async def test_error_recovery_and_result_capture(self):
        turn = Answer()
        handler = local_tool(turn)
        with patch("agent.tools.db.run", side_effect=[
            psycopg.errors.UndefinedColumn("missing column\nSQL details"), [{"net_sales": 123.0}],
        ]):
            error = await handler({"sql": "SELECT bad"})
            result = await handler({"sql": "SELECT good"})
        self.assertTrue(error["is_error"])
        self.assertEqual(json.loads(error["content"][0]["text"])["error"], "missing column")
        self.assertNotIn("is_error", result)
        self.assertEqual(turn.sql, "SELECT good")
        self.assertEqual(turn.rows, [{"net_sales": 123.0}])
        self.assertEqual([step.ok for step in turn.steps], [False, True])

    async def test_attempt_limit_and_request_isolation(self):
        handler = local_tool(Answer())
        with patch("agent.tools.db.run", side_effect=ValueError("invalid SQL")) as execute:
            for _ in range(RETRIES + 1):
                result = await handler({"sql": "bad"})
            self.assertEqual(execute.call_count, RETRIES)
            self.assertIn("limit reached", result["content"][0]["text"])
            await local_tool(Answer())({"sql": "bad"})
            self.assertEqual(execute.call_count, RETRIES + 1)


class AnswerTests(unittest.IsolatedAsyncioTestCase):
    async def test_data_and_exhausted_attempt_answers(self):
        class Client:
            def __init__(self, options):
                self.handler = options.mcp_servers["warehouse"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def query(self, question):
                pass

            async def receive_response(self):
                for _ in range(RETRIES):
                    result = await self.handler({"sql": "SELECT SUM(units) FROM gold.fact_sales"})
                    if not result.get("is_error"):
                        break
                yield AssistantMessage(content=[TextBlock(text="Net units were 12.")], model="test")
                yield ResultMessage(subtype="success", duration_ms=0, duration_api_ms=0,
                                    is_error=False, num_turns=2, session_id="test")

        for fails in (False, True):
            with self.subTest(fails=fails), \
                    patch("agent.answer._check_credentials", return_value=True), \
                    patch("agent.answer.create_tools", side_effect=local_tool), \
                    patch("agent.answer.ClaudeSDKClient", Client), \
                    patch("agent.tools.db.run", side_effect=ValueError("bad") if fails else None,
                          return_value=[{"units": 12}]):
                turns = [turn async for turn in answer("Units?", "chat", "user")]
            if fails:
                self.assertIn("couldn't obtain a working query", turns[-1].text)
                self.assertNotIn("12", turns[-1].text)
                self.assertEqual(len(turns[-1].steps), RETRIES)
            else:
                self.assertEqual(turns[-1].text, "Net units were 12.")
                self.assertEqual(turns[-1].rows, [{"units": 12}])
                self.assertTrue(turns[-1].sql)

    async def test_missing_credentials(self):
        with patch("agent.answer._check_credentials", return_value=False):
            turns = [turn async for turn in answer("Sales?", "chat", "user")]
        self.assertIn("No Claude credential", turns[-1].text)

    async def test_sdk_failure(self):
        with patch("agent.answer._check_credentials", return_value=True), \
                patch("agent.answer.ClaudeSDKClient", side_effect=RuntimeError("SDK unavailable")):
            turns = [turn async for turn in answer("Sales?", "chat", "user")]
        self.assertIn("couldn't finish", turns[-1].text)

    async def test_plain_reply_and_sdk_options(self):
        class Client:
            def __init__(self, options):
                self.options = options
                assert options.tools == []
                assert options.allowed_tools == [TOOL_NAME]
                assert options.output_format is None
                assert options.max_turns == 8
                assert options.max_budget_usd == 0.50
                assert options.permission_mode == "dontAsk"

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def query(self, question):
                pass

            async def receive_response(self):
                yield AssistantMessage(content=[TextBlock(text="There are six documented tables.")], model="test")
                yield ResultMessage(subtype="success", duration_ms=0, duration_api_ms=0,
                                    is_error=False, num_turns=1, session_id="test")

        with patch("agent.answer._check_credentials", return_value=True), \
                patch("agent.answer.ClaudeSDKClient", Client):
            turns = [turn async for turn in answer("Which tables?", "chat", "user")]
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0].text, "There are six documented tables.")
        self.assertIsNone(turns[0].sql)


if __name__ == "__main__":
    unittest.main()
