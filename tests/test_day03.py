"""Day 3 flow tests; no network calls or credentials required."""

import importlib
import json
import os
import unittest
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import MagicMock, patch

import psycopg
from claude_agent_sdk import ResultMessage
from snowflake.connector.errors import ProgrammingError

from agent import db
from agent.prompts import build_system_prompt

answer_module = importlib.import_module("agent.answer")


def result(sql=None, reply=None, text=None):
    return ResultMessage(
        subtype="success", duration_ms=0, duration_api_ms=0, is_error=False,
        num_turns=1, session_id="test-session",
        structured_output={"sql": sql, "reply": reply} if text is None else None,
        result=text,
    )


class AnswerTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, responses, outcomes):
        calls = []

        async def fake_query(*, prompt, options):
            calls.append((prompt, options.resume, options.output_format))
            yield responses.pop(0)

        with (
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test"}, clear=True),
            patch.object(answer_module.db, "is_snowflake", return_value=True),
            patch.object(answer_module.db, "schema_context", return_value="SALES: AMOUNT NUMBER"),
            patch.object(answer_module.db, "run", side_effect=outcomes) as run,
            patch.object(answer_module, "query", side_effect=fake_query),
        ):
            answers = [
                item async for item in answer_module.answer("Net sales?", "chat", "tester")
            ]
        return answers[-1], calls, run

    async def test_success_resumes_with_rows_and_plain_text(self):
        rows = [{"NET_SALES": 1234.5, "PERIOD": "October 2026"}]
        answer, calls, run = await self.ask(
            [result(sql="SELECT 1234.5"), result(text="October 2026: Rs 1,234.50.")],
            [rows],
        )
        self.assertEqual(answer.rows, rows)
        self.assertEqual(answer.sql, "SELECT 1234.5")
        self.assertIn("Rs 1,234.50", answer.text)
        self.assertIsNotNone(calls[0][2])
        self.assertEqual(calls[1][1], "test-session")
        self.assertIsNone(calls[1][2])
        self.assertIn(json.dumps(rows), calls[1][0])
        run.assert_called_once_with("SELECT 1234.5")

    async def test_snowflake_error_repaired_in_same_session(self):
        answer, calls, run = await self.ask(
            [result(sql="SELECT bad"), result(sql="SELECT good"), result(text="Rs 10.")],
            [ProgrammingError("invalid identifier\nprivate detail"), [{"GOOD": 10}]],
        )
        self.assertEqual(answer.sql, "SELECT good")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(calls[1][1], "test-session")
        self.assertIsNotNone(calls[1][2])
        self.assertIn("invalid identifier", calls[1][0])
        self.assertNotIn("private detail", calls[1][0])

    async def test_postgres_error_also_repaired(self):
        answer, _, _ = await self.ask(
            [result(sql="bad"), result(sql="good"), result(text="Rs 10.")],
            [psycopg.errors.UndefinedColumn("bad column"), [{"total": 10}]],
        )
        self.assertEqual(answer.sql, "good")

    async def test_three_retries_then_readable_error(self):
        attempts = answer_module.RETRIES + 1
        answer, calls, run = await self.ask(
            [result(sql="bad") for _ in range(attempts)],
            [ProgrammingError("bad SQL") for _ in range(attempts)],
        )
        self.assertEqual(run.call_count, attempts)
        self.assertEqual(len(calls), attempts)
        self.assertIn("3 retries", answer.text)
        self.assertIsNone(answer.sql)
        self.assertIsNone(answer.rows)

    async def test_schema_reply_never_executes_sql(self):
        answer, calls, run = await self.ask(
            [result(reply="The schema contains SALES.")], [],
        )
        self.assertEqual(answer.text, "The schema contains SALES.")
        self.assertEqual(len(calls), 1)
        run.assert_not_called()

    async def test_empty_rows_are_sent_to_summary(self):
        answer, calls, _ = await self.ask(
            [result(sql="SELECT * FROM sales"), result(text="No rows were returned.")],
            [[]],
        )
        self.assertEqual(answer.rows, [])
        self.assertIn("[]", calls[1][0])

    async def test_sdk_failure_is_not_executed(self):
        failed = result(sql="SELECT 1")
        failed.is_error = True
        answer, _, run = await self.ask([failed], [])
        self.assertIn("Couldn't finish", answer.text)
        run.assert_not_called()


