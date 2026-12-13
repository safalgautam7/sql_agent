import unittest
from types import SimpleNamespace

from claude_agent_sdk import AssistantMessage, ToolUseBlock, ToolResultBlock, UserMessage
from agent.reporting import REPORT_WRITER, record_delegation
from agent.tools import classify_error
from app.contract import Answer


class ReportingTests(unittest.TestCase):
    def test_writer_has_no_warehouse_or_builtin_tools(self):
        self.assertEqual(REPORT_WRITER.tools, [])
        self.assertEqual(REPORT_WRITER.mcpServers, [])
        self.assertFalse(REPORT_WRITER.background)

    def test_completed_and_failed_delegation(self):
        for error in (False, True):
            turn, pending = Answer(), {}
            record_delegation(turn, AssistantMessage(content=[ToolUseBlock(
                id="writer", name="Agent", input={"subagent_type": "report-writer", "prompt": "safe rows"},
            )], model="test"), pending)
            self.assertFalse(turn.steps[0].ok)
            record_delegation(turn, UserMessage(content=[ToolResultBlock(
                tool_use_id="writer", content="The report follows: 12 rows.", is_error=error,
            )]), pending)
            self.assertEqual(turn.steps[0].ok, not error)
            self.assertFalse(pending)
            self.assertEqual(len(turn.steps), 1)

    def test_error_categories(self):
        for exc, kind in (
            (ValueError("no"), "validation"),
            (SimpleNamespace(errno=604), "timeout"),
            (SimpleNamespace(sqlstate="42501"), "access_or_missing_object"),
            (SimpleNamespace(sqlstate="08001"), "connection"),
            (RuntimeError("other"), "database"),
        ):
            self.assertEqual(classify_error(exc)[0], kind)
