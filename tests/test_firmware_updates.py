"""Keep firmware installation unavailable whenever printer state is unsafe."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_service import Service
import firmware_updates


class FirmwareUpdatesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = self.root / "touchscreen.cfg"
        config.write_text("[integration]\nprofile = unlocked\n")
        self.service = Service(config)
        self.service.connected = True
        self.service.publish_software({
            "automatic": True,
            "release": {"id": "release-1", "version": "1.5.0", "notes": "Do not push notes"},
        })

    def test_firmware_schedule_is_seeded_and_preserves_printer_settings(self):
        config = self.root / "updater.cfg"
        self.assertEqual(firmware_updates.load_check_timing(config), {
            "startup_delay_seconds": 30,
            "check_interval_seconds": 43200,
            "retry_interval_seconds": 300,
        })
        self.assertTrue(config.is_file())

        edited = "[firmware]\nstartup_delay_seconds = 0\ncheck_interval_seconds = 7200\nretry_interval_seconds = -1\n"
        config.write_text(edited)
        with self.assertLogs(level="WARNING"):
            self.assertEqual(firmware_updates.load_check_timing(config), {
                "startup_delay_seconds": 0,
                "check_interval_seconds": 7200,
                "retry_interval_seconds": 300,
            })
        self.assertEqual(config.read_text(), edited)

    def test_firmware_check_loop_uses_persistent_schedule_during_print(self):
        self.service.status = {
            "webhooks": {"state": "ready"},
            "print_stats": {"state": "printing"},
            "idle_timeout": {"state": "Printing"},
        }
        (self.root / "updater.cfg").write_text(
            "[firmware]\nstartup_delay_seconds = 10\ncheck_interval_seconds = 20\nretry_interval_seconds = 5\n"
        )
        now = 0
        checked_at = []

        def sleep(seconds):
            nonlocal now
            now += seconds
            if now > 35:
                raise StopIteration

        def command(action):
            if action == "status":
                return {}
            self.assertEqual(action, "check")
            checked_at.append(now)
            if len(checked_at) == 1:
                raise OSError("temporarily offline")
            return {}

        with patch("service.time.monotonic", side_effect=lambda: now), \
                patch("service.time.sleep", side_effect=sleep), \
                patch("firmware_updates.firmware_command", side_effect=command), \
                self.assertRaises(StopIteration):
            self.service.follow_firmware()
        self.assertEqual(checked_at, [10, 15, 35])

    def test_channel_preference_changes_only_after_authoritative_save(self):
        self.service.status = {"webhooks": {"state": "ready"},
                               "print_stats": {"state": "standby"},
                               "idle_timeout": {"state": "Idle"}}
        old = {"id": "old-offer", "version": "5.7.0-beta.1"}
        self.service.firmware_state["release"] = old
        self.service.publish_packages({"automatic": True, "package_id": "pkg", "packages": [
            {"name": "K2 System", "installed": "1", "version": "2"}]})
        self.service.firmware_progress({"installed_channel": "stable", "preferred_channel": "beta"})
        with patch("firmware_updates.firmware_command", return_value={
                "installed_channel": "stable", "preferred_channel": "alpha"}) as command:
            self.service.run_software_action({"action": "update_channel", "request_id": 5, "channel": "alpha"})
        command.assert_called_once_with("channel.set", channel="alpha")
        summary = self.service.software_summary
        self.assertEqual(summary["installed_channel"], "stable")
        self.assertEqual(summary["preferred_channel"], "alpha")
        self.assertTrue(summary["automatic"])
        self.assertEqual(summary["package_id"], "pkg")
        self.assertNotIn("release_id", summary)
        self.assertNotIn("error", self.service.software_response)
        self.assertTrue(self.service.firmware_check_requested)
        self.assertFalse(self.service.software_pending)
        self.assertFalse(self.service.firmware_request_pending)

    def test_channel_rejects_unsafe_or_unconfirmed_changes_without_clear_or_install(self):
        self.service.status = {"webhooks": {"state": "ready"},
                               "print_stats": {"state": "standby"},
                               "idle_timeout": {"state": "Idle"}}
        self.service.firmware_state["release"] = {"id": "old", "version": "5.7.0-alpha.1"}
        self.service.firmware_progress({"installed_channel": "stable", "preferred_channel": "alpha"})
        with patch("firmware_updates.firmware_command") as command:
            self.service.run_software_action({"action": "update_channel", "request_id": 1, "channel": "unknown"})
            self.assertIn("Choose", self.service.software_response["error"])
            self.service.status["print_stats"]["state"] = "printing"
            self.service.run_software_action({"action": "update_channel", "request_id": 2, "channel": "stable"})
            self.assertIn("idle", self.service.software_response["error"])
            command.assert_not_called()
            self.service.status["print_stats"]["state"] = "standby"
            command.return_value = {"installed_channel": "stable", "preferred_channel": "alpha"}
            self.service.run_software_action({"action": "update_channel", "request_id": 3, "channel": "stable"})
            self.assertIn("not confirmed", self.service.software_response["error"])
        self.assertEqual(self.service.software_summary["release_id"], "old")
        self.assertEqual(self.service.software_summary["preferred_channel"], "alpha")
        self.assertFalse(self.service.firmware_check_requested)
        # A lost set receipt may still have been accepted. The next authoritative
        # status invalidates the old offer without repeating the mutation.
        self.service.firmware_progress({"installed_channel": "stable", "preferred_channel": "stable"})
        self.assertNotIn("release_id", self.service.software_summary)
        self.assertEqual(self.service.software_summary["preferred_channel"], "stable")
        self.assertTrue(self.service.firmware_check_requested)

    def test_channel_status_and_check_use_authoritative_fields_without_guessing(self):
        self.service.firmware_progress({"installed_channel": "alpha", "preferred_channel": "stable"})
        self.assertEqual(self.service.software_summary["installed_channel"], "alpha")
        self.assertEqual(self.service.software_summary["preferred_channel"], "stable")
        with patch("firmware_updates.firmware_command", return_value={
                "installed_channel": "alpha", "preferred_channel": "stable",
                "release": {"id": "stable-offer", "version": "5.7.0"}}) as command:
            self.service.check_firmware()
        command.assert_called_once_with("check")
        self.assertEqual(self.service.software_summary["release_id"], "stable-offer")
        self.assertEqual(self.service.software_summary["installed_channel"], "alpha")
        self.service.firmware_progress({"installed_channel": "stable"})
        self.assertNotIn("installed_channel", self.service.software_summary)
        self.assertNotIn("preferred_channel", self.service.software_summary)
        self.assertNotIn("release_id", self.service.software_summary)

    def test_system_accepts_a_reviewed_package_set_and_recovers_lost_reply(self):
        plan = {"package_id": "set", "packages": [
            {"name": "k2-system", "installed": "1", "version": "2"}]}
        self.service.status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}}
        with patch("firmware_updates.SystemAPI") as api:
            call = api.return_value.call
            call.return_value = plan
            self.service.run_software_action({"action": "update_check", "request_id": 1})
            self.assertEqual(call.call_count, 2)
            call.assert_any_call("packages.check", None, timeout=48)
            call.assert_any_call("firmware.check", None, timeout=48)
            self.assertEqual(self.service.software_summary["packages"][0]["name"], "K2 System")
            call.reset_mock()
            call.side_effect = ConnectionResetError()
            self.service.run_software_action({"action": "update_packages", "confirmed": True,
                                              "release_id": "set", "request_id": 2})
            call.assert_called_once_with("packages.start", {"package_id": "set"}, timeout=15)
            self.assertTrue(self.service.package_updating)
            self.service.publish_packages({"package_result": "Packages updated.", "package_job": "job-1"})
            self.assertFalse(self.service.package_updating)
            self.assertNotIn("package_result", self.service.software_summary)
            self.assertEqual(self.service.software_summary["package_success"], "job-1")
            self.assertNotIn("package_id", self.service.software_summary)

    def test_package_restart_and_nonhealthy_outcome_keep_their_instructions(self):
        for result in ("Packages updated. Restart your printer to finish.",
                       "Packages installed. Check printer services before printing.",
                       "Printer busy. Check for updates again when idle."):
            self.service.publish_packages({"package_result": result, "package_job": "job-2"})
            self.assertNotIn("package_success", self.service.software_summary)
            self.assertNotIn("package_failure", self.service.software_summary)
            self.assertEqual(self.service.software_summary["package_result"], result)

    def test_package_failure_receipt_uses_existing_job_for_manual_and_auto_updates(self):
        for automatic, job in ((False, "manual-job"), (True, "automatic-job")):
            for result in firmware_updates.PACKAGE_FAILURE_RESULTS:
                with self.subTest(automatic=automatic, result=result):
                    self.service.publish_packages({"automatic": automatic, "package_result": result,
                                                   "package_updating": True, "package_job": job})
                    self.assertNotIn("package_failure", self.service.software_summary)
                    self.service.publish_packages({"automatic": automatic, "package_result": result,
                                                   "package_job": job})
                    self.assertNotIn("package_success", self.service.software_summary)
                    self.assertNotIn("package_result", self.service.software_summary)
                    self.assertEqual(self.service.software_summary["package_failure"], job)
            self.service.submit({"action": "update_result_seen", "result": "failed",
                                 "package_job": "other-job"})
            self.assertNotEqual(self.service.prefs.get("package_failure_seen"), job)
            self.service.submit({"action": "update_result_seen", "result": "failed", "package_job": job})
            self.assertEqual(self.service.prefs["package_failure_seen"], job)
            restarted = Service(self.root / "touchscreen.cfg")
            self.assertEqual(restarted.prefs["package_failure_seen"], job)
        self.service.publish_packages({"package_result": "Package update failed."})
        self.assertNotIn("package_failure", self.service.software_summary)
        self.assertEqual(self.service.software_summary["package_result"], "Package update failed.")

    def test_worker_launch_rejection_uses_only_new_failure_receipt(self):
        self.service.publish_packages({"package_id": "set", "package_job": "old",
                                       "packages": [{"name": "k2-system", "version": "2", "installed": "1"}]})
        request = {"action": "update_packages", "confirmed": True, "release_id": "set", "request_id": 1}
        for job in ("old", "new"):
            with self.subTest(job=job):
                with patch("firmware_updates.command", side_effect=[
                        ValueError("worker could not start"),
                        {"package_job": job, "package_result": "Could not start the package update."}]):
                    self.service.run_software_action(request)
                if job == "old":
                    self.assertIn("error", self.service.software_response)
                    self.assertNotIn("package_failure", self.service.software_summary)
                else:
                    self.assertNotIn("error", self.service.software_response)
                    self.assertEqual(self.service.software_summary["package_failure"], "new")

    def test_package_failure_reason_is_logged_once_per_reported_job(self):
        state = {"package_job": "first", "package_result": "Could not pause print submissions."}
        with patch("builtins.print") as log:
            self.service.publish_packages(state)
            self.service.publish_packages(state)
            self.service.publish_packages({**state, "package_job": "second"})
        self.assertEqual(log.call_count, 2)
        self.assertIn("Could not pause print submissions.", log.call_args_list[0].args[0])

    def test_firmware_remains_available_without_package_status(self):
        service = self.service
        service.publish_packages(None)
        self.assertFalse(service.software_summary["connected"])
        release = {"id": "fw", "version": "2.0", "notes": "Updated kernel"}
        with patch("firmware_updates.firmware_command", return_value={"release": release}):
            service.check_firmware()
            service.publish_packages(None)
            self.assertEqual(service.software_summary["release_id"], "fw")
            self.assertTrue(service.software_summary["packages_offline"])
            with patch("firmware_updates.command", side_effect=OSError("offline")):
                service.run_software_action({"action": "update_check", "request_id": 1})
                self.assertEqual(service.software_response["release_id"], "fw")
            service.run_software_action({"action": "update_details", "request_id": 2, "release_id": "fw"})
            self.assertEqual(service.software_response["version"], "2.0")
        service.status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}}
        service.status["filament_switch_sensor filament_sensor"] = {"filament_detected": False}
        with patch("firmware_updates.SystemAPI") as api:
            api.return_value.call.return_value = {"stage": "downloading"}
            service.run_software_action({"action": "update_install", "confirmed": True,
                                         "request_id": 3, "release_id": "fw"})
            api.return_value.call.assert_called_once_with(
                "firmware.install", {"release_id": "fw", "confirmed": True}, timeout=48)
        self.assertEqual(service.software_summary["stage"], "Downloading firmware")
        service.publish_packages({"package_updating": True})
        service.publish_packages(None)
        self.assertTrue(service.package_updating)
        service.publish_packages({"automatic": True})
        self.assertFalse(service.package_updating)
        self.assertFalse(service.software_summary["packages_offline"])

    def test_subscription_does_not_read_details(self):
        with patch("firmware_updates.read_object") as read:
            self.service.publish_software({"release": {"id": "release-2", "version": "1.6.0"}})
        read.assert_not_called()
        self.assertEqual(self.service.software_summary["release_id"], "release-2")
        self.assertNotIn("notes", self.service.software_summary)

    def test_component_notes_reach_the_last_section(self):
        notes = ("## K2 Unlocked\n\n### ✨ New Features\n\n- Printer’s camera\n" +
                 "Example\n" * 1200 + "## Camera — v2\n\n### 🐛 Bug Fixes\n\n- Fixed focus")
        (self.root / "available.json").write_text(json.dumps({
            "release": {"id": "release-1", "version": "2", "notes": notes},
        }))
        with patch.object(firmware_updates, "RUNTIME", self.root):
            sections = self.service.software_details("release-1")["sections"]
        self.assertEqual([s["name"] for s in sections], ["K2 Unlocked", "Camera"])
        self.assertIn("Printer's camera", sections[0]["text"])
        self.assertIn("Fixed focus", sections[1]["text"])

    def test_release_notes_preserve_source_order_and_all_h2_sections(self):
        summary = "## Summary\n\n- Keep upgrades reliable.\n- Preserve printer settings.\n"
        component = "\n## K2 Unlocked\n\n### 🐛 Bug Fixes\n\n- Fix a defect.\n"
        other = "\n## Touchscreen — v2\n\n- See [the guide](https://example.com)."
        preamble = ("# Hardware improvements\n\n> [!WARNING]\n"
                    "> **Development pre-release.**\n\nWelcome.")
        for prefix in ("", preamble + "\n\n"):
            with self.subTest(prefix=prefix):
                result = firmware_updates.release_notes(prefix + summary + component + other)
                sections = result["sections"]
                self.assertEqual([s["name"] for s in sections],
                                 ["Summary", "K2 Unlocked", "Touchscreen"])
                self.assertTrue(sections[0]["text"].startswith("• Keep upgrades reliable."))
                self.assertEqual(sections[1]["text"], "Bug Fixes\n• Fix a defect.")
                self.assertEqual(sections[2]["version"], "v2")
                self.assertEqual(sections[2]["text"], "• See the guide.")
                self.assertEqual(result["preamble"], [
                    {"kind": "heading", "text": "Hardware improvements"},
                    {"kind": "text", "text": "Warning: Development pre-release."},
                    {"kind": "text", "text": "Welcome."},
                ] if prefix else [])

    def test_release_notes_keep_named_sections_in_order_without_merging(self):
        sections = firmware_updates.release_notes(
            "## Overview\n\n- Same detail.\n## Summary\n\n- Same detail.\n"
            "## Overview\n\n- Another detail.\n## Camera\n\nCamera fixes.")["sections"]
        self.assertEqual([s["name"] for s in sections], ["Overview", "Summary", "Overview", "Camera"])
        self.assertEqual(sections[2]["text"], "• Another detail.")

    def test_release_notes_plain_text_is_sanitized(self):
        self.assertEqual(firmware_updates.release_notes("# Title\n\n> [!WARNING]\n> **Warning.**\n"),
                         {"preamble": [{"kind": "heading", "text": "Title"},
                                       {"kind": "text", "text": "Warning: Warning."}]})

    def test_package_update_state_survives_command_acknowledgement(self):
        with patch("service.threading.Thread"):
            self.service.submit({"action": "update_packages", "request_id": 1})
        self.assertTrue(self.service.snapshot()["package_updating"])
        self.service.publish_software({"package_updating": True})
        with patch.object(self.service, "install_software"):
            self.service.run_software_action({"action": "update_packages", "release_id": "set", "request_id": 1})
        self.assertTrue(self.service.snapshot()["package_updating"])
        self.service.publish_software({"package_updating": False})
        self.assertFalse(self.service.snapshot()["package_updating"])

    def test_restart_and_completion_with_inventory_open(self):
        self.service.visible_page = "installed"
        plan = {"package_id": "set", "package_updating": True,
                "packages": [{"name": "Touchscreen", "installed": "1", "version": "2"}]}
        with patch("service.threading.Thread") as worker:
            self.service.publish_software(plan)
            self.assertTrue(self.service.package_updating)
            with self.assertRaisesRegex(ValueError, "in progress"):
                self.service.install_software({"action": "update_packages", "confirmed": True}, "set")
            worker.reset_mock()
            self.service.publish_software({"package_updating": False})
            worker.assert_called_once_with(target=self.service.refresh_inventory, daemon=True)
            self.assertFalse(self.service.package_updating)
            self.assertNotIn("packages", self.service.software_summary)

    def test_package_restart_dialogs_stay_in_history(self):
        self.service.publish_software({"package_updating": True})
        self.service.event("Request failed", "Restarting", modal=True)
        self.assertEqual(self.service.messages.events[-1]["detail"], "Restarting")
        self.assertFalse(self.service.notices)
        self.service.event("Printer fault", "Check heater", fault=True)
        self.assertEqual(self.service.notices[-1]["detail"], "Check heater")
        self.service.publish_software({"package_updating": False})
        self.service.event("Request failed", "After update", modal=True)
        self.assertEqual(self.service.notices[-1]["detail"], "After update")

    def test_details_require_matching_release(self):
        (self.root / "available.json").write_text(json.dumps({
            "release": {"id": "release-1", "version": "1.5.0", "notes": "Example notes"},
        }))
        with patch.object(firmware_updates, "RUNTIME", self.root):
            self.assertEqual(self.service.software_details("release-1")["notes"], "Example notes")
            with self.assertRaisesRegex(ValueError, "release changed"):
                self.service.software_details("release-2")

    def test_new_request_clears_retained_response_with_reused_id(self):
        self.service.software_response = {"request_id": 1, "notes": "Stale notes"}
        with patch("service.threading.Thread") as worker:
            self.service.submit({"action": "update_check", "request_id": 1})
        worker.return_value.start.assert_called_once_with()
        self.assertTrue(self.service.software_pending)
        self.assertEqual(self.service.software_response, {})

    def test_home_receives_details_only_after_request(self):
        self.service.visible_page = "home"
        self.assertEqual(self.service.snapshot()["software_response"], {})
        with patch.object(self.service, "software_details", return_value={
            "release_id": "release-1", "version": "1.5.0", "notes": "Example notes",
        }):
            self.service.run_software_action({
                "action": "update_details", "request_id": 1, "release_id": "release-1",
            })
        self.assertEqual(self.service.snapshot()["software_response"]["notes"], "Example notes")

    def test_install_requires_idle_and_explicit_confirmation(self):
        def install(state, confirmed=True):
            self.service.status = {
                "webhooks": {"state": "ready"}, "print_stats": {"state": state},
                "filament_switch_sensor filament_sensor": {"filament_detected": False},
            }
            self.service.run_software_action({
                "action": "update_install", "request_id": 1,
                "release_id": "release-1", "confirmed": confirmed,
            })

        with patch("firmware_updates.command") as command:
            for state, reason in (("printing", "print to finish"), ("paused", "paused print"),
                                  ("", "current operation"), ("error", "print error")):
                with self.subTest(state=state):
                    install(state)
                    self.assertIn(reason, self.service.software_response["error"])
            install("standby", confirmed=False)
            command.assert_not_called()
            install("standby")
            command.assert_called_once_with("install", release_id="release-1")

    def test_packages_still_report_known_activity_when_klipper_is_not_ready(self):
        for state in ("printing", "paused", "error"):
            with self.subTest(state=state):
                reason = firmware_updates.install_wait_reason({
                    "webhooks": {"state": "shutdown"}, "print_stats": {"state": state},
                }, True, package=True)
                self.assertTrue(reason)

    def test_packages_allow_unavailable_klipper_and_unready_motors(self):
        for connected, status in (
            (False, {}),
            (True, {"webhooks": {"state": "shutdown"}}),
            (True, {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
                    "motor_control": {"motor_ready": False}}),
        ):
            with self.subTest(connected=connected, status=status):
                self.service.connected = connected
                self.service.status = status
                self.service.publish_packages({"package_id": "set", "packages": [
                    {"name": "k2-system", "version": "2", "installed": "1"}]})
                with patch("firmware_updates.command", return_value={}) as command:
                    self.service.run_software_action({"action": "update_packages", "confirmed": True,
                                                     "release_id": "set", "request_id": 6})
                    command.assert_called_once_with("update_packages", package_id="set")
                self.assertNotIn("error", self.service.software_response)

    def test_idle_null_filament_activity_allows_installation(self):
        self.service.status = {
            "webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
            "k2_cfs": {"change_pending": False, "filament_activity": None},
            "filament_switch_sensor filament_sensor": {"filament_detected": False},
        }
        with patch("firmware_updates.command", return_value={"stage": "downloading"}) as command:
            self.service.run_software_action({"action": "update_install", "confirmed": True,
                                             "release_id": "release-1", "request_id": 5})
            command.assert_called_once_with("install", release_id="release-1")
        self.assertNotIn("error", self.service.software_response)

    def test_pending_save_does_not_block_package_request_and_errors_explain_failure(self):
        from firmware_updates import SystemAPIError
        self.service.publish_packages({"package_id": "set", "packages": [
            {"name": "k2-system", "version": "2", "installed": "1"}]})
        self.service.status = {"webhooks": {"state": "ready"},
                               "print_stats": {"state": "standby"},
                               "configfile": {"save_config_pending": True}}
        message = "Could not save pending settings. Check the printer console and try again."
        with patch("firmware_updates.SystemAPI") as api:
            api.return_value.call.side_effect = SystemAPIError(message, "config_save_failed")
            self.service.run_software_action({"action": "update_packages", "confirmed": True,
                                             "release_id": "set", "request_id": 4})
            api.return_value.call.assert_called_once_with(
                "packages.start", {"package_id": "set"}, timeout=15)
        self.assertEqual(self.service.software_response["error"], message)
        self.assertFalse(self.service.package_updating)

    def test_automatic_toggle_is_available_during_printing(self):
        self.service.status = {"print_stats": {"state": "printing"}}
        with patch("firmware_updates.command", return_value={"automatic": False}) as command:
            self.service.run_software_action({
                "action": "update_automatic", "request_id": 1, "enabled": False,
            })
        command.assert_called_once_with("set_automatic", enabled=False)

    def test_installed_components_use_manifest_version_across_apk_revisions(self):
        database = self.root / "installed"
        marker = self.root / "k2-unlocked-camera.json"
        with patch.object(firmware_updates, "APK_DB", database), \
                patch.object(firmware_updates, "COMPONENT_VERSIONS", self.root):
            for apk in ("3.2.0_beta1-r0", "3.2.0_beta1-r3"):
                database.write_text(f"P:k2-unlocked-camera\nV:{apk}\n")
                marker.write_text(json.dumps({"apk_version": apk, "component_version": "3.2.0-beta.1"}))
                self.service.refresh_inventory()
                self.assertEqual(self.service.software_summary["components"][-1],
                                 {"name": "Camera", "version": "3.2.0-beta.1"})
                self.assertEqual(database.read_text(), f"P:k2-unlocked-camera\nV:{apk}\n")

    def test_stale_or_invalid_component_metadata_preserves_installed_apk_version(self):
        marker = self.root / "k2-new-tool.json"
        with patch.object(firmware_updates, "COMPONENT_VERSIONS", self.root):
            for value in ("invalid", "[]", "{}", '{"apk_version":"2-r4","component_version":1}',
                          '{"apk_version":"2-r3","component_version":"2"}'):
                with self.subTest(value=value):
                    marker.write_text(value)
                    self.assertEqual(firmware_updates.installed_version("k2-new-tool", "2-r4"), "2-r4")

    def test_running_apk_inventory_includes_new_packages_and_revisions(self):
        database = self.root / "installed"
        database.write_text("P:busybox\nV:1.0\n\nP:k2-new-tool\nV:2.0-r3\n\n"
                            "P:k2-unlocked-camera\nV:1.3-r1\n")
        with patch.object(firmware_updates, "APK_DB", database):
            self.service.refresh_inventory()
            items = self.service.software_summary["components"]
            self.assertEqual([(i["name"], i["version"]) for i in items if not i.get("system")],
                             [("Camera", "1.3-r1"), ("K2 New Tool", "2.0-r3")])
            database.write_text("P:k2-new-tool\nV:2.0-r4\n")
            self.service.refresh_inventory()
            self.assertEqual(self.service.software_summary["components"][-1]["version"], "2.0-r4")

    def test_package_labels_preserve_service_and_application_names(self):
        names = {
            "k2-application-settings": "K2 Application Settings",
            "k2-boot-cleanup": "K2 Boot Cleanup",
            "k2-bootsplash": "Boot Splash",
            "k2-data-layout": "K2 Data Layout",
            "k2-unlocked-config": "K2 Config",
            "k2-unlocked-ngnix-config": "NGINX Config",
            "k2-unlocked-fluidd": "Fluidd",
            "k2-unlocked-klipper": "Klipper",
            "k2-unlocked-mainsail": "Mainsail",
            "k2-unlocked-moonraker": "Moonraker",
        }
        for package, label in names.items():
            self.assertEqual(firmware_updates.package_name(package), label)

    def test_missing_feed_and_firmware_metadata_are_both_reported(self):
        packages = "Package updates unavailable (HTTP 404)\nPackages.adb was not found"
        firmware = "Firmware updates unavailable (HTTP 404)\nlatest.json was not found"
        with patch("firmware_updates.command", side_effect=ValueError(packages)), \
                patch("firmware_updates.firmware_command", side_effect=ValueError(firmware)):
            self.service.run_software_action({"action": "update_check", "request_id": 4})
        self.assertEqual(self.service.software_response["error"], packages + "\n\n" + firmware)

    def test_review_distinguishes_new_k2_packages_and_dependencies(self):
        plan = firmware_updates.package_update({"package_id": "set", "packages": [
            {"name": "k2-system", "installed": "1", "version": "2", "notes": "Faster startup"},
            {"name": "k2-unlocked-new-feature", "installed": "", "version": "1"},
            {"name": "libdemo", "installed": "", "version": "1"},
        ]})
        system, feature, library = plan["packages"]
        self.assertFalse(system["new"])
        self.assertEqual(system["notes"], "Faster startup")
        self.assertNotIn("notes", library)
        self.assertEqual(feature["name"], "New Feature")
        self.assertTrue(feature["new"])
        self.assertFalse(library.get("new"))
        self.assertEqual(library["name"], "libdemo")

    def test_shared_release_keeps_service_versions_and_one_transaction(self):
        system = dict(name="k2-system", installed="1", version="2")
        network = dict(name="k2-network", installed="", version="3")
        boot = dict(name="k2-bootsplash", installed="1", version="4")
        other = dict(name="libdemo", installed="", version="1")
        release = dict(repository="carmanspb/k2-unlocked-platform-services",
                       tag="v2.0.0", packages=[system, network], notes="What’s new")
        single = dict(release, tag="v1.0.0", packages=[boot], notes="Boot changes")
        state = dict(package_id="complete", packages=[system, other, boot, network], releases=[release, single])
        plan = firmware_updates.package_update(state)
        group, dependency, standalone = plan["packages"]
        self.assertEqual(plan["package_id"], "complete")
        self.assertEqual(group["name"], "K2 Platform Services")
        self.assertEqual(group["version"], "v2.0.0")
        self.assertEqual(group["notes"], "What's new")
        self.assertEqual(group["members"], [
            {"name": "K2 System", "change": "1 → 2"},
            {"name": "K2 Network", "change": "New package  ·  3"}])
        self.assertEqual(dependency, other)
        self.assertEqual(standalone["notes"], "Boot changes")
        self.assertEqual(standalone["name"], "Boot Splash")
        self.assertEqual(state["packages"], [system, other, boot, network])

    def test_grouped_install_requires_current_plan_confirmation_and_idle(self):
        packages = [{"name": "Camera", "version": "2-r0", "installed": "1-r0"},
                    {"name": "Library", "version": "1-r0", "installed": ""}]
        with self.assertRaises(ValueError):
            firmware_updates.package_update({"package_id": "set-1", "packages": packages + [{}]})
        self.service.publish_software({"automatic": True, "package_id": "set-1", "packages": packages})
        request = {"action": "update_packages", "request_id": 10, "release_id": "set-1"}
        self.service.status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}}
        with patch("firmware_updates.command", return_value={"package_updating": True}) as command:
            self.service.run_software_action(request)
            request["confirmed"] = True
            self.service.run_software_action(dict(request, release_id="old"))
            self.service.status["print_stats"]["state"] = "printing"
            self.service.run_software_action(request)
            command.assert_not_called()
            self.service.status["print_stats"]["state"] = "standby"
            self.service.run_software_action(request)
            command.assert_called_once_with("update_packages", package_id="set-1")

    def test_seen_notice_survives_restart_and_ignores_stale_ids(self):
        self.service.submit({"action": "update_seen", "release_id": "release-1"})
        self.service.submit({"action": "update_seen", "release_id": "old"})
        restarted = Service(self.root / "touchscreen.cfg")
        self.assertEqual(restarted.prefs["firmware_notice"], "release-1")


    def test_interrupted_attempt_status_survives_backend_restart_and_acknowledgment(self):
        attempt = "A" * 26
        failed = {"stage": "failed", "attempt_id": attempt, "target_version": "5.9.0-beta.1",
                  "reason": "handoff-interrupted", "installed_channel": "alpha",
                  "installed_version": "5.7.0-alpha.1",
                  "preferred_channel": "beta"}
        self.service.firmware_progress(failed)
        state = self.service.snapshot()
        self.assertFalse(state["firmware_status_pending"])
        self.assertFalse(state["firmware_updating"])
        software = state["software"]
        self.assertEqual(software["firmware_result"], "failed")
        self.assertEqual(software["firmware_attempt"], attempt)
        self.assertEqual(software["message"],
                         "The firmware installer could not start. Please report this issue on GitHub.")
        self.assertNotIn("5.9.0-beta.1", software["message"])
        self.assertNotIn("5.7.0-alpha.1", software["message"])
        self.service.submit({"action": "update_result_seen", "attempt_id": "B" * 26, "result": "failed"})
        self.assertIsNone(self.service.prefs.get("firmware_result_seen"))
        before_action = Service(self.root / "touchscreen.cfg")
        before_action.firmware_progress(failed)
        self.assertIsNone(before_action.prefs.get("firmware_result_seen"))
        self.assertEqual(before_action.software_summary["firmware_attempt"], attempt)
        self.service.submit({"action": "update_result_seen", "attempt_id": attempt, "result": "failed"})
        restarted = Service(self.root / "touchscreen.cfg")
        self.assertEqual(restarted.prefs["firmware_result_seen"], attempt + ":failed")
        restarted.firmware_progress(failed)
        self.assertEqual(restarted.software_summary["firmware_attempt"], attempt)
        restarted.firmware_progress({"stage": "staged"})
        self.assertNotIn("firmware_result", restarted.software_summary)
        self.assertNotIn("message", restarted.software_summary)

    def test_confirmed_attempt_result_and_distinct_retry(self):
        attempt = "A" * 26
        self.service.firmware_progress({"stage": "restarting", "attempt_id": attempt})
        self.assertTrue(self.service.firmware_updating)
        self.service.firmware_progress({"stage": "complete", "attempt_id": attempt,
                                        "target_version": "5.9.0-beta.1"})
        self.assertEqual(self.service.software_summary["firmware_result"], "complete")
        self.assertIn("Firmware upgraded.", self.service.software_summary["message"])
        self.assertFalse(self.service.firmware_updating)
        self.service.firmware_progress({"stage": "complete", "attempt_id": attempt,
                                        "reason": "status-unavailable"})
        self.assertEqual(self.service.software_summary["firmware_result_title"], "Firmware upgrade incomplete")
        self.assertIn("could not be completed", self.service.software_summary["message"])
        self.service.submit({"action": "update_result_seen", "attempt_id": attempt, "result": "complete"})
        self.service.firmware_progress({"stage": "failed", "attempt_id": "B" * 26,
                                        "reason": "trial-identity"})
        self.assertEqual(self.service.prefs["firmware_result_seen"], attempt + ":complete")
        self.assertEqual(self.service.software_summary["firmware_attempt"], "B" * 26)
        self.assertIn("Please report this issue on GitHub.", self.service.software_summary["message"])

    def test_historical_completion_preserves_new_firmware_offer(self):
        channels = {"installed_channel": "beta", "preferred_channel": "alpha"}
        receipt = {**channels, "stage": "complete", "attempt_id": "A" * 26,
                   "release_id": "installed-offer", "target_version": "5.9.1-beta.1",
                   "installed_version": "5.9.1-beta.1"}
        self.service.firmware_progress(receipt)
        with patch("firmware_updates.firmware_command", return_value={**channels,
                "release": {"id": "new-offer", "version": "5.9.2-beta.1"}}):
            self.service.check_firmware()
        for _ in range(3):
            self.service.firmware_progress(receipt)
            self.assertEqual(self.service.software_summary["release_id"], "new-offer")
            self.assertEqual(self.service.software_summary["version"], "5.9.2-beta.1")
            self.assertEqual(self.service.software_summary["firmware_result"], "complete")
        self.service.firmware_progress({**receipt, "release_id": "new-offer",
            "target_version": "5.9.2-beta.1", "installed_version": "5.9.2-beta.1"})
        self.assertEqual(self.service.software_summary["release_id"], "new-offer")
        with patch("firmware_updates.firmware_command", return_value={**channels, "release": None}):
            self.service.check_firmware()
        self.assertNotIn("release_id", self.service.software_summary)

    def test_green_firmware_success_requires_matching_verified_receipt(self):
        receipt = {"stage": "complete", "attempt_id": "A" * 26,
                   "target_version": "5.9.0-beta.1", "installed_version": "5.9.0-beta.1"}
        self.service.firmware_progress(receipt)
        self.assertEqual(self.service.software_summary["firmware_installed_version"], "5.9.0-beta.1")
        # Each transition must remove the earlier green success evidence.
        for mutation in ({"reason": "status-unavailable"}, {"reason": "cleanup", "stage": "failed"},
                         {"stage": "confirming"}, {"installed_version": "5.7.0-alpha.1"},
                         {"installed_version": None}, {"attempt_id": "invalid"},
                         {"target_version": "invalid", "installed_version": "invalid"}):
            with self.subTest(mutation=mutation):
                self.service.firmware_progress(receipt)
                self.service.firmware_progress({**receipt, **mutation})
                self.assertNotIn("firmware_installed_version", self.service.software_summary)
        restarted = Service(self.root / "touchscreen.cfg")
        restarted.firmware_progress(receipt)
        self.assertEqual(restarted.software_summary["firmware_installed_version"], "5.9.0-beta.1")
        restarted.firmware_progress({"stage": "failed", "reason": "trial-health",
                                     "attempt_id": "B" * 26})
        self.assertNotIn("firmware_installed_version", restarted.software_summary)

    def test_stale_confirmed_offer_discovers_current_release_without_installing_it(self):
        self.service.status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
                               "filament_switch_sensor filament_sensor": {"filament_detected": False}}
        old = {"id": "release-1", "version": "1.5.0", "notes": "Old notes"}
        new = {"id": "release-2", "version": "1.6.0", "notes": "New notes"}
        self.service.firmware_state["release"] = old
        self.service.firmware_connected = True
        self.service.publish_update_state()
        self.assertEqual(self.service.software_summary["release_id"], "release-1")
        with patch("firmware_updates.command", side_effect=firmware_updates.FirmwareOfferChanged("stale")) as install, \
                patch("firmware_updates.firmware_command", return_value={"release": new}) as check:
            self.service.run_software_action({"action": "update_install", "request_id": 5,
                                             "confirmed": True, "release_id": "release-1"})
            install.assert_called_once_with("install", release_id="release-1")
            check.assert_called_once_with("check")
        self.assertEqual(self.service.software_response["release_id"], "release-2")
        self.assertEqual(self.service.software_response["notes"], "New notes")
        self.assertNotIn("error", self.service.software_response)
        self.assertFalse(self.service.firmware_updating)

    def test_stale_async_offer_refreshes_once_and_never_replays_failure(self):
        old = {"id": "release-1", "version": "1.5.0", "notes": "Old notes"}
        new = {"id": "release-2", "version": "1.6.0", "notes": "New notes"}
        self.service.firmware_state["release"] = old
        receipt = {"stage": "failed", "reason": "offer-changed", "attempt_id": "A" * 26}
        self.service.firmware_progress(receipt)
        self.assertTrue(self.service.firmware_check_requested)
        self.assertNotIn("release_id", self.service.software_summary)
        self.assertNotIn("firmware_result", self.service.software_summary)
        self.service.firmware_check_requested = False
        with patch("firmware_updates.firmware_command", return_value={"release": new}):
            self.service.check_firmware()
        self.service.firmware_progress(receipt)
        self.assertFalse(self.service.firmware_check_requested)
        self.assertEqual(self.service.software_summary["release_id"], "release-2")
        self.assertNotIn("firmware_result", self.service.software_summary)
        self.service.firmware_progress({**receipt, "attempt_id": "B" * 26})
        self.assertTrue(self.service.firmware_check_requested)

    def test_install_preserves_typed_stale_error(self):
        from system_api import SystemAPIError
        with patch("firmware_updates.SystemAPI") as api:
            api.return_value.call.side_effect = SystemAPIError("stale", "stale")
            with self.assertRaises(firmware_updates.FirmwareOfferChanged):
                firmware_updates.firmware_command("install", release_id="old")
            with self.assertRaises(ValueError) as result:
                firmware_updates.firmware_command("check")
            self.assertNotIsInstance(result.exception, firmware_updates.FirmwareOfferChanged)

    def test_incomplete_firmware_outcomes_share_one_safe_message(self):
        message = "The firmware upgrade could not be completed. Please report this issue on GitHub."
        receipt = {"stage": "failed", "attempt_id": "A" * 26,
                   "target_version": "5.9.0-beta.1", "installed_version": "5.9.0-beta.1"}
        for reason in ("trial-identity", "trial-health", "confirmation", "cleanup", "status-unavailable"):
            with self.subTest(reason=reason):
                result = firmware_updates.firmware_result({**receipt, "reason": reason})
                self.assertEqual(result["message"], message)
                self.assertEqual(result["firmware_result_title"], "Firmware upgrade incomplete")
                self.assertNotIn("firmware_installed_version", result)
        result = firmware_updates.firmware_result({**receipt, "stage": "complete", "reason": "status-unavailable"})
        self.assertEqual(result["message"], message)
        self.assertEqual(result["firmware_result_title"], "Firmware upgrade incomplete")
        self.assertNotIn("firmware_installed_version", result)
        self.assertEqual(firmware_updates.firmware_result({"stage": "failed", "reason": "status-unavailable"}),
                         {"message": message})

    def test_firmware_available_with_broken_package_feed(self):
        release = {"id": "new", "version": "2.0.0", "platform": "2.0.0", "kernel": "6.18.2"}
        with patch("firmware_updates.command", side_effect=OSError("offline")), \
                patch("firmware_updates.firmware_command", return_value={"release": release}):
            self.service.run_software_action({"action": "update_check", "request_id": 8})
        self.assertEqual(self.service.software_response["release_id"], "new")
        self.assertIn("6.18.2", self.service.software_response["notes"])

    def test_firmware_waits_for_an_empty_sensor_and_finished_unload(self):
        request = {"action": "update_install", "confirmed": True, "request_id": 2, "release_id": "release-1"}
        status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}}
        self.service.status = status
        with patch("firmware_updates.command") as command:
            for detected, action in ((True, ""), (None, ""), (False, "unload"), (False, "load")):
                with self.subTest(detected=detected, action=action):
                    status["filament_switch_sensor filament_sensor"] = {"filament_detected": detected}
                    status["k2_cfs"] = {"filament_activity": {"action": action}}
                    self.service.run_software_action(request)
                    self.assertIn("filament", self.service.software_response["error"])
                    self.assertFalse(self.service.snapshot()["firmware_updating"])
            command.assert_not_called()

    def test_firmware_blocks_from_confirmation_and_releases_on_rejection(self):
        request = {"action": "update_install", "confirmed": True, "request_id": 2, "release_id": "release-1"}
        self.service.status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
                               "filament_switch_sensor filament_sensor": {"filament_detected": False}}
        with patch("service.threading.Thread"), patch("firmware_updates.command", side_effect=ValueError("busy")):
            self.service.submit(request)
            self.assertTrue(self.service.snapshot()["firmware_updating"])
            self.service.run_software_action(request)
            self.assertEqual(self.service.software_response["error"], "busy")
            self.assertFalse(self.service.snapshot()["firmware_updating"])

    def test_firmware_lost_reply_waits_for_status_and_does_not_retry(self):
        self.service.status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
                               "filament_switch_sensor filament_sensor": {"filament_detected": False}}
        with patch("firmware_updates.SystemAPI") as api:
            api.return_value.call.side_effect = ConnectionRefusedError()
            self.service.run_software_action({"action": "update_install", "confirmed": True,
                                              "request_id": 1, "release_id": "release-1"})
            self.assertIn("error", self.service.software_response)
            self.assertFalse(self.service.snapshot()["firmware_updating"])
        with patch("firmware_updates.command", side_effect=OSError("lost")) as command:
            self.service.run_software_action({"action": "update_install", "confirmed": True,
                                              "request_id": 2, "release_id": "release-1"})
            command.assert_called_once()
            self.assertTrue(self.service.snapshot()["firmware_updating"])
        for end in ("failed", "complete"):
            for stage in ("downloading", "preparing", "restarting", "confirming"):
                self.service.firmware_progress({"stage": stage})
                self.service.publish_packages(None)
                self.assertTrue(self.service.snapshot()["firmware_updating"])
            self.service.firmware_progress({"stage": end})
            self.assertFalse(self.service.snapshot()["firmware_updating"])

    def test_firmware_install_is_confirmed_once(self):
        with patch("firmware_updates.SystemAPI") as api:
            api.return_value.call.return_value = {"stage": "downloading"}
            self.service.status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}}
            self.service.status["filament_switch_sensor filament_sensor"] = {"filament_detected": False}
            self.service.run_software_action({"action": "update_install", "confirmed": True,
                                              "request_id": 2, "release_id": "release-1"})
            api.return_value.call.assert_called_once_with(
                "firmware.install", {"release_id": "release-1", "confirmed": True}, timeout=48)
            self.assertEqual(self.service.software_summary["stage"], "Downloading firmware")
