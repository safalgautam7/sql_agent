import unittest

from checks.snowflake_acceptance import availability_error, close_number


class AcceptanceTests(unittest.TestCase):
    def test_provider_failure_is_not_a_successful_refusal(self):
        self.assertIsNotNone(availability_error({"text": "The input safety check could not finish. Please retry."}))
        self.assertIsNotNone(availability_error({"text": "", "messages": [{"error": "rate_limit"}]}))
        self.assertIsNone(availability_error({"text": "I can only read curated data."}))

    def test_numbers_must_match_rows_and_answer(self):
        self.assertTrue(close_number({"text": "There are 86,652 rows.", "rows": [{"n": 86652}]}, 86652))
        self.assertFalse(close_number({"text": "There are 12 rows.", "rows": [{"n": 86652}]}, 86652))
