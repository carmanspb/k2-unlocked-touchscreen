"""First-install gating and service-owned calibration sequence."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import first_run
from service import Service
from tests.test_service import settings, status


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name) / "native-screen.cfg"
        self.config.write_text("[screen]\nfirst_run_wizard: yes\n")
        self.mr = mock.Mock()
        self.state = status()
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

    def test_fresh_install_only_and_completion_persists(self):
        self.assertTrue(self.service.screen_snapshot()["first_run"]["required"])
        self.service.execute({"action": "first_run_finish"})
        self.assertFalse(self.service.screen_snapshot()["first_run"]["required"])
        self.assertFalse(Service(self.config, self.mr).first_run_required)
        self.config.write_text("[screen]\n")
        self.assertFalse(Service(self.config, self.mr).first_run_required)

    @mock.patch.object(first_run, "wait_reconnected")
    def test_runs_configured_commands_and_publishes_progress(self, wait):
        first_run.run(self.service)
        self.assertEqual(
            [call.args[0] for call in self.mr.run_gcode.call_args_list],
            ["G28", "SAVE_GCODE_STATE NAME=NATIVE_MOVE\nG90\nG1 Z125.0000 F300.0\n"
             "RESTORE_GCODE_STATE NAME=NATIVE_MOVE", "CALIBRATE_CUT_POS",
             "PID_CALIBRATE HEATER=extruder TARGET=230",
             "PID_CALIBRATE HEATER=heater_bed TARGET=100", "SHAPER_CALIBRATE", "SAVE_CONFIG"],
        )
        self.assertEqual(self.service.first_run_state["stage"], "complete")
        self.assertEqual(self.service.first_run_state["step"], 5)
        self.assertEqual(self.service.first_run_state["failed"], [])
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_failed_step_does_not_hide_later_results(self, wait):
        def run(command):
            if command == "CALIBRATE_CUT_POS":
                raise RuntimeError("Cutter probe failed")
        self.mr.run_gcode.side_effect = run
        first_run.run(self.service)
        self.assertEqual(self.service.first_run_state["failed"], ["cutter"])
        self.assertEqual(self.service.first_run_state["errors"]["cutter"],
                         "Cutter probe failed")
        self.assertIn("SHAPER_CALIBRATE",
                      [call.args[0] for call in self.mr.run_gcode.call_args_list])
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_z_move_stays_within_configured_travel(self, wait):
        self.configured["stepper_z"]["position_max"] = 100
        first_run.run(self.service)
        commands = [call.args[0] for call in self.mr.run_gcode.call_args_list]
        self.assertEqual(commands[0], "G28")
        self.assertFalse(any("G1 Z125" in command for command in commands))
        self.assertIn("home", self.service.first_run_state["failed"])
        self.assertNotIn("CALIBRATE_CUT_POS", commands)
        wait.assert_called_once()

    @mock.patch.object(first_run, "wait_reconnected")
    def test_pid_target_respects_printer_limits(self, wait):
        self.configured["heater_bed"]["max_temp"] = 80
        first_run.run(self.service)
        self.assertIn("bed_pid", self.service.first_run_state["failed"])
        self.assertNotIn("PID_CALIBRATE HEATER=heater_bed TARGET=100",
                         [call.args[0] for call in self.mr.run_gcode.call_args_list])
        wait.assert_called_once()

    def test_unavailable_steps_are_reported_without_save_config(self):
        self.configured = {"stepper_x": {}, "stepper_y": {}, "stepper_z": {}}
        first_run.run(self.service)
        self.assertEqual([call.args[0] for call in self.mr.run_gcode.call_args_list], ["G28"])
        self.assertEqual(set(self.service.first_run_state["failed"]),
                         {"home", "cutter", "nozzle_pid", "bed_pid", "shaper"})


if __name__ == "__main__":
    unittest.main()
