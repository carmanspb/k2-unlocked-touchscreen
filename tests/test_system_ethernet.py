"""Exercise the Ethernet status adapter against the local K2 System API."""

import io
import json
import unittest
from unittest import mock

import test_service  # Configures the backend import path.
from platform_services import ethernet_status


class SystemEthernetTests(unittest.TestCase):
    def test_status_uses_system_api_and_selects_ipv4_without_cidr(self):
        payload = {
            "result": {
                "link": True,
                "addresses": ["fe80::12/64", "invalid", "192.0.2.20/24"],
            }
        }
        with mock.patch("system_api.socket.socket") as socket:
            connection = socket.return_value.__enter__.return_value
            connection.makefile.return_value = io.BytesIO(json.dumps(payload).encode() + b"\n")
            self.assertEqual(ethernet_status(), {"link": True, "address": "192.0.2.20"})
            connection.connect.assert_called_once_with("/run/k2-unlocked/system.sock")
            connection.settimeout.assert_called_once_with(2)
            self.assertEqual(
                json.loads(connection.sendall.call_args.args[0]),
                {"version": 1, "method": "ethernet.status"},
            )

    def test_connected_without_ipv4_is_distinct_from_cable_disconnected(self):
        api = mock.Mock()
        api.call.return_value = {"link": True, "addresses": ["fe80::1/64"]}
        self.assertEqual(ethernet_status(api), {"link": True, "address": ""})
        api.call.return_value = {"link": False, "addresses": ["192.0.2.20/24"]}
        self.assertEqual(ethernet_status(api), {"link": False, "address": ""})

    def test_unavailable_or_invalid_response_is_not_a_disconnected_link(self):
        api = mock.Mock()
        for payload in (
            {},
            {"link": "true", "addresses": []},
            {"link": True, "addresses": "192.0.2.20/24"},
        ):
            with self.subTest(payload=payload):
                api.call.return_value = payload
                self.assertEqual(ethernet_status(api), {})
        api.call.side_effect = RuntimeError("Unavailable")
        self.assertEqual(ethernet_status(api), {})
