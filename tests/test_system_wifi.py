"""Exercise the touchscreen Wi-Fi adapter without modifying host networking."""

import io
import json
import unittest
from unittest import mock

import test_service  # Configures the backend import path.
from k2_system_adapter import Wifi
from system_api import SystemAPI, SystemAPIError


class SystemWifiTests(unittest.TestCase):
    def test_system_api_marks_service_errors(self):
        with mock.patch("system_api.socket.socket") as socket:
            connection = socket.return_value.__enter__.return_value
            connection.makefile.return_value = io.BytesIO(
                b'{"error":{"code":"not_connected","message":"Could not connect to this network. Try again."}}\n'
            )
            with self.assertRaises(SystemAPIError) as error:
                SystemAPI().call("wifi.connect", {"ssid": "Demo", "password": "short"})
        self.assertEqual(str(error.exception), "Could not connect to this network. Try again.")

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
            "k2_system_adapter.threading.Thread"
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
        api.call.side_effect = SystemAPIError("Could not connect to this network. Try again.", "not_connected")
        done = mock.Mock()
        wifi = Wifi(api=api)
        with mock.patch("k2_system_adapter.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            wifi.connect("Demo", "testpass", done)
        api.call.assert_called_once_with(
            "wifi.connect", {"ssid": "Demo", "password": "testpass"}, timeout=43,
        )
        done.assert_called_once_with(False)
        self.assertFalse(wifi.busy)
        self.assertEqual(wifi.message, "Could not connect to this network. Try again.")

    def test_join_hides_local_transport_error(self):
        api = mock.Mock()
        api.call.side_effect = OSError("private socket path")
        wifi = Wifi(api=api)
        with mock.patch("k2_system_adapter.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            wifi.connect("Demo", "testpass")
        self.assertEqual(wifi.message, "K2 System is unavailable. Try again in a moment.")

    def test_join_reports_the_address_confirmed_by_dhcp(self):
        api = mock.Mock()
        api.call.return_value = {"connected": True, "address": "", "dhcp": "pending"}
        wifi = Wifi(api=api)
        with mock.patch("k2_system_adapter.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            wifi.connect("Demo", "testpass")
        api.call.assert_called_once()
        self.assertEqual(wifi.message, "Joined Demo; no IP address yet")
