"""Homing and explicit motor actions remain distinct across UI and service."""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import action_policy
import test_native_ui
import test_service


class MoveStateServiceTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_distance_availability_tracks_homing_and_extrusion_readiness(self):
        for homed in ("", "x", "y", "xy", "z", "xyz"):
            for hot in (False, True):
                with self.subTest(homed=homed, hot=hot):
                    self.s.status["toolhead"]["homed_axes"] = homed
                    self.s.status["extruder"] = {"can_extrude": hot}
                    enabled = self.s.snapshot()["availability"]["move_step"]["enabled"]
                    self.assertEqual(enabled, hot or homed in ("xy", "z", "xyz"))

    def test_partial_xy_is_not_enough_for_xy_movement(self):
        for homed in ("", "x", "y", "z", "xz", "yz"):
            self.state["toolhead"]["homed_axes"] = homed
            for axis in "XY":
                with self.assertRaisesRegex(action_policy.ActionBusy, "Home XY first"):
                    self.s.execute({"action": "jog", "axis": axis, "value": 1})
        self.mr.run_gcode.assert_not_called()

    def test_bed_jog_respects_configured_travel_and_pause(self):
        for maximum in (352.5, 302.5):  # K2 Plus and K2 Pro
            with self.subTest(maximum=maximum):
                self.config["stepper_z"].update(position_min=-3, position_max=maximum)
                for key in ("position", "gcode_position"):
                    self.state["gcode_move"][key][2] = 3
                self.mr.run_gcode.reset_mock()
                self.s.execute({"action": "jog", "axis": "Z", "value": 100})
                self.assertIn("G1 Z103.0000", self.mr.run_gcode.call_args.args[0])
                self.mr.run_gcode.reset_mock()
                with self.assertRaisesRegex(ValueError, "outside configured travel"):
                    self.s.execute({"action": "jog", "axis": "Z", "value": -100})
                self.mr.run_gcode.assert_not_called()
                for key in ("position", "gcode_position"):
                    self.state["gcode_move"][key][2] = maximum - 3
                self.s.execute({"action": "jog", "axis": "Z", "value": -100})
                self.assertIn(f"G1 Z{maximum - 103:.4f}", self.mr.run_gcode.call_args.args[0])
                self.mr.run_gcode.reset_mock()
                with self.assertRaisesRegex(ValueError, "outside configured travel"):
                    self.s.execute({"action": "jog", "axis": "Z", "value": 100})
                self.mr.run_gcode.assert_not_called()
        self.state["print_stats"]["state"] = "paused"
        self.state["print_watch"] = {"paused_service": "motion"}
        for delta in (-1, 1):
            with self.assertRaises(action_policy.ActionBusy):
                self.s.execute({"action": "jog", "axis": "Z", "value": delta})
        self.mr.run_gcode.assert_not_called()

    def test_lock_does_not_home_and_unlock_requires_confirmation(self):
        self.config.update({"stepper_x": {}, "stepper_y": {}, "stepper_z": {}})
        self.state["toolhead"]["homed_axes"] = ""
        self.s.execute({"action": "motors", "enable": True})
        command = self.mr.run_gcode.call_args.args[0]
        self.assertIn("SET_STEPPER_ENABLE STEPPER=stepper_x ENABLE=1", command)
        self.assertNotIn("G28", command)
        with self.assertRaises(ValueError):
            self.s.execute({"action": "motors", "enable": False})
        self.s.execute({"action": "motors", "enable": False, "confirm": True})
        self.assertEqual(self.mr.run_gcode.call_args.args[0], "M84")
        self.assertEqual(self.state["toolhead"]["homed_axes"], "")


