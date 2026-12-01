"""Validate boot confirmation snapshots before they can replace the normal view."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import boot_confirmation


class BootConfirmationTests(unittest.TestCase):
    def test_watch_follows_pending_confirmation_to_terminal_status(self):
        with tempfile.TemporaryDirectory() as directory:
            status = Path(directory) / "installation.json"
            state = {"attempt_id": "update-1", "kind": "update", "state": "pending"}
            status.write_text(json.dumps(state))
            results = []

            def finish(_delay):
                replacement = status.with_suffix(".new")
                replacement.write_text(json.dumps(dict(state, state="confirmed")))
                replacement.replace(status)

            with patch("boot_confirmation.time.sleep", side_effect=finish) as sleep:
                boot_confirmation.watch(results.append, status)
            sleep.assert_called_once_with(2)
            self.assertEqual([item["state"] for item in results], ["pending", "confirmed"])

    def test_only_literal_true_marks_a_fallback_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            status = Path(directory) / "installation.json"
            state = {"attempt_id": "install-1", "kind": "install", "state": "failed",
                     "fallback": "Creality", "fallback_verified": "true"}
            status.write_text(json.dumps(state))
            self.assertFalse(boot_confirmation.read_status(status)["fallback_verified"])
            status.write_text(json.dumps(dict(state, state="unexpected")))
            with self.assertRaises(ValueError):
                boot_confirmation.read_status(status)
