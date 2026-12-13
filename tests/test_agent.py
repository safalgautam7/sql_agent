"""Gold-only database and agent tests; no API calls or running warehouse needed."""

import json
import unittest
import tempfile
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import psycopg
from claude_agent_sdk import (
    AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage,
)

from agent import db
from agent.guards import GuardResult
from agent.answer import answer
from agent.run_agent import MAX_TURNS
from agent.messages import serialize
from agent.prompts import SYSTEM_PROMPT
from agent.tools import MAX_SQL_FAILURES, MAX_TOOL_CALLS, TOOL_NAMES, create_tools
from app.contract import Answer

BUSINESS = "SELECT SUM(units) AS units FROM gold.fact_sales"
CATALOG = {
    "fact_sales": [{"name": "units", "type": "integer"}],
    "dim_item": [{"name": "department", "type": "text"}],
    "dim_customer": [{"name": "tier", "type": "text"}, {"name": "email", "type": "text"}],
}


def local_tools(turn):
    with patch("agent.tools.create_sdk_mcp_server", side_effect=lambda **kw: kw):
        return {tool.name: tool for tool in create_tools(turn)["tools"]}


def payload(result):
    summary, text = result["content"][0]["text"].split("\n", 1)
    assert summary
    return json.loads(text)


def result_message():
    return ResultMessage(subtype="success", duration_ms=0, duration_api_ms=0,
                         is_error=False, num_turns=2, session_id="test",
                         usage={"input_tokens": 20, "output_tokens": 10}, total_cost_usd=0.01)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        backend = patch.dict("os.environ", {"WAREHOUSE_BACKEND": "postgres"})
        backend.start()
        self.addCleanup(backend.stop)

    def test_accepts_gold_selects_ctes_and_metrics(self):
        for sql in (
            "SELECT SUM(gross_sales_amount - discount_amount) FROM gold.fact_sales",
            "WITH days AS (SELECT calendar_date FROM gold.dim_date) SELECT calendar_date FROM days",
            "SELECT COUNT(*) FROM gold.dim_customer",
            BUSINESS,
            "SELECT units FROM gold.fact_sales UNION ALL SELECT units FROM gold.fact_sales",
            """WITH latest AS (
                SELECT MAX(d.calendar_date) AS last_day
                FROM gold.fact_sales f JOIN gold.dim_date d ON d.date_key = f.date_key
            ) SELECT last_day + INTERVAL '1 day' AS today FROM latest""",
            """WITH periods AS (
                SELECT SUM(CASE WHEN date_key >= 20260701 THEN units ELSE 0 END) AS current_units,
                       SUM(CASE WHEN date_key < 20260701 THEN units ELSE 0 END) AS previous_units
                FROM gold.fact_sales
            ) SELECT 100.0 * (current_units - previous_units) / NULLIF(previous_units, 0) AS growth_pct
              FROM periods""",
        ):
            with self.subTest(sql=sql):
                self.assertTrue(db.validate(sql))

    def test_rejects_unsafe_or_non_gold_queries_before_connecting(self):
        for sql in (
            "DELETE FROM gold.fact_sales",
            "SELECT 1; SELECT 2",
            "SELECT 1 INTO gold.new_table",
            "WITH gone AS (DELETE FROM gold.fact_sales RETURNING *) SELECT COUNT(*) FROM gone",
            "SELECT units FROM gold.fact_sales FOR UPDATE",
            "SELECT rolname FROM pg_catalog.pg_authid",
            "SELECT table_name FROM information_schema.tables",
            "SELECT pg_sleep(10) FROM gold.fact_sales",
            "SELECT pg_catalog.sum(units) FROM gold.fact_sales",
            "SELECT email FROM gold.dim_customer",
            "SELECT c.* FROM gold.dim_customer c",
            "SELECT c FROM gold.dim_customer c",
            "SELECT CAST(c AS TEXT) FROM gold.dim_customer c",
            "SELECT gold.dim_customer FROM gold.dim_customer",
            "SELECT * FROM gold.fact_sales",
            "SELECT MAX(loaded_at) FROM etl.load_runs",
            "SELECT units FROM raw.fact_sales",
            "SELECT units FROM staging.fact_sales",
            "SELECT units FROM bronze.fact_sales",
            "SELECT units FROM silver.fact_sales",
            "SELECT units FROM ingestion.fact_sales",
            "SELECT units FROM fact_sales",
            "SELECT units FROM otherdb.gold.fact_sales",
            "SELECT units FROM gold.fact_sales UNION ALL SELECT units FROM raw.fact_sales",
            "WITH raw_data AS (SELECT units FROM raw.fact_sales) SELECT units FROM raw_data",
            "SELECT (SELECT COUNT(*) FROM raw.fact_sales) FROM gold.fact_sales",
            "SELECT 1",
        ):
            with self.subTest(sql=sql), patch("agent.db.psycopg.connect") as connect:
                with self.assertRaises(ValueError):
                    db.run(sql)
                connect.assert_not_called()

    def test_json_values(self):
        self.assertEqual(db._json_value({
            "amount": Decimal("123.45"), "date": date(2026, 7, 1),
            "time": time(12, 30), "nested": [datetime(2026, 7, 1, 12, 30)],
        }), {"amount": 123.45, "date": "2026-07-01", "time": "12:30:00",
             "nested": ["2026-07-01T12:30:00"]})

    def test_read_only_timeout_and_bounded_fetch(self):
        with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                patch("agent.db.psycopg.connect") as connect, \
                patch("agent.db._catalog", return_value=CATALOG):
            conn = connect.return_value.__enter__.return_value
            cursor = conn.cursor.return_value.__enter__.return_value
            cursor.fetchmany.return_value = [{"units": Decimal("12.5")}]
            self.assertEqual(db.run(BUSINESS), [{"units": 12.5}])
            self.assertTrue(conn.read_only)
            cursor.fetchmany.assert_called_once_with(100)
            self.assertTrue(any("statement_timeout" in str(c) for c in conn.execute.call_args_list))

    def test_live_catalog_not_a_hardcoded_table_list(self):
        with patch("agent.db._connection"), patch("agent.db._catalog", return_value={
            "new_gold_table": [{"name": "amount", "type": "numeric"}],
        }):
            self.assertEqual(db.describe_table(), {"tables": ["gold.new_gold_table"]})
            self.assertEqual(db.describe_table("gold.new_gold_table")["columns"][0]["name"], "amount")

    def test_unknown_gold_relation_or_view_rejected(self):
        with patch("agent.db._connection") as connection, \
                patch("agent.db._catalog", return_value=CATALOG):
            with self.assertRaisesRegex(ValueError, "not views"):
                db.run("SELECT amount FROM gold.raw_backed_view")
            connection.return_value.__enter__.return_value.cursor.assert_not_called()

    def test_describe_hides_personal_columns(self):
        with patch("agent.db._connection"), patch("agent.db._catalog", return_value=CATALOG):
            result = db.describe_table("gold.dim_customer")
        self.assertEqual(result["columns"], [{"name": "tier", "type": "text"}])

    def test_discovery_and_sampling_reject_bad_identifiers(self):
        for table in ("raw.fact_sales", "etl.load_runs", "gold.dim_item; DROP TABLE x",
                      "dim_item", "other.gold.dim_item"):
            with self.subTest(table=table), patch("agent.db._connection") as connect:
                with self.assertRaises(ValueError):
                    db.describe_table(table)
                with self.assertRaises(ValueError):
                    db.sample_values(table, "department")
                connect.assert_not_called()
        for column in ("email", "full_name", "phone", "department; SELECT 1", "x.y", "x'"):
            with self.subTest(column=column), patch("agent.db._connection") as connect:
                with self.assertRaises(ValueError):
                    db.sample_values("gold.dim_item", column)
                connect.assert_not_called()

    def test_sampling_is_quoted_capped_and_live_validated(self):
        with patch("agent.db._connection") as connection, \
                patch("agent.db._catalog", return_value=CATALOG):
            conn = connection.return_value.__enter__.return_value
            conn.execute.return_value.fetchall.return_value = [{"value": str(i)} for i in range(20)]
            result = db.sample_values("gold.dim_item", "department")
            self.assertEqual(len(result["values"]), 20)
            self.assertTrue(result["possibly_truncated"])
            query, params = conn.execute.call_args.args
            self.assertEqual(params, (20,))
            self.assertIn('"gold"."dim_item"', query.as_string())
            self.assertIn('"department"', query.as_string())
            conn.execute.reset_mock()
            with self.assertRaises(ValueError):
                db.sample_values("gold.dim_item", "unknown_column")
            conn.execute.assert_not_called()


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_mcp_registration_routing_schema_and_annotations(self):
        import anyio
        from mcp import ClientSession
        from mcp.shared.memory import create_client_server_memory_streams

        turn = Answer()
        config = create_tools(turn)
        self.assertEqual(config["type"], "sdk")
        server = config["instance"]
        with anyio.fail_after(10):
            async with create_client_server_memory_streams() as (client_streams, server_streams):
                async with anyio.create_task_group() as group:
                    group.start_soon(server.run, *server_streams, server.create_initialization_options())
                    async with ClientSession(*client_streams) as session:
                        await session.initialize()
                        listing = (await session.list_tools()).model_dump(by_alias=True)
                        tools = {item["name"]: item for item in listing["tools"]}
                        self.assertEqual(set(tools), {"describe_table", "sample_values", "run_sql", "ask_user"})
                        for item in tools.values():
                            self.assertTrue(item["annotations"]["readOnlyHint"])
                            self.assertFalse(item["annotations"]["destructiveHint"])
                        self.assertNotIn("required", tools["describe_table"]["inputSchema"])
                        schema = tools["sample_values"]["inputSchema"]
                        self.assertEqual(schema["required"], ["table", "column"])
                        self.assertTrue(schema["properties"]["column"]["description"])
                        self.assertTrue(tools["run_sql"]["inputSchema"]["properties"]["sql"]["description"])

                        invalid = await session.call_tool("run_sql", {"sql": 123})
                        self.assertTrue(invalid.model_dump(by_alias=True)["isError"])
                        self.assertEqual(turn.steps, [])
                        with patch("agent.tools.db.describe_table", return_value={"tables": ["gold.fact_sales"]}):
                            result = await session.call_tool("describe_table", {})
                        self.assertIn("1 physical Gold tables", result.content[0].text)
                        with patch("agent.tools.db.run", side_effect=ValueError("bad column")):
                            result = await session.call_tool("run_sql", {"sql": BUSINESS})
                        self.assertTrue(result.model_dump(by_alias=True)["isError"])
                        self.assertIn("bad column", result.content[0].text)
                        self.assertEqual([step.ok for step in turn.steps], [True, False])
                    group.cancel_scope.cancel()

    async def test_discovery_sampling_and_multiple_results(self):
        turn = Answer()
        tools = local_tools(turn)
        with patch("agent.tools.db.run", return_value=[{"units": 12}]) as execute, \
                patch("agent.tools.db.describe_table", return_value={"tables": ["gold.fact_sales"]}), \
                patch("agent.tools.db.sample_values", return_value={
                    "table": "gold.dim_item", "column": "department", "values": ["Kids"],
                }):
            # More than three successful queries are allowed.
            for _ in range(6):
                self.assertEqual(payload(await tools["run_sql"].handler({"sql": BUSINESS}))["rows"],
                                 [{"units": 12}])
            await tools["describe_table"].handler({})
            await tools["sample_values"].handler({"table": "gold.dim_item", "column": "department"})
            self.assertEqual(execute.call_count, 6)
        self.assertEqual(turn.sql, BUSINESS)
        self.assertEqual(turn.rows, [{"units": 12}])
        self.assertEqual(len(turn.steps), 8)

    async def test_errors_return_summary_and_recover(self):
        turn = Answer()
        handler = local_tools(turn)["run_sql"].handler
        with patch("agent.tools.db.run", side_effect=[
            psycopg.errors.UndefinedColumn("missing column\nSQL details"), [{"units": 123}],
        ]):
            error = await handler({"sql": "SELECT bad FROM gold.fact_sales"})
            result = await handler({"sql": BUSINESS})
        self.assertTrue(error["is_error"])
        self.assertEqual(payload(error)["error"], "missing column")
        self.assertEqual(payload(error)["sql_failures_remaining"], MAX_SQL_FAILURES - 1)
        self.assertNotIn("is_error", result)
        self.assertEqual(turn.sql, BUSINESS)
        self.assertEqual(turn.rows, [{"units": 123}])
        self.assertEqual([step.ok for step in turn.steps], [False, True])
        self.assertIn("missing column", turn.steps[0].full_output)

    async def test_failure_budget_isolated_and_discovery_still_available(self):
        tools = local_tools(Answer())
        with patch("agent.tools.db.run", side_effect=ValueError("invalid SQL")) as execute, \
                patch("agent.tools.db.describe_table", return_value={"tables": []}):
            for _ in range(MAX_SQL_FAILURES + 1):
                result = await tools["run_sql"].handler({"sql": BUSINESS})
            self.assertEqual(execute.call_count, MAX_SQL_FAILURES)
            self.assertIn("failure limit", payload(result)["error"])
            self.assertNotIn("is_error", await tools["describe_table"].handler({}))
            await local_tools(Answer())["run_sql"].handler({"sql": BUSINESS})
            self.assertEqual(execute.call_count, MAX_SQL_FAILURES + 1)

    async def test_total_call_limit_includes_discovery(self):
        handler = local_tools(Answer())["describe_table"].handler
        with patch("agent.tools.db.describe_table", return_value={"tables": []}) as execute:
            for _ in range(MAX_TOOL_CALLS + 1):
                result = await handler({})
            self.assertEqual(execute.call_count, MAX_TOOL_CALLS)
            self.assertIn("call limit", payload(result)["error"])

    async def test_parallel_calls_respect_failure_limit(self):
        import asyncio
        handler = local_tools(Answer())["run_sql"].handler
        with patch("agent.tools.db.run", side_effect=ValueError("bad")) as execute:
            await asyncio.gather(*(handler({"sql": BUSINESS}) for _ in range(10)))
        self.assertEqual(execute.call_count, MAX_SQL_FAILURES)


class AnswerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        environment = patch.dict("os.environ", {"AGENT_STATE_DIR": state.name})
        environment.start()
        self.addCleanup(environment.stop)
        revision = patch("agent.run_agent.db.data_revision", return_value="fixture-v1")
        revision.start()
        self.addCleanup(revision.stop)
        gate = patch("agent.run_agent.check_question", new=AsyncMock(return_value=GuardResult()))
        gate.start()
        self.addCleanup(gate.stop)

    async def test_session_resumption_revision_reset_and_ownership(self):
        from agent import session
        observed = []
        class Client:
            def __init__(self, options): observed.append(options.resume)
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def query(self, question): pass
            async def receive_response(self): yield result_message()
        with patch("agent.run_agent._check_credentials", return_value=True), \
                patch("agent.run_agent.ClaudeSDKClient", Client):
            [turn async for turn in answer("Count", "resume", "owner")]
            [turn async for turn in answer("Same store", "resume", "owner")]
            self.assertEqual(observed, [None, "test"])
            with patch("agent.run_agent.db.data_revision", return_value="changed"):
                turns = [turn async for turn in answer("Count", "resume", "owner")]
            self.assertIsNone(observed[-1])
            self.assertIn("starts fresh", turns[-1].text)
            before = len(observed)
            turns = [turn async for turn in answer("Count", "resume", "intruder")]
            self.assertEqual(turns[-1].blocked, "Chat unavailable")
            self.assertEqual(len(observed), before)
            self.assertEqual(session.load("resume", "owner")["sdk_id"], "test")

    async def test_data_and_failed_query_answers(self):
        class Client:
            def __init__(self, options):
                self.tools = options.mcp_servers["warehouse"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def query(self, question):
                pass

            async def receive_response(self):
                # A successful schema lookup must not mask a failed business query.
                await self.tools["describe_table"].handler({})
                await self.tools["run_sql"].handler({"sql": BUSINESS})
                yield AssistantMessage(content=[TextBlock(text="Net units were 12.")], model="test")
                yield result_message()

        for fails in (False, True):
            with self.subTest(fails=fails), \
                    patch("agent.run_agent._check_credentials", return_value=True), \
                    patch("agent.run_agent.create_tools", side_effect=local_tools), \
                    patch("agent.run_agent.ClaudeSDKClient", Client), \
                    patch("agent.tools.db.describe_table", return_value={"tables": ["gold.fact_sales"]}), \
                    patch("agent.tools.db.run", side_effect=ValueError("bad") if fails else None,
                          return_value=[{"units": 12}]):
                turns = [turn async for turn in answer("Units?", "chat", "user")]
            if fails:
                self.assertIn("couldn't obtain a working Gold query", turns[-1].text)
                self.assertNotIn("12", turns[-1].text)
            else:
                self.assertEqual(turns[-1].text, "Net units were 12.")
                self.assertEqual(turns[-1].rows, [{"units": 12}])
                self.assertEqual(turns[-1].usage.cost_usd, 0.01)

    async def test_missing_credentials(self):
        with patch("agent.run_agent._check_credentials", return_value=False):
            turns = [turn async for turn in answer("Sales?", "chat", "user")]
        self.assertIn("No Claude credential", turns[-1].text)

    async def test_sdk_failure(self):
        with patch("agent.run_agent._check_credentials", return_value=True), \
                patch("agent.run_agent.ClaudeSDKClient", side_effect=RuntimeError("SDK unavailable")):
            turns = [turn async for turn in answer("Sales?", "chat", "user")]
        self.assertIn("couldn't finish", turns[-1].text)

    async def test_sdk_options_and_full_message_capture_without_duplicate_steps(self):
        messages = [
            AssistantMessage(content=[
                ToolUseBlock(id="call-1", name=TOOL_NAMES[0], input={}),
            ], model="test"),
            UserMessage(content=[
                ToolResultBlock(tool_use_id="call-1", content="Gold tables\n" + "x" * 5000),
            ]),
            AssistantMessage(content=[TextBlock(text="These are the live Gold tables.")], model="test"),
            result_message(),
        ]

        class Client:
            def __init__(self, options):
                assert options.tools == ["Agent"]
                assert options.allowed_tools == [*TOOL_NAMES, "Agent"]
                assert options.output_format is None
                assert options.max_turns == MAX_TURNS
                assert options.max_budget_usd == 0.50
                assert options.permission_mode == "dontAsk"
                assert options.strict_mcp_config
                assert options.setting_sources == []
                self.tools = options.mcp_servers["warehouse"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def query(self, question):
                pass

            async def receive_response(self):
                await self.tools["describe_table"].handler({})
                for message in messages:
                    yield message

        with patch("agent.run_agent._check_credentials", return_value=True), \
                patch("agent.run_agent.create_tools", side_effect=local_tools), \
                patch("agent.run_agent.ClaudeSDKClient", Client), \
                patch("agent.tools.db.describe_table", return_value={"tables": ["gold.fact_sales"]}):
            turns = [turn async for turn in answer("Which tables?", "chat", "user")]
        turn = turns[-1]
        self.assertEqual(turn.text, "These are the live Gold tables.")
        self.assertIsNone(turn.sql)
        self.assertEqual(len(turn.steps), 1)
        self.assertEqual(turn.messages, [serialize(message) for message in messages])
        self.assertEqual(turn.messages[0]["content"][0]["type"], "ToolUseBlock")
        self.assertGreater(len(turn.messages[1]["content"][0]["content"]), 5000)
        json.dumps(turn.messages)

    def test_prompt_uses_live_gold_schema_not_static_schema_or_etl_anchor(self):
        self.assertNotIn("<schema>", SYSTEM_PROMPT)
        self.assertIn("describe_table", SYSTEM_PROMPT)
        self.assertIn("sample_values", SYSTEM_PROMPT)
        self.assertIn("latest\ntransaction date", SYSTEM_PROMPT)
        self.assertNotIn("from etl.load_runs", SYSTEM_PROMPT)
        self.assertIn("final consolidated business query", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
