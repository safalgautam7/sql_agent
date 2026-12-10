"""Opt-in tests against the seeded local warehouse (no Claude/API calls).

RUN_DB_INTEGRATION=1 DATABASE_URL=... python -m unittest discover -s tests -v
"""

import json
import os
import unittest
from unittest.mock import patch

import psycopg

from agent import db
from agent.tools import create_tools
from app.contract import Answer


@unittest.skipUnless(os.environ.get("RUN_DB_INTEGRATION") == "1", "Opt-in local warehouse tests")
class LiveDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_error_then_corrected_query(self):
        turn = Answer()
        with patch("agent.tools.create_sdk_mcp_server", side_effect=lambda **kw: kw):
            handler = create_tools(turn)["tools"][0].handler
        failed = await handler({"sql": "SELECT missing_column FROM gold.fact_sales"})
        self.assertTrue(failed["is_error"])
        self.assertEqual(json.loads(failed["content"][0]["text"])["attempts_remaining"], 2)
        result = await handler({"sql": """
            SELECT SUM(f.gross_sales_amount - f.discount_amount) AS net_sales
            FROM gold.fact_sales f JOIN gold.dim_date d ON d.date_key = f.date_key
            JOIN gold.dim_location l ON l.location_key = f.location_key
            WHERE l.location_type = 'Web' AND d.year = 2026 AND d.month = 7
        """})
        self.assertNotIn("is_error", result)
        self.assertEqual(turn.rows, [{"net_sales": 15393938.8}])
        self.assertEqual([step.ok for step in turn.steps], [False, True])

    async def test_row_cap_and_dates(self):
        rows = db.run("SELECT calendar_date FROM gold.dim_date ORDER BY calendar_date")
        self.assertEqual(len(rows), 100)
        self.assertIsInstance(rows[0]["calendar_date"], str)

    async def test_statement_timeout(self):
        with patch("agent.db.STATEMENT_TIMEOUT_MS", 20):
            with self.assertRaises(psycopg.errors.QueryCanceled):
                db.run("SELECT SUM(a.units * b.units) FROM gold.fact_sales a CROSS JOIN gold.fact_sales b")
