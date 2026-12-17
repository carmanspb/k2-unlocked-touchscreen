"""Preferences remain editable and typed."""

import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import preferences


class PreferencesTests(unittest.TestCase):
    def test_round_trip_editable_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "touchscreen-preferences.cfg"
            preferences.save(path, {"brightness": 75, "first_run_complete": True, "accent": "#aabbcc"})
            self.assertIn("[preferences]", path.read_text())
            self.assertEqual(preferences.load(path), {
                "brightness": 75, "first_run_complete": True, "accent": "#aabbcc"})

    def test_corrupt_config_does_not_block_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "touchscreen-preferences.cfg"
            path.write_text("[preferences]\nbrightness = invalid\n")
            self.assertEqual(preferences.load(path), {})
