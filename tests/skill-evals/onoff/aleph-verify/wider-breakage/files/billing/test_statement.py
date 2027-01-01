import unittest

from billing.statement import statement_lines, statement_total


class StatementTest(unittest.TestCase):
    def test_total_matches_printed_lines(self):
        amounts = ["1.005", "1.015"]
        self.assertEqual(statement_total(amounts), sum(statement_lines(amounts)))
