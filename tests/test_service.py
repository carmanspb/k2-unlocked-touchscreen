"""Native service behavior: guard actual printer actions and retire operation state."""

import copy
import json
import time
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from service import Service, WebSocket
from moonraker_client import MoonrakerTimeouts
from snapshot_codec import SnapshotEncoder
import platform_services
import action_policy


def status():
    return {
        "webhooks": {"state": "ready"},
        "print_stats": {"state": "standby"},
        "toolhead": {"homed_axes": "xyz"},
        "idle_timeout": {"state": "Idle"},
        "motor_control": {"motor_ready": True},
        "gcode_move": {"position": [100, 100, 10], "gcode_position": [100, 100, 10]},
        "k2_cfs": {"fitted": True, "online": True, "active_slot": "A"},
        "filament_switch_sensor filament_sensor": {"filament_detected": True},
        "hark_cfs_slots": {
            "map_tools": ["T0", "T1", "T2", "T3"],
            "map_targets": ["A", "B", "C", "D", "E"],
            "slots": {
                "A": {"loaded": True, "type": "PLA", "color": "123456", "name": "PLA"},
                "B": {"loaded": True, "type": "PLA", "color": "123456", "name": "PLA"},
                "E": {
                    "loaded": True,
                    "type": "PETG",
                    "color": "FFFFFF",
                    "name": "PETG",
                },
            },
        },
    }


