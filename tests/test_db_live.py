"""Opt-in tests against the seeded local warehouse (no Claude/API calls).

RUN_DB_INTEGRATION=1 DATABASE_URL=... python -m unittest discover -s tests -v
"""

import json
import os
import unittest
from unittest.mock import patch

import psycopg

from agent import db
from agent.tools import MAX_SQL_FAILURES, create_tools
from app.contract import Answer


@unittest.skipUnless(os.environ.get("RUN_DB_INTEGRATION") == "1", "Opt-in local warehouse tests")
class LiveDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_error_then_corrected_query(self):
        turn = Answer()
        with patch("agent.tools.create_sdk_mcp_server", side_effect=lambda **kw: kw):
            handler = next(tool.handler for tool in create_tools(turn)["tools"] if tool.name == "run_sql")
        failed = await handler({"sql": "SELECT missing_column FROM gold.fact_sales"})
        self.assertTrue(failed["is_error"])
        self.assertEqual(json.loads(failed["content"][0]["text"].split("\n", 1)[1])["sql_failures_remaining"],
                         MAX_SQL_FAILURES - 1)
        result = await handler({"sql": """
            SELECT SUM(f.gross_sales_amount - f.discount_amount) AS net_sales
            FROM gold.fact_sales f JOIN gold.dim_date d ON d.date_key = f.date_key
            JOIN gold.dim_location l ON l.location_key = f.location_key
            WHERE l.location_type = 'Web' AND d.year = 2026 AND d.month = 7
        """})
        self.assertNotIn("is_error", result)
        expected = db.run("""
            SELECT SUM(f.gross_sales_amount - f.discount_amount) AS net_sales
            FROM gold.fact_sales f JOIN gold.dim_date d ON d.date_key = f.date_key
            JOIN gold.dim_location l ON l.location_key = f.location_key
            WHERE l.location_type = 'Web' AND d.year = 2026 AND d.month = 7
        """)
        self.assertEqual(turn.rows, expected)
        self.assertEqual([step.ok for step in turn.steps], [False, True])

    async def test_row_cap_and_dates(self):
        rows = db.run("SELECT calendar_date FROM gold.dim_date ORDER BY calendar_date")
        self.assertEqual(len(rows), 100)
        self.assertIsInstance(rows[0]["calendar_date"], str)

    async def test_statement_timeout(self):
        with patch("agent.db.STATEMENT_TIMEOUT_MS", 20):
            with self.assertRaises(psycopg.errors.QueryCanceled):
                db.run("SELECT SUM(a.units * b.units) FROM gold.fact_sales a CROSS JOIN gold.fact_sales b")

    async def test_live_discovery_and_sampling(self):
        tables = db.describe_table()["tables"]
        self.assertIn("gold.fact_sales", tables)
        self.assertTrue(all(table.startswith("gold.") for table in tables))
        columns = db.describe_table("gold.fact_sales")["columns"]
        self.assertIn("gross_sales_amount", {column["name"] for column in columns})
        customer_columns = db.describe_table("gold.dim_customer")["columns"]
        self.assertTrue(db.PERSONAL_COLUMNS.isdisjoint(column["name"] for column in customer_columns))
        result = db.sample_values("gold.dim_item", "department")
        self.assertLessEqual(len(result["values"]), 20)
        self.assertTrue(result["values"])

    async def test_non_gold_sources_are_rejected(self):
        for table in ("raw.fact_sales", "staging.fact_sales", "etl.load_runs"):
            with self.subTest(table=table):
                with self.assertRaises(ValueError):
                    db.run(f"SELECT COUNT(*) FROM {table}")
                with self.assertRaises(ValueError):
                    db.describe_table(table)
