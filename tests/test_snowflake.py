"""Snowflake routing and schema boundaries without remote calls."""

import unittest
from unittest.mock import patch

from agent import db, snowflake_db


class SnowflakeTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {"WAREHOUSE_BACKEND": "snowflake", "SNOWFLAKE_SCHEMA": "TGT"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_select_and_cte(self):
        self.assertEqual(db.validate("SELECT COUNT(*) FROM TGT.FCT_SALES"), {"FCT_SALES"})
        self.assertEqual(db.validate("WITH x AS (SELECT COUNT(*) n FROM TGT.FCT_SALES) SELECT n FROM x"),
                         {"FCT_SALES"})

    def test_boundaries(self):
        for sql in ('SELECT COUNT(*) FROM RAW.FCT_SALES', 'SELECT COUNT(*) FROM GOLD.FCT_SALES',
                    'SELECT COUNT(*) FROM OTHER.TGT.FCT_SALES', 'DELETE FROM TGT.FCT_SALES',
                    'SELECT EMAIL FROM TGT.DIM_CUSTOMER', 'SELECT * FROM TGT.FCT_SALES',
                    'SELECT COUNT(*) FROM TGT."fct_sales"'):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                db.validate(sql)

    def test_routes_without_postgres_connection(self):
        with patch("agent.snowflake_db.describe_table", return_value={"tables": []}) as describe, \
                patch("agent.db.psycopg.connect") as postgres:
            self.assertEqual(db.describe_table(), {"tables": []})
            describe.assert_called_once()
            postgres.assert_not_called()
        with patch("agent.snowflake_db.run", return_value=[{"n": 1}]) as run:
            self.assertEqual(db.run("SELECT COUNT(*) n FROM TGT.FCT_SALES"), [{"n": 1}])
            run.assert_called_once()

    def test_discovery_hides_personal_columns(self):
        with patch("agent.snowflake_db.connection"), patch("agent.snowflake_db._catalog", return_value={
            "FCT_SALES": [{"name": "AMOUNT", "type": "NUMBER"}, {"name": "EMAIL", "type": "TEXT"}],
        }):
            self.assertEqual(snowflake_db.describe_table()["tables"], ["TGT.FCT_SALES"])
            self.assertEqual(snowflake_db.describe_table("TGT.FCT_SALES")["columns"],
                             [{"name": "AMOUNT", "type": "NUMBER"}])