def settings():
    return {
        "extruder": {"min_temp": -30, "max_temp": 350, "min_extrude_temp": 170},
        "heater_bed": {"min_temp": 0, "max_temp": 120},
        "heater_generic chamber_heater": {"min_temp": 0, "max_temp": 80},
        "hark_chamber": {"enable": True, "max_target": 60},
        "stepper_x": {"position_min": -9, "position_max": 352.5},
        "stepper_y": {"position_min": 0, "position_max": 350},
        "stepper_z": {"position_min": -10, "position_max": 360},
        "gcode_macro _prepare_print_mesh": {},
        "fan": {},
        "heater_fan hotend_fan": {},
        "output_pin chamber_led": {},
        "z_tilt": {},
    }


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = Path(self.tmp.name) / "native.cfg"
        config.write_text("[brand]\nmodel: Test model\n[screen]\n[integration]\nprofile: unlocked\n")
        self.mr = mock.Mock()
        self.state = status()
        self.config = settings()
        self.mr.query.side_effect = lambda: copy.deepcopy(self.state)
        self.mr.status_snapshot.side_effect = lambda **kwargs: {
            "status": self.mr.query(),
            "eventtime": time.monotonic(),
        }
        self.mr.settings.side_effect = lambda: copy.deepcopy(self.config)
        self.s = Service(config, self.mr)
        self.s.system.usb_drive = mock.Mock(return_value=None)
        self.s.system.timezone = mock.Mock(return_value="UTC")
        self.s.status = copy.deepcopy(self.state)
        self.s.settings = copy.deepcopy(self.config)
        self.s.connected = True
        self.s.materials = [{"name": "PLA", "type": "PLA", "nozzle_temp": 220}]

    def test_confirmed_cancel_uses_moonraker_interrupt(self):
        for state in ("printing", "paused"):
            with self.subTest(state=state):
                self.state["print_stats"] = {"state": state}
                self.mr.reset_mock()
                with self.assertRaisesRegex(ValueError, "confirmation"):
                    self.s.execute({"action": "cancel"})
                self.mr.request.assert_not_called()
                self.s.execute({"action": "cancel", "confirm": True})
                self.mr.request.assert_called_once_with("/printer/print/cancel", {})
                self.mr.run_gcode.assert_not_called()

    def test_screen_restart_ignores_expected_disconnect_until_klipper_is_ready(self):
        for action in ("restart", "firmware_restart"):
            with self.subTest(action=action):
                self.s.execute({"action": action, "confirm": True})
                self.s.merge_display_status({"webhooks": {"state": "ready"}})
                self.assertTrue(self.s.snapshot()["klipper_restarting"])
                with self.assertRaises(EOFError):
                    self.s.stream_message({"method": "notify_klippy_disconnected"})
                snapshot = self.s.snapshot()
                self.assertTrue(snapshot["klipper_restarting"])
                self.assertFalse(snapshot["connected"])
                self.assertFalse(any(m["id"] == "printer_unavailable"
                                     for m in snapshot["messages"]["active"]))
                self.s.merge_display_status({"webhooks": {"state": "startup"}})
                self.assertTrue(self.s.snapshot()["klipper_restarting"])
                self.s.merge_display_status({"webhooks": {"state": "ready"}})
                self.assertFalse(self.s.snapshot()["klipper_restarting"])
        self.assertFalse(any(event["fault"] for event in self.s.events))

    def test_restart_recovers_from_ready_clock_reset_without_disconnect_notification(self):
        for options in ({"new_epoch": True}, {"clock_baseline": 100}):
            with self.subTest(options=options):
                self.s.merge_display_status(status(), eventtime=100, full=True, new_epoch=True)
                self.s.execute({"action": "restart", "confirm": True})
                self.s.merge_display_status(status(), eventtime=1, full=True, **options)
                self.assertFalse(self.s.snapshot()["klipper_restarting"])
                self.assertFalse(any(event["fault"] for event in self.s.events))

    def test_uncorrelated_disconnect_still_reports_unavailability(self):
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        snapshot = self.s.snapshot()
        self.assertFalse(snapshot["klipper_restarting"])
        self.assertIn("printer_unavailable", [m["id"] for m in snapshot["messages"]["active"]])

    def test_restart_startup_error_is_visible_and_logged(self):
        self.s.execute({"action": "restart", "confirm": True})
        self.s.merge_display_status({"webhooks": {"state": "error", "state_message": "Invalid config"}})
        snapshot = self.s.snapshot()
        self.assertFalse(snapshot["klipper_restarting"])
        self.assertIn("printer_unavailable", [m["id"] for m in snapshot["messages"]["active"]])
        self.assertEqual([event["detail"] for event in self.s.events if event["fault"]],
                         ["Invalid config"])

    def test_restart_timeout_does_not_keep_suppressing_disconnect(self):
        self.s.execute({"action": "restart", "confirm": True})
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        with mock.patch("service.time.monotonic", return_value=self.s.klipper_restart_deadline):
            self.s.expire_klipper_restart()
        self.s.expire_klipper_restart()
        snapshot = self.s.snapshot()
        self.assertFalse(snapshot["klipper_restarting"])
        self.assertIn("printer_unavailable", [m["id"] for m in snapshot["messages"]["active"]])
        self.assertEqual([event["title"] for event in self.s.events if event["fault"]],
                         ["Klipper restart timed out"])

    def test_rejected_restart_clears_expectation(self):
        self.s.action_request = mock.Mock(side_effect=RuntimeError("Request rejected"))
        with self.assertRaisesRegex(RuntimeError, "Request rejected"):
            self.s.execute({"action": "restart", "confirm": True})
        self.assertFalse(self.s.snapshot()["klipper_restarting"])

    def test_motor_startup_blocks_motion_and_leaves_independent_actions_available(self):
        state = status()
        state["motor_control"] = {"motor_ready": False}
        for action in ("home", "jog", "start", "resume", "calibrate"):
            with self.subTest(action=action):
                self.assertEqual(
                    action_policy.reason({"action": action}, state, True, ()),
                    "Waiting for motors to initialize",
                )
        self.assertEqual(action_policy.reason({"action": "wifi_scan"}, state, True, ()), "")
        self.assertEqual(
            action_policy.reason({"action": "temperature", "heater": "heater_bed"}, state, True, ()),
            "",
        )
        state.pop("motor_control")
        self.assertEqual(action_policy.reason({"action": "home"}, state, True, ()),
                         "Waiting for motors to initialize")
        state["motor_control"] = {"motor_ready": True}
        self.assertEqual(action_policy.reason({"action": "home"}, state, True, ()), "")

    def test_filament_catalog_queries_once_and_uses_fallback_after_restart(self):
        path = "/printer/objects/query?filament_catalog=presets"
        self.mr.request.return_value = {"status": {"filament_catalog": {"presets": {
            "example": {"name": "Example PLA", "material": "PLA", "target_temp": 215},
        }}}}
        self.s.refresh_catalogue()
        self.s.refresh_catalogue()
        self.mr.request.assert_called_once_with(path)
        baseline = json.loads(SnapshotEncoder().encode(self.s.screen_snapshot()))
        self.assertEqual(baseline["materials"][0]["name"], "Example PLA")
        self.assertFalse((self.s.cache_path / "material-catalogue.json").exists())

        self.s.printer_generation += 1
        self.mr.request.return_value = {"status": {}}
        self.s.refresh_catalogue()
        self.assertEqual(self.mr.request.call_count, 2)
        self.assertEqual({preset["type"] for preset in self.s.materials},
                         {"PLA", "PETG", "ABS", "ASA"})

    def test_refill_sequence_retains_consumed_source_and_live_candidates(self):
        box = {"data_ready": True, "loaded_slot": 1,
               "boxes": [{"online": True, "slots": [0, 1, 2, 3]},
                         {"online": True, "slots": [4, 5, 6, 7]}],
               "slots": [dict(index=i, present=i != 1, material="PLA",
                              color="#C12E1F" if i in (1, 3, 4) else "#FCE300")
                         for i in range(6)],
               "runout": {"loaded_slot": 1, "chain": [4, 3], "leftover_mm": 886}}
        self.s.status.update(self.s.integration.status(
            {"box": box, "print_stats": {"state": "printing"}}, {}))
        first = self.s.snapshot()
        self.assertIn(["1B", "2A", "1D"], first["refill"])
        self.assertIn(["1A", "1C", "2B"], first["refill"])
        self.assertFalse(next(slot for slot in first["slots"] if slot["slot"] == "1B")["loaded"])
        for revisions in (False, True):
            with self.subTest(revisions=revisions):
                self.s.use_input_revisions = revisions
                self.s.status["box"]["runout"]["chain"] = [4, 3]
                first = self.s.snapshot()
                self.s.status["box"]["runout"]["leftover_mm"] = 400
                self.assertIs(first["refill"], self.s.snapshot()["refill"])
                self.s.status["box"]["runout"]["chain"] = [3, 4]
                self.assertIn(["1B", "1D", "2A"], self.s.snapshot()["refill"])
                self.s.status["box"]["runout"]["chain"] = []
                self.assertIn(["1D", "2A"], self.s.snapshot()["refill"])
        self.s.status["box"]["runout"]["chain"] = [3, 4]
        slot = self.s.status["hark_cfs_slots"]["slots"]["1B"]
        slot.update(loaded=True, type="PETG", color="#00FF00")
        self.s.use_input_revisions = False
        self.assertIn(["1B", "1D", "2A"], self.s.snapshot()["refill"])
        self.s.status["print_stats"]["state"] = "standby"
        self.assertNotIn(["1B", "1D", "2A"], self.s.snapshot()["refill"])

    def test_cache_directory_configuration(self):
        config = self.s.config_path
        default = config.parent / "native-screen-cache"
        absolute = config.parent / "managed" / "cache"
        for value, root, thumbnails in (
            (None, default, default),
            ("", default, default),
            ("relative/cache", config.parent / "relative/cache",
             config.parent / "relative/cache/thumbnails"),
            (str(absolute), absolute, absolute / "thumbnails"),
        ):
            with self.subTest(cache_dir=value):
                setting = "" if value is None else f"cache_dir: {value}\n"
                config.write_text("[screen]\n" + setting)
                service = Service(config, self.mr)
                self.assertEqual(service.cache_path, root)
                self.assertEqual(service.thumbnail_cache_path, thumbnails)
                service.resources.publish({"test": True})
                self.assertTrue((root / "screen-resources.json").is_file())
                self.assertEqual(service.prefs_path.parent, config.parent)

    def run_action(self, action, **kw):
        return self.s.execute(dict(action=action, **kw))


    def test_bundled_printer_artwork_switches_with_cfs_presence(self):
        self.s.prepare_artwork()
        with_cfs = self.s.platform["printer_image"]
        self.assertTrue(Path(with_cfs).is_file())
        self.assertEqual(Path(self.s.artwork_key[0]).name, "printer-with-cfs.png")
        self.s.status["k2_cfs"]["fitted"] = False
        self.s.prepare_artwork()
        self.assertNotEqual(self.s.platform["printer_image"], with_cfs)
        self.assertEqual(Path(self.s.artwork_key[0]).name, "printer-without-cfs.png")
        self.s.status["k2_cfs"]["fitted"] = True
        self.s.prepare_artwork()
        self.assertEqual(self.s.platform["printer_image"], with_cfs)

    def test_layered_spool_flag_survives_repeated_platform_refreshes(self):
        with (
            mock.patch.object(self.s.network, "status", return_value={}),
            mock.patch.object(self.s, "refresh_identity"),
            mock.patch.object(self.s.system, "usb_drive", return_value=None),
            mock.patch("service.storage.free_space", return_value="1 GB"),
            mock.patch.object(self.s.system, "timezone", return_value="UTC"),
            mock.patch.object(self.s.wifi, "status", return_value={}),
        ):
            self.s.refresh_platform()
            signature = self.s.artwork_key
            self.assertTrue(self.s.platform["printer_spools"])
            for _ in range(3):
                self.s.refresh_platform()
                self.assertEqual(self.s.artwork_key, signature)
                self.assertTrue(self.s.snapshot()["platform"]["printer_spools"])
            self.s.status["k2_cfs"]["fitted"] = False
            self.s.refresh_platform()
            self.assertFalse(self.s.platform["printer_spools"])

    def test_legacy_image_override_does_not_change_automatic_artwork(self):
        self.s.config.set("brand", "status_image", "/missing/obsolete-printer.png")
        self.s.prepare_artwork()
        self.assertEqual(Path(self.s.artwork_key[0]).name, "printer-with-cfs.png")

    def test_timelapse_can_be_toggled_during_print(self):
        self.state["print_stats"]["state"] = "printing"
        self.s.platform["timelapse"] = {"enabled": False}
        current = {"enabled": False}

        def request(path, body=None):
            if body is not None:
                current.update(body)
                return {}
            return dict(current)

        self.s.system.api.call = mock.Mock(side_effect=request)
        for value in (True, False):
            self.run_action("timelapse", enabled=value)
            self.s.system.api.call.assert_has_calls([
                mock.call("timelapse.set", {"enabled": value}),
                mock.call("timelapse.get"),
            ])
            self.assertEqual(self.s.platform["timelapse"]["enabled"], value)
        self.mr.request.assert_not_called()

    def test_opening_can_change_during_print_without_changing_capture(self):
        self.state["print_stats"]["state"] = "printing"
        for value in (False, True):
            actual = {"enabled": True, "add_opening": value}
            self.s.system.api.call = mock.Mock(side_effect=[{}, actual])
            self.run_action("timelapse", add_opening=value)
            self.assertEqual(self.s.system.api.call.call_args_list, [
                mock.call("timelapse.set", {"add_opening": value}),
                mock.call("timelapse.get"),
            ])
            self.assertEqual(self.s.platform["timelapse"], actual)
        self.mr.request.assert_not_called()

    def test_lost_timelapse_response_uses_actual_setting(self):
        self.s.platform["timelapse"] = {"enabled": False}
        self.s.system.api.call = mock.Mock(side_effect=[TimeoutError("response lost"), {"enabled": True}])
        self.run_action("timelapse", enabled=True)
        self.assertTrue(self.s.platform["timelapse"]["enabled"])

    def test_limits_change_without_model_assumptions(self):
        self.run_action("temperature", heater="extruder", value=350)
        self.mr.run_gcode.assert_called_with("M104 S350", timeout=self.s.timeouts.quick_setting)
        self.config["extruder"]["max_temp"] = 285
        self.s.settings_refresh_needed = True
        with self.assertRaises(ValueError):
            self.run_action("temperature", heater="extruder", value=300)
        self.run_action("temperature", heater="chamber", value=60)
        with self.assertRaises(ValueError):
            self.run_action("temperature", heater="chamber", value=61)
        self.config.pop("extruder")
        self.s.settings_refresh_needed = True
        with self.assertRaises(ValueError):
            self.run_action("temperature", heater="extruder", value=200)

    def test_transparent_thumbnail_padding_is_trimmed_without_stretching(self):
        import io
        import storage
        from PIL import Image

        image = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        image.paste((255, 0, 0, 255), (20, 40, 80, 60))
        source = io.BytesIO()
        image.save(source, format="PNG")
        ready = storage.prepare_image(
            source, Path(self.tmp.name) / "images", "test", (120, 60), trim=True
        )
        with Image.open(ready) as fitted:
            self.assertEqual(fitted.size, (120, 60))
            self.assertEqual(fitted.getchannel("A").getbbox(), (0, 10, 120, 50))

    def test_unreadable_changed_thumbnail_clears_old_preview_and_can_retry(self):
        self.s.platform["file_thumbnails"] = {"part.gcode": "/tmp/old.png"}
        self.s.prepare_thumbnail = mock.Mock(side_effect=OSError("Unreadable preview"))
        self.mr.metadata.return_value = {}
        self.s.file_thumbnails([{"path": "part.gcode", "modified": 2, "size": 100}])
        self.assertNotIn("part.gcode", self.s.platform["file_thumbnails"])
        self.assertNotIn("part.gcode", self.s.file_signatures)

    def test_changed_file_without_thumbnail_clears_stale_preview(self):
        self.s.platform["file_thumbnails"] = {"part.gcode": "/tmp/old.png"}
        self.s.prepare_thumbnail = mock.Mock(return_value=None)
        self.mr.metadata.return_value = {}
        self.s.file_thumbnails([{"path": "part.gcode", "modified": 2, "size": 100}])
        self.assertNotIn("part.gcode", self.s.platform["file_thumbnails"])

    def test_old_thumbnail_worker_cannot_overwrite_new_generation(self):
        self.s.file_generation = 1
        self.s.platform["file_thumbnails"] = {"part.gcode": "/tmp/new.png"}

        def metadata(path):
            self.s.file_generation = 2
            return {}

        self.mr.metadata.side_effect = metadata
        self.s.prepare_thumbnail = mock.Mock(return_value="/tmp/old.png")
        self.s.file_thumbnails([{"path": "part.gcode", "modified": 1, "size": 100}], 1)
        self.assertEqual(
            self.s.platform["file_thumbnails"]["part.gcode"], "/tmp/new.png"
        )
        self.assertNotIn("part.gcode", self.s.file_signatures)

    def test_nan_and_unknown_heaters_never_reach_gcode(self):
        for heater, value in [
            ("extruder", float("nan")),
            ("extruder", float("inf")),
            ("unknown", 100),
        ]:
            with self.assertRaises(ValueError):
                self.run_action("temperature", heater=heater, value=value)
        self.mr.run_gcode.assert_not_called()

    def test_move_uses_fresh_limits_offsets_and_homing(self):
        self.state["gcode_move"]["position"][2] = 9.95
        self.run_action("position", axis="Z", value=360.05)
        self.assertIn("G1 Z360.0500", self.mr.run_gcode.call_args.args[0])
        with self.assertRaises(ValueError):
            self.run_action("position", axis="X", value=-10)
        self.state["toolhead"]["homed_axes"] = "xy"
        with self.assertRaisesRegex(action_policy.ActionBusy, "Home Z first"):
            self.run_action("jog", axis="Z", value=1)

    def test_xy_homing_does_not_request_z(self):
        self.run_action("home", axis="XY")
        self.mr.run_gcode.assert_called_once_with("G28 X Y")
        with self.assertRaises(ValueError):
            self.run_action("home", axis="E")

    def test_z_homing_requests_full_sequence_when_xy_is_unknown(self):
        for axes in ("", "x", "y", "z", "xz", "yz", "xy", "xyz"):
            with self.subTest(homed_axes=axes):
                self.state["toolhead"]["homed_axes"] = axes
                self.run_action("home", axis="Z")
                expected = "G28 Z" if set("xy") <= set(axes) else "G28"
                self.mr.run_gcode.assert_called_with(expected)

    def test_manual_extrusion_preserves_gcode_state_and_configured_speed(self):
        self.state["extruder"] = {"temperature": 220, "can_extrude": True}
        self.config["extruder"].update(
            max_extrude_only_distance=20, max_extrude_only_velocity=2
        )
        self.run_action("extrude", value=-10)
        command = self.mr.run_gcode.call_args.args[0]
        self.assertIn("M83\nG1 E-10.0000 F120.0", command)
        self.assertTrue(command.endswith("RESTORE_GCODE_STATE NAME=NATIVE_EXTRUDE"))
        self.assertNotIn("CFS_", command)

    def test_manual_extrusion_rechecks_cold_and_configured_distance_limits(self):
        self.config["extruder"].update(
            min_extrude_temp=230, max_extrude_only_distance=8
        )
        self.state["extruder"] = {"temperature": 220, "can_extrude": True}
        with self.assertRaises(ValueError):
            self.run_action("extrude", value=1)
        self.state["extruder"]["temperature"] = 240
        for value in (9, -9, 0, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.run_action("extrude", value=value)
        self.state["extruder"]["can_extrude"] = False
        with self.assertRaises(ValueError):
            self.run_action("extrude", value=1)
        self.mr.run_gcode.assert_not_called()

    def test_manual_extrusion_waits_for_cfs_filament_change(self):
        self.state["extruder"] = {"temperature": 220, "can_extrude": True}
        self.state["k2_cfs"]["change_pending"] = True
        with self.assertRaises(RuntimeError):
            self.run_action("extrude", value=1)
        self.mr.run_gcode.assert_not_called()

    def test_unavailable_during_printing_and_paused(self):
        for state in ("printing", "paused"):
            self.state["print_stats"]["state"] = state
            for action, kw in [
                ("home", {}),
                ("motors", {}),
                ("extrude", {"value": 1}),
                ("heaters_off", {}),
                ("calibrate", {"kind": "home", "confirm": True}),
            ]:
                with (
                    self.subTest(state=state, action=action),
                    self.assertRaises(RuntimeError),
                ):
                    self.run_action(action, **kw)
        self.mr.run_gcode.assert_not_called()

    def test_no_automatic_heater_fan_mutation(self):
        with self.assertRaises(KeyError):
            self.run_action("fan", fan="hotend", value=50)
        with self.assertRaises(ValueError):
            self.run_action("fan", fan="part", value=101)
        self.run_action("fan", fan="part", value=50)
        self.mr.run_gcode.assert_called_with("M106 S127", timeout=self.s.timeouts.quick_setting)

    def test_quick_setting_timeout_checks_actual_state(self):
        from dataclasses import replace
        self.s.timeouts = replace(self.s.timeouts, quick_setting=0.02)
        self.mr.run_gcode.side_effect = TimeoutError("response lost")
        self.state["heater_bed"] = {"temperature": 25, "target": 40}
        self.s.quick_gcode("M140 S40", "heater_bed", "target", 40)
        self.mr.status_snapshot.assert_called()
        self.state["heater_bed"]["target"] = 0
        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            self.s.quick_gcode("M140 S40", "heater_bed", "target", 40)


    def prepare_mesh(self):
        self.config["bed_mesh"] = {}
        self.state["bed_mesh"] = {
            "profile_name": "PLA 60C",
            "probed_matrix": [[0, 0.1], [0.2, 0.3]],
            "profiles": {
                "PLA 60C": {"points": [[0, 0.1], [0.2, 0.3]]},
                "PETG 80C": {"points": [[0.1, 0.2], [0.2, 0.4]]},
            },
        }

    def test_mesh_profile_commands_require_confirmation_and_do_not_restart(self):
        self.prepare_mesh()
        with self.assertRaises(ValueError):
            self.run_action("mesh_profile", operation="load", name="PETG 80C")
        self.run_action("mesh_profile", operation="load", name="PETG 80C", confirm=True)
        self.mr.run_gcode.assert_called_once_with('BED_MESH_PROFILE LOAD="PETG 80C"')
        self.mr.run_gcode.reset_mock()
        self.run_action(
            "mesh_profile",
            operation="rename",
            name="PLA 60C",
            new_name="PLA warm",
            confirm=True,
        )
        self.mr.run_gcode.assert_called_once_with(
            'BED_MESH_PROFILE SAVE="PLA warm"\nBED_MESH_PROFILE LOAD="PLA warm"\nBED_MESH_PROFILE REMOVE="PLA 60C"'
        )
        self.assertNotIn("SAVE_CONFIG", self.mr.run_gcode.call_args.args[0])

    def test_standalone_mesh_save_is_removed(self):
        self.prepare_mesh()
        with self.assertRaisesRegex(ValueError, "Unknown mesh profile operation"):
            self.run_action("mesh_profile", operation="save", name="New mesh", confirm=True)
        self.mr.run_gcode.assert_not_called()

    def test_rename_unloaded_mesh_restores_current_profile(self):
        self.prepare_mesh()
        self.run_action("mesh_profile", operation="rename", name="PETG 80C", new_name="PETG warm", confirm=True)
        self.mr.run_gcode.assert_called_once_with(
            'BED_MESH_PROFILE LOAD="PETG 80C"\nBED_MESH_PROFILE SAVE="PETG warm"\nBED_MESH_PROFILE LOAD="PETG warm"\nBED_MESH_PROFILE REMOVE="PETG 80C"\nBED_MESH_PROFILE LOAD="PLA 60C"')

    def test_rename_with_no_loaded_mesh_restores_empty_state(self):
        for points in ([], [[]], [[], []]):
            with self.subTest(points=points):
                self.prepare_mesh()
                self.mr.run_gcode.reset_mock()
                self.state["bed_mesh"].update(profile_name="", probed_matrix=points)
                self.run_action(
                    "mesh_profile", operation="rename", name="PETG 80C",
                    new_name="PETG warm", confirm=True,
                )
                self.mr.run_gcode.assert_called_once()
                command = self.mr.run_gcode.call_args.args[0]
                self.assertTrue(command.startswith('BED_MESH_PROFILE LOAD="PETG 80C"\n'))
                self.assertIn('BED_MESH_PROFILE SAVE="PETG warm"', command)
                self.assertIn('BED_MESH_PROFILE REMOVE="PETG 80C"', command)
                self.assertTrue(command.endswith("\nBED_MESH_CLEAR"))
                self.assertNotIn("SAVE_CONFIG", command)

    def test_rename_unloaded_mesh_preserves_unsaved_mesh(self):
        self.prepare_mesh()
        self.state["bed_mesh"].update(profile_name="", probed_matrix=[[0, 0], [0, 0]])
        with self.assertRaisesRegex(ValueError, "current mesh is unsaved"):
            self.run_action("mesh_profile", operation="rename", name="PETG 80C", new_name="PETG warm", confirm=True)
        self.mr.run_gcode.assert_not_called()

    def test_mesh_profile_changes_reject_printing_stale_names_and_command_injection(
        self,
    ):
        self.prepare_mesh()
        for operation, name, new_name in (
            ("load", "missing", ""),
            ("save", "bad\nM112", ""),
            ("save", "default", ""),
            ("save", "PLA 60C", ""),
            ("rename", "PLA 60C", 'name";M112'),
        ):
            with self.subTest(operation=operation, name=name):
                with self.assertRaises((ValueError, RuntimeError)):
                    self.run_action(
                        "mesh_profile",
                        operation=operation,
                        name=name,
                        new_name=new_name,
                        confirm=True,
                    )
        self.state["print_stats"]["state"] = "printing"
        with self.assertRaises(RuntimeError):
            self.run_action(
                "mesh_profile", operation="delete", name="PLA 60C", confirm=True
            )
        self.mr.run_gcode.assert_not_called()

    def test_automatic_file_refresh_uses_recent_cache_manual_refresh_does_not(self):
        self.s.files_refreshed_at = 100
        with (
            mock.patch("service.time.monotonic", return_value=110),
            mock.patch("service.threading.Thread") as thread,
        ):
            self.s.submit({"action": "files", "automatic": True})
            thread.assert_not_called()
            self.s.submit({"action": "files"})
            thread.assert_called_once()
        self.s.files_refreshing = False
        with (
            mock.patch("service.time.monotonic", return_value=116),
            mock.patch("service.threading.Thread") as thread,
        ):
            self.s.submit({"action": "files", "automatic": True})
            thread.assert_called_once()

    def test_startup_file_preload_retries_failed_reads_without_looping(self):
        self.s.files_error = "Unavailable"
        with (
            mock.patch("service.time.monotonic", return_value=100),
            mock.patch.object(self.s, "submit") as submit,
        ):
            self.s.preload_files()
            self.s.preload_files()
            submit.assert_called_once_with(
                {"action": "files", "source": "gcodes", "automatic": True}
            )
        with (
            mock.patch("service.time.monotonic", return_value=131),
            mock.patch.object(self.s, "submit") as submit,
        ):
            self.s.preload_files()
            submit.assert_called_once()
        self.s.files_preloaded = True
        with mock.patch.object(self.s, "submit") as submit:
            self.s.preload_files()
            submit.assert_not_called()

    def test_files_always_use_configured_printer_root(self):
        self.mr.files.return_value = [
            {"path": "folder/old.gcode", "modified": 1},
            {"path": "new.gcode", "modified": 2},
        ]
        with mock.patch("service.threading.Thread"):
            self.run_action("files", source="usb")
        self.mr.files.assert_called_once_with()
        self.assertEqual(self.s.files_source, "gcodes")
        self.assertEqual(self.s.files[0]["path"], "new.gcode")

    def test_file_refresh_is_background_coalesced_and_preserves_foreground_operation(
        self,
    ):
        self.s.files = [{"path": "cached.gcode"}]
        self.mr.files.return_value = [{"path": "new.gcode", "modified": 2}]
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "files"})
            self.s.submit({"action": "files"})
            self.assertEqual(thread.call_count, 1)
            self.assertTrue(self.s.files_refreshing)
            self.assertIsNone(self.s.operation)
            self.assertEqual(self.s.files[0]["path"], "cached.gcode")
            self.s.submit({"action": "home"})
            operation = self.s.operation
            self.s.refresh_files()
            self.assertIs(self.s.operation, operation)
        self.assertFalse(self.s.files_refreshing)
        self.assertEqual(self.s.files[0]["path"], "new.gcode")
        self.assertIsNone(self.s.result)
        self.mr.run_gcode.assert_not_called()

    def test_failed_background_refresh_retains_cache_without_modal_notice(self):
        self.s.files = [{"path": "cached.gcode"}]
        self.mr.files.side_effect = RuntimeError("Storage is unavailable")
        self.s.files_refreshing = True
        self.s.refresh_files()
        self.assertFalse(self.s.files_refreshing)
        self.assertEqual(self.s.files[0]["path"], "cached.gcode")
        self.assertEqual(
            self.s.snapshot()["files_refresh"]["error"], "Storage is unavailable"
        )
        self.assertEqual(self.s.notices, [])
        self.assertIsNone(self.s.operation)

    def test_previews_cover_all_files_and_cache_unchanged_entries(self):
        files = [
            {"path": "part%d.gcode" % i, "modified": i, "size": 10} for i in range(17)
        ]
        self.s.prepare_thumbnail = mock.Mock(return_value="/tmp/test-preview.png")
        self.s.file_thumbnails(files)
        self.assertEqual(self.mr.metadata.call_count, 17)
        self.assertEqual(len(self.s.platform["file_thumbnails"]), 17)
        self.s.file_thumbnails(files)
        self.assertEqual(self.mr.metadata.call_count, 17)

    def test_closed_websocket_handshake_exits_and_closes_socket(self):
        sock = mock.Mock()
        sock.recv.side_effect = [b"", AssertionError("must not spin on EOF")]
        with mock.patch("service.socket.create_connection", return_value=sock):
            with self.assertRaises(EOFError):
                WebSocket("http://127.0.0.1:7125")
        sock.close.assert_called_once_with()

    def test_reconnect_keeps_settings_until_refreshed_on_same_host_boot(self):
        self.s.merge_status(self.state, 100, full=True)
        self.s.stream_message({"result": {"eventtime": 101, "status": self.state}})
        snap = self.s.snapshot()
        self.assertTrue(snap["connected"])
        self.assertTrue(snap["heaters"])
        self.assertEqual(snap["settings"]["extruder"]["max_temp"], 350)
        self.assertTrue(self.s.settings_refresh_needed)

    def configure_saved_timers(self):
        self.s.prefs.update(idle=900, light_off=300, cfs_auto_refill=True)
        self.s.settings.update({
            "gcode_macro _light_idle": {"variable_off_after": 0},
            "idle_timeout": {"timeout": 1800},
        })
        self.s.settings_refresh_needed = False

    def test_startup_restores_only_saved_timers_once(self):
        self.configure_saved_timers()
        self.s.restore_timer_preferences()
        self.mr.run_gcode.assert_called_once_with(
            "SET_IDLE_TIMEOUT TIMEOUT=900"
        )
        self.s.restore_timer_preferences()
        self.mr.run_gcode.assert_called_once()
        # A fresh subscription on the same Klipper boot is not a restart.
        self.s.merge_status(self.state, 101, full=True, new_epoch=True)
        self.s.settings_refresh_needed = False
        self.s.restore_timer_preferences()
        self.mr.run_gcode.assert_called_once()

    def test_timer_restore_waits_for_ready_idle_and_fresh_settings(self):
        for guard in ("disconnected", "not_ready", "printing", "paused", "settings", "operation"):
            with self.subTest(guard=guard):
                self.configure_saved_timers()
                self.s.timer_preferences_pending = True
                self.s.connected = guard != "disconnected"
                self.s.status["webhooks"]["state"] = "startup" if guard == "not_ready" else "ready"
                self.s.status["print_stats"]["state"] = guard if guard in ("printing", "paused") else "standby"
                self.s.settings_refresh_needed = guard == "settings"
                self.s.operations = {"test": {"id": "test", "resources": ["motion"]}} if guard == "operation" else {}
                self.s.restore_timer_preferences()
                self.mr.run_gcode.assert_not_called()
                self.assertTrue(self.s.timer_preferences_pending)
        self.s.operations = {}
        self.s.restore_timer_preferences()
        self.mr.run_gcode.assert_called_once()

    def test_timer_restore_keeps_screen_responsive_while_moonraker_waits(self):
        self.configure_saved_timers()
        entered, release, snapshot_done = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def blocked_gcode(command):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release Moonraker")

        def restore():
            try:
                self.s.restore_timer_preferences()
            except Exception as error:
                errors.append(error)

        def snapshot():
            self.s.snapshot()
            snapshot_done.set()

        self.mr.run_gcode.side_effect = blocked_gcode
        worker = threading.Thread(target=restore)
        reader = threading.Thread(target=snapshot)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            reader.start()
            self.assertTrue(snapshot_done.wait(1), "timer request blocked screen snapshots")
            self.s.restore_timer_preferences()
            self.mr.run_gcode.assert_called_once()
            self.s.merge_status({"extruder": {"temperature": 25}}, 100)
        finally:
            release.set()
            worker.join(2)
            if reader.ident is not None:
                reader.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertFalse(self.s.timer_preferences_pending)

    def test_restart_during_timer_request_does_not_consume_pending_restore(self):
        self.configure_saved_timers()

        def restarting_gcode(command):
            with self.assertRaises(EOFError):
                self.s.stream_message({"method": "notify_klippy_ready"})

        self.mr.run_gcode.side_effect = restarting_gcode
        self.s.restore_timer_preferences()
        self.assertTrue(self.s.timer_preferences_pending)
        self.mr.run_gcode.side_effect = None
        self.s.merge_status(self.state, 100, full=True, new_epoch=True)
        self.s.settings_refresh_needed = False
        self.s.restore_timer_preferences()
        self.assertEqual(self.mr.run_gcode.call_count, 2)
        self.assertFalse(self.s.timer_preferences_pending)

    def test_timer_restore_retries_failure_and_restarts_after_klipper_ready(self):
        self.configure_saved_timers()
        self.mr.run_gcode.side_effect = OSError("Klipper unavailable")
        with self.assertRaises(OSError):
            self.s.restore_timer_preferences()
        self.assertTrue(self.s.timer_preferences_pending)
        self.mr.run_gcode.side_effect = None
        self.s.restore_timer_preferences()
        self.assertFalse(self.s.timer_preferences_pending)
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.assertTrue(self.s.timer_preferences_pending)
        self.assertTrue(self.s.settings_refresh_needed)
        self.s.restore_timer_preferences()
        self.assertEqual(self.mr.run_gcode.call_count, 2)
        self.s.merge_status(self.state, 100, full=True, new_epoch=True)
        self.s.settings_refresh_needed = False
        self.s.restore_timer_preferences()
        self.assertEqual(self.mr.run_gcode.call_count, 3)

    def test_nonready_status_and_remote_reboot_rearm_timer_restore(self):
        self.configure_saved_timers()
        self.s.restore_timer_preferences()
        self.s.merge_status({"webhooks": {"state": "shutdown"}}, 100)
        self.assertTrue(self.s.timer_preferences_pending)
        self.assertTrue(self.s.settings_refresh_needed)
        self.s.timer_preferences_pending = False
        self.s.merge_status(self.state, 1, full=True, clock_baseline=100)
        self.assertTrue(self.s.timer_preferences_pending)

    def test_timer_restore_skips_invalid_or_missing_preferences_and_capabilities(self):
        self.configure_saved_timers()
        for prefs in ({}, {"idle": -1, "light_off": "300"}, {"idle": True, "light_off": False}):
            self.s.prefs = prefs
            self.s.timer_preferences_pending = True
            self.s.restore_timer_preferences()
            self.mr.run_gcode.assert_not_called()
        self.s.prefs = {"idle": 0, "light_off": 0}
        self.s.timer_preferences_pending = True
        self.s.settings = {}
        self.s.restore_timer_preferences()
        self.mr.run_gcode.assert_not_called()
        self.s.settings = {"idle_timeout": {}}
        self.s.timer_preferences_pending = True
        self.s.restore_timer_preferences()
        self.mr.run_gcode.assert_called_once_with("SET_IDLE_TIMEOUT TIMEOUT=86400")

    def test_background_poll_restores_timers_after_config_refresh(self):
        self.configure_saved_timers()
        self.config.update(self.s.settings)
        self.s.settings_refresh_needed = True
        self.s.stream_connected = True
        self.s.update_screen_idle = mock.Mock()
        self.s.preload_files = mock.Mock()
        self.s.refresh_platform = mock.Mock()
        with mock.patch("service.time.sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                self.s.poll()
        self.mr.run_gcode.assert_called_once()
        self.assertFalse(self.s.timer_preferences_pending)

    def test_settings_are_cached_until_klipper_requires_refresh(self):
        self.s.system.timelapse = mock.Mock(return_value={"enabled": True})
        self.s.settings_refresh_needed = False
        self.s.stream_connected = True
        self.s.update_screen_idle = mock.Mock()
        self.s.preload_files = mock.Mock()
        self.s.refresh_platform = mock.Mock()
        with mock.patch("service.time.sleep", side_effect=[None, StopIteration]):
            with self.assertRaises(StopIteration):
                self.s.poll()
        self.mr.settings.assert_not_called()
        self.assertIn("timelapse", self.s.platform)
        self.s.fresh()
        self.mr.settings.assert_not_called()

        self.s.settings_refresh_needed = True
        self.config["extruder"]["max_temp"] = 300
        _, loaded = self.s.fresh()
        self.assertEqual(loaded["extruder"]["max_temp"], 300)
        resource = json.loads(Path(self.s.resources.descriptor["path"]).read_text())
        self.assertEqual(resource["settings"]["extruder"]["max_temp"], 300)
        self.s.fresh()
        self.mr.settings.assert_called_once_with()

    def test_settings_poll_waits_for_klipper_ready(self):
        self.s.settings_refresh_needed = True
        self.s.status["webhooks"]["state"] = "startup"
        self.s.stream_connected = True
        self.s.update_screen_idle = mock.Mock()
        self.s.preload_files = mock.Mock()
        self.s.refresh_platform = mock.Mock()
        with mock.patch("service.time.sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                self.s.poll()
        self.mr.settings.assert_not_called()
        self.assertTrue(self.s.settings_refresh_needed)


    def test_background_refresh_failure_does_not_disconnect_live_printer(self):
        self.s.merge_status(self.state, 10)
        self.s.stream_connected = True
        self.s.update_screen_idle = mock.Mock()
        self.s.preload_files = mock.Mock()
        self.s.refresh_platform = mock.Mock(side_effect=OSError("USB query failed"))
        self.s.refresh_network = mock.Mock()
        with mock.patch("service.time.sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                self.s.poll()
        self.assertTrue(self.s.connected)
        self.assertEqual(self.s.platform["background_error"], "USB query failed")
        self.assertNotIn("connection_error", self.s.platform)

    def test_http_failure_uses_live_stream_but_detects_real_disconnect(self):
        for live in (True, False):
            with self.subTest(live=live):
                self.s.merge_status(self.state, 10)
                self.s.stream_connected = live
                self.mr.status_snapshot.side_effect = OSError("HTTP unavailable")
                with mock.patch("service.time.sleep", side_effect=StopIteration):
                    with self.assertRaises(StopIteration):
                        self.s.poll()
                self.assertEqual(self.s.connected, live)

    def test_timezone_view_requests_a_refresh_when_opened(self):
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "view", "page": "timezone"})
            thread.assert_called_once_with(target=self.s.refresh_timezone, daemon=True)
            thread.return_value.start.assert_called_once_with()
            self.s.submit({"action": "view", "page": "timezone"})
            self.assertEqual(thread.call_count, 1)

    def test_timezone_refresh_publishes_the_system_zone(self):
        self.s.system.timezone = mock.Mock(return_value="America/Detroit")
        self.s.refresh_timezone()
        self.assertEqual(self.s.platform["timezone"], "America/Detroit")
        self.assertNotIn("timezone", self.s.current_preferences())

    def test_timezone_setting_uses_system_service_without_saving_a_preference(self):
        self.s.system.api.call = mock.Mock(return_value={"zone": "America/Detroit"})
        with mock.patch.object(self.s, "save_preferences") as save:
            self.s.execute({"action": "timezone", "name": "America/Detroit"})
        self.s.system.api.call.assert_called_once_with(
            "timezone.set", {"zone": "America/Detroit"}
        )
        self.assertEqual(self.s.platform["timezone"], "America/Detroit")
        self.assertNotIn("timezone", self.s.prefs)
        save.assert_not_called()
        event, = self.s.snapshot()["events"]
        self.assertEqual((event["title"], event["detail"]), ("Time zone set to America/Detroit", ""))

    def test_preference_log_records_only_successful_saves(self):
        self.s.system.set_backlight = mock.Mock()
        self.s.run_operation({"action": "preference", "key": "brightness", "value": 50}, 1)
        self.s.run_operation({"action": "preference", "key": "brightness", "value": 42}, 2)

        snapshot = self.s.snapshot()
        self.assertEqual(snapshot["prefs"]["brightness"], 50)
        self.assertEqual(
            [(event["title"], event["detail"]) for event in snapshot["events"]],
            [("Brightness set to 50%", ""), ("Saving settings failed", "Invalid preference value")],
        )
        notice, = snapshot["notices"]
        self.assertEqual(notice["title"], "Saving settings failed")

    def test_timezone_presets_read_retained_firmware_mapping(self):
        import storage

        source = Path(self.tmp.name) / "timezone.sh"
        source.write_text("#!/bin/sh\nUTC-05:00;EST\nUTC+05:30;Asia/Kolkata\n")
        with mock.patch("storage.timezones", return_value=["EST", "Asia/Kolkata"]):
            choices = storage.timezone_presets(str(source))
        self.assertEqual([item["id"] for item in choices], ["EST", "Asia/Kolkata"])
        self.assertEqual(choices[0]["name"], "Eastern Standard Time (EST)")
        self.assertEqual(choices[1]["cities"], "Kolkata")
        self.assertEqual(choices[1]["label"], "UTC+05:30")

    def test_new_subscription_resets_remote_clock_and_rejects_old_http_response(self):
        self.s.merge_status(
            {"extruder": {"temperature": 240}, "toolhead": {"homed_axes": "xyz"}}, 9000
        )
        old_epoch = self.s.status_epoch
        self.s.stream_message(
            {
                "result": {
                    "eventtime": 5,
                    "status": {
                        "webhooks": {"state": "ready"},
                        "extruder": {"temperature": 25},
                        "toolhead": {"homed_axes": ""},
                        "print_stats": {"state": "standby"},
                    },
                }
            }
        )
        self.assertEqual(self.s.status["extruder"]["temperature"], 25)
        self.assertEqual(self.s.status["toolhead"]["homed_axes"], "")
        self.assertFalse(
            self.s.merge_status(
                {"extruder": {"temperature": 240}}, 9001, epoch=old_epoch
            )
        )
        self.assertEqual(self.s.status["extruder"]["temperature"], 25)

    def test_action_query_from_previous_connection_is_rejected(self):
        def settings_after_reconnect():
            self.s.stream_message(
                {
                    "result": {
                        "eventtime": 5,
                        "status": {
                            "webhooks": {"state": "ready"},
                            "print_stats": {"state": "standby"},
                            "toolhead": {"homed_axes": ""},
                        },
                    }
                }
            )
            return self.config

        self.mr.settings.side_effect = settings_after_reconnect
        with self.assertRaisesRegex(RuntimeError, "connection changed"):
            self.run_action("jog", axis="X", value=1)
        self.mr.run_gcode.assert_not_called()
        self.assertEqual(self.s.status["toolhead"]["homed_axes"], "")

    def test_http_fallback_recovers_after_remote_monotonic_clock_resets(self):
        self.s.merge_status(
            {"extruder": {"temperature": 240}, "toolhead": {"homed_axes": "xyz"}}, 9000
        )
        self.s.stream_connected = False
        self.s.merge_status(
            {"webhooks": {"state": "ready"}, "extruder": {"temperature": 25}},
            5,
            full=True,
            clock_baseline=9000,
        )
        self.assertEqual(self.s.status["extruder"]["temperature"], 25)
        self.assertNotIn("toolhead", self.s.status)

    def test_ready_notification_advances_printer_generation(self):
        self.assertEqual(self.s.snapshot()["printer_generation"], 0)
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.assertEqual(self.s.snapshot()["printer_generation"], 1)
        self.assertFalse(self.s.connected)

    def test_restart_invalidates_subscription_and_accepts_fresh_status(self):
        self.s.stream_connected = True
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        self.assertFalse(self.s.stream_connected)
        self.assertFalse(self.s.connected)
        self.s.stream_message(
            {
                "result": {
                    "eventtime": 12,
                    "status": {
                        "box": {"data_ready": True, "boxes": [
                            {"address": 1, "online": True, "temp_c": 24, "humidity_pct": 25}
                        ]}
                    },
                }
            }
        )
        self.assertTrue(self.s.connected)
        self.assertTrue(self.s.stream_connected)
        self.assertEqual(self.s.status["box"]["boxes"][0]["temp_c"], 24)

    def test_full_refresh_fills_dynamic_cfs_fields_without_rewinding_status(self):
        self.s.merge_status({"k2_cfs": {"online": None}}, 10, full=True)
        self.s.merge_status(
            {"k2_cfs": {"online": True, "temperature": 24, "humidity": 25}},
            12,
            full=True,
        )
        self.s.merge_status({"k2_cfs": {"online": None}}, 11, full=True)
        self.assertTrue(self.s.status["k2_cfs"]["online"])
        self.assertEqual(self.s.status["k2_cfs"]["humidity"], 25)
        with self.assertRaises(RuntimeError):
            self.s.stream_message({"error": {"message": "Klipper not ready"}})

    def test_startup_is_not_presented_as_a_printer_fault(self):
        self.s.status["webhooks"] = {
            "state": "startup",
            "state_message": "Printer is not ready",
        }
        self.assertEqual(self.s.snapshot()["error"], "")
        self.s.status["webhooks"]["state"] = "error"
        self.assertEqual(self.s.snapshot()["error"], "Printer is not ready")

    def test_distinct_klipper_faults_remain_in_history_without_queued_modals(self):
        self.s.merge_status({"webhooks": {"state": "shutdown", "state_message": "Heater fault"}})
        self.s.merge_status({"webhooks": {"state_message": "Probe fault"}})
        self.s.merge_status({"webhooks": {"state_message": "Probe fault"}})
        faults = [event for event in self.s.events if event["fault"]]
        self.assertEqual([event["detail"] for event in faults], ["Heater fault", "Probe fault"])
        self.assertEqual(self.s.notices, [])
        self.assertEqual(self.s.snapshot()["error"], "Probe fault")

    def test_opening_error_log_clears_only_printer_error_warnings(self):
        self.s.event("Printer error", "Heater fault", fault=True)
        self.s.event("Request failed", "USB export failed", modal=True)
        self.s.submit({"action": "ack_errors"})
        self.assertEqual([notice["title"] for notice in self.s.notices], ["Request failed"])
        self.assertEqual(len(self.s.events), 2)

    def test_operation_failures_route_only_printer_errors_to_error_log(self):
        with mock.patch.object(self.s, "execute", side_effect=RuntimeError("Example failure")):
            for token, action in enumerate(("wifi_join", "wifi_scan", "load", "usb_format"), 1):
                self.s.run_operation({"action": action}, token)
        events = {event["title"]: event for event in self.s.events}
        self.assertFalse(events["Wi-Fi connection failed"]["fault"])
        self.assertFalse(events["Scanning Wi-Fi failed"]["fault"])
        self.assertTrue(events["Loading filament failed"]["fault"])
        self.assertFalse(events["Formatting USB failed"]["fault"])
        self.assertEqual([notice["title"] for notice in self.s.notices],
                         [event["title"] for event in self.s.events])



    def test_starting_survives_previous_terminal_job_telemetry(self):
        for previous in ("cancelled", "error"):
            with self.subTest(previous=previous):
                self.s.status["print_stats"] = {
                    "state": previous,
                    "filename": "old.gcode",
                }
                self.s.platform["starting_file"] = "next.gcode"
                self.s.merge_status({"extruder": {"temperature": 25}})
                self.s.merge_status({"print_stats": {"state": previous}}, full=True)
                self.assertEqual(self.s.platform["starting_file"], "next.gcode")
                self.s.merge_status(
                    {"print_stats": {"state": "printing", "filename": "next.gcode"}}
                )
                self.assertNotIn("starting_file", self.s.platform)

    def test_start_reuses_selected_preview_until_klipper_reports_printing(self):
        self.s.metadata["part.gcode"] = {
            "filaments": [{"tool": 0}],
            "estimated_time": 1200,
            "layer_count": 250,
        }
        self.s.selected_file = "part.gcode"
        self.s.platform["file_thumbnail"] = "selected.png"

        def accepted(*args):
            self.assertEqual(self.s.platform["starting_file"], "part.gcode")
            self.assertEqual(self.s.platform["thumbnail"], "selected.png")

        self.state["box"] = {"data_ready": True, "boxes": [],
                             "slots": [{"index": 16, "external": True, "material": "PLA",
                                        "color": "ABCDEF"}],
                             "filament_detected": True}
        self.state["filament_switch_sensor filament_sensor"]["filament_detected"] = True
        self.mr.request.side_effect = accepted
        self.run_action("start", path="part.gcode", mapping={"0": "E"})
        self.assertEqual(self.s.platform["layer_count"], 250)
        self.s.merge_status(
            {"print_stats": {"filename": "part.gcode", "state": "printing"}}
        )
        self.assertNotIn("starting_file", self.s.platform)
        self.assertEqual(self.s.platform["thumbnail"], "selected.png")
        self.assertEqual(self.s.platform["estimated_time"], 1200)


    def prepare_external_start(self, path="folder/part.gcode"):
        self.s.metadata[path] = {"filaments": [{"tool": 0}]}
        self.state["box"] = {"data_ready": True, "boxes": [], "filament_prompt": {},
                             "slots": [{"index": 16, "external": True, "material": "PLA"}],
                             "filament_detected": False}
        self.state["filament_switch_sensor filament_sensor"]["filament_detected"] = False
        self.s.timeouts = MoonrakerTimeouts(quick_setting=.03)
        return {"action": "start", "path": path, "mapping": {"0": "E"}}

    def test_lost_start_response_recovers_exact_prestart_prompt(self):
        request = self.prepare_external_start()
        def accepted(*args):
            self.state["print_stats"].update(filename=request["path"], state="standby")
            self.state["virtual_sdcard"] = {"file_path": "/gcodes/" + request["path"], "is_active": False}
            self.state["box"]["filament_prompt"] = {
                "start": True, "kind": "insert", "title": "Insert filament", "detail": "Insert filament.", "ready": False,
            }
            raise TimeoutError("response lost")
        self.mr.request.side_effect = accepted
        self.s.run_operation(request, 1)
        self.assertTrue(self.s.result["success"])
        self.assertNotIn("starting_file", self.s.platform)
        self.assertEqual(self.s.gcode_prompts.current["filament"]["kind"], "insert")
        self.assertFalse(any(event["fault"] for event in self.s.events))
        self.mr.request.assert_called_once_with("/printer/print/start", {"filename": request["path"]})

    def test_lost_start_response_does_not_hide_rejection_or_mismatch(self):
        request = self.prepare_external_start()
        self.mr.request.side_effect = RuntimeError("Native start rejected")
        self.s.run_operation(request, 1)
        self.assertFalse(self.s.result["success"])
        self.assertEqual(self.s.result["error"], "Native start rejected")
        self.assertTrue(any(event["fault"] for event in self.s.events))
        self.assertNotIn("starting_file", self.s.platform)
        self.mr.request.assert_called_once()
        self.mr.request.reset_mock()
        def mismatched(*args):
            self.state["print_stats"].update(filename="other/part.gcode", state="printing")
            self.state["virtual_sdcard"] = {"file_path": "/gcodes/other/part.gcode", "is_active": True}
            raise TimeoutError("response lost")
        self.mr.request.side_effect = mismatched
        self.s.run_operation(request, 2)
        self.assertFalse(self.s.result["success"])
        self.assertIn("different file", self.s.result["error"])
        self.assertNotIn("starting_file", self.s.platform)
        self.mr.request.assert_called_once()

    def test_lost_start_without_confirmation_is_not_a_fault_or_retry(self):
        request = self.prepare_external_start()
        def stale(*args):
            self.state["print_stats"].update(filename=request["path"], state="standby")
            self.state["virtual_sdcard"] = {"file_path": None, "is_active": False}
            raise TimeoutError("response lost")
        self.mr.request.side_effect = stale
        self.s.run_operation(request, 1)
        self.assertFalse(self.s.result["success"])
        self.assertEqual(self.s.events[-1]["title"], "Print start not confirmed")
        self.assertFalse(self.s.events[-1]["fault"])
        self.assertNotIn("starting_file", self.s.platform)
        self.mr.request.assert_called_once()

    def test_lost_start_response_with_native_error_is_reported(self):
        request = self.prepare_external_start()
        def failed(*args):
            self.state["print_stats"].update(filename=request["path"], state="error", message="Startup homing failed")
            self.state["virtual_sdcard"] = {"file_path": None, "is_active": False}
            raise TimeoutError("response lost")
        self.mr.request.side_effect = failed
        self.s.run_operation(request, 1)
        self.assertFalse(self.s.result["success"])
        self.assertEqual(self.s.result["error"], "Startup homing failed")
        self.assertTrue(self.s.events[-1]["fault"])
        self.mr.request.assert_called_once()

    def test_lost_start_and_unavailable_status_stays_unconfirmed(self):
        request = self.prepare_external_start()
        def unavailable(*args):
            self.mr.status_snapshot.side_effect = RuntimeError("Status server unavailable")
            raise TimeoutError("response lost")
        self.mr.request.side_effect = unavailable
        self.s.run_operation(request, 1)
        self.assertEqual(self.s.events[-1]["title"], "Print start not confirmed")
        self.assertFalse(self.s.events[-1]["fault"])
        self.assertNotIn("starting_file", self.s.platform)
        self.mr.request.assert_called_once()

    def test_lost_start_and_malformed_status_stays_unconfirmed(self):
        request = self.prepare_external_start()
        for failure in (json.JSONDecodeError("Truncated reply", "", 0), {"status": None}):
            with self.subTest(failure=failure):
                self.mr.status_snapshot.side_effect = lambda **kwargs: {"status": self.mr.query(), "eventtime": time.monotonic()}
                self.mr.status_snapshot.return_value = None
                def malformed(*args):
                    if isinstance(failure, Exception):
                        self.mr.status_snapshot.side_effect = failure
                    else:
                        self.mr.status_snapshot.side_effect = None
                        self.mr.status_snapshot.return_value = failure
                    raise TimeoutError("response lost")
                self.mr.request.reset_mock()
                self.mr.request.side_effect = malformed
                self.s.run_operation(request, 1)
                self.assertEqual(self.s.events[-1]["title"], "Print start not confirmed")
                self.assertFalse(self.s.events[-1]["fault"])
                self.assertNotIn("starting_file", self.s.platform)
                self.mr.request.assert_called_once()

    def test_selected_unconfirmed_start_remains_cancellable(self):
        request = self.prepare_external_start()
        def selected(*args):
            self.state["print_stats"].update(filename=request["path"], state="standby")
            self.state["virtual_sdcard"] = {"file_path": "/gcodes/" + request["path"], "is_active": False}
            raise TimeoutError("response lost")
        self.mr.request.side_effect = selected
        self.s.run_operation(request, 1)
        self.assertEqual(self.s.platform["starting_file"], request["path"])
        self.assertEqual(self.s.events[-1]["title"], "Print start not confirmed")
        self.assertFalse(self.s.events[-1]["fault"])
        self.assertTrue(self.s.snapshot()["availability"]["cancel"]["enabled"])
        self.mr.request.assert_called_once()
        self.mr.request.reset_mock(side_effect=True)
        self.s.execute({"action": "cancel", "confirm": True})
        self.mr.request.assert_called_once_with("/printer/print/cancel", {})
        self.assertNotIn("starting_file", self.s.platform)

    def test_external_tools_use_manual_path_even_with_empty_sensor(self):
        self.s.metadata["part.gcode"] = {"filaments": [{"tool": 0}, {"tool": 1}]}
        self.state["box"] = {"filament_prompt": {}}
        self.state["filament_switch_sensor filament_sensor"]["filament_detected"] = False
        with mock.patch.object(self.s.integration, "start_print") as start:
            self.s.start_print({"path": "part.gcode", "mapping": {"0": "A", "1": "E"}},
                               self.state, self.config)
            self.assertEqual(start.call_args.args[2], {0: "A", 1: "E"})
            self.state["k2_cfs"]["fitted"] = False
            self.s.start_print({"path": "part.gcode"}, self.state, self.config)
            self.assertEqual(start.call_args.args[2], {0: "E", 1: "E"})

    def test_restore_filament_wait_before_start(self):
        prompt = dict(kind="insert", title="Insert filament", detail="Insert filament.",
                      ready=False, start=True)
        self.s.platform["starting_file"] = "part.gcode"
        self.s.merge_status({"box": {"filament_prompt": prompt}})
        self.assertNotIn("starting_file", self.s.platform)
        current = self.s.snapshot()["gcode_prompt"]
        self.assertEqual(current["buttons"][0]["script"], "M24")
        self.state["box"] = {"filament_prompt": prompt}
        sensor = self.state["filament_switch_sensor filament_sensor"]
        def press():
            with mock.patch("threading.Thread") as thread:
                self.s.submit({"action": "gcode_prompt_button", "id": current["id"], "index": 0})
            self.s.run_gcode_prompt_button(*thread.call_args.kwargs["args"])
        sensor["filament_detected"] = False
        press()
        self.mr.run_gcode.assert_not_called()
        self.assertIn("Filament not detected", current["error"])
        sensor["filament_detected"] = True
        press()
        self.mr.run_gcode.assert_called_once_with("M24")
        self.s.merge_status({"box": {"filament_prompt": dict(prompt, ready=True)}})
        self.assertTrue(self.s.snapshot()["gcode_prompt"]["filament"]["ready"])
        self.s.merge_status({"box": {"filament_prompt": {}}})
        self.assertIsNone(self.s.snapshot()["gcode_prompt"])

    def test_external_attendance_continue_uses_firmware_not_cached_ready(self):
        self.state["print_stats"]["state"] = "paused"
        for kind, title in (("change", "Change filament"), ("pull", "Pull out filament")):
            with self.subTest(kind=kind):
                self.mr.run_gcode.reset_mock()
                prompt = dict(kind=kind, title=title, detail="Attend to filament.",
                              ready=False, start=False)
                self.s.merge_status({"box": {"filament_prompt": prompt}})
                current = self.s.gcode_prompts.current
                request = {"action": "gcode_prompt_button", "id": current["id"], "index": 0}

                with mock.patch("threading.Thread") as thread:
                    self.s.submit(request)
                    # A second click while the request is in flight does not execute again.
                    self.s.submit(request)
                    thread.assert_called_once()
                self.assertTrue(current["busy"])
                self.mr.run_gcode.side_effect = ValueError("Firmware says filament not ready")
                self.s.run_gcode_prompt_button(*thread.call_args.kwargs["args"])
                self.mr.run_gcode.assert_called_once_with("RESUME")
                self.assertIs(self.s.gcode_prompts.current, current)
                self.assertFalse(current["busy"])
                self.assertIn("Firmware says filament not ready", current["error"])

                # The next explicit confirmation is allowed even before a cached sensor update.
                self.mr.run_gcode.reset_mock(side_effect=True)
                with mock.patch("threading.Thread") as thread:
                    self.s.submit(request)
                self.s.run_gcode_prompt_button(*thread.call_args.kwargs["args"])
                self.mr.run_gcode.assert_called_once_with("RESUME")

    def test_external_attendance_firmware_reprompt_keeps_new_owner(self):
        self.state["print_stats"]["state"] = "paused"
        prompt = dict(kind="change", title="Change filament", detail="Change filament.",
                      ready=False, start=False)
        self.s.merge_status({"box": {"filament_prompt": prompt}})
        current = self.s.gcode_prompts.current
        request = {"action": "gcode_prompt_button", "id": current["id"], "index": 0}

        def reprompt(script):
            self.assertEqual(script, "RESUME")
            self.s.merge_status({"box": {"filament_prompt": {}}})
            self.s.merge_status({"box": {"filament_prompt": dict(
                kind="insert", title="Insert filament", detail="Insert filament.",
                ready=False, start=False)}})
            raise ValueError("Filament removed during preparation")

        self.mr.run_gcode.side_effect = reprompt
        with mock.patch("threading.Thread") as thread:
            self.s.submit(request)
        self.s.run_gcode_prompt_button(*thread.call_args.kwargs["args"])
        self.mr.run_gcode.assert_called_once_with("RESUME")
        new = self.s.gcode_prompts.current
        self.assertNotEqual(new["id"], current["id"])
        self.assertEqual(new["filament"]["kind"], "insert")
        self.assertNotIn("error", new)
        self.assertFalse(new.get("busy", False))

    def test_external_attendance_continue_preserves_busy_and_owner_guards(self):
        prompt = dict(kind="pull", title="Pull out filament", detail="Pull filament.",
                      ready=False, start=False)
        self.s.merge_status({"box": {"filament_prompt": prompt}})
        current = self.s.gcode_prompts.current
        request = {"action": "gcode_prompt_button", "id": current["id"], "index": 0}
        self.s.operations[1] = {"action": "jog"}
        with mock.patch("threading.Thread") as thread:
            with self.assertRaises(action_policy.ActionBusy):
                self.s.submit(request)
            thread.assert_not_called()
        self.s.operations.clear()
        self.s.connected = False
        with self.assertRaisesRegex(ValueError, "Printer is unavailable"):
            self.s.submit(request)
        self.s.connected = True
        with self.assertRaisesRegex(ValueError, "no longer available"):
            self.s.submit(dict(request, id=current["id"] + 1))
        self.mr.run_gcode.assert_not_called()

    def test_legacy_multifilament_external_and_unloaded_mapping_refused(self):
        self.s.metadata["part.gcode"] = {"filaments": [{"tool": 0}, {"tool": 1}]}
        with self.assertRaises(ValueError):
            self.run_action("start", path="part.gcode", mapping={"0": "E", "1": "E"})
        self.state["hark_cfs_slots"]["slots"]["A"]["loaded"] = False
        with self.assertRaises(ValueError):
            self.run_action("start", path="part.gcode", mapping={"0": "A", "1": "B"})
        self.mr.run_gcode.assert_not_called()

    def test_stop_restart_exclude_require_confirmation(self):
        self.state["print_stats"]["state"] = "printing"
        for action in ("cancel", "restart", "firmware_restart"):
            with self.assertRaises(ValueError):
                self.run_action(action)
        self.state["exclude_object"] = {"objects": [{"name": "part"}, {"name": "other-part"}]}
        with self.assertRaises(ValueError):
            self.run_action("exclude", names=["other"], confirm=True)
        self.run_action("exclude", names=["part"], confirm=True)
        self.mr.run_gcode.assert_called_with('EXCLUDE_OBJECT NAME="part"')

    def test_last_object_cancel_requires_fresh_matching_confirmation(self):
        self.state["print_stats"].update(state="printing", filename="part.gcode")
        self.state["exclude_object"] = {"objects": [{"name": "part", "center": [175.523, 172.357]},
                                                    {"name": "other", "polygon": [[0, 0], [1, 0], [1, 1]]}],
                                       "excluded_objects": ["other"]}
        with self.assertRaisesRegex(ValueError, "Last object"):
            self.run_action("exclude", names=["part"], confirm=True)
        self.mr.run_gcode.assert_not_called()
        with self.assertRaises(ValueError):
            self.run_action("cancel", exclude_names=["part"], filename="new.gcode", confirm=True)
        self.state["exclude_object"]["excluded_objects"] = []
        with self.assertRaises(ValueError):
            self.run_action("cancel", exclude_names=["part"], filename="part.gcode", confirm=True)
        self.mr.request.assert_not_called()
        self.run_action("cancel", exclude_names=["part", "other"], filename="part.gcode", confirm=True)
        self.mr.request.assert_called_once_with("/printer/print/cancel", {})
        self.mr.run_gcode.assert_not_called()
        self.mr.request.reset_mock()
        self.state["exclude_object"]["excluded_objects"] = ["other"]
        for names in ([], ["unknown"], ["other"], ["part", "unknown"]):
            with self.assertRaises(ValueError):
                self.run_action("cancel", exclude_names=names, filename="part.gcode", confirm=True)
        with self.assertRaises(ValueError):
            self.run_action("cancel", exclude_names=["part"], filename="part.gcode")
        self.mr.request.assert_not_called()
        self.run_action("cancel", exclude_names=["part"], filename="part.gcode", confirm=True)
        self.mr.request.assert_called_once_with("/printer/print/cancel", {})
        self.mr.run_gcode.assert_not_called()

    def test_name_only_object_retains_ordinary_skip(self):
        self.state["print_stats"].update(state="printing", filename="part.gcode")
        for definition in ({"name": "part"}, {"name": "part", "center": [1]},
                           {"name": "part", "polygon": [[0, 0], [1, 1]]}):
            self.state["exclude_object"] = {"objects": [definition], "excluded_objects": []}
            self.run_action("exclude", names=["part"], confirm=True)
            with self.assertRaises(ValueError):
                self.run_action("cancel", exclude_names=["part"], filename="part.gcode", confirm=True)
        self.mr.request.assert_not_called()
        self.state["exclude_object"] = {"objects": [{"name": "CUBE_ID_0_COPY_0",
            "center": [175.523, 172.357], "polygon": [[158.023,154.857],[193.023,154.857],
                [193.023,189.857],[158.023,189.857],[158.023,154.857]]}], "excluded_objects": []}
        self.run_action("cancel", exclude_names=["CUBE_ID_0_COPY_0"], filename="part.gcode", confirm=True)
        self.mr.request.assert_called_once_with("/printer/print/cancel", {})

    def test_unknown_action_cannot_execute_arbitrary_gcode(self):
        with self.assertRaises(ValueError):
            self.run_action("gcode", script="G28")
        self.mr.run_gcode.assert_not_called()

    def test_ack_does_not_resume_and_old_notice_stays_acknowledged(self):
        e = self.s.event("Unloading failed", "test", fault=True)
        self.s.submit({"action": "ack", "id": e["id"]})
        self.assertEqual(self.s.notices, [])
        self.assertEqual(len(self.s.events), 1)
        self.s.merge_status({"gcode_macro _STAGE": {"text": "Unloading filament"}})
        self.assertEqual(self.s.notices, [])
        self.mr.run_gcode.assert_not_called()

    def test_failed_operation_retires_before_next_home(self):
        self.mr.run_gcode.side_effect = RuntimeError("unload failed")
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "unload"})
            token = self.s.operation["id"]
            self.s.run_operation({"action": "unload"}, token)
            self.assertIsNone(self.s.operation)
            self.assertEqual(self.s.result["action"], "unload")
            self.assertFalse(self.s.result["success"])
            self.s.submit({"action": "home"})
            self.assertEqual(self.s.operation["label"], "Homing")

    def test_shutdown_can_restart_but_cannot_move(self):
        self.state["webhooks"]["state"] = "shutdown"
        with self.assertRaises(RuntimeError):
            self.run_action("home")
        self.run_action("restart", confirm=True)
        self.mr.request.assert_called_with("/printer/restart", {})

    def test_save_config_saves_without_restart_or_reconnect_wait(self):
        with mock.patch.object(self.s, "request_klipper_restart") as restart:
            self.run_action("save_config", confirm=True)
        self.mr.run_gcode.assert_called_once_with("SAVE_CONFIG RESTART=0")
        restart.assert_not_called()
        self.assertIsNone(self.s.klipper_restart_deadline)

    def test_save_config_reports_write_failure_without_restart(self):
        self.mr.run_gcode.side_effect = RuntimeError("Unable to write config file")
        with self.assertRaisesRegex(RuntimeError, "Unable to write config file"):
            self.run_action("save_config", confirm=True)
        self.assertIsNone(self.s.klipper_restart_deadline)

    def test_lost_calibration_response_blocks_retry_as_unconfirmed(self):
        import first_run
        self.mr.run_gcode.side_effect = ConnectionResetError("response lost")
        with self.assertRaises(first_run.CalibrationCompletionUnknown):
            self.run_action("calibrate", kind="nozzle_pid", confirm=True)
        self.assertTrue(self.s.prefs["calibration_completion_unknown"])
        self.mr.run_gcode.side_effect = None
        with mock.patch.object(self.s, "execute", side_effect=first_run.CalibrationCompletionUnknown("unknown")):
            self.s.run_operation({"action": "calibrate", "kind": "nozzle_pid"}, 42)
        self.assertEqual(self.s.notices[-1]["title"], "Calibration completion unconfirmed")


    def test_missing_hardware_capabilities_do_not_invent_heaters(self):
        self.s.status = {"print_stats": {"state": "standby"}}
        self.s.settings = {}
        snap = self.s.snapshot()
        self.assertEqual(snap["model"], "Test model")
        self.assertEqual(snap["heaters"], [])


    def test_stream_updates_and_reconnect_baselines(self):
        import json
        import socket
        import threading

        def connection():
            server, client = socket.socketpair()
            client.settimeout(3)
            thread = threading.Thread(target=self.s.client, args=(server,), daemon=True)
            thread.start()
            reader = client.makefile("rb")
            try:
                baseline = json.loads(reader.readline())
                self.assertNotIn("settings", baseline)
                self.assertIn("resources", baseline)
                self.assertNotIn("_screen_patch", baseline)
                with self.s.lock:
                    self.s.changed()
                    self.s.status["extruder"] = {
                        "temperature": self.s.status.get("extruder", {}).get("temperature", 20) + 1
                    }
                update = json.loads(reader.readline())
                self.assertTrue(update["_screen_patch"])
                self.assertNotIn("settings", update["set"])
                self.assertIn("extruder", update["status_set"])
            finally:
                reader.close()
                client.close()
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())

        connection()
        connection()
        connection()


    def test_status_objects_remain_immutable_across_deltas_and_presented_targets(self):
        self.s.status["extruder"] = {"temperature": 29, "target": 0}
        before = self.s.snapshot()
        original = before["status"]["extruder"]
        self.s.merge_status({"extruder": {"temperature": 30}}, 20)
        after = self.s.snapshot()
        self.assertEqual(original, {"temperature": 29, "target": 0})
        self.assertEqual(after["status"]["extruder"]["temperature"], 30)
        self.assertIs(before["status"]["hark_cfs_slots"], after["status"]["hark_cfs_slots"])
        self.s.requested_values[("temperature", "extruder")] = (180, time.monotonic() + 8)
        presented = self.s.snapshot()
        self.assertEqual(presented["status"]["extruder"]["target"], 180)
        self.assertEqual(self.s.status["extruder"]["target"], 0)
        self.assertEqual(after["status"]["extruder"]["target"], 0)






    def test_subscription_renewal_keeps_epoch_and_configuration(self):
        self.s.merge_status(self.state, 100, full=True)
        epoch = self.s.status_epoch
        self.s.settings_refresh_needed = False
        self.s.stream_message({"id": 2, "result": {"eventtime": 101, "status": self.state}})
        self.assertEqual(self.s.status_epoch, epoch)
        self.assertFalse(self.s.settings_refresh_needed)

    def test_healthy_stream_does_not_poll_full_status_repeatedly(self):
        self.s.stream_connected = True
        self.s.visible_page = "home"
        self.s.refresh_platform = mock.Mock()
        self.s.update_screen_idle = mock.Mock()
        self.s.preload_files = mock.Mock()
        with mock.patch("service.time.sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                self.s.poll()
        self.mr.status_snapshot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
