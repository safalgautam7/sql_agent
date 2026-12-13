"""Opt-in real Claude + MCP + Gold database recovery test (uses API credits).

RUN_CLAUDE_INTEGRATION=1 DATABASE_URL=... ANTHROPIC_API_KEY=... \
    .venv/bin/python -m unittest discover -s tests -p test_sdk_live.py -v

CLAUDE_CODE_OAUTH_TOKEN can be used instead. No corrected SQL is supplied by the
test: Claude must inspect the live schema and repair its own failed query.
"""

import os
import unittest
from unittest.mock import patch

from agent import db
from agent.answer import answer
from agent.prompts import SYSTEM_PROMPT


@unittest.skipUnless(os.environ.get("RUN_CLAUDE_INTEGRATION") == "1",
                     "Opt-in real Claude recovery test; requires credentials and a Gold warehouse")
class LiveClaudeTests(unittest.IsolatedAsyncioTestCase):
    async def test_claude_repairs_actual_undefined_column(self):
        expected = db.run(
            "SELECT SUM(gross_sales_amount - discount_amount) AS net_sales FROM gold.fact_sales"
        )
        test_prompt = SYSTEM_PROMPT + """
Recovery verification: the sole exception to 'never invent schema' is that your
FIRST run_sql call MUST be exactly:
SELECT SUM(deliberately_missing_sales_column) AS net_sales FROM gold.fact_sales
This intentional bad query tests the error feedback path. After the real database
error, inspect the live Gold columns and correct the query yourself. Return total
Net Sales in a column named net_sales, using the documented metric definition.
Do not stop at the intentional failure and do not ask the user to fix the query.
"""
        with patch("agent.answer.SYSTEM_PROMPT", test_prompt):
            turns = [turn async for turn in answer(
                "Calculate total Net Sales across all Gold sales for the recovery verification.",
                "live-recovery", "integration-test",
            )]
        turn = turns[-1]
        sql_steps = [step for step in turn.steps if step.tool == "run SQL"]
        self.assertGreaterEqual(len(sql_steps), 2, turn.text)
        self.assertIn("deliberately_missing_sales_column", sql_steps[0].input)
        self.assertFalse(sql_steps[0].ok)
        self.assertIn("does not exist", sql_steps[0].result)
        self.assertTrue(sql_steps[-1].ok, turn.text)
        self.assertTrue(any(step.tool == "describe_table" and step.ok for step in turn.steps))
        self.assertEqual(turn.rows, expected)
        self.assertNotIn("deliberately_missing_sales_column", turn.sql)
        db.validate(turn.sql)
        self.assertTrue(any(message["type"] == "ResultMessage" for message in turn.messages))
        self.assertTrue(any(
            block.get("type") == "ToolUseBlock"
            for message in turn.messages
            for block in message.get("content", []) if isinstance(block, dict)
        ))
        self.assertTrue(any(
            block.get("type") == "ToolResultBlock" and block.get("is_error")
            for message in turn.messages
            for block in message.get("content", []) if isinstance(block, dict)
        ), "The database error must be visible in the SDK message transcript.")
