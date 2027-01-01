import unittest

from temperature import to_fahrenheit


class TemperatureTest(unittest.TestCase):
    def test_boiling(self):
        self.assertEqual(to_fahrenheit(100), 212)
