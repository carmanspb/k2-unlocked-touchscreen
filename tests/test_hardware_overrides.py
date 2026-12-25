"""Native configuration and touchscreen hardware switch contracts."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_service import Service, settings, status
from service import cartographer_scan_travel
import action_policy
import hardware_overrides
import test_native_ui


class HardwareOverridesTests(unittest.TestCase):
    def test_hotend_tune_uses_profile_z_limit(self):
        mr = mock.Mock()
        mr.request.return_value = {"status": {"configfile": {"save_config_pending": False}}}
        mr.query.return_value = {
            "extruder": {"temperature": 50},
            "toolhead": {"homed_axes": "xyz", "position": [0, 0, 100]},
            "filament_switch_sensor filament_sensor": {"filament_detected": False}}
        for speed, feed in ((30, 1800), (10, 600), (8.5, 510)):
            mr.run_gcode.reset_mock()
            cfg = dict(settings(), printer={"max_z_velocity": speed})
            hardware_overrides.prepare_hotend_tune(mr, cfg)
            self.assertEqual(mr.run_gcode.call_args_list, [
                mock.call("G28 X Y Z"), mock.call("G90"), mock.call(f"G1 Z100 F{feed}")])
        mr.run_gcode.reset_mock()
        with self.assertRaisesRegex(ValueError, "velocity"):
            hardware_overrides.prepare_hotend_tune(mr, dict(settings(), printer={}))
        mr.run_gcode.assert_not_called()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.printer = self.root / "printer.cfg"
        self.printer.write_text("# K2 Plus F008 / CR0CN240319C13.\n")
        self.override = self.root / "printer-overrides.cfg"
        self.original = (
            b"# [include dxc2.cfg]\r\n"
            b"# [include micro-swiss-flowtech.cfg]\r\n"
            b"[include cartographer.cfg]\r\n"
            b"\r\n[mcu cartographer]\r\nserial: /dev/test\r\n"
            b"\r\n[cartographer]\r\nx_offset: 1\r\n"
            b"\r\n[extruder]\r\nrotation_distance: 7\r\n"
        )
        self.override.write_bytes(self.original)
        for name in ("dxc2", "cartographer", "micro-swiss-flowtech"):
            (self.root / (name + ".cfg")).touch()
        self.mr = mock.Mock()
        self.mr.request.return_value = {"config_file": str(self.printer)}

    def test_native_service_dispatches_hardware_through_k2_system(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.status, service.settings, service.connected = status(), settings(), True
        service.fresh = mock.Mock(return_value=(status(), settings()))
        enabled = {"dxc2": False, "micro-swiss-flowtech": False}
        service.system.hardware = mock.Mock(side_effect=lambda name: {"enabled": enabled[name]})
        service.system.set_hardware = mock.Mock(side_effect=lambda name, value: enabled.__setitem__(name, value))
        for action, hardware_id in (("dxc2", "dxc2"), ("micro_swiss", "micro-swiss-flowtech")):
            with mock.patch.object(hardware_overrides, "check_hotend_tune"), \
                 mock.patch.object(hardware_overrides, "tune_hotend") as tune:
                service.execute({"action": action, "enabled": True, "confirm": True})
                service.system.set_hardware.assert_any_call(hardware_id, True)
                self.assertTrue(service.snapshot()[action]["enabled"])
                if action == "micro_swiss":
                    tune.assert_called_once_with(self.mr, settings(), save_config=service.gcode)

    def test_failed_pid_tune_clears_waiting_state(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.status, service.settings, service.connected = status(), settings(), True
        service.fresh = mock.Mock(return_value=(status(), settings()))
        applied = {"enabled": False}
        service.system.hardware = mock.Mock(side_effect=lambda _: dict(applied))
        service.system.set_hardware = mock.Mock(
            side_effect=lambda _, enabled: applied.update(enabled=enabled)
        )
        with (mock.patch.object(hardware_overrides, "check_hotend_tune"),
              mock.patch.object(hardware_overrides, "tune_hotend",
                                side_effect=RuntimeError("PID failed")),
              self.assertRaisesRegex(RuntimeError, "PID tuning could not be completed")):
            service.set_hardware("micro_swiss", {"enabled": True, "confirm": True})
        self.assertFalse(service.micro_swiss_state["tuning"])
        self.assertFalse(service.micro_swiss_state["busy"])
        self.assertTrue(service.micro_swiss_state["enabled"])

    def test_hardware_request_retries_discovery_after_startup_failure(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.status, service.settings, service.connected = status(), settings(), True
        service.system.hardware = mock.Mock(return_value={"enabled": False})
        service.run_operation = mock.Mock()
        service.submit({"action": "dxc2", "enabled": True, "confirm": True})
        self.assertTrue(service.dxc2_state["available"])
        service.system.hardware.assert_called_with("dxc2")

    def test_cartographer_disable_saves_pending_calibration_before_patch(self):
        service = Service(self.root / "screen.cfg", self.mr)
        pending = dict(status(), configfile={"save_config_pending": True})
        saved = dict(status(), configfile={"save_config_pending": False})
        service.fresh = mock.Mock(side_effect=[(pending, settings())] * 2 + [(saved, settings())])
        service.system = mock.Mock()
        service.system.hardware.return_value = {"enabled": False}
        service.system.patch_hardware.return_value = {"transaction": "draft"}
        service.wait_hardware_ready = mock.Mock(return_value=saved)
        service.connected = True
        service.status = pending

        def observe_disconnect(_transaction):
            self.assertTrue(service.snapshot()["klipper_restarting"])
            with self.assertRaises(EOFError):
                service.stream_message({"method": "notify_klippy_disconnected"})
            snapshot = service.snapshot()
            self.assertTrue(snapshot["klipper_restarting"])
            self.assertEqual(snapshot["messages"]["active"], [])

        service.system.restart_klipper_service.side_effect = observe_disconnect
        calls = mock.Mock()
        calls.attach_mock(self.mr.run_gcode, "save")
        calls.attach_mock(service.system.patch_hardware, "patch")
        calls.attach_mock(service.system.restart_klipper_service, "restart")
        service.apply_hardware({"confirm": True, "changes": {"cartographer": False},
                                "cartographer_offsets": {}})
        self.assertEqual(calls.mock_calls, [
            mock.call.save("SAVE_CONFIG RESTART=0"),
            mock.call.patch("cartographer", "enabled", False, ""),
            mock.call.restart("draft"),
        ])
        service.merge_display_status(saved)
        self.assertFalse(service.snapshot()["klipper_restarting"])

    def test_unverified_save_stops_before_hardware_changes(self):
        pending = dict(status(), configfile={"save_config_pending": True})
        for result in (pending, status(), RuntimeError("save failed")):
            with self.subTest(result=result):
                service = Service(self.root / "screen.cfg", self.mr)
                service.fresh = mock.Mock(side_effect=[(pending, settings())] * 2 + [(result, settings())])
                service.system = mock.Mock()
                service.system.hardware.return_value = {"enabled": True}
                service.wait_hardware_ready = mock.Mock(return_value=status())
                service.gcode = mock.Mock(side_effect=result if isinstance(result, Exception) else None)
                with self.assertRaises(RuntimeError):
                    service.apply_hardware({"confirm": True, "changes": {"cartographer": False},
                                            "cartographer_offsets": {}})
                service.system.patch_hardware.assert_not_called()
                service.system.restart_klipper_service.assert_not_called()
                self.assertEqual(service.hardware_stage, "")

    def test_motion_starting_during_preflight_prevents_calibration_save(self):
        service = Service(self.root / "screen.cfg", self.mr)
        pending = dict(status(), configfile={"save_config_pending": True})
        moving = dict(pending, idle_timeout={"state": "Printing"})
        service.fresh = mock.Mock(side_effect=[(pending, settings()), (moving, settings())])
        service.system = mock.Mock()
        service.system.hardware.return_value = {"enabled": True}
        with self.assertRaisesRegex(action_policy.ActionBusy, "movement"):
            service.apply_hardware({"confirm": True, "changes": {"cartographer": False},
                                    "cartographer_offsets": {}})
        self.mr.run_gcode.assert_not_called()
        service.system.patch_hardware.assert_not_called()
        service.system.restart_klipper_service.assert_not_called()

    def test_batch_patches_each_setting_then_restarts_once(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[brand]\nmodel: K2 Plus\n[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.fresh = mock.Mock(return_value=(status(), settings()))
        current = {"dxc2": {"enabled": False},
                   "cartographer": {"enabled": False, "x_offset": 0.0,
                                    "y_offset": -21.0, "mesh_min": [15.0, 29.0],
                                    "mesh_max": [335.0, 334.0],
                                    "mesh_direction": "x", "mesh_max_corner_radius": 5.0},
                   "micro-swiss-flowtech": {"enabled": False}}
        service.system.hardware = mock.Mock(side_effect=lambda name: current[name])
        service.system.patch_hardware = mock.Mock(
            side_effect=lambda name, key, value, transaction: (
                current[name].__setitem__(key, value) or {"transaction": "draft-token"})
        )
        service.system.restart_klipper_service = mock.Mock()
        service.wait_hardware_ready = mock.Mock(return_value=status())
        service.apply_hardware({"confirm": True, "changes": {"dxc2": True},
                                "cartographer_offsets": {"x_offset": -5.0}})
        self.assertEqual(service.system.patch_hardware.call_args_list, [
            mock.call("dxc2", "enabled", True, ""),
            mock.call("cartographer", "x_offset", -5.0, "draft-token"),
            mock.call("cartographer", "mesh_min", [15.0, 29.0], "draft-token"),
            mock.call("cartographer", "mesh_max", [335.0, 334.0], "draft-token"),
        ])
        self.mr.run_gcode.assert_not_called()
        service.system.restart_klipper_service.assert_called_once_with("draft-token")

    def test_hardware_wait_separates_klipper_and_motor_readiness(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        self.mr.query.return_value = {
            "webhooks": {"state": "ready"},
            "motor_control": {"motor_ready": False},
        }
        result = service.wait_hardware_ready()
        self.assertIs(result["motor_control"]["motor_ready"], False)
        self.mr.query.assert_called_once_with()
        self.mr.query.reset_mock()
        self.mr.query.side_effect = [
            {"webhooks": {"state": "ready"}, "motor_control": {"motor_ready": False}},
            {"webhooks": {"state": "ready"}, "motor_control": {"motor_ready": True}},
        ]
        with mock.patch("service.time.sleep"):
            service.wait_hardware_ready(motors=True)
        self.assertEqual(self.mr.query.call_count, 2)

    def test_offset_rejects_unsafe_travel_before_staging(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[brand]\nmodel: K2 Plus\n[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.fresh = mock.Mock(return_value=(status(), settings()))
        service.system.hardware = mock.Mock(return_value={
            "enabled": False, "x_offset": 0.0, "y_offset": -21.0,
            "mesh_min": [15.0, 29.0], "mesh_max": [335.0, 334.0],
            "mesh_direction": "x", "mesh_max_corner_radius": 5.0,
        })
        service.system.patch_hardware = mock.Mock()
        with self.assertRaisesRegex(ValueError, "exceeds safe travel"):
            service.apply_hardware({"confirm": True, "changes": {},
                                    "cartographer_offsets": {"x_offset": 400.0}})
        service.system.patch_hardware.assert_not_called()

    def test_offset_round_trip_preserves_reliable_coil_area(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[brand]\nmodel: K2 Plus\n[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.fresh = mock.Mock(return_value=(status(), settings()))
        scanner = {"enabled": False, "x_offset": 0.0, "y_offset": -21.0,
                   "mesh_min": [15.0, 29.0], "mesh_max": [335.0, 334.0],
                   "mesh_direction": "x", "mesh_max_corner_radius": 5.0}
        service.system.hardware = mock.Mock(side_effect=lambda _: dict(scanner))
        service.system.patch_hardware = mock.Mock(side_effect=lambda name, key, value, token: (
            scanner.__setitem__(key, value) or {"transaction": "draft-token"}))
        service.system.restart_klipper_service = mock.Mock()
        service.wait_hardware_ready = mock.Mock(return_value=status())
        for offset in (-5.0, 0.0):
            service.apply_hardware({"confirm": True, "changes": {},
                                    "cartographer_offsets": {"x_offset": offset}})
            self.assertEqual(scanner["mesh_min"][0], 15.0)
            self.assertEqual(scanner["mesh_max"][0], 335.0)
        self.assertEqual(scanner["mesh_min"], [15.0, 29.0])
        self.assertEqual(scanner["mesh_max"], [335.0, 334.0])
        self.assertEqual([call.args[1] for call in service.system.patch_hardware.call_args_list],
                         ["x_offset", "mesh_min", "mesh_max"] * 2)

    def test_y_offset_keeps_coil_on_reliable_bed_area(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[brand]\nmodel: K2 Plus\n[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        limits = settings()
        limits["stepper_y"]["position_max"] = 400
        service.fresh = mock.Mock(return_value=(status(), limits))
        scanner = {"enabled": False, "x_offset": 0.0, "y_offset": -21.0,
                   "mesh_min": [15.0, 29.0], "mesh_max": [335.0, 334.0],
                   "mesh_direction": "x", "mesh_max_corner_radius": 5.0}
        service.system.hardware = mock.Mock(side_effect=lambda _: scanner)
        service.system.patch_hardware = mock.Mock(side_effect=lambda name, key, value, token: (
            scanner.__setitem__(key, value) or {"transaction": "draft-token"}))
        service.system.restart_klipper_service = mock.Mock()
        service.wait_hardware_ready = mock.Mock(return_value=status())
        service.apply_hardware({"confirm": True, "changes": {},
                                "cartographer_offsets": {"y_offset": -30.0}})
        self.assertEqual(scanner["mesh_min"], [15.0, 29.0])
        self.assertEqual(scanner["mesh_max"], [335.0, 325.0])
        self.assertEqual(scanner["mesh_min"][1] - scanner["y_offset"], 59.0)
        self.assertEqual(scanner["mesh_max"][1] - scanner["y_offset"], 355.0)

    def test_offset_clips_mesh_to_travel_and_turn_clearance(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[brand]\nmodel: K2 Plus\n[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.fresh = mock.Mock(return_value=(status(), settings()))
        scanner = {"enabled": False, "x_offset": 0.0, "y_offset": -21.0,
                   "mesh_min": [15.0, 29.0], "mesh_max": [335.0, 334.0],
                   "mesh_direction": "x", "mesh_max_corner_radius": 5.0}
        service.system.hardware = mock.Mock(side_effect=lambda _: scanner)
        service.system.patch_hardware = mock.Mock(side_effect=lambda name, key, value, token: (
            scanner.__setitem__(key, value) or {"transaction": "draft-token"}))
        service.system.restart_klipper_service = mock.Mock()
        service.wait_hardware_ready = mock.Mock(return_value=status())
        service.apply_hardware({"confirm": True, "changes": {},
                                "cartographer_offsets": {"x_offset": 20.0}})
        self.assertEqual(scanner["mesh_min"], [16.0, 29.0])
        self.assertEqual(scanner["mesh_max"], [335.0, 334.0])

    def test_k2_plus_mount_positions_keep_coil_over_reliable_mesh(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[brand]\nmodel: Creality K2 Plus\n[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        limits = settings()
        limits["stepper_x"].update(position_min=-4, position_max=352.5)
        limits["stepper_y"].update(position_min=-6.2, position_max=400)
        service.fresh = mock.Mock(return_value=(status(), limits))
        scanner = {"enabled": False, "x_offset": 0.0, "y_offset": -21.0,
                   "mesh_min": [15.0, 29.0], "mesh_max": [335.0, 334.0],
                   "mesh_direction": "x", "mesh_max_corner_radius": 5.0}
        service.system.hardware = mock.Mock(side_effect=lambda _: scanner)
        service.system.patch_hardware = mock.Mock(side_effect=lambda name, key, value, token: (
            scanner.__setitem__(key, value) or {"transaction": "draft-token"}))
        service.system.restart_klipper_service = mock.Mock()
        service.wait_hardware_ready = mock.Mock(return_value=status())
        for key, value, expected in (("y_offset", -21, ([15, 29], [335, 334])),
                                     ("y_offset", 21, ([15, 29], [335, 334])),
                                     ("x_offset", 16, ([17, 29], [335, 334])),
                                     ("x_offset", -16, ([15, 29], [331.4, 334]))):
            scanner.update(x_offset=0.0, y_offset=-21.0,
                           mesh_min=[15.0, 29.0], mesh_max=[335.0, 334.0])
            service.apply_hardware({"confirm": True, "changes": {},
                                    "cartographer_offsets": {key: value}})
            self.assertEqual(scanner["mesh_min"], expected[0])
            self.assertEqual(scanner["mesh_max"], expected[1])
            self.assertGreaterEqual(scanner["mesh_min"][1], 29)
            self.assertLessEqual(scanner["mesh_max"][1], 334)
            self.assertGreaterEqual(scanner["mesh_min"][0], 15)
            self.assertLessEqual(scanner["mesh_max"][0], 335)
        scanner.update(x_offset=0.0, y_offset=-21.0,
                       mesh_min=[15.0, 29.0], mesh_max=[335.0, 334.0])
        service.apply_hardware({"confirm": True, "changes": {},
                                "cartographer_offsets": {"y_offset": -30}})
        self.assertEqual(scanner["mesh_max"][1], 325.0)

    def test_scan_limits_select_pro_from_configured_travel(self):
        limits = settings()
        limits["stepper_y"]["position_max"] = 302
        self.assertEqual(cartographer_scan_travel(limits, ""),
                         ((-10.0, 309.0), (-10.0, 332.0)))
        limits["stepper_y"]["position_max"] = 400
        self.assertEqual(cartographer_scan_travel(limits, ""),
                         ((-10.0, 352.4), (-4.8, 355.0)))
        limits["stepper_y"]["position_max"] = 360
        with self.assertRaisesRegex(ValueError, "No unambiguous Cartographer"):
            cartographer_scan_travel(limits, "")

    def test_k2_pro_default_offsets_keep_current_mesh(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[brand]\nmodel: K2 Pro\n[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        limits = settings()
        limits["stepper_x"].update(position_min=-4, position_max=302)
        limits["stepper_y"].update(position_min=-6.5, position_max=302)
        service.fresh = mock.Mock(return_value=(status(), limits))
        scanner = {"enabled": False, "x_offset": 0.0, "y_offset": -21.0,
                   "mesh_min": [15.0, 29.0], "mesh_max": [285.0, 274.0],
                   "mesh_direction": "x", "mesh_max_corner_radius": 5.0}
        service.system.hardware = mock.Mock(side_effect=lambda _: scanner)
        service.system.patch_hardware = mock.Mock(side_effect=lambda name, key, value, token: (
            scanner.__setitem__(key, value) or {"transaction": "draft-token"}))
        service.system.restart_klipper_service = mock.Mock()
        service.wait_hardware_ready = mock.Mock(return_value=status())
        service.apply_hardware({"confirm": True, "changes": {},
                                "cartographer_offsets": {"x_offset": 0, "y_offset": -21}})
        self.assertEqual(scanner["mesh_min"], [15.0, 29.0])
        self.assertEqual(scanner["mesh_max"], [285.0, 274.0])

    def test_flowtech_batch_requires_unloaded_sensor_before_patching(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        loaded = status()
        loaded["filament_switch_sensor filament_sensor"] = {"filament_detected": True}
        service.fresh = mock.Mock(return_value=(loaded, settings()))
        service.system.patch_hardware = mock.Mock()
        with self.assertRaisesRegex(ValueError, "Unload filament"):
            service.apply_hardware({"confirm": True, "changes": {"micro_swiss": True},
                                    "cartographer_offsets": {}})
        service.system.patch_hardware.assert_not_called()

    def test_wizard_defers_nozzle_pid_but_hardware_settings_runs_it(self):
        for wizard in (True, False):
            with self.subTest(wizard=wizard):
                profile = self.root / "screen.cfg"
                profile.write_text("[integration]\nprofile: unlocked\n")
                service = Service(profile, self.mr)
                service.first_run_required = True
                ready = status()
                ready["filament_switch_sensor filament_sensor"] = {"filament_detected": False}
                service.fresh = mock.Mock(return_value=(ready, settings()))
                current = {"enabled": False}
                service.system.hardware = mock.Mock(return_value=current)
                service.system.patch_hardware = mock.Mock(
                    side_effect=lambda name, key, value, token: (
                        current.__setitem__(key, value) or {"transaction": "draft-token"}))
                service.system.restart_klipper_service = mock.Mock()
                service.wait_hardware_ready = mock.Mock(return_value=ready)
                with mock.patch.object(hardware_overrides, "check_hotend_tune"), \
                     mock.patch.object(hardware_overrides, "prepare_hotend_tune") as prepare, \
                     mock.patch.object(hardware_overrides, "tune_hotend") as tune:
                    service.apply_hardware({"confirm": True,
                                            "changes": {"micro_swiss": True},
                                            "cartographer_offsets": {},
                                            "wizard_calibration": wizard})
                self.assertEqual(prepare.call_count, 0 if wizard else 1)
                self.assertEqual(tune.call_count, 0 if wizard else 1)
                service.system.restart_klipper_service.assert_called_once_with("draft-token")

    def test_hardware_apply_failure_uses_workflow_popup_without_generic_notice(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.execute = mock.Mock(side_effect=RuntimeError("Klipper did not become ready"))
        service.run_operation({"action": "hardware_apply"}, 1)
        self.assertFalse(service.result["success"])
        self.assertEqual(service.notices, [])
        self.assertEqual(service.events[-1]["detail"], "Klipper did not become ready")

    def test_batch_discards_draft_when_later_patch_fails(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.fresh = mock.Mock(return_value=(status(), settings()))
        service.system.hardware = mock.Mock(side_effect=lambda name: {"enabled": False})
        service.system.patch_hardware = mock.Mock(side_effect=[{"transaction": "draft-token"}, RuntimeError("patch failed")])
        service.system.discard_hardware = mock.Mock()
        service.system.restart_klipper_service = mock.Mock()
        with mock.patch("service.cartographer_toggle.device_connected", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "patch failed"):
                service.apply_hardware({"confirm": True,
                                        "changes": {"cartographer": True, "dxc2": True},
                                        "cartographer_offsets": {}})
        self.assertEqual(service.system.patch_hardware.call_args_list, [
            mock.call("cartographer", "enabled", True, ""),
            mock.call("dxc2", "enabled", True, "draft-token"),
        ])
        service.system.discard_hardware.assert_called_once_with("draft-token")
        service.system.restart_klipper_service.assert_not_called()

    def test_cartographer_batch_requires_connected_device_before_patching(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.system.patch_hardware = mock.Mock()
        with mock.patch("service.cartographer_toggle.device_connected", return_value=False):
            with self.assertRaisesRegex(ValueError, "Cartographer 3D is connected properly"):
                service.apply_hardware({"confirm": True,
                                        "changes": {"cartographer": True},
                                        "cartographer_offsets": {}})
        service.system.patch_hardware.assert_not_called()

    def test_emergency_stop_action_is_not_exposed(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        request = {"action": "stop_hotend_tuning"}
        with self.assertRaisesRegex(ValueError, "Unknown touchscreen action"):
            service.submit(request)
        self.mr.request.assert_not_called()

    def test_hotend_tunes_and_saves_only_its_pid_settings(self):
        expected = {"control": "pid", "pid_kp": "12", "pid_ki": "1", "pid_kd": "40"}
        clear = {"save_config_pending": False, "save_config_pending_items": {}}
        pending = {"save_config_pending": True, "save_config_pending_items": {"extruder": expected}}
        unloaded = status()
        unloaded["filament_switch_sensor filament_sensor"] = {"filament_detected": False}
        self.mr.query.return_value = unloaded
        self.mr.settings.return_value = {"extruder": expected}
        with mock.patch.object(hardware_overrides, "pending_config", side_effect=[clear, pending, clear]):
            hardware_overrides.tune_hotend(self.mr, settings())
        self.assertEqual(self.mr.run_gcode.call_args_list, [
            mock.call("PID_CALIBRATE HEATER=extruder TARGET=200"), mock.call("SAVE_CONFIG")
        ])

    def test_pid_timeout_does_not_send_emergency_stop(self):
        self.mr.run_gcode.side_effect = TimeoutError("test timeout")
        self.mr.query.return_value = {"filament_switch_sensor filament_sensor": {"filament_detected": False}}
        with (
            mock.patch.object(hardware_overrides, "check_hotend_tune"),
            self.assertRaisesRegex(RuntimeError, "did not confirm completion"),
        ):
            hardware_overrides.tune_hotend(self.mr, settings())
        self.mr.request.assert_not_called()
        self.mr.run_gcode.assert_called_once_with("PID_CALIBRATE HEATER=extruder TARGET=200")

    def test_hotend_timeout_reserves_printer_until_shutdown(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        service.status, service.settings, service.connected = status(), settings(), True
        service.fresh = mock.Mock(return_value=(status(), settings()))
        applied = {"enabled": False}
        service.system.hardware = mock.Mock(side_effect=lambda _: dict(applied))
        service.system.set_hardware = mock.Mock(
            side_effect=lambda _, enabled: applied.update(enabled=enabled)
        )
        with (mock.patch.object(hardware_overrides, "check_hotend_tune"),
              mock.patch.object(hardware_overrides, "tune_hotend",
                                side_effect=hardware_overrides.TuningCompletionUnknown("unconfirmed")),
              self.assertRaisesRegex(RuntimeError, "unconfirmed")):
            service.set_hardware("micro_swiss", {"enabled": True, "confirm": True})
        self.assertIn(-1, service.operations)
        self.assertEqual(action_policy.reason({"action": "hardware_apply"},
                                              service.status, True, service.operations.values()),
                         "Calibration completion is unconfirmed. Restart Klipper before another action")
        service.merge_status({"webhooks": {"state": "shutdown"}})
        self.assertNotIn(-1, service.operations)

    def test_pending_or_unsafe_temperature_blocks_heating(self):
        with mock.patch.object(hardware_overrides, "pending_config",
                               return_value={"save_config_pending": True}):
            with self.assertRaisesRegex(ValueError, "Save pending"):
                hardware_overrides.tune_hotend(self.mr, settings())
        with self.assertRaisesRegex(ValueError, "temperature limits"):
            hardware_overrides.tune_hotend(self.mr, {"extruder": {"min_temp": 0, "max_temp": 200}})
        self.mr.run_gcode.assert_not_called()


@unittest.skipUnless(test_native_ui.BINARY.exists(), "Build the native application before UI tests")
class HardwareSwitchUITests(unittest.TestCase):
    def test_batch_progress_redraws_for_hotend_tuning(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = copy.deepcopy(ui.data)
        data["micro_swiss"] = {"available": True, "enabled": False, "tuning": False}
        tuning = copy.deepcopy(data)
        tuning["hardware_stage"] = "Calibrating hotend temperature…"
        tuning["micro_swiss"]["tuning"] = True
        request = json.dumps({"action": "hardware_apply", "confirm": True,
                              "changes": {"micro_swiss": True},
                              "cartographer_offsets": {}})
        items, commands = ui.render("hardware", [
            request, {"snapshot": tuning},
        ], data)
        self.assertFalse(any(item["action"] == "stop_hotend_tuning" for item in items))
        self.assertTrue(any(command["action"] == "hardware_apply" for command in commands))

    def test_late_batch_error_after_restart_timeout_is_shown(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = copy.deepcopy(ui.data)
        data["dxc2"] = {"available": True, "enabled": False}
        waiting = copy.deepcopy(data)
        waiting["hardware_stage"] = "Waiting for Klipper and motors…"
        failed = copy.deepcopy(waiting)
        failed["results"] = [{"id": 1, "action": "hardware_apply", "success": False,
                              "error": "Configuration rejected"}]
        request = json.dumps({"action": "hardware_apply", "confirm": True,
                              "changes": {"dxc2": True}, "cartographer_offsets": {}})
        items, _ = ui.render("hardware", [
            request, {"snapshot": waiting}, {"advance_ms": 61000}, {"snapshot": failed},
            {"advance_ms": 16},
        ], data)
        self.assertTrue(any(item["action"] == "close" for item in items))
        self.assertFalse(any(item["action"] == "cartographer_dismiss" for item in items))

    def test_late_batch_success_after_restart_timeout_returns_to_hardware(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = copy.deepcopy(ui.data)
        waiting = copy.deepcopy(data)
        waiting["hardware_stage"] = "Waiting for Klipper and motors…"
        completed = copy.deepcopy(waiting)
        completed["results"] = [{"id": 1, "action": "hardware_apply", "success": True}]
        request = json.dumps({"action": "hardware_apply", "confirm": True,
                              "changes": {"dxc2": True}, "cartographer_offsets": {}})
        items, _ = ui.render("hardware", [
            request, {"snapshot": waiting}, {"advance_ms": 61000}, {"snapshot": completed},
        ], data)
        self.assertTrue(any(item["action"] == "route:cartographer" for item in items))
        self.assertFalse(any(item["action"] == "cartographer_dismiss" for item in items))

    def test_apply_progress_keeps_hardware_controls_blocked_during_disconnect(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = ui.data
        data["hardware_preview"] = True
        data["hardware_progress"] = True
        lost = copy.deepcopy(data)
        lost["connected"] = False
        lost["status"]["webhooks"]["state"] = "startup"
        for state in (data, lost):
            items, commands = ui.render("hardware", data=state)
            self.assertFalse(any(item["action"] in {"route:home", "hardware_preview:apply"}
                                 for item in items))
            self.assertEqual(commands, [])

    def test_preview_stages_and_cancels_without_printer_commands(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        recipe = json.loads((Path(__file__).resolve().parents[1] /
                             "developer-tools/fixtures/cases/cartographer-settings.json").read_text())
        data = ui.data
        for name in ("cartographer", "dxc2", "micro_swiss"):
            data[name] = recipe[name]
        data["hardware_draft"] = recipe["hardware_draft"]
        data["hardware_preview"] = True
        items, commands = ui.render("hardware", data=data)
        actions = {item["action"] for item in items}
        self.assertTrue({"hardware_preview:apply", "hardware_preview:cancel"} <= actions)
        self.assertEqual(commands, [])
        items, commands = ui.render("cartographer", ["hardware_preview:apply"], data)
        self.assertIn("route:cartographer", {item["action"] for item in items})
        self.assertNotIn("hardware_preview:apply", {item["action"] for item in items})
        self.assertEqual(commands, [])
        items, commands = ui.render("cartographer", ["hardware_preview:cancel"], data)
        self.assertIn("route:cartographer", {item["action"] for item in items})
        self.assertEqual(commands, [])
        submenu, commands = ui.render("cartographer", ["hardware_offset:x_offset"], data)
        self.assertIn("number:±", {item["action"] for item in submenu})
        self.assertIn("number:Set", {item["action"] for item in submenu})
        self.assertEqual(commands, [])
        _, commands = ui.render("cartographer", ["hardware_offset:y_offset", "number:±",
                                                "number:5", "number:Set"], data)
        self.assertEqual(commands, [])
        items, commands = ui.render("hardware", ["hardware_preview:cancel"], data)
        self.assertNotIn("hardware_preview:apply", {item["action"] for item in items})
        self.assertEqual(commands, [])

    def test_hardware_switches_stage_changes_even_when_installation_is_unavailable(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        for name in ("dxc2", "micro_swiss"):
            unavailable = copy.deepcopy(ui.data)
            items, _ = ui.render("hardware", data=unavailable)
            self.assertTrue(any(item["action"] == "hardware_preview:" + name for item in items))
            data = copy.deepcopy(ui.data)
            data[name] = {"available": True, "enabled": False}
            data["availability"][name] = {"enabled": True, "reason": ""}
            items, _ = ui.render("hardware", data=data)
            self.assertTrue(any(item["action"] == "hardware_preview:" + name for item in items))
            self.assertFalse(any(item["action"] == "route:" + name for item in items))
            items, commands = ui.render("hardware", ["hardware_preview:" + name], data)
            self.assertTrue(any(item["action"] == "hardware_preview:apply" for item in items))
            self.assertEqual(commands, [])


    def test_hardware_tab_order_and_cartographer_navigation(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = ui.data
        data["cartographer"] = {"available": True, "enabled": False}
        items, _ = ui.render("settings", data=data)
        tabs = [item["action"] for item in items if item["rect"][0] >= 103
                and item["rect"][1] == 16 and item["action"].startswith("route:")]
        self.assertEqual(tabs, ["route:settings", "route:network", "route:storage",
                                "route:software", "route:hardware", "route:system"])
        items, _ = ui.render("settings", ["route:hardware", "route:cartographer"], data)
        self.assertTrue(any(item["action"] == "hardware_preview:cartographer" for item in items))
        items, _ = ui.render("hardware", ["route:cartographer", "back"], data)
        self.assertTrue(any(item["action"] == "route:cartographer" for item in items))

    def test_emergency_stop_is_not_available_during_tuning(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = ui.data
        data["micro_swiss"] = {"available": True, "enabled": False}
        data["availability"]["micro_swiss"] = {"enabled": True, "reason": ""}
        tuning = copy.deepcopy(data)
        tuning["micro_swiss"].update(busy=True, tuning=True, desired=True)
        items, commands = ui.render("hardware", [
            "micro_swiss_toggle", "confirmed", {"snapshot": tuning}
        ], data)
        self.assertFalse(any(item["action"] == "stop_hotend_tuning" for item in items))
        self.assertFalse(any(command.get("action") == "stop_hotend_tuning" for command in commands))

    def test_switching_back_requires_stock_hotend_confirmation(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = ui.data
        data["micro_swiss"] = {"available": True, "enabled": True}
        data["availability"]["micro_swiss"] = {"enabled": True, "reason": ""}
        _, commands = ui.render("hardware", ["micro_swiss_toggle", "close"], data)
        self.assertEqual(commands, [])
        _, commands = ui.render("hardware", ["micro_swiss_toggle", "confirmed"], data)
        self.assertEqual(commands, [{"action": "micro_swiss", "enabled": False, "confirm": True}])
