"""Ethernet status is read through K2 System rather than host network commands."""

import unittest
from unittest import mock

import test_service  # Configures the backend import path.
from platform_services import Network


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
