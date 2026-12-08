"""Ethernet status is read through K2 System rather than host network commands."""

import io
import json
import unittest
from unittest import mock

import test_service  # Configures the backend import path.
from k2_system_adapter import Network


class SystemNetworkTests(unittest.TestCase):
    def test_ethernet_status_uses_system_api(self):
        api = mock.Mock()
        api.call.return_value = {"link": True, "addresses": ["fe80::1/64", "192.0.2.20/24"]}
        self.assertEqual(Network(api).status(), {
            "interfaces": {"ethernet": {"link": True, "address": "192.0.2.20"}},
        })
        api.call.assert_called_once_with("ethernet.status", timeout=2)

    def test_unavailable_api_is_distinct_from_disconnected_link(self):
        api = mock.Mock()
        api.call.side_effect = OSError("system socket unavailable")
        self.assertEqual(Network(api).status(), {"interfaces": {}})

        api.call.side_effect = None
        api.call.return_value = {"link": False, "addresses": []}
        self.assertEqual(Network(api).status(), {
            "interfaces": {"ethernet": {"link": False, "address": ""}},
        })

    def test_status_uses_socket_and_skips_invalid_addresses(self):
        payload = {"result": {
            "link": True,
            "addresses": ["fe80::12/64", "invalid", None, "192.0.2.20/24"],
        }}
        with mock.patch("system_api.socket.socket") as socket:
            connection = socket.return_value.__enter__.return_value
            connection.makefile.return_value = io.BytesIO(json.dumps(payload).encode() + b"\n")
            self.assertEqual(Network().status(), {
                "interfaces": {"ethernet": {"link": True, "address": "192.0.2.20"}},
            })
            connection.connect.assert_called_once_with("/run/k2-unlocked/system.sock")
            connection.settimeout.assert_called_once_with(2)
            self.assertEqual(
                json.loads(connection.sendall.call_args.args[0]),
                {"version": 1, "method": "ethernet.status"},
            )

    def test_link_without_ipv4_and_disconnected_stale_address(self):
        api = mock.Mock()
        api.call.return_value = {"link": True, "addresses": ["fe80::1/64"]}
        self.assertEqual(Network(api).status(), {
            "interfaces": {"ethernet": {"link": True, "address": ""}},
        })
        api.call.return_value = {"link": False, "addresses": ["192.0.2.20/24"]}
        self.assertEqual(Network(api).status(), {
            "interfaces": {"ethernet": {"link": False, "address": ""}},
        })

    def test_invalid_status_is_not_a_disconnected_link(self):
        api = mock.Mock()
        for payload in (
            {},
            {"link": "true", "addresses": []},
            {"link": True, "addresses": "192.0.2.20/24"},
        ):
            with self.subTest(payload=payload):
                api.call.return_value = payload
                self.assertEqual(Network(api).status(), {"interfaces": {}})
        api.call.side_effect = RuntimeError("Unavailable")
        self.assertEqual(Network(api).status(), {"interfaces": {}})
