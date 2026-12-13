"""Snowflake routing and schema boundaries without remote calls."""

import unittest
from datetime import date
from decimal import Decimal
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

    def test_date_math_window_and_metric_functions(self):
        for sql in (
            "SELECT DATEADD(day, 1, MAX(SALE_DATE)) AS today FROM TGT.FCT_SALES",
            "SELECT DATE_TRUNC('month', MAX(SALE_DATE)) AS month FROM TGT.FCT_SALES",
            "SELECT STORE_ID, SUM(QUANTITY) / NULLIF(COUNT(DISTINCT TRANSACTION_ID),0) AS upt FROM TGT.FCT_SALES GROUP BY STORE_ID",
            "SELECT SALE_DATE, SUM(QUANTITY) OVER (ORDER BY SALE_DATE) AS running FROM TGT.FCT_SALES",
        ):
            with self.subTest(sql=sql):
                self.assertEqual(db.validate(sql), {"FCT_SALES"})

    def test_rows_are_bounded_and_serialized(self):
        with patch("agent.snowflake_db.connection") as connection, \
                patch("agent.snowflake_db._catalog", return_value={"FCT_SALES": []}):
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchmany.return_value = [{"N": Decimal("12.5"), "DAY": date(2026, 1, 1)}]
            self.assertEqual(db.run("SELECT QUANTITY FROM TGT.FCT_SALES"), [{"n": 12.5, "day": "2026-01-01"}])
            cursor.fetchmany.assert_called_once_with(100)

    def test_views_and_unknown_objects_never_execute(self):
        with patch("agent.snowflake_db.connection") as connection, \
                patch("agent.snowflake_db._catalog", return_value={"FCT_SALES": []}):
            with self.assertRaises(ValueError):
                db.run("SELECT QUANTITY FROM TGT.RAW_BACKED_VIEW")
            connection.return_value.__enter__.return_value.cursor.assert_not_called()

    def test_catalog_only_physical_tables_in_configured_database_schema(self):
        with patch.dict("os.environ", {"SNOWFLAKE_DATABASE": "RETAIL_DWH"}), \
                patch("agent.snowflake_db._rows", return_value=[]) as rows:
            snowflake_db._catalog(object())
            sql, params = rows.call_args.args[1:]
            self.assertIn("t.table_type = 'BASE TABLE'", sql)
            self.assertIn('"RETAIL_DWH".information_schema', sql)
            self.assertEqual(params, ("TGT",))

    def test_connection_requires_settings_and_sets_timeouts(self):
        settings = {"SNOWFLAKE_" + key: "test" for key in (
            "ACCOUNT", "USER", "PASSWORD", "ROLE", "WAREHOUSE", "DATABASE", "SCHEMA",
        )}
        with patch.dict("os.environ", settings), patch("agent.snowflake_db.snowflake.connector.connect") as connect:
            with snowflake_db.connection(): pass
            self.assertEqual(connect.call_args.kwargs["session_parameters"]["STATEMENT_TIMEOUT_IN_SECONDS"], 10)
        with patch.dict("os.environ", {"SNOWFLAKE_PASSWORD": ""}), \
                patch("agent.snowflake_db.snowflake.connector.connect") as connect:
            with self.assertRaises(ValueError):
                with snowflake_db.connection(): pass
            connect.assert_not_called()

    def test_sampling_quotes_and_hides_personal_fields(self):
        catalog = {"FCT_SALES": [{"name": "STORE_ID", "type": "TEXT"}]}
        with patch("agent.snowflake_db.connection"), patch("agent.snowflake_db._catalog", return_value=catalog), \
                patch("agent.snowflake_db._rows", return_value=[{"value": "one"}]) as rows:
            self.assertEqual(db.sample_values("tgt.fct_sales", "store_id")["values"], ["one"])
            self.assertIn('"TGT"."FCT_SALES"', rows.call_args.args[1])
            self.assertIn("LIMIT 20", rows.call_args.args[1])
            with self.assertRaises(ValueError):
                db.sample_values("TGT.FCT_SALES", "EMAIL")
            with self.assertRaises(ValueError):
                db.sample_values("RAW.FCT_SALES", "STORE_ID")

    def test_revision_is_internal_and_gold_only(self):
        with patch("agent.snowflake_db.connection"), patch("agent.snowflake_db._catalog", return_value={"FCT_SALES": []}), \
                patch("agent.snowflake_db._rows", return_value=[{"name": "FCT_SALES", "n": 1, "fingerprint": 9}]) as rows:
            self.assertEqual(db.data_revision()[0]["fingerprint"], 9)
            self.assertIn('HASH_AGG(*) AS fingerprint FROM "TGT"."FCT_SALES"', rows.call_args.args[1])
