import sys, unittest

dirs = ["tests"] + (["billing"] if "--all" in sys.argv else [])
suite = unittest.TestSuite(unittest.defaultTestLoader.discover(d, top_level_dir=".") for d in dirs)
result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(not result.wasSuccessful())
