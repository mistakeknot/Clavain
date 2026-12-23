import unittest

from slugs import slugify


class SlugTest(unittest.TestCase):
    def test_lowercase(self):
        self.assertEqual(slugify("Hello"), "hello")

    def test_runs(self):
        self.assertEqual(slugify("a  &  b"), "a-b")

    def test_length(self):
        self.assertEqual(len(slugify("x" * 60)), 40)

    def test_edges(self):
        self.assertEqual(slugify("  hi!  "), "hi")
