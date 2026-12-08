"""K2 System request contract and messages shown by the touchscreen."""

import unittest
import re
from unittest import mock

import test_service  # Adds backend to sys.path.
from k2_system_adapter import K2SystemAdapter, MESSAGES
from system_api import SystemAPIError


class K2SystemAdapterTests(unittest.TestCase):
    def setUp(self):
        self.api = mock.Mock()
        self.system = K2SystemAdapter(self.api)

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

    def test_known_service_errors_have_safe_messages(self):
        for code, wording in MESSAGES.items():
            with self.subTest(code=code):
                self.api.call.side_effect = SystemAPIError("internal detail", code)
                with self.assertRaisesRegex(RuntimeError, re.escape(wording)) as caught:
                    self.system.eject_usb("selected")
                self.assertNotIn("internal detail", str(caught.exception))

    def test_invalid_and_transport_errors_are_readable(self):
        self.api.call.side_effect = SystemAPIError("invalid IANA time zone", "invalid_params")
        with self.assertRaisesRegex(RuntimeError, "This time zone is unavailable"):
            self.system.set_timezone("Missing/Zone")
        self.api.call.side_effect = OSError("private socket path")
        with self.assertRaisesRegex(RuntimeError, "K2 System is unavailable"):
            self.system.usb_drive()


class TouchscreenSystemRoutingTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_usb_format_and_eject_use_selected_service_drive(self):
        drive = {"id": "selected", "mounted": True}
        self.s.system.usb_drive = mock.Mock(return_value=drive)
        self.s.system.format_usb = mock.Mock()
        self.s.execute({"action": "usb_format", "confirm": True})
        self.s.system.format_usb.assert_called_once_with("selected")
        self.assertFalse(self.s.platform["usb"]["mounted"])
        self.s.system.eject_usb = mock.Mock()
        self.s.execute({"action": "usb_eject"})
        self.s.system.eject_usb.assert_called_once_with("selected")

    def test_export_uses_service_and_printer_log_names(self):
        self.s.system.usb_drive = mock.Mock(return_value={"id": "selected", "mounted": True})
        self.s.system.export_usb = mock.Mock()
        with mock.patch("storage.exportable_logs", return_value=["klippy.log", "moonraker.log"]):
            self.s.execute({"action": "export", "kind": "logs"})
        self.assertEqual(self.s.system.export_usb.call_args_list, [
            mock.call("selected", "logs", "klippy.log"),
            mock.call("selected", "logs", "moonraker.log"),
        ])
