import unittest

from durations import parse_duration


class ParseTest(unittest.TestCase):
    def test_compact(self):
        self.assertEqual(parse_duration("1h30m"), 5400)

    def test_spaced(self):
        self.assertEqual(parse_duration("1h 30m"), 5400)
