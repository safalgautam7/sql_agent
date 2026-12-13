"""Opt-in read-only real Snowflake adapter checks (no Claude credits)."""

import os
import unittest

from agent import db


@unittest.skipUnless(os.environ.get("RUN_SNOWFLAKE_INTEGRATION") == "1", "Opt-in real Snowflake tests")
class SnowflakeLiveTests(unittest.TestCase):
    def test_discovery_aggregates_sampling_and_revision(self):
        self.assertEqual(db.backend(), "snowflake")
        tables = db.describe_table()["tables"]
        schema = os.environ["SNOWFLAKE_SCHEMA"]
        table = f"{schema}.FCT_SALES"
        self.assertIn(table, tables)
        self.assertTrue(all(name.startswith(schema + ".") for name in tables))
        columns = db.describe_table(table)["columns"]
        self.assertIn("SALE_DATE", {col["name"] for col in columns})
        self.assertLessEqual(len(db.sample_values(table, "STORE_ID")["values"]), 20)
        row = db.run(f"SELECT COUNT(*) AS n, MIN(SALE_DATE) AS first_date FROM {table}")[0]
        self.assertGreater(row["n"], 0)
        self.assertIsInstance(row["first_date"], str)
        self.assertEqual(len(db.run(f"SELECT SALE_DATE FROM {table} ORDER BY SALE_DATE")), 100)
        self.assertEqual(db.data_revision(), db.data_revision())

    def test_real_error_then_corrected_query_and_boundaries(self):
        schema = os.environ["SNOWFLAKE_SCHEMA"]
        with self.assertRaises(Exception):
            db.run(f"SELECT NOT_A_REAL_COLUMN FROM {schema}.FCT_SALES")
        self.assertGreater(db.run(f"SELECT COUNT(*) AS n FROM {schema}.FCT_SALES")[0]["n"], 0)
        for query in ("DELETE FROM TGT.FCT_SALES", "SELECT COUNT(*) FROM RAW.FCT_SALES", "SELECT * FROM TGT.FCT_SALES"):
            with self.assertRaises(ValueError):
                db.run(query)
