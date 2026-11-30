"""Include the removable feature's tests in the main unittest suite."""
from pathlib import Path
import unittest


def load_tests(loader, tests, pattern):
    directory=Path(__file__).resolve().parents[1]/'features/bed_screw_adjust/verification/tests'
    if not directory.is_dir():
        return tests  # The feature may have been removed from this checkout.
    return unittest.TestLoader().discover(str(directory), pattern='test_*.py')
