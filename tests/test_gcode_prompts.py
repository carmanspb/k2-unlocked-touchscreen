"""Klipper action prompts are distinct from ordinary errors and survive reconnects."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from gcode_prompts import GcodePrompts
import test_service


LINES = (
    "// Bed debris detected; clear the bed and retry homing",
    "// action:prompt_begin Bed debris detected",
    "// action:prompt_text Remove the object from the bed before retrying homing.",
    "// action:prompt_button Retry homing|RETRY_BED_INSPECTION|primary",
    "// action:prompt_button Cancel homing|CANCEL_BED_INSPECTION|error",
    "// action:prompt_show",
)


class PromptParserTests(unittest.TestCase):
    def test_builds_and_ends_prompt_without_treating_info_as_action(self):
        prompts = GcodePrompts()
        self.assertFalse(prompts.response(LINES[0]))
        for line in LINES[1:]:
            self.assertTrue(prompts.response(line))
        self.assertEqual(prompts.current["title"], "Bed debris detected")
        self.assertEqual(prompts.current["buttons"][0]["script"], "RETRY_BED_INSPECTION")
        self.assertTrue(prompts.response("// action:prompt_end"))
        self.assertIsNone(prompts.current)

    def test_reconnect_restores_and_unblocks_debris_prompt(self):
        prompts = GcodePrompts()
        prompts.restore_bed_inspection({"blocked": True, "reason": LINES[0]})
        self.assertEqual(prompts.current["buttons"][0]["label"], "Retry homing")
        self.assertEqual(prompts.current["buttons"][1]["script"], "CANCEL_BED_INSPECTION")
        prompts.restore_bed_inspection({"blocked": False, "reason": None})
        self.assertIsNone(prompts.current)

    def test_no_extrusion_dialog_restores_and_clears(self):
        prompts = GcodePrompts()
        prompts.restore_failed_print({"print_active": True, "no_extrusion_prompt_active": True})
        self.assertEqual(prompts.current["title"], "Filament may not be extruding")
        self.assertTrue(prompts.current["detail"].endswith("nozzle or extruder is blocked."))
        self.assertEqual([button["script"] for button in prompts.current["buttons"]],
                         ["RESUME", "CANCEL_PRINT"])
        prompts.restore_failed_print({"print_active": True, "no_extrusion_prompt_active": False})
        self.assertIsNone(prompts.current)

    def test_reconnect_restores_and_ends_failed_print_prompt(self):
        prompts = GcodePrompts()
        prompts.restore_failed_print({"print_active": True, "failed_prompt_active": True})
        self.assertEqual([button["script"] for button in prompts.current["buttons"]],
                         ["RESUME", "CANCEL_PRINT"])
        prompts.restore_failed_print({"print_active": False, "failed_prompt_active": False})
        self.assertIsNone(prompts.current)


class PromptServiceTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_filament_continue_does_not_overtake_pending_service_move(self):
        import action_policy
        from unittest import mock
        prompt_state = {"kind": "insert", "start": True, "title": "Insert filament",
                        "detail": "Insert filament.", "ready": True}
        self.s.gcode_prompts.restore_filament(prompt_state)
        prompt = self.s.gcode_prompts.current
        self.s.operations[1] = {"id": 1, "action": "jog", "resources": ["motion"],
                                 "label": "Moving", "started": 0}
        self.assertTrue(self.s.snapshot()["gcode_prompt"]["service_busy"])
        with self.assertRaises(action_policy.ActionBusy):
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 0})
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 1})
            self.assertEqual(thread.call_args.kwargs["args"][1], "SDCARD_RESET_FILE")

    def test_cancel_homing_uses_shared_command_without_starting_motion(self):
        self.s.merge_status({"bed_inspection": {"blocked": True}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        index = next(i for i, button in enumerate(prompt["buttons"])
                     if button["script"] == "CANCEL_BED_INSPECTION")
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": index})
        self.assertFalse(self.s.operations)
        self.s.run_gcode_prompt_button(*thread.call_args.kwargs["args"])
        self.mr.run_gcode.assert_called_once_with("CANCEL_BED_INSPECTION")
        self.assertEqual(self.s.result["action"], "bed_inspection_cancel")
        self.assertTrue(self.s.result["success"])
        self.s.merge_status({"bed_inspection": {"blocked": False}}, 11)
        self.assertIsNone(self.s.snapshot()["gcode_prompt"])

    def test_print_watch_block_survives_reconnect_and_clears_on_retry(self):
        reason = LINES[0][3:]
        self.s.merge_display_status({"bed_inspection": {}, "print_watch": {
            "blocked": True, "reason": reason}}, 10, full=True)
        snapshot = self.s.snapshot()
        self.assertEqual(snapshot["status"]["bed_inspection"],
                         {"blocked": True, "reason": reason})
        self.assertEqual(snapshot["gcode_prompt"]["buttons"][0]["script"],
                         "RETRY_BED_INSPECTION")
        self.s.merge_display_status({"print_watch": {"blocked": False, "reason": None}}, 11)
        self.assertFalse(self.s.snapshot()["status"]["bed_inspection"]["blocked"])
        self.assertIsNone(self.s.snapshot()["gcode_prompt"])

    def test_debris_abort_before_status_does_not_overlay_retry_screen(self):
        reason = LINES[0][3:]
        with mock.patch.object(self.s, "execute", side_effect=RuntimeError(reason)):
            self.s.run_operation({"action": "home"}, 1)
        self.assertFalse(self.s.result["success"])
        self.assertEqual(self.s.result["error"], reason)
        self.assertEqual(self.s.notices, [])
        with mock.patch.object(self.s, "execute", side_effect=RuntimeError("Endstop timeout")):
            self.s.run_operation({"action": "home"}, 2)
        self.assertEqual(self.s.notices[-1]["title"], "Homing failed")

    def test_failed_print_status_restores_prompt_after_reconnect(self):
        self.s.merge_status({"print_watch": {"print_active": True,
                                              "failed_prompt_active": True}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        self.assertEqual(prompt["title"], "Print needs attention")
        self.s.merge_status({"print_watch": {"print_active": False,
                                              "failed_prompt_active": False}}, 11)
        self.assertIsNone(self.s.snapshot()["gcode_prompt"])

    def test_web_close_keeps_print_watch_actions_until_klipper_resolves_alert(self):
        for flag, title, script in (
            ("failed_prompt_active", "Print needs attention", "RESUME"),
            ("no_extrusion_prompt_active", "Filament may not be extruding", "CANCEL_PRINT"),
        ):
            with self.subTest(flag=flag):
                self.s.merge_display_status({
                    "print_watch": {"print_active": True,
                                    "failed_prompt_active": flag == "failed_prompt_active",
                                    "no_extrusion_prompt_active": flag == "no_extrusion_prompt_active"},
                    "print_stats": {"state": "paused"},
                })
                close = {"method": "notify_gcode_response",
                         "params": ["// action:prompt_end"]}
                prompt = self.s.snapshot()["gcode_prompt"]
                self.s.stream_message(close)
                self.assertEqual(self.s.snapshot()["gcode_prompt"], prompt)
                index = next(i for i, button in enumerate(prompt["buttons"])
                             if button["script"] == script)
                request = {"action": "gcode_prompt_button", "id": prompt["id"], "index": index}
                with mock.patch("service.threading.Thread") as thread:
                    self.s.submit(request)
                    self.s.stream_message(close)
                    active = self.s.snapshot()["gcode_prompt"]
                    self.assertEqual(active["title"], title)
                    self.assertTrue(active["busy"])
                    self.assertEqual(active["id"], prompt["id"])
                    self.s.submit(request)
                    thread.assert_called_once()
                self.s.run_gcode_prompt_button(*thread.call_args.kwargs["args"])
                self.mr.run_gcode.assert_called_once_with(script)
                self.mr.run_gcode.reset_mock()
                self.s.merge_display_status({"print_watch": {flag: False}})
                self.assertIsNone(self.s.snapshot()["gcode_prompt"])
                self.s.stream_message(close)
                self.assertIsNone(self.s.snapshot()["gcode_prompt"])

    def test_response_status_and_retry_use_moonraker(self):
        self.assertEqual(self.s.subscription_objects()["bed_inspection"],
                         ["blocked", "reason"])
        for line in LINES:
            self.s.stream_message({"method": "notify_gcode_response", "params": [line]})
        self.assertFalse(any(event["fault"] for event in self.s.events))
        prompt = self.s.snapshot()["gcode_prompt"]
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 0})
            thread.assert_called_once()
        self.assertTrue(self.s.snapshot()["gcode_prompt"]["busy"])
        token = next(token for token, op in self.s.operations.items()
                     if op["action"] == "home")
        self.s.stream_message({"method": "notify_gcode_response",
                               "params": ["// action:prompt_end"]})
        self.s.merge_status({"bed_inspection": {"blocked": False}}, 11)
        self.assertIn("Homing in progress", test_service.action_policy.reason(
            {"action": "home"}, self.s.status, True, self.s.operations.values()))
        self.s.run_gcode_prompt_button(prompt["id"], "RETRY_BED_INSPECTION", token)
        self.mr.run_gcode.assert_called_once_with("RETRY_BED_INSPECTION")
        self.assertNotIn(token, self.s.operations)
        self.assertEqual(self.s.result["action"], "bed_inspection_retry")
        self.assertTrue(self.s.result["success"])
        self.assertIsNone(self.s.snapshot()["gcode_prompt"])

    def test_web_close_keeps_blocked_retry_until_status_clears(self):
        self.s.merge_display_status({
            "print_watch": {"blocked": True, "startup_retry_pending": True},
            "print_stats": {"state": "paused"}}, 10)
        close = {"method": "notify_gcode_response",
                 "params": ["// action:prompt_end"]}
        self.s.stream_message(close)
        prompt = self.s.snapshot()["gcode_prompt"]
        self.assertEqual(prompt["buttons"][0]["script"], "RETRY_BED_INSPECTION")
        request = {"action": "gcode_prompt_button", "id": prompt["id"], "index": 0}
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit(request)
            self.s.stream_message(close)
            self.assertTrue(self.s.snapshot()["gcode_prompt"]["busy"])
            self.s.submit(request)
            thread.assert_called_once()
        self.s.run_gcode_prompt_button(*thread.call_args.kwargs["args"])
        self.mr.run_gcode.assert_called_once_with("RETRY_BED_INSPECTION")
        self.s.merge_display_status({"print_watch": {"blocked": False}}, 11)
        self.assertIsNone(self.s.snapshot()["gcode_prompt"])

    def test_retry_prompt_allows_startup_pause_and_keeps_normal_homing_blocked(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]},
                             "print_stats": {"state": "paused"}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        request = {"action": "gcode_prompt_button", "id": prompt["id"], "index": 0}
        with self.assertRaises(test_service.action_policy.ActionBusy):
            self.s.submit({"action": "home"})
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit(request)
        args = thread.call_args.kwargs["args"]
        self.s.run_gcode_prompt_button(*args)
        self.mr.run_gcode.assert_called_once_with("RETRY_BED_INSPECTION")

    def test_retry_prompt_still_blocks_while_print_is_running(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]},
                             "print_stats": {"state": "printing"}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        with self.assertRaisesRegex(test_service.action_policy.ActionBusy,
                                    "Unavailable during printing"):
            self.s.submit({"action": "gcode_prompt_button",
                           "id": prompt["id"], "index": 0})
        self.mr.run_gcode.assert_not_called()

    def test_reconnect_restores_prompt_and_rejects_stale_button(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        self.assertEqual(prompt["title"], "Bed debris detected")
        self.s.merge_status({"bed_inspection": {"blocked": False}}, 11)
        self.assertIsNone(self.s.snapshot()["gcode_prompt"])
        with self.assertRaises(ValueError):
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 0})

    def test_retry_failure_remains_actionable_without_entering_error_log(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        self.mr.run_gcode.side_effect = RuntimeError("Wait for bed inspection to end")
        self.s.run_gcode_prompt_button(prompt["id"], "RETRY_BED_INSPECTION")
        self.assertEqual(self.s.snapshot()["gcode_prompt"]["error"],
                         "Wait for bed inspection to end")
        self.assertFalse(self.s.snapshot()["gcode_prompt"]["busy"])
        self.assertFalse(any(event["fault"] for event in self.s.events))

    def test_lost_retry_response_keeps_homing_interlock_until_klipper_restart(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 0})
        token = next(token for token, op in self.s.operations.items()
                     if op["action"] == "home")
        self.s.stream_message({"method": "notify_gcode_response",
                               "params": ["// action:prompt_end"]})
        self.s.merge_status({"bed_inspection": {"blocked": False}}, 11)
        self.mr.run_gcode.side_effect = ConnectionResetError("response lost")
        self.s.run_gcode_prompt_button(prompt["id"], "RETRY_BED_INSPECTION", token)

        self.assertNotIn(token, self.s.operations)
        self.assertIn(-2, self.s.operations)
        self.assertTrue(self.s.prefs["bed_retry_completion_unknown"])
        self.assertIn("Homing completion is unconfirmed", test_service.action_policy.reason(
            {"action": "home"}, self.s.status, True, self.s.operations.values()))
        with self.assertRaises(test_service.action_policy.ActionBusy):
            self.s.submit({"action": "home"})
        self.assertEqual("", test_service.action_policy.reason(
            {"action": "restart"}, self.s.status, True, self.s.operations.values()))
        restored = test_service.Service(self.s.config_path, self.mr)
        self.assertIn(-2, restored.operations)

        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.assertNotIn(-2, self.s.operations)
        self.assertFalse(self.s.prefs.get("bed_retry_completion_unknown"))

    def test_rejected_retry_does_not_leave_unknown_completion(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 0})
        token = next(token for token, op in self.s.operations.items()
                     if op["action"] == "home")
        self.mr.run_gcode.side_effect = RuntimeError("Wait for bed inspection to end")
        self.s.run_gcode_prompt_button(prompt["id"], "RETRY_BED_INSPECTION", token)
        self.assertNotIn(-2, self.s.operations)
        self.assertNotIn(token, self.s.operations)
        self.assertEqual(self.s.result["action"], "bed_inspection_retry")
        self.assertFalse(self.s.result["success"])
        self.assertEqual(self.s.snapshot()["gcode_prompt"]["error"],
                         "Wait for bed inspection to end")

    def test_late_retry_error_after_klipper_restart_does_not_restore_interlock(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 0})
        token = next(token for token, op in self.s.operations.items()
                     if op["action"] == "home")
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.mr.run_gcode.side_effect = ConnectionResetError("old response lost")
        self.s.run_gcode_prompt_button(prompt["id"], "RETRY_BED_INSPECTION", token)
        self.assertNotIn(-2, self.s.operations)
        self.assertNotIn(token, self.s.operations)
        self.assertFalse(self.s.prefs.get("bed_retry_completion_unknown"))

    def test_late_retry_error_after_klipper_shutdown_does_not_restore_interlock(self):
        self.s.merge_status({"bed_inspection": {"blocked": True, "reason": LINES[0]}}, 10)
        prompt = self.s.snapshot()["gcode_prompt"]
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "gcode_prompt_button", "id": prompt["id"], "index": 0})
        token = next(token for token, op in self.s.operations.items()
                     if op["action"] == "home")
        self.s.merge_status({"webhooks": {"state": "shutdown"}}, 11)
        self.mr.run_gcode.side_effect = ConnectionResetError("old response lost")
        self.s.run_gcode_prompt_button(prompt["id"], "RETRY_BED_INSPECTION", token)
        self.assertNotIn(-2, self.s.operations)
        self.assertFalse(self.s.prefs.get("bed_retry_completion_unknown"))


if __name__ == "__main__":
    unittest.main()
