import unittest

from durations import format_duration


class FormatTest(unittest.TestCase):
    def test_zero(self):
        self.assertEqual(format_duration(0), "0s")

    def test_mixed(self):
        self.assertEqual(format_duration(3700), "1h 1m 40s")
