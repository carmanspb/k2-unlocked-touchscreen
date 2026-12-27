"""Filament activity is shared, slot-specific and tied to real operation state."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import action_policy
import model
import test_service


class PrinterActivityTests(unittest.TestCase):
    def test_shared_display_message_requires_ready_printer(self):
        status = {"webhooks": {"state": "ready"}, "display_status": {
            "message": "Heat soaking the bed for 90 seconds",
        }}
        self.assertEqual(model.printer_activity(status),
                         "Heat soaking the bed for 90 seconds")
        status["webhooks"]["state"] = "shutdown"
        self.assertEqual(model.printer_activity(status), "")


class PrinterActivityLogTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_print_states_do_not_invent_history_messages(self):
        for state in ('standby', 'printing', 'paused', 'printing', 'cancelled'):
            self.s.merge_display_status({'print_stats': {'state': state}})
        self.assertEqual(self.s.events, [])

    def test_printer_operation_success_does_not_add_a_second_message(self):
        for token, action in enumerate(('home', 'load', 'unload', 'calibrate', 'start', 'cancel', 'plr'), 1):
            with self.subTest(action=action), mock.patch.object(self.s, 'execute'):
                self.s.run_operation({'action': action}, token)
                self.assertEqual(self.s.events, [])

    def test_file_operation_success_still_has_a_confirmation(self):
        with mock.patch.object(self.s, 'execute'):
            self.s.run_operation({'action': 'delete_file', 'path': 'part.gcode'}, 1)
        self.assertEqual([(e['title'], e['detail']) for e in self.s.events],
                         [('File deleted', 'part.gcode')])

    def test_print_stage_fits_one_line_without_changing_the_log(self):
        self.s.merge_display_status({"print_stats": {"state": "printing"}}, 9)
        message = "Printing\r\nfront_panel.gcode"
        self.s.merge_display_status({"display_status": {"message": message}}, 10)
        snapshot = self.s.snapshot()
        self.assertEqual(snapshot["print_stage"], "Printing front_panel.gcode")
        self.assertIn(message, [event["title"] for event in snapshot["events"]])

    def test_logs_new_messages_during_active_print_without_a_phase_allowlist(self):
        self.s.merge_display_status({"print_stats": {"state": "printing"}}, 9)
        self.s.merge_display_status({"display_status": {
            "activity": {"phase": "future_activity"}, "message": "Homing",
        }}, 10)
        self.s.merge_display_status({"display_status": {"progress": 0.1}}, 11)
        self.s.merge_display_status({**self.s.status}, 12, full=True, new_epoch=True)
        for time, message in enumerate((
                "Flushing 42.5 mm of filament", "Flushing 70.0 mm of filament",
                "Cooling nozzle to 215 °C", None), 13):
            self.s.merge_display_status({"display_status": {"message": message}}, time)
            self.assertEqual(self.s.snapshot()["print_stage"], message or "")

        messages = {event["title"] for event in self.s.snapshot()["events"]}
        self.assertTrue({"Homing", "Flushing 42.5 mm of filament",
                         "Flushing 70.0 mm of filament",
                         "Cooling nozzle to 215 °C"}.issubset(messages))
        self.assertEqual(sum(event["title"] == "Homing"
                             for event in self.s.snapshot()["events"]), 1)

    def test_soak_countdown_updates_the_screen_but_is_logged_once(self):
        def show(phase, message, time):
            self.s.merge_display_status({"display_status": {
                "activity": {"phase": phase}, "message": message}}, time)
            self.assertEqual(self.s.snapshot()["print_stage"], message)

        def soak(time):
            show("soaking_bed", "Heat soaking the bed for 5 minutes", time)
            for step in range(1, 30):
                show("soaking_bed", "Heat soaking the bed — %d seconds remaining"
                     % (300 - 10 * step), time + step)

        self.s.merge_display_status({"print_stats": {"state": "printing"}}, 9)
        soak(10)
        # The bed cooled down, so the soak starts again.
        show("heating_bed", "Heating bed to 80 °C", 50)
        soak(60)
        show("measuring_bed", "Measuring bed mesh", 100)
        self.assertCountEqual([event["title"] for event in self.s.events], [
            "Heat soaking the bed for 5 minutes", "Heating bed to 80 °C",
            "Heat soaking the bed for 5 minutes", "Measuring bed mesh"])


class ActivityTests(unittest.TestCase):
    def test_explicit_load_slot_takes_priority_over_old_active_slot(self):
        status = test_service.status()
        result = model.filament_activity(status, [{"action": "load", "slot": "B"}])
        self.assertEqual(result, {"action": "load", "slot": "B"})
        self.assertIsNone(model.filament_activity(status, []))

    def test_driver_phases_are_busy_but_operating_modes_and_failed_change_are_not(self):
        status = test_service.status()
        for mode, action in (("preloading", "load"), ("wrappering", "unload")):
            status["k2_cfs"]["filament_activity"] = {"action": action, "slot": "A"}
            self.assertEqual(
                model.filament_activity(status), {"action": action, "slot": "A"}
            )
            for operation in (
                "load",
                "unload",
                "slot_save",
                "slot_clear",
                "home_files",
            ):
                self.assertTrue(
                    action_policy.reason({"action": operation}, status, True, [])
                )
            self.assertFalse(
                action_policy.reason({"action": "light"}, status, True, [])
            )
        for mode in ("idle", "printing", "error", "preloading", "wrappering"):
            status["k2_cfs"].update(
                box_mode=mode, change_pending="A>B", filament_activity=None
            )
            self.assertIsNone(model.filament_activity(status))

    def test_driver_phase_overrides_aggregate_load_then_restores_it(self):
        status = test_service.status()
        operations = [{"action": "load", "slot": "B"}]
        status["k2_cfs"]["filament_activity"] = {"action": "unload", "slot": "A"}
        self.assertEqual(
            model.filament_activity(status, operations),
            {"action": "unload", "slot": "A"},
        )
        status["k2_cfs"]["filament_activity"] = None
        self.assertEqual(
            model.filament_activity(status, operations), {"action": "load", "slot": "B"}
        )
        self.assertIsNone(model.filament_activity(status))

    def test_unknown_slot_never_marks_an_arbitrary_spool(self):
        status = test_service.status()
        self.assertEqual(
            model.filament_activity(status, [{"action": "load", "slot": "99Z"}]),
            {"action": "load", "slot": ""},
        )
        status["k2_cfs"].update(
            filament_activity={"action": "load", "slot": ""}, active_slot=None
        )
        self.assertEqual(
            model.filament_activity(status), {"action": "load", "slot": ""}
        )


class OperationLifecycleTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_unload_retains_original_slot_after_driver_clears_selection(self):
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "unload"})
        self.s.status["k2_cfs"]["active_slot"] = None
        self.s.status["filament_switch_sensor filament_sensor"]["filament_detected"] = (
            False
        )
        self.assertEqual(
            self.s.snapshot()["filament_activity"], {"action": "unload", "slot": "A"}
        )
        self.s.operations.clear()
        self.assertIsNone(self.s.snapshot()["filament_activity"])

    def test_failed_load_releases_busy_state_and_reports_error(self):
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "load", "slot": "B"})
        token = next(iter(self.s.operations))
        with mock.patch.object(
            self.s, "execute", side_effect=RuntimeError("CFS jammed")
        ):
            self.s.run_operation({"action": "load", "slot": "B"}, token)
        snapshot = self.s.snapshot()
        self.assertIsNone(snapshot["filament_activity"])
        self.assertTrue(
            any(
                notice["fault"] and "CFS jammed" in notice["detail"]
                for notice in snapshot["notices"]
            )
        )