class DatabaseTests(unittest.TestCase):
    def test_snowflake_bounds_rows_and_converts_values(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchmany.return_value = [{
            "AMOUNT": Decimal("123.45"), "DAY": date(2026, 10, 1),
            "AT": datetime(2026, 10, 1, 12), "TIME": time(12), "EMPTY": None,
        }]
        with patch.object(db, "_snowflake_connection", return_value=connection):
            rows = db.run("SELECT * FROM sales")
        cursor.fetchmany.assert_called_once_with(100)
        self.assertEqual(cursor.execute.call_args_list[0].args, ("USE SECONDARY ROLES NONE",))
        cursor.execute.assert_called_with("SELECT * FROM sales", num_statements=1)
        self.assertEqual(rows[0]["AMOUNT"], 123.45)
        self.assertEqual(rows[0]["DAY"], "2026-10-01")
        self.assertEqual(rows[0]["AT"], "2026-10-01T12:00:00")
        self.assertEqual(rows[0]["TIME"], "12:00:00")
        json.dumps(rows)

    def test_postgres_read_only_and_bounded(self):
        connection = MagicMock()
        conn = connection.__enter__.return_value
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchmany.return_value = [{"total": Decimal("5")}]
        with (
            patch.dict(os.environ, {"WAREHOUSE_BACKEND": "postgres", "DATABASE_URL": "test"}),
            patch.object(db.psycopg, "connect", return_value=connection),
        ):
            self.assertEqual(db.run("SELECT 5"), [{"total": 5.0}])
        self.assertTrue(conn.read_only)
        cursor.fetchmany.assert_called_once_with(100)

    def test_live_schema_replaces_example_postgres_schema(self):
        prompt = build_system_prompt("ACTUAL_TABLE: ACTUAL_COLUMN NUMBER")
        self.assertIn("ACTUAL_TABLE", prompt)
        self.assertIn("SQL dialect: Snowflake", prompt)
        self.assertNotIn("## gold.fact_sales", prompt)
        self.assertIn("`TGT` is the Gold layer", prompt)
        self.assertIn("derived from the `TGT` tables", prompt)

    def test_postgres_backend_keeps_seeded_schema_documentation(self):
        prompt = build_system_prompt()
        self.assertIn("## gold.fact_sales", prompt)
        self.assertIn("SQL dialect: PostgreSQL", prompt)

    def test_metadata_is_not_limited_to_100_columns(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{
            "TABLE_CATALOG": "RETAIL_DWH", "TABLE_SCHEMA": "STG",
            "TABLE_NAME": "SALES", "COLUMN_NAME": "AMOUNT", "DATA_TYPE": "NUMBER",
        }]
        with (
            patch.dict(os.environ, {"SNOWFLAKE_SCHEMA": "STG"}, clear=True),
            patch.object(db, "_snowflake_connection", return_value=connection),
        ):
            schema = db.schema_context()
        self.assertIn('"RETAIL_DWH"."STG"."SALES": "AMOUNT" NUMBER', schema)
        cursor.fetchall.assert_called_once()

    def test_discovery_uses_parameterized_reporting_schema_allowlist(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{
            "TABLE_CATALOG": "RETAIL_DWH", "TABLE_SCHEMA": "TGT",
            "TABLE_NAME": "FCT_SALES", "COLUMN_NAME": "AMOUNT", "DATA_TYPE": "NUMBER",
            "COMMENT": "Sales amount",
        }]
        with (
            patch.dict(os.environ, {"SNOWFLAKE_DISCOVERY_SCHEMAS": "TGT, MART_SALES"}, clear=True),
            patch.object(db, "_snowflake_connection", return_value=connection),
        ):
            schema = db.schema_context()
        sql, params = cursor.execute.call_args.args
        self.assertIn("TABLE_SCHEMA IN (%s, %s)", sql)
        self.assertEqual(params, ("TGT", "MART_SALES"))
        self.assertIn("Sales amount", schema)


if __name__ == "__main__":
    unittest.main()
