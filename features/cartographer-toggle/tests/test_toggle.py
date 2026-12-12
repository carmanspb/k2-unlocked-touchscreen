"""Discovered by tests/test_cartographer_toggle.py in the normal full suite."""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import action_policy
import cartographer_toggle as feature
from test_service import Service, settings, status




import hardware_overrides


class PolicyTests(unittest.TestCase):
    def test_toggle_blocks_prints_initialization_motion_and_other_operations(self):
        base = status()
        self.assertEqual(feature.blocked(base, True, []), "")
        for state in ("printing", "paused", None):
            changed = copy.deepcopy(base)
            changed["print_stats"]["state"] = state
            self.assertTrue(
                action_policy.reason({"action": "cartographer"}, changed, True, [])
            )
        changed = dict(base, idle_timeout={"state": "Printing"})
        self.assertTrue(feature.blocked(changed, True, []))
        motors_initializing = dict(base, motor_control={"motor_ready": False})
        self.assertEqual(feature.blocked(motors_initializing, True, []), "")
        operation = {"action": "temperature", "label": "Heating", "resources": ["bed"]}
        self.assertTrue(
            action_policy.reason({"action": "cartographer"}, base, True, [operation])
        )

    def test_all_other_mutations_are_blocked_during_toggle(self):
        operation = {
            "action": "cartographer",
            "label": "Changing Cartographer",
            "resources": ["*"],
        }
        for action in action_policy.ACTIONS:
            if action in ("temperature", "fan", "preference"):
                continue
            with self.subTest(action=action):
                self.assertTrue(
                    action_policy.reason(
                        {"action": action}, status(), True, [operation]
                    )
                )

    def test_availability_cache_tracks_motor_and_motion_state(self):
        base = status()
        before = action_policy.availability_inputs(base, True, [])
        for key, value in (
            ("idle_timeout", {"state": "Printing"}),
            ("motor_control", {"motor_ready": False}),
        ):
            self.assertNotEqual(
                before,
                action_policy.availability_inputs(dict(base, **{key: value}), True, []),
            )


