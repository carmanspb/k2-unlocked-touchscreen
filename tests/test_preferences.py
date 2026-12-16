"""Preferences stay editable and existing installations retain saved choices."""

import json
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

    def test_corrupt_legacy_file_does_not_block_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "touchscreen-preferences.cfg"
            legacy = path.with_name("native-screen-settings.json")
            legacy.write_text("{")
            self.assertEqual(preferences.load(path), {})
            self.assertFalse(path.exists())
            self.assertEqual(legacy.read_text(), "{")

    def test_corrupt_config_does_not_block_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "touchscreen-preferences.cfg"
            path.write_text("[preferences]\nbrightness = invalid\n")
            self.assertEqual(preferences.load(path), {})

    def test_migrates_legacy_json_without_deleting_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "touchscreen-preferences.cfg"
            legacy = path.with_name("native-screen-settings.json")
            legacy.write_text(json.dumps({"sleep_after": 300, "first_run_complete": True}))
            self.assertEqual(preferences.load(path), {"sleep_after": 300, "first_run_complete": True})
            self.assertTrue(path.exists())
            self.assertTrue(legacy.exists())
            path.write_text("[preferences]\nsleep_after = 120\nfirst_run_complete = false\n")
            self.assertEqual(preferences.load(path), {"sleep_after": 120, "first_run_complete": False})