class MoveStateUITests(unittest.TestCase):
    setUp = test_native_ui.NativeUI.setUp
    render = test_native_ui.NativeUI.render

    def state(self, homed):
        data = copy.deepcopy(self.data)
        data["status"]["toolhead"]["homed_axes"] = homed
        data["availability"] = action_policy.availability(data["status"], True, [])
        return data

    def test_unhomed_controls_disabled_but_homing_available(self):
        items, commands = self.render("move", data=self.state(""))
        self.assertFalse(
            any(
                i["enabled"] and i["action"].startswith(("jog:", "position:"))
                for i in items
            )
        )
        self.assertTrue(any('"home"' in i["action"] and i["enabled"] for i in items))
        self.assertEqual(commands, [])

    def test_unhomed_hot_nozzle_allows_selecting_extrusion_distance(self):
        cold = self.state("")
        hot = copy.deepcopy(cold)
        hot["status"]["extruder"].update(temperature=220, can_extrude=True)
        hot["availability"] = action_policy.availability(hot["status"], True, [])
        items, commands = self.render(
            "move", [{"snapshot": hot}, "step:50", "extrude:1"], data=cold
        )
        self.assertTrue(next(i["enabled"] for i in items if i["action"] == "step:50"))
        self.assertEqual(commands, [{"action": "extrude", "value": 50}])
        self.assertFalse(any(i["enabled"] and i["action"].startswith("jog:") for i in items))
        items, _ = self.render("move", [{"snapshot": cold}], data=hot)
        self.assertTrue(all(not i["enabled"] for i in items if i["action"].startswith("step:")))

    def test_partial_and_updated_homing_rebuilds_movement_controls(self):
        items, _ = self.render("move", data=self.state("z"))
        self.assertTrue(any(i["action"] == "jog:Z:1" and i["enabled"] for i in items))
        self.assertFalse(any(i["action"] == "jog:X:1" and i["enabled"] for i in items))
        items, _ = self.render(
            "move", [{"snapshot": self.state("xyz")}], data=self.state("")
        )
        self.assertTrue(any(i["action"] == "jog:X:1" and i["enabled"] for i in items))
        items, _ = self.render(
            "move", [{"snapshot": self.state("")}], data=self.state("xyz")
        )
        self.assertFalse(any(i["action"] == "jog:X:1" and i["enabled"] for i in items))

    def test_physical_bed_arrows_and_xy_directions(self):
        items, _ = self.render("move")
        rects = {i["action"]: i["rect"] for i in items if i["action"].startswith("jog:")}
        self.assertLess(rects["jog:Z:-1"][1], rects["jog:Z:1"][1])
        self.assertLess(rects["jog:Y:1"][1], rects["jog:Y:-1"][1])
        self.assertLess(rects["jog:X:-1"][0], rects["jog:X:1"][0])
        taps = [{"tap": [x + w // 2, y + h // 2]}
                for x, y, w, h in (rects["jog:Z:-1"], rects["jog:Z:1"],
                                   rects["jog:Y:1"], rects["jog:X:-1"])]
        _, commands = self.render("move", ["step:100", *taps])
        self.assertEqual(commands, [
            {"action": "jog", "axis": "Z", "value": -100},
            {"action": "jog", "axis": "Z", "value": 100},
            {"action": "jog", "axis": "Y", "value": 100},
            {"action": "jog", "axis": "X", "value": -100},
        ])
        paused = self.state("xyz")
        paused["status"]["print_stats"]["state"] = "paused"
        paused["status"]["print_watch"] = {"paused_service": "motion"}
        paused["availability"] = action_policy.availability(paused["status"], True, [])
        items, commands = self.render("move", taps[:2], data=paused)
        self.assertFalse(any(i["enabled"] for i in items if i["action"].startswith("jog:Z:")))
        self.assertEqual(commands, [])

    def test_open_position_editor_disables_set_if_homing_is_lost(self):
        items, commands = self.render(
            "move", ["position:X", {"snapshot": self.state("")}, "number:Set"]
        )
        self.assertFalse(
            next(i for i in items if i["action"] == "number:Set")["enabled"]
        )
        self.assertEqual(commands, [])

    def test_motor_unlock_confirm_and_lock_are_explicit(self):
        items, commands = self.render("move", ["motor_toggle"])
        self.assertTrue(any(i["action"] == "confirmed" for i in items))
        self.assertEqual(commands, [])
        _, commands = self.render("move", ["motor_toggle", "confirmed"])
        self.assertEqual(
            commands, [{"action": "motors", "enable": False, "confirm": True}]
        )
        data = self.state("")
        data["status"]["stepper_enable"]["steppers"] = {"stepper_x": False}
        _, commands = self.render("move", ["motor_toggle"], data=data)
        self.assertEqual(commands, [{"action": "motors", "enable": True}])