class ServiceTests(unittest.TestCase):
    def setUp(self):
        connected = mock.patch.object(feature, "device_connected", return_value=True)
        connected.start()
        self.addCleanup(connected.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = Path(self.tmp.name) / "native.cfg"
        config.write_text("[brand]\nmodel: Test printer\n[screen]\n[integration]\nprofile: unlocked\n")
        self.mr = mock.Mock(base="http://127.0.0.1:7125")
        self.s = Service(config, self.mr)
        self.s.status, self.s.settings, self.s.connected = status(), settings(), True
        self.enabled = False
        self.s.system.hardware = mock.Mock(side_effect=lambda name: {"enabled": self.enabled})
        self.s.system.set_hardware = mock.Mock()
        self.s.refresh_cartographer()
        self.s.fresh = mock.Mock(return_value=(status(), settings()))

    def test_missing_device_blocks_enable_before_hardware_change(self):
        with mock.patch.object(feature, "device_connected", return_value=False):
            with self.assertRaisesRegex(ValueError, "Cartographer 3D is connected properly"):
                self.s.execute({"action": "cartographer", "enabled": True, "confirm": True})
            self.assertFalse(self.s.snapshot()["cartographer_device_connected"])
        self.assertFalse(self.s.cartographer_state["enabled"])
        self.s.system.set_hardware.assert_not_called()

    def test_hardware_is_refreshed_on_every_settings_entry(self):
        config = Path(self.tmp.name) / "startup.cfg"
        config.write_text("[brand]\nmodel: Test printer\n[screen]\n[integration]\nprofile: unlocked\n")
        with mock.patch("service.K2SystemAdapter.hardware", return_value=None) as inspect:
            service = Service(config, self.mr)
            service.status, service.settings, service.connected = (
                status(),
                settings(),
                True,
            )
            for _ in range(5):
                service.snapshot()
                service.screen_snapshot()
                service.submit({"action": "view", "page": "settings"})
                service.submit({"action": "view", "page": "cartographer"})
            self.assertGreaterEqual(inspect.call_count, 18)

    def test_busy_rejection_acknowledges_without_reserving_or_starting_operation(self):
        self.s.operation_id = 7
        existing = {
            "id": 7,
            "action": "home",
            "label": "Homing",
            "resources": ["motion"],
        }
        self.s.operations[7] = existing
        with self.assertRaises(action_policy.ActionBusy):
            self.s.submit({"action": "cartographer", "enabled": True, "confirm": True})
        result = self.s.snapshot()["result"]
        self.assertEqual(result["id"], 8)
        self.assertTrue(result["rejected"])
        self.assertFalse(result["success"])
        self.assertEqual(result["action"], "cartographer")
        self.assertEqual(self.s.operations, {7: existing})
        self.assertFalse(self.s.cartographer_state["busy"])
        self.assertFalse(self.s.cartographer_state["enabled"])
        self.assertEqual(self.s.cartographer_state["error"], result["error"])
        self.s.system.set_hardware.assert_not_called()
        self.s.fresh.assert_not_called()

    def test_confirmation_and_boolean_are_required_before_mutation(self):
        for request in ({"enabled": True}, {"confirm": True, "enabled": "true"}):
            with self.assertRaises(ValueError):
                self.s.execute(dict(action="cartographer", **request))
        self.s.system.set_hardware.assert_not_called()

    def test_success_is_published_after_system_verification(self):
        def switch(name, enabled):
            self.assertTrue(self.s.snapshot()["cartographer"]["busy"])
            self.enabled = enabled

        self.s.system.set_hardware.side_effect = switch
        self.s.execute({"action": "cartographer", "enabled": True, "confirm": True})
        self.s.system.set_hardware.assert_called_once_with("cartographer", True)
        self.assertEqual(self.s.snapshot()["cartographer"],
                         {"available": True, "enabled": True, "busy": False})

    def test_failure_keeps_actual_state_and_releases_busy(self):
        self.s.system.set_hardware.side_effect = RuntimeError("restart failed")
        with self.assertRaisesRegex(RuntimeError, "restart failed"):
            self.s.execute({"action": "cartographer", "enabled": True, "confirm": True})
        state = self.s.snapshot()["cartographer"]
        self.assertFalse(state["enabled"])
        self.assertFalse(state["busy"])
        self.assertEqual(state["error"], "restart failed")

    def test_fresh_printing_status_blocks_stale_idle_request(self):
        busy = status()
        busy["print_stats"]["state"] = "printing"
        self.s.fresh.return_value = busy, settings()
        with self.assertRaises(action_policy.ActionBusy):
            self.s.execute({"action": "cartographer", "enabled": True, "confirm": True})
        self.s.system.set_hardware.assert_not_called()

    def test_missing_installation_disables_control_and_rejects_submit(self):
        self.s.system.hardware.return_value = None
        self.s.system.hardware.side_effect = None
        self.s.refresh_cartographer()
        self.assertFalse(self.s.snapshot()["cartographer"]["available"])
        with self.assertRaises(action_policy.ActionBusy):
            self.s.submit({"action": "cartographer", "enabled": True, "confirm": True})

    def test_runtime_waits_for_klipper_and_configuration(self):
        self.mr.query.side_effect = [
            dict(status(), webhooks={"state": "startup"}, motor_control={"motor_ready": False}),
            dict(status(), motor_control={"motor_ready": False}),
        ]
        self.mr.settings.return_value = {"cartographer": {}, "mcu cartographer": {}}
        with mock.patch.object(feature.time, "sleep"):
            feature.verify_runtime(self.mr, True)
        self.assertEqual(self.mr.query.call_count, 2)
        with mock.patch.object(feature.time, "monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(RuntimeError, "did not return"):
                feature.verify_runtime(self.mr, True, timeout=0.1)


class NativeToggleTests(unittest.TestCase):
    def setUp(self):
        import test_native_ui

        if not test_native_ui.BINARY.exists():
            self.skipTest("Build the native application before UI tests")
        self.ui = test_native_ui.NativeUI()
        self.ui.setUp()
        self.addCleanup(self.ui.doCleanups)
        self.data = self.ui.data
        self.data["cartographer"] = {"available": True, "enabled": False, "busy": False}
        self.data["availability"]["cartographer"] = {"enabled": True, "reason": ""}

    def test_settings_entry_is_visible_for_supported_models(self):
        for available in (False, True):
            self.data["cartographer"]["available"] = available
            items, _ = self.ui.render("hardware", data=self.data)
            rows = [i for i in items if i["action"] == "route:cartographer"]
            self.assertTrue(rows)
            if rows:
                self.assertLessEqual(rows[0]["rect"][1] + rows[0]["rect"][3], 480)

    def test_disabled_control_never_opens_confirmation(self):
        self.data["availability"]["cartographer"] = {
            "enabled": False,
            "reason": "Unavailable during printing",
        }
        items, commands = self.ui.render("cartographer", data=self.data)
        toggle = next(i for i in items if i["action"] == "hardware_preview:cartographer")
        self.assertTrue(toggle["enabled"])
        self.assertEqual(commands, [])

    def test_missing_device_shows_guidance_and_keeps_toggle_off(self):
        self.data["cartographer_device_connected"] = False
        items, commands = self.ui.render(
            "cartographer", ["hardware_preview:cartographer"], self.data
        )
        self.assertEqual(commands, [])
        self.assertIn("close", {item["action"] for item in items})
        self.assertFalse(self.data["cartographer"]["enabled"])
        items, _ = self.ui.render(
            "cartographer", ["hardware_preview:cartographer", "close"], self.data
        )
        self.assertFalse(any(item["action"] == "hardware_preview:apply" for item in items))

    def test_cancel_keeps_state_and_confirmation_sends_exactly_once(self):
        _, commands = self.ui.render(
            "cartographer", ["cartographer_toggle", "close"], self.data
        )
        self.assertEqual(commands, [])
        for enabled in (True, False):
            self.data["cartographer"]["enabled"] = enabled
            items, commands = self.ui.render(
                "cartographer",
                ["cartographer_toggle", "confirmed", "confirmed"],
                self.data,
            )
            self.assertEqual(
                commands,
                [{"action": "cartographer", "enabled": not enabled, "confirm": True}],
            )
            self.assertEqual(items, [])  # Operation screen has no actionable controls.

    def test_expected_disconnect_stays_on_operation_screen_and_returns_to_setting(self):
        steps = ["cartographer_toggle", "confirmed"]
        lost = copy.deepcopy(self.data)
        lost["connected"] = False
        lost["status"]["webhooks"]["state"] = "startup"
        lost["cartographer"].update(busy=True, desired=True)
        items, _ = self.ui.render(
            "cartographer", steps + [{"snapshot": lost}], self.data
        )
        self.assertEqual(items, [])  # No generic recovery/restart buttons.
        ready = copy.deepcopy(self.data)
        ready["cartographer"]["enabled"] = True
        ready["printer_generation"] = 1
        ready["results"] = [{"id": 1, "action": "cartographer", "success": True}]
        ready["result"] = ready["results"][0]
        items, _ = self.ui.render(
            "cartographer", steps + [{"snapshot": lost}, {"snapshot": ready}], self.data
        )
        self.assertTrue(any(i["action"] == "hardware_preview:cartographer" for i in items))
        self.assertFalse(any(i["action"] == "open_files" for i in items))

    def test_rejected_request_immediately_restores_settings_controls(self):
        rejected = copy.deepcopy(self.data)
        rejected["status"]["print_stats"]["state"] = "printing"
        rejected["availability"]["cartographer"] = {
            "enabled": False,
            "reason": "Unavailable during printing",
        }
        rejected["cartographer"]["error"] = "Unavailable during printing"
        rejected["results"] = [
            {
                "id": 1,
                "action": "cartographer",
                "success": False,
                "rejected": True,
                "error": "Unavailable during printing",
            }
        ]
        rejected["result"] = rejected["results"][0]
        items, commands = self.ui.render(
            "cartographer",
            ["cartographer_toggle", "confirmed", {"snapshot": rejected}],
            self.data,
        )
        toggle = next(i for i in items if i["action"] == "hardware_preview:cartographer")
        self.assertTrue(toggle["enabled"])
        self.assertTrue(any(i["action"] == "back" for i in items))
        self.assertEqual(
            commands, [{"action": "cartographer", "enabled": True, "confirm": True}]
        )

    def test_unrelated_connection_loss_still_has_normal_recovery(self):
        lost = copy.deepcopy(self.data)
        lost["connected"] = False
        items, _ = self.ui.render("cartographer", [{"snapshot": lost}], self.data)
        actions = {i["action"] for i in items}
        self.assertTrue({"route:home", "route:settings", "route:printer_status"} <= actions)
        self.assertFalse(any(action.startswith("restart:") for action in actions))

    def test_failed_operation_has_specific_recovery_and_timeout_is_bounded(self):
        failed = copy.deepcopy(self.data)
        failed["connected"] = False
        failed["cartographer"]["error"] = "Test restart failure"
        failed["results"] = [{"id": 1, "action": "cartographer", "success": False}]
        failed["result"] = failed["results"][0]
        steps = ["cartographer_toggle", "confirmed"]
        items, _ = self.ui.render(
            "cartographer", steps + [{"snapshot": failed}], self.data
        )
        self.assertTrue(any(i["action"] == "cartographer_dismiss" for i in items))
        lost = copy.deepcopy(self.data)
        lost["connected"] = False
        lost["cartographer"].update(busy=True, desired=True)
        items, _ = self.ui.render(
            "cartographer",
            steps + [{"snapshot": lost}, {"advance_ms": 240001}],
            self.data,
        )
        self.assertTrue(any(i["action"] == "cartographer_dismiss" for i in items))


class PackagingTests(unittest.TestCase):
    def test_feature_runtime_is_fingerprinted_but_tests_and_docs_are_not(self):
        import test_package_installation as packaging

        fixture = packaging.PackageChecks()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        folder = fixture.source / "features/cartographer-toggle"
        (folder / "tests").mkdir(parents=True)
        (folder / "cartographer_toggle.py").write_text("# runtime")
        (folder / "cartographer_toggle.c").write_text("/* renderer */")
        (folder / "tests/test_toggle.py").write_text("# tests")
        (folder / "README.md").write_text("documentation")
        inputs = packaging.package_check.source_inputs(fixture.source)
        self.assertIn(
            "touchscreen/features/cartographer-toggle/cartographer_toggle.py", inputs
        )
        self.assertIn(
            "touchscreen/features/cartographer-toggle/cartographer_toggle.c", inputs
        )
        self.assertFalse(
            any("/tests/" in name or name.endswith("README.md") for name in inputs)
        )


class SocketRejectionTests(unittest.TestCase):
    def test_stale_idle_toggle_gets_rejection_through_real_socket_handler(self):
        import test_state_updates

        for scenario in ("printing", "movement", "operation"):
            with self.subTest(scenario=scenario):
                fixture = test_state_updates.StateUpdates()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                service = fixture.s
                service.cartographer_state = {
                    "available": True,
                    "enabled": False,
                    "busy": False,
                }
                peer, reader, baseline = fixture.connect()
                self.assertTrue(baseline["availability"]["cartographer"]["enabled"])
                with service.lock:
                    if scenario == "printing":
                        service.status = dict(
                            service.status, print_stats={"state": "printing"}
                        )
                    elif scenario == "movement":
                        service.status = dict(
                            service.status, idle_timeout={"state": "Printing"}
                        )
                    else:
                        service.operations[3] = {
                            "id": 3,
                            "action": "home",
                            "resources": ["motion"],
                            "label": "Homing",
                        }
                        service.operation_id = 3
                    service.changed()
                with mock.patch.object(service, "execute") as execute:
                    peer.sendall(
                        b'{"action":"cartographer","enabled":true,"confirm":true}\n'
                    )
                    for _ in range(5):
                        patch = json.loads(reader.readline())
                        result = patch.get("set", patch).get("result")
                        if result and result.get("rejected"):
                            break
                    else:
                        self.fail("Backend did not acknowledge the rejected toggle")
                    self.assertFalse(result["success"])
                    self.assertEqual(result["action"], "cartographer")
                    self.assertTrue(result["error"])
                    self.assertFalse(service.cartographer_state["busy"])
                    execute.assert_not_called()
