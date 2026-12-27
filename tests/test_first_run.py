"""First-install gating and service-owned calibration sequence."""

import copy
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import first_run
import action_policy
from service import Moonraker, Service
from tests.test_service import settings, status


class FirstRunTests(unittest.TestCase):
    def test_wizard_owned_failures_are_logged_without_duplicate_notices(self):
        actions = ("first_run_restart", "first_run_finish", "first_run_calibrate",
                   "first_run_features", "hardware_apply")
        for action in actions:
            with self.subTest(action=action):
                self.service.events = []
                self.service.notices = []
                with mock.patch.object(self.service, "execute", side_effect=OSError("Test failure")):
                    self.service.run_operation({"action": action}, 1)
                self.assertFalse(self.service.result["success"])
                self.assertEqual(self.service.result["error"], "Test failure")
                self.assertEqual(self.service.notices, [])
                self.assertEqual(self.service.events[-1]["detail"], "Test failure")
                self.assertEqual(self.service.events[-1]["fault"],
                                 action in action_policy.PRINTER_ERROR_ACTIONS)

    def test_gcode_request_has_no_fixed_completion_timeout(self):
        moonraker = Moonraker("http://localhost")
        with mock.patch.object(moonraker, "request") as request:
            moonraker.run_gcode("PID_CALIBRATE HEATER=heater_bed TARGET=60")
        request.assert_called_once_with(
            "/printer/gcode/script",
            {"script": "PID_CALIBRATE HEATER=heater_bed TARGET=60"},
            None,
        )

    def test_save_config_does_not_accept_unchanged_ready_state(self):
        self.service.status = self.state
        self.service.settings = self.configured
        self.service.settings_refresh_needed = False
        self.service.connected = True
        with self.assertRaisesRegex(RuntimeError, "did not reconnect"):
            first_run.wait_reconnected(self.service, timeout=0)

    def test_save_config_accepts_ready_printer_without_box(self):
        self.service.status = self.state
        self.service.settings = self.configured
        self.service.settings_refresh_needed = False
        self.service.connected = True
        self.service.klipper_restart_seen = True
        first_run.wait_reconnected(self.service, timeout=0)

    def test_save_config_times_out_with_pending_cfs(self):
        self.service.status = self.state
        self.service.settings = dict(self.configured, box={})
        self.service.settings_refresh_needed = False
        self.service.connected = True
        self.service.klipper_restart_seen = True
        with self.assertRaisesRegex(RuntimeError, "CFS did not finish initializing"):
            first_run.wait_reconnected(self.service, timeout=0)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name) / "touchscreen.cfg"
        self.config.write_text("[screen]\n")
        self.mr = mock.Mock()
        self.state = status()
        self.state["extruder"] = {"temperature": 25}
        self.state["filament_switch_sensor filament_sensor"] = {"filament_detected": False}
        self.configured = settings()
        self.configured["motor_control"] = {}
        self.configured["resonance_tester"] = {}
        self.mr.query.side_effect = lambda: copy.deepcopy(self.state)
        self.mr.status_snapshot.side_effect = lambda **kwargs: {
            "status": self.mr.query(), "eventtime": 1.0,
        }
        self.mr.settings.side_effect = lambda: copy.deepcopy(self.configured)
        self.service = Service(self.config, self.mr)
        self.service.connected = True
        self.service.status = copy.deepcopy(self.state)
        self.service.settings = copy.deepcopy(self.configured)

    def test_refresh_features_when_the_feature_page_opens(self):
        with mock.patch("service.threading.Thread") as thread:
            self.service.submit({"action": "first_run_features_refresh"})
            self.assertTrue(self.service.snapshot()["first_run"]["features_loading"])
            self.assertIn(self.service.load_first_run_features,
                          [call.kwargs["target"] for call in thread.call_args_list])
        with mock.patch.object(self.service, "refresh_software_controls") as refresh:
            self.service.load_first_run_features()
            self.assertCountEqual([call.args[0][0] for call in refresh.call_args_list],
                                  self.service.software_controls)
        self.assertFalse(self.service.snapshot()["first_run"]["features_loading"])

    def test_reentering_feature_page_rechecks_a_service_that_started_late(self):
        self.service.system = mock.Mock()
        self.service.system.ssh_status.return_value = {"running": True, "enabled": True}
        self.service.system.bridge_status.return_value = {"running": False, "enabled": False}
        client = self.service.print_watch = mock.Mock()
        client.state.side_effect = RuntimeError("Print Watch is unavailable.")
        with mock.patch("service.threading.Thread"):
            self.service.submit({"action": "view", "page": "first_run"})
            self.assertFalse(self.service.features_loading)
            self.service.submit({"action": "first_run_features_refresh"})
            self.service.load_first_run_features()
            self.assertFalse(self.service.software_controls["bed_debris"]["available"])

            client.state.side_effect = None
            client.state.return_value = {"available": True, "enabled": False}
            self.service.submit({"action": "first_run_features_refresh"})
            self.service.load_first_run_features()
            self.assertTrue(self.service.software_controls["bed_debris"]["available"])
            self.assertNotIn("error", self.service.software_controls["bed_debris"])

    def test_completed_checks_are_editable_while_other_controls_load(self):
        self.service.features_loading = set(self.service.software_controls)
        self.service.software_controls["ssh"]["available"] = True
        self.service.system = mock.Mock()
        self.service.system.web_selection.return_value = "mainsail"

        def read(name):
            if name == "bed_debris":
                controls = self.service.snapshot()["software_controls"]
                self.assertTrue(controls["ssh"]["checking"])
                self.assertFalse(controls["webui"].get("checking"))
                with self.assertRaises(ValueError):
                    self.service.apply_first_run_features({"ssh": True})
                self.service.apply_first_run_features({"webui": "mainsail"})
            return {"available": True, "id": self.service.system.web_selection()}

        with mock.patch.object(self.service, "read_software_control", side_effect=read):
            self.service.load_first_run_features()
        self.service.system.set_web_selection.assert_called_once_with("mainsail")
        self.service.system.set_ssh_enabled.assert_not_called()

    def test_feature_batch_validates_before_any_write(self):
        self.service.system = mock.Mock()
        self.service.software_controls["ssh"]["available"] = True
        for changes in ({"ssh": True, "webui": "fluidd"}, {"ssh": 1}, {"other": True}, {}):
            with self.assertRaises(ValueError):
                self.service.apply_first_run_features(changes)
        self.service.first_run_required = False
        with self.assertRaises(ValueError):
            self.service.apply_first_run_features({"ssh": True})
        self.assertFalse(self.service.system.mock_calls)
        self.assertFalse(self.service.software_controls["ssh"]["pending"])

    def test_feature_batch_verifies_partial_failure_and_releases_controls(self):
        system = self.service.system = mock.Mock()
        system.ssh_status.return_value = {"enabled": True, "running": True}
        system.web_selection.return_value = "fluidd"
        system.set_bridge_enabled.side_effect = RuntimeError("Bridge failed")
        system.bridge_status.return_value = {"enabled": False, "running": False}
        changes = {"ssh": True, "bridge": True, "webui": "mainsail"}
        for key in changes:
            self.service.software_controls[key]["available"] = True
        self.service.run_operation({"action": "first_run_features", "changes": changes}, 10)
        self.assertFalse(self.service.result["success"])
        self.assertIn("Creality Bridge", self.service.result["error"])
        self.assertIn("WebUI", self.service.result["error"])
        self.assertTrue(self.service.software_controls["ssh"]["running"])
        self.assertFalse(any(state["pending"] for state in self.service.software_controls.values()))
        system.set_web_selection.assert_called_once_with("mainsail")

    def test_timelapse_is_read_and_verified_through_the_feature_batch(self):
        system = self.service.system = mock.Mock()
        for current in (False, True):
            with self.subTest(current=current):
                system.timelapse.reset_mock()
                system.timelapse.side_effect = [
                    {"enabled": current}, None, {"enabled": not current},
                ]
                self.service.refresh_software_controls(("timelapse",))
                state = self.service.software_controls["timelapse"]
                self.assertTrue(state["available"])
                self.assertIs(state["enabled"], current)
                self.service.apply_first_run_features({"timelapse": not current})
                self.assertEqual(system.timelapse.call_args_list,
                                 [mock.call(), mock.call(not current), mock.call()])
                self.assertIs(self.service.platform["timelapse"]["enabled"], not current)

    def test_timelapse_batch_reports_unconfirmed_setting(self):
        system = self.service.system = mock.Mock()
        system.timelapse.return_value = {"enabled": False}
        self.service.refresh_software_controls(("timelapse",))
        with self.assertRaisesRegex(RuntimeError, "Could not confirm: Time-lapse"):
            self.service.apply_first_run_features({"timelapse": True})
        self.assertFalse(self.service.software_controls["timelapse"]["pending"])

    def test_feature_batch_success(self):
        print_watch = self.service.print_watch = mock.Mock()
        print_watch.state.return_value = {"available": True, "enabled": True}
        self.service.software_controls["bed_debris"]["available"] = True
        self.service.run_operation({"action": "first_run_features",
                                    "changes": {"bed_debris": True}}, 11)
        self.assertTrue(self.service.result["success"])
        print_watch.set_enabled.assert_called_once_with("bed_debris", True)
        self.assertTrue(self.service.software_controls["bed_debris"]["enabled"])

    def test_combined_setup_applies_software_then_restarts_once_for_all_hardware(self):
        service = self.service
        system = service.system = mock.Mock()
        print_watch = service.print_watch = mock.Mock()
        system.attach_mock(print_watch, "print_watch")
        service.wait_hardware_ready = mock.Mock(return_value=self.state)
        current = {"dxc2": False, "cartographer": True, "micro-swiss-flowtech": False}
        system.hardware.side_effect = lambda name: {"enabled": current[name]}

        def stage(name, key, value, transaction):
            current[name] = value
            return {"transaction": "setup-draft"}

        system.patch_hardware.side_effect = stage
        system.ssh_status.return_value = {"running": True, "enabled": True}
        print_watch.state.return_value = {"available": True, "enabled": True}
        software = {"ssh": True, "failed_print": True}
        for name in software:
            service.software_controls[name]["available"] = True
        request = {"action": "hardware_apply", "confirm": True, "wizard_calibration": True,
                   "changes": {"dxc2": True, "cartographer": False}, "cartographer_offsets": {},
                   "software_changes": software}

        with mock.patch("service.threading.Thread") as thread:
            service.submit(request)
        thread.assert_called_once()
        _, token = thread.call_args.kwargs["args"]
        self.assertEqual(service.operations[token]["resources"], ["*"])
        self.assertFalse(system.mock_calls)
        service.run_operation(request, token)
        writes = [call for call in system.mock_calls if call[0] in {
            "set_ssh_enabled", "print_watch.set_enabled", "patch_hardware", "restart_klipper_service",
        }]
        self.assertEqual(writes, [
            mock.call.set_ssh_enabled(True),
            mock.call.print_watch.set_enabled("failed_print", True),
            mock.call.patch_hardware("dxc2", "enabled", True, ""),
            mock.call.patch_hardware("cartographer", "enabled", False, "setup-draft"),
            mock.call.restart_klipper_service("setup-draft"),
        ])
        self.assertTrue(service.result["success"], service.result["error"])
        self.assertNotIn(token, service.operations)

    def test_combined_setup_does_not_restart_when_software_fails_or_printer_becomes_busy(self):
        service = self.service
        system = service.system = mock.Mock()
        system.hardware.return_value = {"enabled": False}
        service.software_controls["ssh"]["available"] = True
        request = {"action": "hardware_apply", "confirm": True, "wizard_calibration": True,
                   "changes": {"dxc2": True}, "cartographer_offsets": {},
                   "software_changes": {"ssh": True}}
        system.ssh_status.return_value = {"running": False, "enabled": False}
        with self.assertRaisesRegex(RuntimeError, "Could not confirm: SSH"):
            service.apply_hardware(request)
        self.assertFalse(service.software_controls["ssh"]["pending"])

        system.ssh_status.return_value = {"running": True, "enabled": True}

        def start_moving(_enabled):
            self.state["idle_timeout"]["state"] = "Printing"

        system.set_ssh_enabled.side_effect = start_moving
        with self.assertRaisesRegex(action_policy.ActionBusy, "printer movement"):
            service.apply_hardware(request)
        system.patch_hardware.assert_not_called()
        system.restart_klipper_service.assert_not_called()

    def test_combined_setup_requires_an_active_wizard(self):
        service = self.service
        system = service.system = mock.Mock()
        service.first_run_required = False
        with self.assertRaisesRegex(ValueError, "only during initial setup"):
            service.apply_hardware({"confirm": True, "wizard_calibration": True,
                                    "changes": {"dxc2": True}, "cartographer_offsets": {},
                                    "software_changes": {"ssh": True}})
        self.assertFalse(system.mock_calls)

    def test_platform_completion_survives_preferences_reset_and_explicit_restart(self):
        state = self.config.parent / "setup.json"
        with mock.patch.dict(os.environ, K2_SETUP_STATE=str(state)):
            service = Service(self.config, self.mr)
            self.assertTrue(service.first_run_required)
            service.execute({"action": "first_run_finish"})
            service.prefs_path.unlink()
            restored = Service(self.config, self.mr)
            self.assertFalse(restored.first_run_required)
            restored.execute({"action": "first_run_restart"})
            self.assertTrue(Service(self.config, self.mr).first_run_required)

    def test_migrate_only_explicit_legacy_completion(self):
        state = self.config.parent / "setup.json"
        self.service.execute({"action": "first_run_finish"})
        with mock.patch.dict(os.environ, K2_SETUP_STATE=str(state)):
            self.assertFalse(Service(self.config, self.mr).first_run_required)
            self.assertEqual(state.stat().st_mode & 0o777, 0o600)
            for bad in ("{}", "invalid", '{"setup_version":1,"completed":"false"}'):
                state.write_text(bad)
                self.assertTrue(Service(self.config, self.mr).first_run_required)

    def test_missing_completion_flag_starts_wizard_and_completion_persists(self):
        self.assertTrue(self.service.screen_snapshot()["first_run"]["required"])
        self.service.execute({"action": "first_run_finish"})
        self.assertFalse(self.service.screen_snapshot()["first_run"]["required"])
        self.assertFalse(Service(self.config, self.mr).first_run_required)
        self.config.write_text("[screen]\n")
        self.assertFalse(Service(self.config, self.mr).first_run_required)

    def test_restart_setup_persists_and_resets_progress_without_changing_preferences(self):
        self.service.execute({"action": "first_run_finish"})
        self.service.prefs["brightness"] = 70
        self.service.first_run_state.update(stage="complete", step=6, failed=["cutter"])
        self.service.execute({"action": "first_run_restart"})
        self.assertEqual(self.service.first_run_state,
                         {"required": True, "stage": "idle", "step": 0, "failed": []})
        restored = Service(self.config, self.mr)
        self.assertTrue(restored.first_run_required)
        self.assertEqual(restored.prefs["brightness"], 70)
        self.mr.run_gcode.assert_not_called()

    def test_restart_setup_save_failure_keeps_wizard_complete(self):
        self.service.execute({"action": "first_run_finish"})
        with mock.patch("service.preferences.save", side_effect=OSError("Disk full")):
            with self.assertRaisesRegex(OSError, "Disk full"):
                self.service.execute({"action": "first_run_restart"})
        self.assertFalse(self.service.first_run_required)
        self.assertTrue(self.service.prefs["first_run_complete"])

    def test_restart_setup_rejection_publishes_result_for_pending_renderer(self):
        self.service.execute({"action": "first_run_finish"})
        self.assertTrue(self.service.snapshot()["availability"]["first_run_restart"]["enabled"])
        self.service.status["print_stats"]["state"] = "printing"
        with self.assertRaises(action_policy.ActionBusy):
            self.service.submit({"action": "first_run_restart"})
        result = self.service.screen_snapshot()["result"]
        self.assertEqual(result["action"], "first_run_restart")
        self.assertFalse(result["success"])
        self.assertTrue(result["rejected"])
        self.assertTrue(self.service.prefs["first_run_complete"])
        self.assertFalse(self.service.first_run_required)

    def test_restart_setup_is_blocked_during_print_or_operation(self):
        request = {"action": "first_run_restart"}
        for state in ("printing", "paused"):
            status = copy.deepcopy(self.state)
            status["print_stats"]["state"] = state
            self.assertTrue(action_policy.reason(request, status, True, []))
        operation = {"action": "calibrate", "label": "Calibration", "resources": ["motion"]}
        self.assertTrue(action_policy.reason(request, self.state, True, [operation]))

    @mock.patch.object(first_run, "wait_reconnected")
    def test_runs_configured_commands_and_publishes_progress(self, wait):
        first_run.run(self.service)
        self.assertEqual(
            [call.args[0] for call in self.mr.run_gcode.call_args_list],
            ["G28", "Z_TILT_ADJUST",
             "SAVE_GCODE_STATE NAME=NATIVE_MOVE\nG90\nG1 Z125.0000 F300.0\n"
             "RESTORE_GCODE_STATE NAME=NATIVE_MOVE", "M400", "CALIBRATE_CUT_POS",
             "PID_CALIBRATE HEATER=extruder TARGET=200",
             "M140 S40\nTEMPERATURE_WAIT SENSOR=heater_bed MINIMUM=39\nM140 S0",
             "SHAPER_CALIBRATE", "SAVE_CONFIG"],
        )
        self.assertEqual(self.service.first_run_state["stage"], "complete")
        self.assertEqual(self.service.first_run_state["step"], 6)
        self.assertEqual(self.service.first_run_state["failed"], [])
        wait.assert_called_once_with(self.service)

    def test_save_waits_for_settings_motors_and_cfs_after_expected_restart(self):
        self.configured["box"] = {}
        self.state.update(
            box={"data_ready": False},
            box_api={"backend_ready": False},
        )
        booting = copy.deepcopy(self.state)
        booting["motor_control"]["motor_ready"] = False

        def send(command):
            if command == "SAVE_CONFIG":
                with self.assertRaises(EOFError):
                    self.service.stream_message({"method": "notify_klippy_disconnected"})
                with self.assertRaises(EOFError):
                    self.service.stream_message({"method": "notify_klippy_ready"})
                self.service.merge_display_status(booting, full=True, new_epoch=True)

        def publish_settings():
            self.service.settings = copy.deepcopy(self.configured)
            self.service.settings_refresh_needed = False
            self.service.publish_settings()

        updates = iter([
            publish_settings,
            lambda: self.service.merge_display_status({"motor_control": {"motor_ready": True}}),
            lambda: self.service.merge_display_status({"box_api": {"backend_ready": True}}),
            lambda: self.service.merge_display_status({"box": {"data_ready": True}}),
        ])

        def tick(_):
            self.assertEqual(self.service.first_run_state["stage"], "reconnecting")
            next(updates)()

        self.mr.run_gcode.side_effect = send
        with mock.patch.object(first_run.time, "sleep", side_effect=tick) as sleep:
            first_run.run(self.service)
        self.assertEqual(sleep.call_count, 4)
        self.assertEqual(self.service.first_run_state["stage"], "complete")
        self.assertEqual(self.service.first_run_state["failed"], [])

    def test_save_initialization_timeout_publishes_distinct_failure(self):
        self.service.timeouts = replace(self.service.timeouts, startup=0)
        first_run.run(self.service)
        self.assertEqual(self.service.first_run_state["stage"], "initialization_failed")
        self.assertEqual(self.service.first_run_state["failed"], ["save"])
        self.assertEqual(self.service.first_run_state["errors"]["save"],
                         "Klipper did not reconnect after saving calibration")

    def test_initialization_timeout_preserves_an_earlier_calibration_failure(self):
        def run(command):
            if command == "CALIBRATE_CUT_POS":
                raise RuntimeError("Cutter probe failed")

        self.mr.run_gcode.side_effect = run
        self.service.timeouts = replace(self.service.timeouts, startup=0)
        first_run.run(self.service)
        self.assertEqual(self.service.first_run_state["stage"], "complete")
        self.assertEqual(self.service.first_run_state["failed"], ["cutter", "save"])

    @mock.patch.object(first_run, "wait_reconnected")
    def test_failed_step_stops_before_later_calibrations(self, wait):
        def run(command):
            if command == "CALIBRATE_CUT_POS":
                raise RuntimeError("Cutter probe failed")
        self.mr.run_gcode.side_effect = run
        first_run.run(self.service)
        self.assertEqual(self.service.first_run_state["failed"], ["cutter"])
        self.assertEqual(self.service.first_run_state["errors"]["cutter"],
                         "Cutter probe failed")
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertNotIn("SHAPER_CALIBRATE", commands)
        self.assertEqual(commands[-1], "SAVE_CONFIG")
        self.assertEqual(self.service.first_run_state["step"], 3)
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_k2_pro_skips_z_alignment_and_waits_for_bed_move(self, wait):
        self.configured.pop("z_tilt")
        first_run.run(self.service)
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertEqual(commands[:3], ["G28", commands[1], "M400"])
        self.assertIn("G1 Z125", commands[1])
        self.assertNotIn("Z_TILT_ADJUST", commands)
        self.assertEqual(self.service.first_run_state["step"], 5)
        self.assertFalse(self.service.first_run_state["z_align"])
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_z_move_stays_within_configured_travel(self, wait):
        self.configured["stepper_z"]["position_max"] = 100
        first_run.run(self.service)
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertEqual(commands[0], "G28")
        self.assertFalse(any("G1 Z125" in command for command in commands))
        self.assertIn("z_align", self.service.first_run_state["failed"])
        self.assertNotIn("CALIBRATE_CUT_POS", commands)
        self.assertNotIn("SAVE_CONFIG", commands)
        wait.assert_not_called()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_bed_heat_target_respects_printer_limits(self, wait):
        self.configured["heater_bed"]["max_temp"] = 40
        first_run.run(self.service)
        self.assertIn("bed_heat", self.service.first_run_state["failed"])
        self.assertFalse(any("M140 S40" in call.args[0]
                             for call in self.mr.run_gcode.call_args_list))
        self.assertEqual(self.mr.run_gcode.call_args.args[0], "SAVE_CONFIG")
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_failed_bed_heat_check_turns_heater_off(self, wait):
        def run(command):
            if command.startswith("M140 S40"):
                raise RuntimeError("Bed did not reach 40 °C")
        self.mr.run_gcode.side_effect = run
        first_run.run(self.service)
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertEqual(commands[-2:], ["M140 S0", "SAVE_CONFIG"])
        self.assertEqual(self.service.first_run_state["failed"], ["bed_heat"])
        self.assertNotIn("SHAPER_CALIBRATE", commands)
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_loaded_filament_blocks_nozzle_pid(self, wait):
        self.state["filament_switch_sensor filament_sensor"] = {
            "filament_detected": True,
        }
        first_run.run(self.service)
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertNotIn("PID_CALIBRATE HEATER=extruder TARGET=200", commands)
        self.assertIn("nozzle_pid", self.service.first_run_state["failed"])
        self.assertIn("Unload filament", self.service.first_run_state["errors"]["nozzle_pid"])
        self.assertEqual(commands[-1], "SAVE_CONFIG")
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_hot_nozzle_blocks_homing(self, wait):
        self.state["extruder"]["temperature"] = 220
        first_run.run(self.service)
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertNotIn("G28", commands)
        self.assertIn("home", self.service.first_run_state["failed"])
        self.assertIn("cool below 150", self.service.first_run_state["errors"]["home"])
        self.assertNotIn("CALIBRATE_CUT_POS", commands)
        wait.assert_not_called()

    def test_unavailable_steps_are_reported_without_save_config(self):
        self.configured = {"stepper_x": {}, "stepper_y": {}, "stepper_z": {}}
        first_run.run(self.service)
        self.assertEqual([call.args[0] for call in self.mr.run_gcode.call_args_list], ["G28"])
        self.assertEqual(self.service.first_run_state["failed"], ["home"])

    def test_motor_bus_blocks_initial_calibration(self):
        self.state["motor_control"] = {"motor_ready": False}
        self.service.status = copy.deepcopy(self.state)
        request = {"action": "first_run_calibrate", "confirm": True}
        self.assertEqual(action_policy.reason(request, self.state, True, ()),
                         "Waiting for motors to initialize")
        with self.assertRaises(action_policy.ActionBusy):
            self.service.submit(request)
        self.mr.run_gcode.assert_not_called()
        self.assertEqual(self.service.result["action"], "first_run_calibrate")
        self.assertTrue(self.service.result["rejected"])

    def test_cfs_change_blocks_initial_calibration(self):
        self.state["k2_cfs"]["change_pending"] = True
        self.service.status = copy.deepcopy(self.state)
        request = {"action": "first_run_calibrate", "confirm": True}
        reason = "Wait for the filament change to finish"
        self.assertEqual(action_policy.reason(request, self.state, True, ()), reason)
        with self.assertRaisesRegex(action_policy.ActionBusy, reason):
            self.service.submit(request)
        self.mr.run_gcode.assert_not_called()
        self.assertEqual(self.service.result["error"], reason)

    def test_pending_config_allows_hardware_apply_only_when_idle(self):
        before = action_policy.availability_inputs(self.state, True, ())
        self.state["configfile"] = {"save_config_pending": True}
        self.assertNotEqual(before, action_policy.availability_inputs(self.state, True, ()))
        self.service.status = copy.deepcopy(self.state)
        controls = self.service.snapshot()["availability"]
        self.assertTrue(controls["hardware_apply"]["enabled"])
        self.assertFalse(controls["cartographer"]["enabled"])
        for change in ({"print_stats": {"state": "printing"}},
                       {"print_stats": {"state": "paused"}},
                       {"idle_timeout": {"state": "Printing"}},
                       {"k2_cfs": {"change_pending": True}}):
            with self.subTest(change=change):
                self.assertTrue(action_policy.reason(
                    {"action": "hardware_apply"}, dict(self.state, **change), True, ()))

    def test_pid_timeout_aborts_sequence_without_emergency_stop(self):
        def run(command):
            if command == "PID_CALIBRATE HEATER=extruder TARGET=200":
                raise TimeoutError("Moonraker response timed out")
        self.mr.run_gcode.side_effect = run
        self.service.operations[42] = {
            "id": 42, "action": "first_run_calibrate", "label": "Initial calibration",
            "resources": ["*"], "interrupt": False,
        }
        self.service.run_operation({"action": "first_run_calibrate", "confirm": True}, 42)
        self.assertFalse(any(call.args[0] == "/printer/emergency_stop"
                             for call in self.mr.request.call_args_list))
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertFalse(any("M140 S40" in command for command in commands))
        self.assertNotIn("SHAPER_CALIBRATE", commands)
        self.assertNotIn("SAVE_CONFIG", commands)
        self.assertEqual(self.service.first_run_state["stage"], "complete")
        self.assertEqual(self.service.first_run_state["failed"], ["nozzle_pid"])
        self.assertIn("did not confirm completion",
                      self.service.first_run_state["errors"]["nozzle_pid"])
        self.assertIn(-1, self.service.operations)
        self.assertNotIn(42, self.service.operations)
        with self.assertRaisesRegex(action_policy.ActionBusy, "completion is unconfirmed"):
            self.service.submit({"action": "first_run_calibrate", "confirm": True})
        self.assertEqual(action_policy.reason(
            {"action": "first_run_finish"}, self.service.status, True,
            self.service.operations.values()), "")
        self.service.execute({"action": "first_run_finish"})
        self.assertIn(-1, self.service.operations)
        restarted = Service(self.config, self.mr)
        self.assertIn(-1, restarted.operations)
        restarted.merge_status({"webhooks": {"state": "shutdown"}})
        self.assertNotIn(-1, restarted.operations)
        self.assertNotIn("calibration_completion_unknown", restarted.prefs)
        restarted.mark_calibration_completion_unknown()
        with self.assertRaises(EOFError):
            restarted.stream_message({"method": "notify_klippy_disconnected"})
        self.assertIn(-1, restarted.operations)
        with self.assertRaises(EOFError):
            restarted.stream_message({"method": "notify_klippy_ready"})
        self.assertNotIn(-1, restarted.operations)
        self.assertNotIn("calibration_completion_unknown", restarted.prefs)


if __name__ == "__main__":
    unittest.main()
