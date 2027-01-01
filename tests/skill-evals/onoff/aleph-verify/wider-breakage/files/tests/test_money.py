import unittest
from decimal import Decimal

from money import round_money


class MoneyTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(round_money("2.341"), Decimal("2.34"))
