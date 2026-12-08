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
                    tune.assert_called_once_with(self.mr, settings())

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
