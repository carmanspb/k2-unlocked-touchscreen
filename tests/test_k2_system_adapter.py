"""K2 System request contract and messages shown by the touchscreen."""

import time
import unittest
from unittest import mock

import test_service  # Adds backend to sys.path.
from k2_system_adapter import K2SystemAdapter
from system_api import SystemAPIError
from bridge_client import BridgeClient


class K2SystemAdapterTests(unittest.TestCase):
    def setUp(self):
        self.api = mock.Mock()
        self.system = K2SystemAdapter(self.api)

    def test_boot_firmware_validates_default_and_readback(self):
        self.api.call.return_value = {"id": "creality", "running": "unlocked"}
        self.assertEqual(self.system.boot_firmware(), "creality")
        self.api.call.assert_called_once_with("boot.get", timeout=48)
        with self.assertRaises(RuntimeError):
            self.system.boot_firmware("unlocked")
        self.api.call.assert_called_with("boot.set", {"id": "unlocked"}, timeout=48)
        with self.assertRaises(ValueError):
            self.system.boot_firmware("A")
        self.assertEqual(self.api.call.call_count, 2)

    def test_factory_model_names(self):
        for model, label in (("K2Plus", "K2 Plus"), ("K2Pro", "K2 Pro"), ("K2", "K2")):
            self.api.call.return_value = {"model": model}
            self.assertEqual(self.system.factory_model(), label)
        for invalid in (None, " ", 12):
            self.api.call.return_value = {"model": invalid}
            with self.assertRaises(RuntimeError):
                self.system.factory_model()

    def test_system_operations_send_service_parameters(self):
        self.api.call.side_effect = [
            {"zone": "America/Detroit"},
            {"drive": {"id": "selected", "device": "/dev/sdb", "bytes": 1_000_000_000,
                       "mounted": True}},
            {"formatted": True}, {"ejected": True}, {"name": "klippy.log"},
            {"applied": True}, {"applied": True},
        ]
        self.assertEqual(self.system.set_timezone("America/Detroit"), "America/Detroit")
        self.assertEqual(self.system.usb_drive()["id"], "selected")
        self.system.format_usb("selected")
        self.system.eject_usb("selected")
        self.system.export_usb("selected", "logs", "klippy.log")
        self.system.set_backlight(percent=25)
        self.system.set_backlight(on=False)
        self.assertEqual(self.api.call.call_args_list, [
            mock.call("timezone.set", {"zone": "America/Detroit"}),
            mock.call("usb.get"),
            mock.call("usb.format", {"id": "selected", "confirm": True}, timeout=50),
            mock.call("usb.eject", {"id": "selected"}),
            mock.call("usb.export", {"id": "selected", "kind": "logs", "name": "klippy.log"}, timeout=50),
            mock.call("backlight.set", {"percent": 25}),
            mock.call("backlight.set", {"on": False}),
        ])

    def test_log_archive_request_and_timeout(self):
        self.api.call.return_value = {"name": "K2-test-logs.zip", "bytes": 123}
        self.assertEqual(self.system.export_logs("selected"), self.api.call.return_value)
        self.api.call.assert_called_once_with("usb.logs", {"id": "selected"}, timeout=605)

    def test_service_messages_are_preserved_for_all_error_codes(self):
        for code in ("mount_failed", "unsupported_filesystem", "ambiguous_volume",
                     "rollback_failed", "invalid_params", "future_service_error"):
            with self.subTest(code=code):
                message = "Reconnect the USB drive and try again."
                self.api.call.side_effect = SystemAPIError(message, code)
                with self.assertRaises(RuntimeError) as caught:
                    self.system.eject_usb("selected")
                self.assertEqual(str(caught.exception), message)

    def test_hardware_restart_uses_existing_service_control(self):
        self.system.restart_klipper_service("draft-token")
        self.api.call.assert_called_once_with(
            "service.set", {"id": "k2-klipper", "action": "restart",
                            "transaction": "draft-token"}, timeout=50
        )

    def test_bridge_enable_starts_service_and_verifies_both_states(self):
        self.api.call.side_effect = [
            {"running": False, "enabled": False},
            {"running": False, "enabled": True},
            {"running": True, "enabled": True},
            {"running": True, "enabled": True},
        ]
        self.assertEqual(self.system.set_bridge_enabled(True),
                         {"running": True, "enabled": True})
        self.assertEqual(self.api.call.call_args_list, [
            mock.call("service.get", {"id": "k2-creality-bridge"}, timeout=3),
            mock.call("service.set", {"id": "k2-creality-bridge", "action": "enable"}, timeout=15),
            mock.call("service.set", {"id": "k2-creality-bridge", "action": "start"}, timeout=15),
            mock.call("service.get", {"id": "k2-creality-bridge"}, timeout=3),
        ])

    def test_bridge_disable_stops_service_and_removes_boot_entry(self):
        self.api.call.side_effect = [
            {"running": True, "enabled": True}, {}, {},
            {"running": False, "enabled": False},
        ]
        self.assertFalse(self.system.set_bridge_enabled(False)["enabled"])
        self.assertEqual([call.args[1]["action"] for call in self.api.call.call_args_list
                          if call.args[0] == "service.set"], ["stop", "disable"])

    def test_failed_bridge_start_restores_previous_boot_setting(self):
        self.api.call.side_effect = [
            {"running": False, "enabled": False}, {},
            SystemAPIError("Could not start Bridge", "operation_failed"), {},
        ]
        with self.assertRaisesRegex(RuntimeError, "Could not start Bridge"):
            self.system.set_bridge_enabled(True)
        self.assertEqual([call.args[1]["action"] for call in self.api.call.call_args_list
                          if call.args[0] == "service.set"], ["enable", "start", "disable"])

    def test_ssh_enable_and_disable_control_dropbear(self):
        self.api.call.side_effect = [
            {"running": False, "enabled": False}, {}, {},
            {"running": True, "enabled": True},
            {"running": True, "enabled": True}, {}, {},
            {"running": False, "enabled": False},
        ]
        self.assertTrue(self.system.set_ssh_enabled(True)["running"])
        self.assertFalse(self.system.set_ssh_enabled(False)["enabled"])
        service_calls = [call.args[1] for call in self.api.call.call_args_list
                         if call.args[0] == "service.set"]
        self.assertEqual(service_calls, [
            {"id": "dropbear", "action": "enable"},
            {"id": "dropbear", "action": "start"},
            {"id": "dropbear", "action": "stop"},
            {"id": "dropbear", "action": "disable"},
        ])

    def test_failed_ssh_start_restores_boot_setting(self):
        self.api.call.side_effect = [
            {"running": False, "enabled": False}, {},
            SystemAPIError("Could not start SSH", "operation_failed"), {},
        ]
        with self.assertRaisesRegex(RuntimeError, "Could not start SSH"):
            self.system.set_ssh_enabled(True)
        self.assertEqual([call.args[1]["action"] for call in self.api.call.call_args_list
                          if call.args[0] == "service.set"], ["enable", "start", "disable"])

    def test_web_selection_reads_and_confirms_platform_choice(self):
        self.api.call.side_effect = [{"id": "mainsail"}, {"id": "mainsail"},
                                     {"id": "fluidd"}, {"id": "fluidd"}]
        self.assertEqual(self.system.web_selection(), "mainsail")
        self.assertEqual(self.system.set_web_selection("fluidd"), "fluidd")
        self.assertEqual(self.api.call.call_args_list, [
            mock.call("web.get", timeout=3),
            mock.call("web.get", timeout=3),
            mock.call("web.set", {"id": "fluidd"}, timeout=15),
            mock.call("web.get", timeout=3),
        ])

    def test_web_selection_does_not_rewrite_current_choice(self):
        self.api.call.return_value = {"id": "fluidd"}
        self.assertEqual(self.system.set_web_selection("fluidd"), "fluidd")
        self.api.call.assert_called_once_with("web.get", timeout=3)

    def test_hardware_patch_and_discard_share_transaction(self):
        self.system.patch_hardware("cartographer", "x_offset", -12.5, "draft-token")
        self.system.discard_hardware("draft-token")
        self.assertEqual(self.api.call.call_args_list, [
            mock.call("hardware.patch", {"id": "cartographer", "key": "x_offset",
                                         "value": -12.5, "transaction": "draft-token",
                                         "confirm": True}, timeout=20),
            mock.call("hardware.discard", {"transaction": "draft-token"}),
        ])

    def test_invalid_and_transport_errors_are_readable(self):
        self.api.call.side_effect = SystemAPIError("This time zone is unavailable.", "invalid_params")
        with self.assertRaisesRegex(RuntimeError, "This time zone is unavailable"):
            self.system.set_timezone("Missing/Zone")
        for error in (OSError("private socket path"), RuntimeError("invalid response")):
            self.api.call.side_effect = error
            with self.assertRaisesRegex(RuntimeError, "K2 System is unavailable"):
                self.system.usb_drive()


class TouchscreenSystemRoutingTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_system_reboot_requires_confirmation_and_uses_k2_system(self):
        api = mock.Mock()
        self.s.system = K2SystemAdapter(api)
        with self.assertRaisesRegex(ValueError, "requires confirmation"):
            self.s.execute({"action": "system_reboot"})
        api.call.assert_not_called()
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "system_reboot", "confirm": True})
        api.call.assert_called_once_with("system.reboot", {"confirm": True}, timeout=30)
        self.assertTrue(self.s.result["success"])

        self.s.status["print_stats"]["state"] = "paused"
        with self.assertRaisesRegex(RuntimeError, "Unavailable during printing"):
            self.s.submit({"action": "system_reboot", "confirm": True})
        api.call.assert_called_once()
        self.assertEqual(self.s.result["action"], "system_reboot")
        self.assertTrue(self.s.result["rejected"])
        self.assertEqual(self.s.notices[-1]["title"], "Reboot unavailable")

    def test_system_reboot_reports_the_live_guard_from_k2_system(self):
        self.s.system.reboot = mock.Mock(side_effect=RuntimeError("Finish or cancel the print before rebooting."))
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "system_reboot", "confirm": True})
        self.s.system.reboot.assert_called_once()
        self.assertFalse(self.s.result["success"])
        self.assertIn("Finish or cancel the print", self.s.result["error"])
        self.assertEqual(self.s.notices[-1]["title"], "Reboot failed")

    def test_system_reboot_allows_unavailable_klipper_and_unapplied_hardware(self):
        self.s.connected = False
        self.s.status["webhooks"]["state"] = "shutdown"
        self.s.status["print_stats"]["state"] = "printing"  # Stale telemetry.
        self.s.hardware_draft = {"dxc2": True}
        self.s.system.reboot = mock.Mock()
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "system_reboot", "confirm": True})
        self.s.system.reboot.assert_called_once()
        self.assertTrue(self.s.result["success"])

    @staticmethod
    def immediate_thread(target, args=(), daemon=True):
        return mock.Mock(start=lambda: target(*args))

    def test_opening_restart_uses_boot_firmware_from_system(self):
        self.s.system.boot_firmware = mock.Mock(return_value="creality")
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "view", "page": "restart"})
        self.s.system.boot_firmware.assert_called_once_with(None)
        self.assertEqual(self.s.snapshot()["boot_firmware"]["id"], "creality")

    def test_boot_save_serializes_and_confirms_without_reboot(self):
        self.s.system.boot_firmware = mock.Mock(side_effect=["unlocked", "creality"])
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "view", "page": "system"})
        with mock.patch("service.threading.Thread") as thread:
            for _ in range(2):
                self.s.submit({"action": "boot_set", "id": "creality"})
            thread.assert_called_once()
            pending = self.s.snapshot()["boot_firmware"]
            self.assertTrue(pending["pending"])
            self.assertEqual(pending["id"], "creality")
            for number, action in enumerate(("update_check", "update_install", "update_packages"), 2):
                self.s.submit({"action": action, "request_id": number})
                snapshot = self.s.snapshot()
                self.assertFalse(snapshot["software_pending"])
                reply = snapshot["software_response"]
                self.assertEqual((reply["request_id"], reply["action"]), (number, action))
                self.assertIn("boot firmware", reply["error"])
            thread.assert_called_once()
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        state = self.s.snapshot()["boot_firmware"]
        self.assertFalse(state["pending"])
        self.assertEqual(state["id"], "creality")
        self.assertEqual(self.s.system.boot_firmware.call_args_list, [mock.call(None), mock.call("creality")])
        self.assertIn("Boot firmware set to Creality",
                      [event["title"] for event in self.s.events])

        self.s.software_summary["connected"] = True
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread), \
                mock.patch("service.firmware_updates.command", return_value={}) as command, \
                mock.patch("service.firmware_updates.firmware_command", return_value={}) as firmware:
            self.s.submit({"action": "update_check", "request_id": 5})
        firmware.assert_called_once_with("check")
        command.assert_called_once_with("check")
        self.assertEqual(self.s.snapshot()["software_response"], {"request_id": 5, "action": "update_check", "has_packages": False})

    def test_boot_save_does_not_depend_on_machine_state(self):
        self.s.connected = False
        self.s.status["webhooks"]["state"] = "shutdown"
        self.s.status["print_stats"]["state"] = "paused"
        self.s.status["configfile"] = {"save_config_pending": True}
        self.s.hardware_draft = {"dxc2": True}
        self.s.operations[4] = {"action": "calibrate", "resources": {"motion"}, "label": "Calibrating"}
        self.s.boot_firmware.update(id="unlocked")
        self.s.system.boot_firmware = mock.Mock(return_value="creality")
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "boot_set", "id": "creality"})
        self.s.system.boot_firmware.assert_called_once_with("creality")
        self.assertEqual(self.s.boot_firmware["id"], "creality")
        self.assertFalse(self.s.boot_firmware["error"])

    def test_boot_save_waits_for_detached_package_worker(self):
        self.s.boot_firmware.update(id="unlocked")
        self.s.software_summary["package_updating"] = True
        with mock.patch("service.threading.Thread") as thread:
            with self.assertRaisesRegex(ValueError, "current operation"):
                self.s.submit({"action": "boot_set", "id": "creality"})
            thread.assert_not_called()
        self.assertFalse(self.s.boot_firmware["pending"])

    def test_boot_failure_recovers_actual_selection_or_disables_control(self):
        for actual in ("unlocked", "creality", RuntimeError("offline")):
            self.s.boot_firmware.update(id="unlocked")
            self.s.system.boot_firmware = mock.Mock(side_effect=[RuntimeError("lost reply"), actual])
            with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
                self.s.submit({"action": "boot_set", "id": "creality"})
            state = self.s.snapshot()["boot_firmware"]
            self.assertFalse(state["pending"])
            self.assertEqual(state["id"], actual if isinstance(actual, str) else "")
            self.assertEqual(bool(state["error"]), actual != "creality")

    def test_software_pages_read_live_controls_on_each_open(self):
        self.s.system.bridge_status = mock.Mock(return_value={"running": False, "enabled": False})
        self.s.system.ssh_status = mock.Mock(return_value={"running": False, "enabled": False})
        self.s.system.web_selection = mock.Mock(return_value="mainsail")
        self.s.print_watch.state = mock.Mock(side_effect=lambda feature: {
            "feature": feature, "available": feature == "bed_debris", "enabled": False})
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "view", "page": "software"})
            self.s.submit({"action": "view", "page": "software"})
            self.s.submit({"action": "view", "page": "creality_bridge"})
            self.s.print_watch.state.assert_not_called()
            self.s.submit({"action": "view", "page": "print_watch"})
            self.s.submit({"action": "view", "page": "print_watch"})
        self.assertEqual(self.s.system.bridge_status.call_count, 3)
        self.assertEqual(self.s.system.web_selection.call_count, 2)
        self.assertEqual(self.s.system.ssh_status.call_count, 2)
        self.assertEqual(self.s.print_watch.state.call_args_list, [
            mock.call(feature) for _ in range(2)
            for feature in ("bed_debris", "failed_print", "no_extrusion")
        ])
        controls = self.s.snapshot()["software_controls"]
        self.assertFalse(controls["bridge"]["enabled"])
        self.assertEqual(controls["webui"]["id"], "mainsail")
        self.assertFalse(controls["ssh"]["enabled"])
        self.assertTrue(controls["bed_debris"]["available"])
        self.assertFalse(controls["failed_print"]["available"])

    def test_debris_toggle_uses_print_watch_and_preserves_service(self):
        self.s.print_watch.state = mock.Mock(return_value={
            "feature": "bed_debris", "available": True, "enabled": False})
        self.s.print_watch.set_enabled = mock.Mock()
        self.s.software_controls["bed_debris"]["available"] = True
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "print_watch_set", "feature": "bed_debris", "enabled": True})
        self.s.print_watch.set_enabled.assert_called_once_with("bed_debris", True)
        self.assertFalse(self.s.snapshot()["software_controls"]["bed_debris"]["enabled"])
        with self.assertRaisesRegex(ValueError, "Invalid"):
            self.s.submit({"action": "print_watch_set", "feature": "bed_debris", "enabled": "yes"})

    def test_debris_can_be_disabled_during_warning_without_releasing_homing(self):
        self.s.merge_display_status({"print_watch": {"blocked": True}}, 10)
        self.s.print_watch.state = mock.Mock(return_value={
            "feature": "bed_debris", "available": True, "enabled": False})
        self.s.print_watch.set_enabled = mock.Mock()
        self.s.software_controls["bed_debris"].update(available=True, enabled=True)
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "print_watch_set", "feature": "bed_debris", "enabled": False})
        self.s.print_watch.set_enabled.assert_called_once_with("bed_debris", False)
        snapshot = self.s.snapshot()
        self.assertFalse(snapshot["software_controls"]["bed_debris"]["enabled"])
        self.assertTrue(snapshot["status"]["bed_inspection"]["blocked"])
        self.assertIsNotNone(snapshot["gcode_prompt"])
        self.mr.run_gcode.assert_not_called()

    def test_ssh_change_confirms_state_and_rejects_invalid_value(self):
        self.s.system.set_ssh_enabled = mock.Mock()
        self.s.system.ssh_status = mock.Mock(return_value={"running": True, "enabled": True})
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "ssh_set", "enabled": True})
        self.s.system.set_ssh_enabled.assert_called_once_with(True)
        state = self.s.snapshot()["software_controls"]["ssh"]
        self.assertTrue(state["running"])
        self.assertFalse(state["pending"])
        with self.assertRaisesRegex(ValueError, "Invalid SSH setting"):
            self.s.submit({"action": "ssh_set", "enabled": "yes"})

    def test_failed_ssh_change_shows_error_and_current_state(self):
        self.s.system.set_ssh_enabled = mock.Mock(side_effect=RuntimeError("SSH did not start"))
        self.s.system.ssh_status = mock.Mock(return_value={"running": False, "enabled": False})
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "ssh_set", "enabled": True})
        state = self.s.snapshot()["software_controls"]["ssh"]
        self.assertFalse(state["running"])
        self.assertEqual(state["error"], "SSH did not start")
        self.assertFalse(state["pending"])

    def test_bridge_split_controls(self):
        api = mock.Mock()
        self.s.system = K2SystemAdapter(api)
        active = {"enabled": True, "running": True}
        local = {"print_enabled": True, "cloud_enabled": False,
                 "registration": {"registered": False, "key_status": "available"}}
        registered = dict(local, registration={"registered": True, "key_status": "missing"})
        remote = dict(registered, cloud_enabled=True)
        api.call.side_effect = [active, {"enabled": False, "running": False}]
        self.s.bridge._exchange = mock.Mock(side_effect=[
            local, registered, remote, dict(remote, print_enabled=False), dict(local, print_enabled=False)])
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "view", "page": "creality_bridge"})
            with self.assertRaises(ValueError):
                self.s.submit({"action": "bridge_delete"})
            self.s.submit({"action": "bridge_register"})
            self.assertTrue(self.s.software_controls["bridge"]["cloud_enabled"])
            notice, = self.s.snapshot()["notices"]
            self.assertEqual(notice["title"], "Creality Cloud registration succeeded")
            self.assertEqual(notice["detail"], "The printer used the key file and deleted it.")
            self.s.submit({"action": "ack", "id": notice["id"]})
            self.s.submit({"action": "bridge_print_set", "enabled": False})
            state = self.s.snapshot()["software_controls"]["bridge"]
            self.assertTrue(state["cloud_enabled"])
            self.assertFalse(state["print_enabled"])
            self.assertFalse(state["pending"])
            self.s.submit({"action": "bridge_delete", "confirm": True})
            self.assertFalse(self.s.software_controls["bridge"]["registration"]["registered"])
            self.s.refresh_software_controls(("bridge",))
            self.s.submit({"action": "bridge_register"})
        self.assertEqual(self.s.software_controls["bridge"]["registration"], {})
        self.assertEqual(
            [(event["title"], event["detail"]) for event in self.s.snapshot()["events"]],
            [("Creality Cloud registration succeeded", "The printer used the key file and deleted it."), ("Creality Print disabled", ""),
             ("Creality Cloud registration removed", "")],
        )
        self.assertEqual(api.call.call_args_list, [
            mock.call("service.get", {"id": "k2-creality-bridge"}, timeout=3),
            mock.call("service.get", {"id": "k2-creality-bridge"}, timeout=3),
        ])
        self.assertEqual(self.s.bridge._exchange.call_args_list, [
            mock.call("status"), mock.call("register"), mock.call("cloud.on"),
            mock.call("print.off"), mock.call("delete")])

    def test_missing_bridge_key_publishes_a_dismissible_notice(self):
        self.s.software_controls["bridge"].update(available=True, enabled=True, running=True)
        self.s.bridge._exchange = mock.Mock(return_value={
            "print_enabled": True, "cloud_enabled": False, "error": "registration_failed",
            "registration": {"registered": False, "key_status": "missing"},
        })
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "bridge_register"})
        state = self.s.snapshot()
        self.assertNotIn("error", state["software_controls"]["bridge"]["registration"])
        notice, = state["notices"]
        self.assertEqual(notice["title"], "Creality Cloud registration failed")
        self.assertIn("Copy one .tk file", notice["detail"])
        self.s.submit({"action": "ack", "id": notice["id"]})
        self.assertEqual(self.s.snapshot()["notices"], [])
        self.s.bridge._exchange.assert_called_once_with("register")

    def test_cloud_start_failure_keeps_successful_registration(self):
        client = BridgeClient()
        registered = {"print_enabled": True, "cloud_enabled": False,
                      "registration": {"registered": True, "key_status": "missing"}}
        with mock.patch.object(client, "_exchange", side_effect=[
            dict(registered, error="cleanup_needed"), dict(registered, error="cloud_start_failed"),
        ]) as exchange:
            state = client.controls("bridge_register")
        self.assertTrue(state["registration"]["registered"])
        self.assertFalse(state["cloud_enabled"])
        self.assertIn("could not confirm deletion", state["registration"]["error"])
        self.assertIn("Could not start Creality Cloud", state["registration"]["error"])
        self.assertEqual(exchange.call_args_list, [mock.call("register"), mock.call("cloud.on")])

    def test_direct_bridge_filters_invalid_actions_and_responses(self):
        client = BridgeClient()
        with mock.patch.object(client, "_exchange") as exchange:
            for args in [("bridge_delete",), ("bridge_print_set", 1), ("config",)]:
                with self.assertRaises(ValueError):
                    client.controls(*args)
            exchange.assert_not_called()
            exchange.return_value = {"print_enabled": True, "cloud_enabled": False,
                                     "registration": {"registered": True, "key_status": "missing",
                                                      "extra": "private"}, "error": "private"}
            self.assertNotIn("private", str(client.controls("bridge_cloud_set", False)))
            exchange.assert_called_with("cloud.off")
            exchange.return_value = []
            with self.assertRaises(RuntimeError):
                client.controls("bridge_print_set", True)
            exchange.assert_called_with("print.on")

    def test_bridge_register_reports_current_key_error(self):
        client = BridgeClient()
        for status, message in (
            ("missing", "Copy one .tk file beside creality-bridge.cfg, then try again."),
            ("multiple", "Leave only one .tk file beside creality-bridge.cfg, then try again."),
            ("unavailable", "Could not check the registration key. Try again."),
            ("available", "Registration failed. Check the .tk file and internet connection."),
        ):
            with self.subTest(status=status), mock.patch.object(client, "_exchange") as exchange:
                exchange.return_value = {
                    "print_enabled": True, "cloud_enabled": False,
                    "registration": {"registered": False, "key_status": status},
                    "error": "registration_failed",
                }
                self.assertEqual(client.controls("bridge_register")["registration"]["error"], message)
                exchange.assert_called_once_with("register")

    def test_bridge_and_webui_changes_confirm_state_from_k2_system(self):
        self.s.system.set_bridge_enabled = mock.Mock()
        self.s.system.bridge_status = mock.Mock(return_value={"running": True, "enabled": True})
        self.s.system.set_web_selection = mock.Mock()
        self.s.system.web_selection = mock.Mock(return_value="fluidd")
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "bridge_set", "enabled": True})
            self.s.submit({"action": "webui_set", "id": "fluidd"})
        self.s.system.set_bridge_enabled.assert_called_once_with(True)
        self.s.system.set_web_selection.assert_called_once_with("fluidd")
        controls = self.s.snapshot()["software_controls"]
        self.assertTrue(controls["bridge"]["running"])
        self.assertEqual(controls["webui"]["id"], "fluidd")
        self.assertFalse(controls["bridge"]["pending"])
        self.assertFalse(controls["webui"]["pending"])

    def test_webui_selection_moves_immediately_then_confirms_or_reverts(self):
        self.s.software_controls["webui"] = {"available": True, "id": "mainsail",
                                             "pending": False}
        workers = []

        def deferred_thread(target, args=(), daemon=True):
            return mock.Mock(start=lambda: workers.append((target, args)))

        with mock.patch("service.threading.Thread", side_effect=deferred_thread):
            self.s.submit({"action": "webui_set", "id": "fluidd"})
        state = self.s.snapshot()["software_controls"]["webui"]
        self.assertEqual(state["id"], "fluidd")
        self.assertTrue(state["pending"])

        self.s.system.set_web_selection = mock.Mock(side_effect=RuntimeError("switch failed"))
        self.s.system.web_selection = mock.Mock(return_value="mainsail")
        workers[0][0](*workers[0][1])
        state = self.s.snapshot()["software_controls"]["webui"]
        self.assertEqual(state["id"], "mainsail")
        self.assertFalse(state["pending"])
        self.assertIn("switch failed", state["error"])

    def test_failed_bridge_change_reports_error_and_actual_service_state(self):
        self.s.system.set_bridge_enabled = mock.Mock(side_effect=RuntimeError("Bridge did not start"))
        self.s.system.bridge_status = mock.Mock(return_value={"running": False, "enabled": False})
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "bridge_set", "enabled": True})
        state = self.s.snapshot()["software_controls"]["bridge"]
        self.assertFalse(state["enabled"])
        self.assertEqual(state["error"], "Bridge did not start")
        self.assertFalse(state["pending"])

    def test_unavailable_controls_retry_on_next_screen_open(self):
        self.s.system.bridge_status = mock.Mock(side_effect=RuntimeError("Bridge status unavailable"))
        self.s.system.web_selection = mock.Mock(side_effect=RuntimeError("WebUI unavailable"))
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "view", "page": "software"})
        controls = self.s.snapshot()["software_controls"]
        self.assertFalse(controls["bridge"]["available"])
        self.assertEqual(controls["webui"]["error"], "WebUI unavailable")
        self.s.system.bridge_status.side_effect = None
        self.s.system.bridge_status.return_value = {"running": False, "enabled": False}
        self.s.system.web_selection.side_effect = None
        self.s.system.web_selection.return_value = "fluidd"
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "view", "page": "software"})
        controls = self.s.snapshot()["software_controls"]
        self.assertTrue(controls["bridge"]["available"])
        self.assertTrue(controls["webui"]["available"])
        self.assertNotIn("error", controls["webui"])

    def test_usb_format_and_eject_use_selected_service_drive(self):
        drive = {"id": "selected", "mounted": True}
        self.s.system.usb_drive = mock.Mock(return_value=drive)
        self.s.system.format_usb = mock.Mock()
        self.s.execute({"action": "usb_format", "confirm": True})
        self.s.system.format_usb.assert_called_once_with("selected")
        self.assertTrue(self.s.platform["usb"]["mounted"])
        self.assertNotIn("ejected", self.s.platform["usb"])
        self.s.system.eject_usb = mock.Mock()
        self.s.execute({"action": "usb_eject"})
        self.s.system.eject_usb.assert_called_once_with("selected")
        self.assertFalse(self.s.platform["usb"]["mounted"])
        self.assertTrue(self.s.platform["usb"]["ejected"])
        self.assertEqual(self.s.notices, [])

    def test_usb_query_failure_keeps_other_platform_refreshes_running(self):
        disk = {"id": "selected", "mounted": True}
        self.s.platform["usb"] = disk
        self.s.static_platform_at = time.monotonic()
        self.s.system.usb_drive = mock.Mock(side_effect=RuntimeError("K2 System unavailable"))
        with mock.patch("storage.free_space", return_value=123):
            self.s.refresh_platform()
        self.assertEqual(self.s.platform["usb"], disk)
        self.assertEqual(self.s.platform["free"], 123)

    def test_timezone_query_failure_keeps_static_refresh_running(self):
        self.s.static_platform["timezone"] = "America/Detroit"
        self.s.static_platform_at = float("-inf")
        self.s.system.timezone = mock.Mock(side_effect=RuntimeError("K2 System unavailable"))
        with mock.patch("storage.free_space", return_value=321):
            self.s.refresh_platform()
        self.assertEqual(self.s.platform["timezone"], "America/Detroit")
        self.assertEqual(self.s.platform["free"], 321)
        self.assertNotEqual(self.s.static_platform_at, float("-inf"))

    def test_export_collects_one_archive_through_system_service(self):
        self.s.system.usb_drive = mock.Mock(return_value={"id": "selected", "mounted": True})
        self.s.system.export_logs = mock.Mock(return_value={"name": "K2-test-logs.zip", "bytes": 123})
        self.s.execute({"action": "export", "kind": "logs"})
        self.s.system.export_logs.assert_called_once_with("selected")
        self.assertEqual(self.s.notices[-1]["title"], "Logs saved to USB")
        self.assertIn("K2-test-logs.zip", self.s.notices[-1]["detail"])

    def test_log_export_requires_a_live_mounted_drive(self):
        self.s.system.export_logs = mock.Mock()
        for disk in (None, {"id": "selected", "mounted": False}):
            with self.subTest(disk=disk):
                self.s.system.usb_drive = mock.Mock(return_value=disk)
                with self.assertRaisesRegex(RuntimeError, "Mount a USB drive"):
                    self.s.execute({"action": "export", "kind": "logs"})
        self.s.system.export_logs.assert_not_called()

    def test_log_export_failure_retires_operation_and_shows_error(self):
        self.s.system.usb_drive = mock.Mock(return_value={"id": "selected", "mounted": True})
        self.s.system.export_logs = mock.Mock(side_effect=RuntimeError("USB drive removed"))
        with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
            self.s.submit({"action": "export", "kind": "logs"})
        self.assertFalse(self.s.operations)
        self.assertFalse(self.s.result["success"])
        self.assertEqual(self.s.notices[-1]["detail"], "USB drive removed")
        self.assertFalse(any(row["title"] == "Logs saved to USB" for row in self.s.notices))

    def test_log_export_does_not_require_klipper_idle_or_motor_readiness(self):
        self.s.system.usb_drive = mock.Mock(return_value={"id": "selected", "mounted": True})
        self.s.system.export_logs = mock.Mock(return_value={"name": "logs.zip", "bytes": 123})
        for connected, state, print_state in ((False, "shutdown", "standby"),
                                              (True, "ready", "printing"),
                                              (True, "ready", "paused")):
            with self.subTest(connected=connected, state=state, print_state=print_state):
                self.s.connected = connected
                self.s.status["webhooks"]["state"] = state
                self.s.status["print_stats"]["state"] = print_state
                self.s.status["motor_control"] = {"motor_ready": False}
                self.s.status["toolhead"]["homed_axes"] = ""
                with mock.patch("service.threading.Thread", side_effect=self.immediate_thread):
                    self.s.submit({"action": "export", "kind": "logs"})
                self.assertTrue(self.s.result["success"], self.s.result)
        self.assertEqual(self.s.system.export_logs.call_count, 3)
