"""Include legacy top-level test modules when the account uses that layout."""

from pathlib import Path
import unittest


def load_tests(loader, tests, pattern):
    root = Path(__file__).resolve().parents[1]
    suite = unittest.TestSuite([tests])
    for file in sorted(root.glob("test_*.py")):
        suite.addTests(loader.loadTestsFromName(file.stem))
    return suite
