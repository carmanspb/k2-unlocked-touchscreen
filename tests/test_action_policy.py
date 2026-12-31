"""Resource ownership, independent actions, and stale/double tap protection."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import threading
import time
import unittest
from unittest import mock

import action_policy
import test_service


class PolicyTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_settings_menu_availability_tracks_native_print_lifecycle(self):
        for fields in (
            {"virtual_sdcard": {"is_active": True}},
            {"print_stats": {"state": "printing"}},
            {"print_stats": {"state": "paused"}},
            {"pause_resume": {"is_paused": True}},
            {"print_watch": {"startup_retry_pending": True}},
            {"print_watch": {"no_extrusion_prompt_active": True}},
            {"print_watch": {"print_active": True}},
            {"idle_timeout": {"state": "Printing"}},
            {"box": {"filament_prompt": {"kind": "insert", "start": True, "ready": False}}},
            {"box": {"filament_prompt": {"kind": "pull", "start": False}}},
            {"box": {"operation": {"state": "running"}}},
            {"box_api": {"active_request_id": "load-request"}},
            {"k2_cfs": {"change_pending": True}},
        ):
            with self.subTest(fields=fields):
                self.s.status = test_service.status()
                self.s.status.update(fields)
                available = self.s.snapshot()["availability"]
                for key in action_policy.SETTINGS_KEYS:
                    self.assertFalse(available[key]["enabled"], key)
                    self.assertEqual(available[key]["reason"], action_policy.SETTINGS_IDLE_REASON)
                self.assertTrue(available["cancel"]["enabled"])
        self.s.status = test_service.status()
        for name in ("start", "cancel", "resume", "plr", "load", "unload", "rfid_refresh",
                     "home", "calibrate", "hardware_apply"):
            operation = {"action": name, "resources": list(action_policy.ACTIONS[name].resources), "label": name}
            available = action_policy.availability(self.s.status, True, [operation])
            for key in action_policy.SETTINGS_KEYS:
                self.assertFalse(available[key]["enabled"])
        for state in ("standby", "complete", "cancelled"):
            self.s.status["print_stats"]["state"] = state
            for key in action_policy.SETTINGS_KEYS:
                self.assertTrue(self.s.snapshot()["availability"][key]["enabled"])
        self.s.status["print_stats"]["state"] = "printing"
        self.s.connected = False
        available = self.s.snapshot()["availability"]
        self.assertFalse(available["hardware_settings"]["enabled"])
        self.assertTrue(available["software_updates"]["enabled"])

    def test_native_job_ownership_blocks_machine_and_preserves_other_files(self):
        self.state["print_stats"]["filename"] = "active.gcode"
        self.state["virtual_sdcard"] = {"is_active": True}
        available = action_policy.availability(self.state, True, ())
        for key in ("start", "review_mapping", "jog:X", "position:Z", "home", "load", "unload",
                    "rfid_refresh", "delete_file_current", "hardware_settings", "software_updates"):
            self.assertFalse(available[key]["enabled"], key)
        for key in ("file", "delete_file", "temperature:extruder", "light", "wifi_scan", "restart"):
            self.assertTrue(available[key]["enabled"], key)
        self.state["virtual_sdcard"] = {"is_active": False}
        self.state["print_stats"]["state"] = "cancelled"
        cancel = {"action": "cancel", "resources": ["interrupt"], "label": "Stopping print"}
        available = action_policy.availability(self.state, True, (cancel,))
        for key in ("start", "jog:X", "temperature:extruder", "delete_file_current"):
            self.assertFalse(available[key]["enabled"], key)
        self.assertTrue(available["delete_file"]["enabled"])
        start = {"action": "start", "resources": ["file:next.gcode"], "label": "Starting print"}
        available = action_policy.availability(self.state, True, (start,))
        self.assertFalse(available["delete_file_starting"]["enabled"])
        self.assertTrue(available["delete_file"]["enabled"])
        available = action_policy.availability(self.state, True, (), starting_file="next.gcode")
        for key in ("delete_file_starting", "start", "review_mapping", "jog:X", "hardware_settings", "software_updates"):
            self.assertFalse(available[key]["enabled"], key)
        self.assertTrue(available["delete_file"]["enabled"])
        # Deferred action was admitted before the job started; fresh status
        # rejects it using the exact same policy, without dispatching motion.
        self.s.status["print_stats"]["state"] = "standby"
        self.state["virtual_sdcard"] = {"is_active": True}
        with self.assertRaisesRegex(action_policy.ActionBusy, "Unavailable during printing"):
            self.s.execute({"action":"jog","axis":"X","value":1})
        self.mr.run_gcode.assert_not_called()

    def test_cfs_startup_blocks_only_dependent_actions_and_rechecks_on_execution(self):
        self.s.wake_screen = mock.Mock()
        self.assertTrue(self.s.screen_snapshot()["availability"]["start"]["enabled"])
        self.s.merge_status({"box": {"cfs_ready": False, "startup_phase": "discovering"}})
        pending = self.s.screen_snapshot()["availability"]
        for key in ("start", "load", "unload", "extrude", "rfid_refresh", "resume",
                    "slot_save", "slot_clear"):
            self.assertFalse(pending[key]["enabled"], key)
            self.assertEqual(pending[key]["reason"], "Waiting for CFS", key)
        self.assertEqual(action_policy.reason({"action": "plr"}, self.s.status, True, ()), "Waiting for CFS")
        for key in ("jog:X", "home", "calibrate", "temperature:heater_bed",
                    "temperature:extruder", "cancel", "pause", "home_files"):
            self.assertTrue(pending[key]["enabled"], key)
        self.s.merge_status({"box": {"data_ready": True, "startup_phase": "initializing"}})
        self.assertFalse(self.s.screen_snapshot()["availability"]["start"]["enabled"])
        self.s.merge_status({"box": {"startup_phase": "error", "startup_error": "CFS 2 offline"}})
        self.assertEqual(self.s.screen_snapshot()["availability"]["start"]["reason"], "CFS 2 offline")
        self.s.merge_status({"box": {"cfs_ready": True, "startup_phase": "ready",
                                     "startup_error": None, "boxes": []}})
        self.assertTrue(self.s.screen_snapshot()["availability"]["start"]["enabled"])
        self.state["box"] = {"cfs_ready": False, "startup_phase": "initializing"}
        for request in ({"action": "start", "path": "part.gcode"},
                        {"action": "slot_save", "slot": "E", "record": {}},
                        {"action": "slot_clear", "slot": "E", "confirm": True}):
            with self.assertRaisesRegex(action_policy.ActionBusy, "Waiting for CFS"):
                self.s.execute(request)
        self.mr.run_gcode.assert_not_called()

    def test_verified_partial_cfs_unload_is_only_startup_exemption(self):
        # A known physical path is still in the CFS but not in the printhead.
        fault = {
            "cfs_ready": False, "startup_phase": "error",
            "startup_error": "CFS 1 buffer overtravel",
            "partial_unload_available": False, "data_ready": True,
            "loaded_slot": 0, "filament_detected": False,
            "boxes": [{"address": 1, "online": True, "slots": [0, 1, 2, 3]}],
            "slots": [{"index": 0, "present": True}, {"index": 16, "external": True}],
        }
        sensor = "filament_switch_sensor filament_sensor"
        self.state[sensor]["filament_detected"] = False
        self.state["box"] = dict(fault)
        self.s.merge_status({"box": fault, sensor: self.state[sensor]})
        self.assertFalse(self.s.screen_snapshot()["availability"]["unload"]["enabled"])

        # A status-only eligibility change must also refresh cached availability.
        self.state["box"]["partial_unload_available"] = True
        self.s.merge_status({"box": {"partial_unload_available": True}})
        available = self.s.screen_snapshot()["availability"]
        self.assertTrue(available["unload"]["enabled"])
        for key in ("start", "resume", "plr", "load", "extrude", "rfid_refresh",
                    "slot_save", "slot_clear", "slot_save:1A"):
            self.assertFalse(available[key]["enabled"], key)

        # The existing unload adapter uses the native API and loaded-path selector.
        def reply(path, body=None):
            if path.endswith("/info"):
                return {"ok": True, "api_version": 1, "backend_ready": True,
                        "session_id": "session", "next_request_id": "session:1",
                        "topology": "current", "capabilities": {"operations": ["unload"]}}
            self.assertTrue(path.endswith("/submit"))
            return {"ok": True, "api_version": 1,
                    "operation": {"terminal": True, "state": "succeeded"}}
        self.mr.request.side_effect = reply
        self.s.execute({"action": "unload"})
        self.assertEqual(self.mr.request.call_count, 2)
        sent = self.mr.request.call_args.args[1]["request"]
        self.assertEqual(sent["operation"], "unload")
        self.assertEqual(sent["slot"], "loaded")
        self.mr.run_gcode.assert_not_called()

        # Fresh execution must reject revoked or missing eligibility before API submission.
        for unavailable in (False, None, 1, "true"):
            self.mr.request.reset_mock()
            self.state["box"]["partial_unload_available"] = unavailable
            with self.assertRaisesRegex(action_policy.ActionBusy, "buffer overtravel"):
                self.s.execute({"action": "unload"})
            self.mr.request.assert_not_called()
        self.state["box"]["partial_unload_available"] = True
        self.s.merge_status({"box": {"partial_unload_available": True}})
        del self.state["box"]["partial_unload_available"]
        with self.assertRaisesRegex(action_policy.ActionBusy, "buffer overtravel"):
            self.s.execute({"action": "unload"})
        self.mr.request.assert_not_called()
        self.s.merge_status({"box": {"partial_unload_available": False}})
        self.assertFalse(self.s.screen_snapshot()["availability"]["unload"]["enabled"])

    def test_partial_unload_preserves_idle_readiness_and_operation_guards(self):
        status = test_service.status()
        status["box"] = {"cfs_ready": False, "startup_phase": "error",
                         "startup_error": "CFS 1 buffer overtravel",
                         "partial_unload_available": True}
        request = {"action": "unload"}
        self.assertFalse(action_policy.reason(request, status, True, ()))
        for state in ("printing", "paused"):
            status["print_stats"]["state"] = state
            self.assertTrue(action_policy.reason(request, status, True, ()))
        status["print_stats"]["state"] = "standby"
        self.assertTrue(action_policy.reason(request, status, True, (), starting_file="next.gcode"))
        status["virtual_sdcard"] = {"is_active": True}
        self.assertTrue(action_policy.reason(request, status, True, ()))
        status["virtual_sdcard"] = {"is_active": False}
        self.assertTrue(action_policy.reason(request, status, False, ()))
        op = {"action": "unload", "resources": list(action_policy.ACTIONS["unload"].resources),
              "label": "Unloading filament"}
        self.assertTrue(action_policy.reason(request, status, True, (op,)))

    def test_bed_inspection_refreshes_printer_control_availability(self):
        ready = self.s.snapshot()["availability"]
        self.s.status["bed_inspection"] = {"blocked": True, "reason": "Bed debris detected"}
        blocked = self.s.snapshot()["availability"]
        for key in ("home", "home_files", "temperature:heater_bed", "fan:part",
                    "light", "preference:cfs_auto_refill", "dxc2"):
            self.assertFalse(blocked[key]["enabled"], key)
        self.assertTrue(blocked["preference:brightness"]["enabled"])
        self.assertTrue(blocked["wifi_scan"]["enabled"])
        self.s.status["bed_inspection"]["blocked"] = False
        self.assertEqual(self.s.snapshot()["availability"], ready)

    # Inherit fixture setup only; do not rerun the ServiceTests methods here.
    def test_contract_covers_controls_and_has_required_fields(self):
        for request in action_policy.controls().values():
            spec = action_policy.describe(request)
            self.assertTrue(spec.label)
            self.assertIsInstance(spec.resources, frozenset)
            self.assertIsInstance(spec.idle_only, bool)
        with self.assertRaises(ValueError):
            action_policy.describe({"action": "raw_gcode"})

    def test_calibration_blocks_wizard_and_save_configuration(self):
        for action,kind in (('calibrate','home'),('calibrate','tilt'),('calibrate','mesh'),
                            ('calibrate','shaper'),('calibrate','belt'),('calibrate','cutter'),
                            ('calibration_result',''),('screw_wizard','')):
            spec=action_policy.describe({'action':action})
            operation={'action':action,'kind':kind,'label':spec.label,'resources':list(spec.resources)}
            available=action_policy.availability(self.s.status,True,[operation])
            self.assertFalse(available['screw_wizard']['enabled'],(action,kind))
            self.assertFalse(available['save_config']['enabled'],(action,kind))
        available=action_policy.availability(self.s.status,True,[])
        self.assertTrue(available['screw_wizard']['enabled'])
        self.assertTrue(available['save_config']['enabled'])

    def test_busy_machine_rejects_conflicts_but_accepts_independent_controls(self):
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def run(command):
            if command.startswith("G28"):
                started.set()
                release.wait(3)
                finished.set()

        self.mr.run_gcode.side_effect = run
        try:
            self.s.submit({"action": "home", "axis": "XY"})
            self.assertTrue(started.wait(1))
            availability = self.s.snapshot()["availability"]
            self.assertFalse(availability["jog"]["enabled"])
            self.assertFalse(availability["temperature:extruder"]["enabled"])
            self.assertFalse(availability["fan:part"]["enabled"])
            self.assertTrue(availability["temperature:heater_bed"]["enabled"])
            self.assertTrue(availability["fan:exhaust"]["enabled"])
            with self.assertRaises(action_policy.ActionBusy):
                self.s.submit({"action": "load", "slot": "B"})
            with self.assertRaises(action_policy.ActionBusy):
                self.s.submit({"action": "jog", "axis": "X", "value": 1})
            self.s.submit(
                {"action": "temperature", "heater": "heater_bed", "value": 40}
            )
            deadline = time.monotonic() + 1
            while not self.s.results and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(self.s.results)
            self.assertEqual(self.s.operation["action"], "home")
            self.s.submit({"action": "restart", "confirm": True})
            deadline = time.monotonic() + 1
            while not self.mr.request.called and time.monotonic() < deadline:
                time.sleep(0.01)
            self.mr.request.assert_called_with("/printer/restart", {})
        finally:
            release.set()
            finished.wait(1)
            deadline = time.monotonic() + 1
            while self.s.operations and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertFalse(self.s.operations)
        results = list(self.s.results)
        self.assertEqual(
            {r["action"] for r in results}, {"home", "temperature", "restart"}
        )
        self.assertEqual(len({r["id"] for r in results}), 3)
        self.assertTrue(self.s.snapshot()["availability"]["jog"]["enabled"])

    def test_filament_owns_only_needed_resources(self):
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "load", "slot": "B"})
            available = self.s.snapshot()["availability"]
            for key in (
                "load",
                "unload",
                "home",
                "slot_save",
                "start",
                "temperature:extruder",
                "fan:part",
                "preference:cfs_auto_refill",
            ):
                self.assertFalse(available[key]["enabled"], key)
            for key in (
                "light",
                "temperature:heater_bed",
                "temperature:chamber",
                "fan:side",
                "fan:exhaust",
                "preference:accent",
                "wifi_scan",
            ):
                self.assertTrue(available[key]["enabled"], key)
            self.s.submit({"action": "preference", "key": "accent", "value": "#3d8bfd"})
            with self.assertRaises(action_policy.ActionBusy):
                self.s.submit({"action": "timezone", "name": "Europe/Athens"})

    def test_external_pause_allows_only_guarded_xy_motion(self):
        self.state["print_stats"] = {"state": "paused"}
        self.state["toolhead"]["homed_axes"] = "xyz"
        watch = self.state["print_watch"] = {}
        for ready in (False, True):
            watch["paused_service"] = "xy" if ready else "unavailable"
            controls = action_policy.availability(self.state, True, ())
            for key in ("jog:X", "position:Y", "move_step"):
                self.assertEqual(controls[key]["enabled"], ready, key)
            for key in ("jog:Z", "home", "motors", "extrude"):
                self.assertFalse(controls[key]["enabled"], key)
        self.s.execute({"action": "jog", "axis": "Y", "value": 1})
        self.assertTrue(self.mr.run_gcode.call_args.args[0].startswith(
            "PRINT_WATCH_SERVICE_MOVE AXIS=Y "))

    def test_ordinary_pause_services_have_the_same_admission_for_cfs_and_external(self):
        self.state["print_stats"] = {"state": "paused"}
        self.state["toolhead"]["homed_axes"] = "xyz"
        self.state["extruder"] = {"can_extrude": True, "temperature": 210.}
        for fitted in (False, True):
            self.state["k2_cfs"]["fitted"] = fitted
            for ready in (False, True):
                with self.subTest(fitted=fitted, ready=ready):
                    self.state["print_watch"] = {"paused_service": "motion" if ready else "unavailable"}
                    controls = action_policy.availability(self.state, True, ())
                    for key in ("jog:X", "position:Y", "move_step", "extrude"):
                        self.assertEqual(controls[key]["enabled"], ready, key)
                    for key in ("jog:Z", "position:Z", "home", "motors", "temperature:heater_bed"):
                        self.assertFalse(controls[key]["enabled"], key)
                    self.assertTrue(controls["temperature:extruder"]["enabled"])
            self.s.execute({"action": "jog", "axis": "X", "value": 1})
            self.assertTrue(self.mr.run_gcode.call_args.args[0].startswith(
                "PRINT_WATCH_SERVICE_MOVE AXIS=X "))
            self.s.execute({"action": "extrude", "value": 1})
            self.assertTrue(self.mr.run_gcode.call_args.args[0].startswith(
                "PRINT_WATCH_SERVICE_EXTRUDE LENGTH=1"))

    def test_failed_print_and_terminal_cfs_pause_share_settled_service_controls(self):
        self.state["print_stats"] = {"state": "paused"}
        self.state["toolhead"]["homed_axes"] = "xyz"
        self.state["extruder"] = {"can_extrude": True, "temperature": 210.}
        self.state["k2_cfs"]["print_locked_slots"] = []
        for failed_cfs in (False, True):
            self.state["box"] = ({"operation": {"state": "failed"}, "recovery": {"blocked": True}}
                                 if failed_cfs else {})
            for capability in ("unavailable", "xy", "motion"):
                self.state["print_watch"] = {"failed_prompt_active": not failed_cfs,
                                               "paused_service": capability}
                controls = action_policy.availability(self.state, True, ())
                for key in ("jog:X", "position:Y", "move_step"):
                    self.assertEqual(controls[key]["enabled"], capability != "unavailable", key)
                for key in ("extrude", "temperature:extruder"):
                    self.assertEqual(controls[key]["enabled"], capability == "motion", key)
                for key in ("jog:Z", "position:Z", "home", "motors", "temperature:heater_bed"):
                    self.assertFalse(controls[key]["enabled"], key)
                if failed_cfs:
                    for key in ("load", "unload", "rfid_refresh", "slot_save:B", "slot_clear:B"):
                        self.assertFalse(controls[key]["enabled"], key)
                self.assertTrue(controls["resume"]["enabled"])
            self.s.execute({"action": "extrude", "value": -1})
            self.assertTrue(self.mr.run_gcode.call_args.args[0].startswith("PRINT_WATCH_SERVICE_EXTRUDE LENGTH=-1"))
        previous = action_policy.availability_inputs(self.state, True, ())
        self.state["box"]["recovery"]["blocked"] = False
        self.assertNotEqual(previous, action_policy.availability_inputs(self.state, True, ()))
        self.assertTrue(action_policy.availability(self.state, True, ())["slot_save:B"]["enabled"])

    def test_manual_attendance_uses_only_authoritative_yielded_service(self):
        self.state["print_stats"] = {"state": "standby"}
        self.state["toolhead"]["homed_axes"] = "xyz"
        self.state["extruder"] = {"can_extrude": True, "temperature": 210.}
        self.state["k2_cfs"]["change_pending"] = True
        owner = {"action": "load", "resources": ["motion", "filament", "nozzle"],
                 "label": "Loading filament"}
        cases = (
            {"filament_prompt": {"kind": "insert", "start": True, "title": "Insert filament", "detail": "Insert filament.", "ready": True}},
            {"operation": {"state": "running", "steps": [{"name": "insert", "state": "active"}]}},
            {"operation": {"state": "running", "steps": [{"name": "pull", "state": "active"}]}},
        )
        for box in cases:
            self.state["box"] = box
            for capability in ("unavailable", "xy", "motion"):
                with self.subTest(box=box, capability=capability):
                    self.state["print_watch"] = {"paused_service": capability}
                    available = action_policy.availability(self.state, True, (owner,))
                    for key in ("jog:X", "position:Y", "move_step"):
                        self.assertEqual(available[key]["enabled"], capability != "unavailable", key)
                    for key in ("extrude", "temperature:extruder"):
                        self.assertEqual(available[key]["enabled"], capability == "motion", key)
                    for key in ("jog:Z", "position:Z", "home", "motors",
                                "temperature:heater_bed", "temperature:chamber",
                                "start", "unload", "calibrate", "tune:z", "tune:z_offset"):
                        self.assertFalse(available[key]["enabled"], key)
        self.state["box"] = cases[0]
        self.state["print_watch"] = {"paused_service": "motion"}
        self.s.execute({"action": "jog", "axis": "X", "value": 1})
        self.assertTrue(self.mr.run_gcode.call_args.args[0].startswith("PRINT_WATCH_SERVICE_MOVE "))
        self.s.execute({"action": "extrude", "value": 1})
        self.assertTrue(self.mr.run_gcode.call_args.args[0].startswith("PRINT_WATCH_SERVICE_EXTRUDE "))
        self.state["print_watch"]["paused_service"] = "unavailable"
        with self.assertRaises(action_policy.ActionBusy):
            self.s.execute({"action": "jog", "axis": "X", "value": 1})
        self.state["print_watch"]["paused_service"] = "motion"
        other = {"action": "jog", "resources": ["motion"], "label": "Moving"}
        self.assertFalse(action_policy.availability(self.state, True, (owner, other))["jog:X"]["enabled"])
        self.state["box"] = {"operation": {"state": "running", "steps": [{"name": "load", "state": "active"}]}}
        self.assertFalse(action_policy.availability(self.state, True, (owner,))["jog:X"]["enabled"])
        self.state["print_stats"]["state"] = "printing"
        self.state["box"] = cases[0]
        self.assertFalse(action_policy.availability(self.state, True, (owner,))["jog:X"]["enabled"])

    def test_home_resume_and_service_requests_cannot_overtake_each_other(self):
        self.state["print_stats"] = {"state": "paused"}
        self.state["toolhead"]["homed_axes"] = "xyz"
        self.state["extruder"] = {"can_extrude": True, "temperature": 210.}
        self.state["print_watch"] = {"paused_service": "motion"}
        self.s.merge_status(self.state)
        for action, resource in (("jog", "motion"), ("extrude", "filament"),
                                 ("temperature", "nozzle")):
            op = {"id": 5, "action": action, "heater": "extruder",
                  "resources": [resource], "label": "Service", "started": 0}
            self.s.operations[5] = op
            available = action_policy.availability(self.state, True, (op,))
            self.assertFalse(available["resume"]["enabled"], action)
            self.assertTrue(available["cancel"]["enabled"], action)
            with self.assertRaisesRegex(action_policy.ActionBusy, "service action"):
                self.s.submit({"action": "resume"})
            with self.assertRaisesRegex(action_policy.ActionBusy, "service action"):
                self.s.execute({"action": "resume"})
        self.s.operations.clear()
        self.mr.run_gcode.assert_not_called()
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "resume"})
        available = action_policy.availability(self.state, True, self.s.operations.values())
        for key in ("jog:X", "position:Y", "extrude", "temperature:extruder"):
            self.assertFalse(available[key]["enabled"], key)

    def test_live_z_tune_only_during_active_print(self):
        self.state["print_stats"] = {"state": "paused"}
        self.state["gcode_move"].update(speed_factor=1., extrude_factor=1., homing_origin=[0, 0, 0])
        for key in ("z", "z_offset"):
            request = {"action": "tune", "key": key, "value": .01}
            self.assertFalse(action_policy.availability(self.state, True, ())["tune:" + key]["enabled"])
            with self.assertRaisesRegex(action_policy.ActionBusy, "Z offset"):
                self.s.execute(request)
        self.assertTrue(action_policy.availability(self.state, True, ())["tune"]["enabled"])
        self.mr.run_gcode.assert_not_called()
        self.state["print_stats"]["state"] = "printing"
        available = action_policy.availability(self.state, True, ())
        for key in ("z", "z_offset"):
            self.assertTrue(available["tune:" + key]["enabled"])
            self.s.execute({"action": "tune", "key": key, "value": .01})
            self.assertIn("SET_GCODE_OFFSET", self.mr.run_gcode.call_args.args[0])

    def test_submitted_attendance_move_cannot_become_an_ordinary_jog(self):
        self.state["print_stats"] = {"state": "standby"}
        self.state["toolhead"]["homed_axes"] = "xyz"
        self.state["box"] = {"operation": {"state": "running",
            "steps": [{"name": "pull", "state": "active"}]}}
        self.state["print_watch"] = {"paused_service": "motion"}
        self.s.merge_status(self.state)
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "jog", "axis": "X", "value": 1})
        queued = thread.call_args.kwargs["args"][0]
        self.assertTrue(queued["_service_context"])
        self.state["box"] = {"operation": None}
        with self.assertRaisesRegex(action_policy.ActionBusy, "service has ended"):
            self.s.execute(queued)
        self.mr.run_gcode.assert_not_called()

    def test_no_extrusion_pause_allows_only_clearance_checked_service_controls(self):
        self.state["print_stats"] = {"state": "paused"}
        self.state["toolhead"]["homed_axes"] = "xyz"
        watch = self.state["print_watch"] = {"no_extrusion_prompt_active": True}
        commands = ("jog:X", "jog:Y", "position:X", "position:Y", "extrude", "move_step")
        for ready in (False, True):
            watch["paused_service"] = "motion" if ready else "unavailable"
            available = action_policy.availability(self.state, True, ())
            for key in commands:
                self.assertEqual(available[key]["enabled"], ready, key)
            for key in ("jog:Z", "position:Z", "home", "motors", "temperature:heater_bed"):
                self.assertFalse(available[key]["enabled"], key)
            self.assertTrue(available["temperature:extruder"]["enabled"])
        watch["no_extrusion_prompt_active"] = False
        watch["paused_service"] = "unavailable"
        with self.assertRaises(action_policy.ActionBusy):
            self.s.execute({"action": "jog", "axis": "X", "value": 1})
        watch["no_extrusion_prompt_active"] = True
        watch["paused_service"] = "motion"
        with self.assertRaises(action_policy.ActionBusy):
            self.s.execute({"action": "jog", "axis": "Z", "value": 1})
        self.mr.run_gcode.assert_not_called()
        self.s.execute({"action": "jog", "axis": "X", "value": 1})
        self.assertTrue(self.mr.run_gcode.call_args.args[0].startswith(
            "PRINT_WATCH_SERVICE_MOVE AXIS=X "))

    def test_reader_changes_invalidate_controls_and_block_stale_requests(self):
        self.s.status["filament_switch_sensor filament_sensor"]["filament_detected"] = False
        request = {"action": "rfid_refresh", "slot": "1A"}
        self.s.wake_screen = mock.Mock()
        for reading, preload, locked in ((False, False, False), (True, False, True),
                                         (False, True, True), (False, False, False)):
            self.s.merge_status({"box": {
                "data_ready": True, "rfid_insert_reading_enabled": True,
                "boxes": [{"slots": [0, 1], "state": "PRELOAD" if preload else "IDLE"}],
                "slots": [{"index": 0, "present": True},
                          {"index": 1, "present": True, "rfid_reading": reading,
                           "rfid_pending": True}]}})
            availability = self.s.screen_snapshot()["availability"]
            for key in ("rfid_refresh", "cfs_settings"):
                self.assertEqual(availability[key]["enabled"], not locked)
            reason = action_policy.reason(request, self.s.status, True, ())
            self.assertEqual(bool(reason), locked)
            for key in ("cfs_insertion_read", "cfs_startup_read"):
                self.assertTrue(availability["preference:" + key]["enabled"])

    def test_native_cfs_actions_follow_print_state(self):
        self.s.status["filament_switch_sensor filament_sensor"]["filament_detected"] = False
        actions = ("load", "unload", "rfid_refresh")
        for state, enabled in (("standby", True), ("printing", False), ("paused", True)):
            with self.subTest(state=state):
                self.s.status["print_stats"] = {"state": state}
                self.s.status["print_watch"] = {"paused_service": "motion" if state == "paused" else "unavailable"}
                available = self.s.snapshot()["availability"]
                for action in actions:
                    self.assertEqual(available[action]["enabled"], enabled, action)
                self.assertEqual(available["extrude"]["enabled"], state != "printing")
        self.s.status["print_watch"]["paused_service"] = "unavailable"
        for action in actions:
            self.assertFalse(self.s.snapshot()["availability"][action]["enabled"], action)
        self.s.status["print_watch"]["paused_service"] = "motion"
        self.s.status["k2_cfs"]["change_pending"] = True
        available = self.s.snapshot()["availability"]
        for action in actions:
            self.assertFalse(available[action]["enabled"], action)

    def test_native_cfs_actions_recheck_print_state_before_dispatch(self):
        for action in ("load", "unload", "rfid_refresh"):
            with self.subTest(action=action), mock.patch.object(self.s.integration, "filament") as run:
                request = {"action": action, "slot": "1B"}
                self.state["print_stats"] = {"state": "paused"}
                self.state["print_watch"] = {"paused_service": "motion"}
                self.state["filament_switch_sensor filament_sensor"]["filament_detected"] = False
                self.s.execute(request)
                run.assert_called_once_with(self.mr, action, request, status=self.s.status)
                run.reset_mock()
                self.state["print_watch"]["paused_service"] = "unavailable"
                with self.assertRaisesRegex(action_policy.ActionBusy, "parked"):
                    self.s.execute(request)
                run.assert_not_called()
                self.state["print_stats"] = {"state": "printing"}
                with self.assertRaisesRegex(action_policy.ActionBusy, "Pause the print"):
                    self.s.execute(request)
                run.assert_not_called()

    def test_printing_blocks_metadata_and_pause_allows_unassigned_slots(self):
        self.s.status["print_stats"] = {"state": "printing"}
        self.s.status["k2_cfs"]["print_locked_slots"] = ["A"]
        available = self.s.snapshot()["availability"]
        for action in ("slot_save", "slot_clear"):
            self.assertFalse(available[action + ":A"]["enabled"])
            self.assertFalse(available[action + ":B"]["enabled"])
        self.assertFalse(available["rfid_refresh"]["enabled"])
        self.s.status["print_stats"] = {"state": "paused"}
        for action in ("slot_save", "slot_clear"):
            available = self.s.snapshot()["availability"]
            self.assertFalse(available[action + ":A"]["enabled"])
            self.assertTrue(available[action + ":B"]["enabled"])
        self.s.status["k2_cfs"]["print_locked_slots"] = ["B"]
        available = self.s.snapshot()["availability"]
        self.assertTrue(available["slot_save:A"]["enabled"])
        self.assertFalse(available["slot_save:B"]["enabled"])
        del self.s.status["k2_cfs"]["print_locked_slots"]
        self.assertFalse(self.s.snapshot()["availability"]["slot_save:A"]["enabled"])

    def test_printing_permits_only_authorized_refilled_source_metadata(self):
        state = test_service.status()
        state["print_stats"] = {"state": "printing"}
        cfs = state["k2_cfs"]
        cfs.update(print_locked_slots=["A", "B"], runout_profile_editable_slots=["A"],
                   change_pending=True, filament_activity={"action": "load", "slot": "B"})
        available = action_policy.availability(state, True, ())
        self.assertTrue(available["slot_save:A"]["enabled"])
        for key in ("slot_save:B", "slot_save:E", "slot_clear:A", "load",
                    "unload", "rfid_refresh"):
            self.assertFalse(available[key]["enabled"], key)
        cfs["filament_activity"] = {"action": "rfid_refresh", "slot": "A"}
        self.assertFalse(action_policy.availability(state, True, ())["slot_save:A"]["enabled"])
        cfs["filament_activity"] = {"action": "load", "slot": "B"}
        del cfs["runout_profile_editable_slots"]
        self.assertFalse(action_policy.availability(state, True, ())["slot_save:A"]["enabled"])

    def test_refilled_source_save_rechecks_draft_when_firmware_window_closes(self):
        state = self.state
        state["print_stats"]["state"] = "printing"
        box = {"data_ready": True, "print_locked_slots": [0, 2],
               "runout_profile_editable_slots": [0],
               "slots": [{"index": 0, "present": True, "runout_profile_revision": "rev",
                          "runout_profile_topology": "top"}, {"index": 2}],
               "operation": {"state": "running", "source": 0, "target": 2}}
        state["box"] = box
        self.mr.request.return_value = {"ok": True}
        request = {"action": "slot_save", "slot": "1A", "record": {
            "name": "PLA", "nozzle_temp": 220, "color": "123456",
            "runout_profile_revision": "rev", "runout_profile_topology": "top"}}
        with mock.patch.object(self.s, "refresh_catalogue"):
            self.s.execute(request)
            self.assertEqual(self.mr.request.call_args.args[0], "/printer/box/api/profile")
            self.assertTrue(self.mr.request.call_args.args[1]["request"]["refill"])
            self.mr.run_gcode.assert_not_called()
            self.mr.request.reset_mock()
            box.update(runout_profile_editable_slots=[], operation={})
            state["print_stats"]["state"] = "standby"
            with self.assertRaisesRegex(ValueError, "Reopen the slot"):
                self.s.execute(request)
            self.mr.request.assert_not_called()
            self.mr.run_gcode.assert_not_called()

    def test_assigned_physical_slot_save_only_on_authorized_paused_state(self):
        self.s.status["print_stats"] = self.state["print_stats"] = {"state": "paused"}
        for status in (self.s.status, self.state):
            status["k2_cfs"]["print_locked_slots"] = ["B", "E"]
            status["k2_cfs"]["paused_profile_editable_slots"] = ["B"]
        available = self.s.snapshot()["availability"]
        self.assertTrue(available["slot_save:B"]["enabled"])
        self.assertFalse(available["slot_clear:B"]["enabled"])
        self.assertFalse(available["slot_save:E"]["enabled"])
        self.state["k2_cfs"]["paused_profile_editable_slots"] = []
        with self.assertRaisesRegex(action_policy.ActionBusy, "assigned"):
            self.s.execute({"action": "slot_save", "slot": "B"})
        self.mr.run_gcode.assert_not_called()
        self.s.status["print_stats"]["state"] = "printing"
        self.assertFalse(self.s.snapshot()["availability"]["slot_save:B"]["enabled"])

    def test_initial_external_insert_admits_only_settled_holder_save(self):
        from copy import deepcopy

        state = test_service.status()
        state.update(
            box={"filament_prompt": {"kind": "insert", "start": True, "ready": False}},
            print_watch={"paused_service": "motion"},
            virtual_sdcard={"is_active": False},
        )
        state["k2_cfs"]["print_locked_slots"] = []
        available = action_policy.availability(state, True, ())
        self.assertTrue(available["slot_save:E"]["enabled"])
        for key in ("slot_save:A", "slot_clear:E", "load", "unload", "rfid_refresh"):
            self.assertFalse(available[key]["enabled"], key)
        for fields in (
            {"print_watch": {"paused_service": "xy"}},
            {"print_watch": {"paused_service": "unavailable"}},
            {"virtual_sdcard": {"is_active": True}},
            {"pause_resume": {"is_paused": True}},
            {"print_stats": {"state": "printing"}},
            {"print_stats": {"state": "cancelled"}},
            {"webhooks": {"state": "shutdown"}},
            {"box_api": {"active_request_id": "manual-load"}},
            {"box": {"filament_prompt": state["box"]["filament_prompt"],
                     "operation": {"state": "running"}}},
            {"box": {"operation": {"state": "running", "steps": [{"name": "insert", "state": "active"}]}}},
            {"k2_cfs": {"print_locked_slots": ["E"]}},
            {"k2_cfs": {"print_locked_slots": [], "change_pending": True}},
        ):
            with self.subTest(fields=fields):
                other = deepcopy(state)
                other.update(fields)
                self.assertFalse(action_policy.availability(other, True, ())["slot_save:E"]["enabled"])
        for name in ("start", "load", "unload", "resume", "cancel"):
            spec = action_policy.ACTIONS[name]
            op = {"action": name, "label": spec.label, "resources": spec.resources}
            self.assertFalse(action_policy.availability(state, True, (op,))["slot_save:E"]["enabled"], name)

    def test_paused_external_save_requires_explicit_firmware_permission(self):
        state = test_service.status()
        state.update(print_stats={"state": "paused"}, print_watch={"paused_service": "motion"})
        state["k2_cfs"].update(print_locked_slots=["B", "E"], paused_profile_editable_slots=["B", "E"])
        state["box"] = {"operation": {"state": "waiting"},
                        "filament_prompt": {"kind": "change", "start": False}}
        available = action_policy.availability(state, True, ())
        for slot in ("B", "E"):
            self.assertTrue(available["slot_save:" + slot]["enabled"], slot)
            self.assertFalse(available["slot_clear:" + slot]["enabled"], slot)
        for key in ("slot_save:A", "load", "unload", "rfid_refresh"):
            self.assertFalse(available[key]["enabled"], key)
        state["k2_cfs"]["paused_profile_editable_slots"] = ["B"]
        self.assertFalse(action_policy.availability(state, True, ())["slot_save:E"]["enabled"])
        state["k2_cfs"]["paused_profile_editable_slots"] = ["E"]
        state["print_watch"]["paused_service"] = "xy"
        self.assertFalse(action_policy.availability(state, True, ())["slot_save:E"]["enabled"])
        state["print_watch"]["paused_service"] = "motion"
        state["box"]["operation"]["state"] = "running"
        self.assertFalse(action_policy.availability(state, True, ())["slot_save:E"]["enabled"])

    def test_settled_native_holder_save_dispatches_only_guarded_metadata(self):
        state = self.state
        prompt = {"kind": "insert", "start": True, "ready": False,
                  "title": "Insert filament", "detail": "Insert filament."}
        box = {"data_ready": True, "print_locked_slots": [],
               "slots": [{"index": 4, "external": True}], "filament_prompt": prompt}
        state.update(box=box, print_watch={"paused_service": "motion"})
        request = {"action": "slot_save", "slot": "E",
                   "record": {"name": "PLA", "nozzle_temp": 220, "color": "123456"}}
        with mock.patch.object(self.s, "refresh_catalogue"):
            self.s.execute(request)
            command = ('_BOX_SLOT_SET SLOT=4 MATERIAL="PLA" COLOR=123456 NAME="PLA"'
                       ' TARGET_TEMP=220 BRAND="" GUARD_PRINT=1')
            self.mr.run_gcode.assert_called_once_with(command)
            self.mr.run_gcode.reset_mock()
            state["print_stats"]["state"] = "paused"
            box.update(print_locked_slots=[4], paused_profile_editable_slots=[4],
                       filament_prompt=dict(prompt, kind="change", start=False))
            self.s.execute(request)
            self.mr.run_gcode.assert_called_once_with(command)
            self.mr.run_gcode.reset_mock()
            box["paused_profile_editable_slots"] = []
            with self.assertRaises(action_policy.ActionBusy):
                self.s.execute(request)
            self.mr.run_gcode.assert_not_called()

    def test_metadata_save_does_not_overtake_continue_or_outlive_attendance(self):
        state = self.state
        prompt = {"kind": "insert", "start": True, "ready": False,
                  "title": "Insert filament", "detail": "Insert filament."}
        box = {"data_ready": True, "print_locked_slots": [], "slots": [{"index": 0, "external": True}],
               "filament_prompt": prompt}
        state.update(box=box, print_watch={"paused_service": "motion"})
        self.s.merge_status(state)
        request = {"action": "slot_save", "slot": "E",
                   "record": {"name": "PLA", "nozzle_temp": 220, "color": "123456"}}
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit(request)
        queued = thread.call_args.kwargs["args"][0]
        self.assertTrue(queued["_service_context"])
        self.assertTrue(action_policy.service_pending(self.s.operations.values()))
        state["box"] = dict(box, filament_prompt={})
        with self.assertRaisesRegex(action_policy.ActionBusy, "service has ended"):
            self.s.execute(queued)
        self.mr.run_gcode.assert_not_called()
        self.s.operations.clear()
        state["box"] = box
        self.s.merge_status(state)
        self.s.gcode_prompts.current["busy"] = True
        with self.assertRaisesRegex(action_policy.ActionBusy, "prompt action"):
            self.s.submit(request)

    def test_slot_writes_recheck_assignments_after_admission(self):
        self.s.status["print_stats"] = self.state["print_stats"] = {"state": "paused"}
        self.s.status["k2_cfs"]["print_locked_slots"] = []
        self.state["k2_cfs"]["print_locked_slots"] = ["B"]
        requests = ({"action": "slot_save", "slot": "B"},
                    {"action": "slot_clear", "slot": "B", "confirm": True})
        for request in requests:
            with self.subTest(action=request["action"]):
                self.assertEqual(action_policy.reason(request, self.s.status, True, ()), "")
                with self.assertRaisesRegex(action_policy.ActionBusy, "assigned"):
                    self.s.execute(request)
                self.s.status["k2_cfs"]["print_locked_slots"] = []
        self.mr.run_gcode.assert_not_called()

    def test_manual_motion_and_rfid_can_overlap_in_either_order(self):
        self.state["filament_switch_sensor filament_sensor"]["filament_detected"] = False
        def running(action):
            spec = action_policy.ACTIONS[action]
            return {"action": action, "resources": spec.resources, "label": spec.label}

        scan = {"action": "rfid_refresh", "slot": "A"}
        self.state["k2_cfs"]["filament_activity"] = scan
        for action in ("jog", "position"):
            with self.subTest(action=action):
                self.assertEqual(action_policy.reason(
                    {"action": action}, self.state, True, [running("rfid_refresh")]), "")
        self.state["k2_cfs"]["filament_activity"] = None
        for action in ("jog", "position"):
            with self.subTest(action=action):
                for request in (scan, {"action": "slot_save", "slot": "B"}):
                    self.assertEqual(action_policy.reason(
                        request, self.state, True, [running(action)]), "")
        self.assertEqual(action_policy.reason(
            {"action": "slot_save", "slot": "B"}, self.state, True, [running("home")]), "")
        for action in ("home", "calibrate", "load", "unload", "start"):
            with self.subTest(action=action):
                self.assertTrue(action_policy.reason(
                    scan, self.state, True, [running(action)]))
        self.state["print_stats"] = {"state": "paused"}
        self.state["print_watch"] = {"paused_service": "motion"}
        self.assertIn("Moving", action_policy.reason(
            scan, self.state, True, [running("jog")]))

    def test_bounded_admission_reserves_an_interrupt_slot(self):
        with mock.patch("service.threading.Thread"):
            for heater in ("extruder", "heater_bed", "chamber"):
                self.s.submit({"action": "temperature", "heater": heater, "value": 30})
            for fan in ("part", "side", "exhaust"):
                self.s.submit({"action": "fan", "fan": fan, "value": 10})
            with self.assertRaises(action_policy.ActionBusy):
                self.s.submit({"action": "light"})
            self.assertFalse(self.s.snapshot()["availability"]["light"]["enabled"])
            self.s.submit({"action": "restart", "confirm": True})
            self.assertEqual(len(self.s.operations), 7)
            with self.assertRaises(action_policy.ActionBusy):
                self.s.submit({"action": "firmware_restart", "confirm": True})

    def test_unload_is_disabled_only_when_empty_is_known(self):
        self.state["k2_cfs"]["active_slot"] = None
        self.state["filament_switch_sensor filament_sensor"]["filament_detected"] = (
            False
        )
        available = action_policy.availability(self.state, True, [])
        self.assertFalse(available["unload"]["enabled"])
        self.assertTrue(available["load"]["enabled"])
        self.state["k2_cfs"]["active_slot"] = "B"
        self.assertTrue(
            action_policy.availability(self.state, True, [])["unload"]["enabled"]
        )

    def test_old_stage_text_does_not_become_an_unrelated_action_progress(self):
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "light"})
            self.s.merge_status(
                {"gcode_macro _STAGE": {"text": "Unloading filament"}}, 10
            )
            self.assertNotIn("detail", self.s.operation)
            token = self.s.operation["id"]
            self.s.run_operation({"action": "light"}, token)
            self.s.submit({"action": "home"})
            self.assertEqual(self.s.operation["label"], "Homing")
            self.assertNotIn("detail", self.s.operation)

    def test_start_failure_releases_reservation(self):
        with mock.patch("service.threading.Thread") as thread:
            thread.return_value.start.side_effect = RuntimeError(
                "Could not start worker"
            )
            with self.assertRaises(RuntimeError):
                self.s.submit({"action": "home"})
        self.assertFalse(self.s.operations)
