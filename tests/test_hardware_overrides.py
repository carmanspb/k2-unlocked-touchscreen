"""Native configuration and touchscreen hardware switch contracts."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_service import Service, settings, status
import action_policy
import hardware_overrides
import test_native_ui


class HardwareOverridesTests(unittest.TestCase):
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

    def test_independent_switches_preserve_other_config(self):
        for name in ("dxc2", "micro-swiss-flowtech"):
            adapter = hardware_overrides.Override(name, self.root)
            expected = self.original.replace(
                f"# [include {name}.cfg]".encode(), f"[include {name}.cfg]".encode()
            )
            verify = mock.Mock()
            adapter.apply(True, self.mr, verify)
            self.assertEqual(self.override.read_bytes(), expected)
            self.assertTrue(adapter.inspect()["enabled"])
            verify.assert_called_once_with(True)
            adapter.apply(False, self.mr, verify)
            self.assertEqual(self.override.read_bytes(), self.original)
        self.assertEqual(
            self.mr.request.call_args_list.count(mock.call("/printer/firmware_restart", {})), 4
        )

    def test_cartographer_disable_quarantines_only_local_scanner_sections(self):
        adapter = hardware_overrides.Override("cartographer", self.root)
        adapter.apply(False, self.mr, mock.Mock())
        edited = self.override.read_bytes()
        self.assertIn(b"# [include cartographer.cfg]\r\n", edited)
        self.assertIn(b"# k2-touchscreen-disabled: [mcu cartographer]\r\n", edited)
        self.assertIn(b"# k2-touchscreen-disabled: x_offset: 1\r\n", edited)
        self.assertIn(b"[extruder]\r\nrotation_distance: 7\r\n", edited)
        adapter.apply(True, self.mr, mock.Mock())
        self.assertEqual(self.override.read_bytes(), self.original)

    def test_restart_failure_restores_original_file_and_restarts_again(self):
        adapter = hardware_overrides.Override("dxc2", self.root)
        verify = mock.Mock(side_effect=[RuntimeError("startup failed"), None])
        with self.assertRaisesRegex(RuntimeError, "reverted: startup failed"):
            adapter.apply(True, self.mr, verify)
        self.assertEqual(self.override.read_bytes(), self.original)
        self.assertEqual(verify.call_args_list, [mock.call(True), mock.call(False)])
        self.assertEqual(self.mr.request.call_count, 3)

    def test_invalid_bundle_and_wrong_active_config_are_rejected(self):
        adapter = hardware_overrides.Override("dxc2", self.root)
        self.mr.request.return_value = {"config_file": str(self.root / "other.cfg")}
        with self.assertRaisesRegex(ValueError, "not using"):
            adapter.apply(True, self.mr, mock.Mock())
        self.assertEqual(self.override.read_bytes(), self.original)
        self.override.write_bytes(self.original + b"[include dxc2.cfg]\n")
        self.assertFalse(adapter.inspect()["available"])
        self.printer.write_text("# K2-PRO / F012\n")
        self.assertFalse(
            hardware_overrides.Override("micro-swiss-flowtech", self.root).inspect()["available"]
        )

    def test_native_service_dispatch_and_openklipper_rejection(self):
        profile = self.root / "screen.cfg"
        cls = hardware_overrides.Override
        for integration in ("openklipper", "unlocked"):
            profile.write_text(f"[integration]\nprofile: {integration}\n")
            with mock.patch.object(
                hardware_overrides, "Override", side_effect=lambda name: cls(name, self.root)
            ) as factory:
                service = Service(profile, self.mr)
            service.status, service.settings, service.connected = status(), settings(), True
            for name in ("dxc2", "micro_swiss"):
                request = {"action": name, "enabled": True, "confirm": True}
                if integration == "openklipper":
                    factory.assert_not_called()
                    with self.assertRaises(action_policy.ActionBusy):
                        service.submit(request)
                    self.assertFalse(service.snapshot()[name]["available"])
                    self.assertNotIn(name, service.control_availability(service.status))
                    continue
                service.fresh = mock.Mock(return_value=(status(), settings()))
                with (
                    mock.patch.object(hardware_overrides, "verify_ready") as verify,
                    mock.patch.object(hardware_overrides, "check_hotend_tune"),
                    mock.patch.object(hardware_overrides, "tune_hotend") as tune,
                ):
                    service.execute(request)
                    if name == "micro_swiss":
                        tune.assert_called_once_with(self.mr, settings())
                        service.execute(request)  # A duplicate confirmation must not heat again.
                        tune.assert_called_once()
                    else:
                        tune.assert_not_called()
                verify.assert_called_once_with(self.mr, name, True)
                self.assertTrue(service.snapshot()[name]["enabled"])


    def test_emergency_stop_bypasses_the_active_tuning_operation(self):
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        service = Service(profile, self.mr)
        request = {"action": "stop_hotend_tuning"}
        with self.assertRaises(action_policy.ActionBusy):
            service.submit(request)
        self.mr.request.assert_not_called()
        service.micro_swiss_state["tuning"] = True
        service.operations[1] = {"action": "micro_swiss"}
        service.submit(request)
        self.mr.request.assert_called_once_with("/printer/emergency_stop", {})

    def test_stock_config_stays_active_if_tuning_fails_after_switch(self):
        self.override.write_bytes(self.original.replace(
            b"# [include micro-swiss-flowtech.cfg]", b"[include micro-swiss-flowtech.cfg]"
        ))
        profile = self.root / "screen.cfg"
        profile.write_text("[integration]\nprofile: unlocked\n")
        cls = hardware_overrides.Override
        with mock.patch.object(
            hardware_overrides, "Override", side_effect=lambda name: cls(name, self.root)
        ):
            service = Service(profile, self.mr)
        service.status, service.settings, service.connected = status(), settings(), True
        service.fresh = mock.Mock(return_value=(status(), settings()))
        with (
            mock.patch.object(hardware_overrides, "check_hotend_tune"),
            mock.patch.object(hardware_overrides, "verify_ready"),
            mock.patch.object(hardware_overrides, "tune_hotend", side_effect=RuntimeError("test fault")),
        ):
            with self.assertRaisesRegex(RuntimeError, "Hotend settings applied"):
                service.execute({"action": "micro_swiss", "enabled": False, "confirm": True})
        self.assertEqual(self.override.read_bytes(), self.original)
        self.assertFalse(service.micro_swiss_state["enabled"])
        self.assertFalse(service.micro_swiss_state["busy"])

    def test_hotend_tunes_and_saves_only_its_pid_settings(self):
        expected = {"control": "pid", "pid_kp": "12", "pid_ki": "1", "pid_kd": "40"}
        clear = {"save_config_pending": False, "save_config_pending_items": {}}
        pending = {"save_config_pending": True, "save_config_pending_items": {"extruder": expected}}
        self.mr.query.return_value = status()
        self.mr.settings.return_value = {"extruder": expected}
        with mock.patch.object(hardware_overrides, "pending_config", side_effect=[clear, pending, clear]):
            hardware_overrides.tune_hotend(self.mr, settings())
        self.assertEqual(self.mr.run_gcode.call_args_list, [
            mock.call("PID_CALIBRATE HEATER=extruder TARGET=200"), mock.call("SAVE_CONFIG")
        ])

    def test_lost_pid_response_stops_klipper_before_releasing_the_operation(self):
        self.mr.run_gcode.side_effect = TimeoutError("test timeout")
        self.mr.request.side_effect = [OSError("Moonraker unavailable"), {}]
        with (
            mock.patch.object(hardware_overrides, "check_hotend_tune"),
            mock.patch.object(hardware_overrides.time, "sleep"),
            self.assertRaisesRegex(RuntimeError, "Klipper was stopped"),
        ):
            hardware_overrides.tune_hotend(self.mr, settings())
        self.assertEqual(self.mr.request.call_args_list, [
            mock.call("/printer/emergency_stop", {}), mock.call("/printer/emergency_stop", {})
        ])
        self.mr.run_gcode.assert_called_once_with("PID_CALIBRATE HEATER=extruder TARGET=200")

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
    def test_native_switches_open_confirmation_and_stay_hidden_when_unavailable(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        for name in ("dxc2", "micro_swiss"):
            unavailable = copy.deepcopy(ui.data)
            items, _ = ui.render("hardware", data=unavailable)
            self.assertFalse(any(item["action"] == name + "_toggle" for item in items))
            data = copy.deepcopy(ui.data)
            data[name] = {"available": True, "enabled": False}
            data["availability"][name] = {"enabled": True, "reason": ""}
            items, _ = ui.render("hardware", data=data)
            self.assertTrue(any(item["action"] == name + "_toggle" for item in items))
            self.assertFalse(any(item["action"] == "route:" + name for item in items))
            _, commands = ui.render("hardware", [name + "_toggle", "confirmed"], data)
            self.assertEqual(commands, [{"action": name, "enabled": True, "confirm": True}])


    def test_hardware_tab_order_and_cartographer_navigation(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = ui.data
        data["cartographer"] = {"available": True, "enabled": False}
        items, _ = ui.render("settings", data=data)
        tabs = [item["action"] for item in items if item["rect"][0] >= 103
                and item["rect"][1] == 16 and item["action"].startswith("route:")]
        self.assertEqual(tabs[-3:], ["route:storage", "route:hardware", "route:system"])
        items, _ = ui.render("settings", ["route:hardware", "route:cartographer"], data)
        self.assertTrue(any(item["action"] == "cartographer_toggle" for item in items))
        items, _ = ui.render("hardware", ["route:cartographer", "back"], data)
        self.assertTrue(any(item["action"] == "route:cartographer" for item in items))

    def test_emergency_stop_is_available_during_tuning(self):
        ui = test_native_ui.NativeUI()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        data = ui.data
        data["micro_swiss"] = {"available": True, "enabled": False}
        data["availability"]["micro_swiss"] = {"enabled": True, "reason": ""}
        tuning = copy.deepcopy(data)
        tuning["micro_swiss"].update(busy=True, tuning=True, desired=True)
        items, commands = ui.render("hardware", [
            "micro_swiss_toggle", "confirmed", {"snapshot": tuning}, "stop_hotend_tuning"
        ], data)
        self.assertTrue(any(item["action"] == "stop_hotend_tuning" for item in items))
        self.assertEqual(commands[-1], {"action": "stop_hotend_tuning"})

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
