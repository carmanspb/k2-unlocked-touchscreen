"""Exercise the touchscreen Wi-Fi adapter without modifying host networking."""

import io
import json
import unittest
from unittest import mock

import test_service  # Configures the backend import path.
from platform_services import Wifi


class SystemWifiTests(unittest.TestCase):
    def test_status_queries_system_socket_and_keeps_ui_address_shape(self):
        payload = {"result": {"ssid": "Demo", "state": "COMPLETED",
                              "addresses": ["192.0.2.10/24"], "rssi": -53}}
        with mock.patch("system_api.socket.socket") as socket:
            connection = socket.return_value.__enter__.return_value
            connection.makefile.return_value = io.BytesIO(json.dumps(payload).encode() + b"\n")
            self.assertEqual(Wifi().status(), {
                "ssid": "Demo", "wpa_state": "COMPLETED", "ip_address": "192.0.2.10", "rssi": "-53",
            })
            connection.connect.assert_called_once_with("/run/k2-unlocked/system.sock")
            self.assertEqual(json.loads(connection.sendall.call_args.args[0]),
                             {"version": 1, "method": "wifi.status"})

    def test_scan_uses_only_system_api_and_keeps_strongest_access_point(self):
        networks = [
            {"ssid": "Demo", "signal": -70, "flags": "[WPA2-PSK]"},
            {"ssid": "Demo", "signal": -40, "flags": "[WPA2-PSK]"},
            {"ssid": "Guest", "signal": -60, "flags": "[ESS]"},
        ]
        with mock.patch("system_api.socket.socket") as socket, mock.patch(
            "platform_services.threading.Thread"
        ) as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            connection = socket.return_value.__enter__.return_value
            payload = {"result": {"networks": networks}}
            connection.makefile.return_value = io.BytesIO(
                json.dumps(payload).encode() + b"\n"
            )
            wifi = Wifi()
            wifi.scan()

            socket.assert_called_once()
            connection.connect.assert_called_once_with("/run/k2-unlocked/system.sock")
            self.assertEqual(json.loads(connection.sendall.call_args.args[0]),
                             {"version": 1, "method": "wifi.scan"})
            self.assertEqual(wifi.networks, [("Demo", -40, True), ("Guest", -60, False)])
            self.assertFalse(wifi.busy)

    def test_join_failure_clears_busy_and_notifies_waiter(self):
        api = mock.Mock()
        api.call.side_effect = RuntimeError("Could not associate")
        done = mock.Mock()
        wifi = Wifi(api=api)
        with mock.patch("platform_services.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            wifi.connect("Demo", "testpass", done)
        api.call.assert_called_once_with(
            "wifi.connect", {"ssid": "Demo", "password": "testpass"}, timeout=43,
        )
        done.assert_called_once_with(False)
        self.assertFalse(wifi.busy)
        self.assertEqual(wifi.message, "Connection failed. Try again.")

    def test_join_translates_system_errors_for_the_screen(self):
        cases = {
            "invalid SSID or WPA passphrase length": "Check the network name and password, then try again.",
            "WPA passphrase must use printable ASCII": "The password contains an unsupported character.",
            "the selected Wi-Fi network did not associate": "Could not connect to this network. Try again.",
            "could not restore the previous Wi-Fi state": "Wi-Fi settings could not be restored. Restart the printer before trying again.",
            "another platform change is in progress": "Another change is in progress. Try again in a few seconds.",
            "request parameters are missing or invalid": "Could not start the connection. Try again.",
            "the local operation failed": "Connection failed. Try again.",
        }
        with mock.patch("platform_services.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            for service_error, expected in cases.items():
                with self.subTest(service_error=service_error):
                    api = mock.Mock()
                    api.call.side_effect = RuntimeError(service_error)
                    wifi = Wifi(api=api)
                    wifi.connect("Demo", "testpass")
                    self.assertEqual(wifi.message, expected)

    def test_join_reports_the_address_confirmed_by_dhcp(self):
        api = mock.Mock()
        api.call.return_value = {"connected": True, "address": "", "dhcp": "pending"}
        wifi = Wifi(api=api)
        with mock.patch("platform_services.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            wifi.connect("Demo", "testpass")
        api.call.assert_called_once()
        self.assertEqual(wifi.message, "Joined Demo; no IP address yet")
