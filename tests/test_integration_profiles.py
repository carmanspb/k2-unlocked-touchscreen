"""Distribution identity and native API operations must never fall back to legacy."""
import configparser
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'backend'))
import action_policy
from integrations import select
from integrations.unlocked import Unlocked


class Profiles(unittest.TestCase):
    def test_package_identity_selects_native_and_rejects_mismatched_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source = Path(__file__).resolve().parents[1] / "integration-profiles/unlocked.json"
            (path / "integration.json").write_text(source.read_text())
            config=configparser.ConfigParser()
            self.assertIsInstance(select(config, path), Unlocked)
            config.read_dict({'integration':{'profile':'unknown'}})
            with self.assertRaisesRegex(ValueError,'do not match'):select(config,path)
            (path/'integration.json').write_text(json.dumps({'profile':'unlocked','api_version':2}))
            with self.assertRaises(ValueError):select(config,path)

    def test_unmapped_commands_are_rejected(self):
        mr=mock.Mock();client=Unlocked()
        for command in ('UNKNOWN_MACRO', 'G28\nUNKNOWN_MACRO', 'M112'):
            with self.assertRaises(ValueError):client.gcode(mr,command,{})
        mr.run_gcode.assert_not_called()
        client.gcode(mr,'G28\nBED_MESH_CALIBRATE',{})
        mr.run_gcode.assert_called_once_with('G28\nBED_MESH_CALIBRATE')

    def test_native_cfs_preferences_use_driver_state_and_persistence(self):
        from service import Service

        client = Unlocked()
        mr = mock.Mock()
        fields = {
            "driver_ready": True,
            "runout_swap_enabled": True,
            "rfid_insert_reading_enabled": False,
            "rfid_startup_reading_enabled": True,
        }
        status = {"box": fields, "print_stats": {"state": "printing"}}
        with tempfile.TemporaryDirectory() as directory:
            service = Service(Path(directory) / "screen.cfg", mr)
            service.integration = client
            service.connected = True
            service.prefs = {"cfs_startup_read": False}
            service.status = status
            service.use_input_revisions = True
            self.assertFalse(service.snapshot()["prefs"]["cfs_insertion_read"])
            self.assertTrue(service.snapshot()["prefs"]["cfs_startup_read"])
            for key, command in (
                ("cfs_auto_refill", "_BOX_SET_RUNOUT_SWAP"),
                ("cfs_insertion_read", "_BOX_SET_RFID_INSERT_READING"),
                ("cfs_startup_read", "_BOX_SET_RFID_STARTUP_READING"),
            ):
                with self.subTest(key=key):
                    self.assertTrue(service.snapshot()["availability"]["preference:" + key]["enabled"])
                    service.preference({"key": key, "value": True}, status, {})
                    mr.run_gcode.assert_called_with(command + " ENABLE=1")
            self.assertEqual(service.prefs, {"cfs_startup_read": False})
            self.assertFalse(service.prefs_path.exists())
            service.status["box"] = {**fields, "rfid_insert_reading_enabled": True}
            self.assertTrue(service.snapshot()["prefs"]["cfs_insertion_read"])
            service.status["box"] = {"driver_ready": False}
            self.assertNotIn("cfs_startup_read", service.snapshot()["prefs"])
            mr.run_gcode.reset_mock()
            with self.assertRaisesRegex(ValueError, "does not support changing that CFS setting"):
                service.preference({"key": "cfs_startup_read", "value": True}, service.status, {})
            mr.run_gcode.assert_not_called()

    def test_native_chamber_and_exhaust_use_live_objects(self):
        from service import Service

        native = Unlocked()
        settings = native.settings({
            "heater_generic chamber_heater": {"min_temp": -30, "max_temp": 80},
            "temperature_fan_manual_floor chamber_fan": {},
        })
        objects = {"hark_chamber": None, "fan_generic exhaust_fan": None}
        self.assertEqual(native.subscription(objects), {
            "heater_generic chamber_heater": ["temperature", "target"],
            "temperature_fan chamber_fan": ["manual_speed"],
        })
        status = native.status({
            "heater_generic chamber_heater": {"temperature": 23, "target": 42},
            "temperature_fan chamber_fan": {"manual_speed": .25},
        }, {})
        self.assertEqual(status["hark_chamber"]["requested"], 42)
        self.assertEqual(status["fan_generic exhaust_fan"]["speed"], .25)
        with tempfile.TemporaryDirectory() as directory:
            mr = mock.Mock()
            service = Service(Path(directory) / "screen.cfg", mr)
            service.integration = native
            service.connected = True
            service.fresh = mock.Mock(return_value=(status, settings))
            service.execute({"action": "temperature", "heater": "chamber", "value": 42})
            mr.run_gcode.assert_called_with(
                "SET_HEATER_TEMPERATURE HEATER=chamber_heater TARGET=42",
                timeout=service.timeouts.quick_setting)
            service.execute({"action": "fan", "fan": "exhaust", "value": 25})
            mr.run_gcode.assert_called_with(
                "SET_TEMPERATURE_FAN_MANUAL_SPEED TEMPERATURE_FAN=chamber_fan SPEED=0.25",
                timeout=service.timeouts.quick_setting)
            mr.run_gcode.side_effect = TimeoutError("response lost")
            mr.status_snapshot.return_value = {
                "status": {"heater_generic chamber_heater": {"target": 42}}
            }
            service.quick_gcode("SET_HEATER_TEMPERATURE HEATER=chamber_heater TARGET=42",
                                "hark_chamber", "requested", 42)

    def test_unlocked_preserves_stricter_or_disabled_chamber_policy(self):
        from model import heater_limits

        profile = Unlocked()
        settings = {"heater_generic chamber_heater": {"min_temp": -30, "max_temp": 80}}
        self.assertEqual(heater_limits(profile.settings(settings), "chamber").maximum, 60)
        settings["hark_chamber"] = {"max_target": 45}
        self.assertEqual(heater_limits(profile.settings(settings), "chamber").maximum, 45)
        settings["hark_chamber"]["enable"] = False
        self.assertIsNone(heater_limits(profile.settings(settings), "chamber"))

    def test_native_jog_and_speed_match_standard_klipper(self):
        from service import Service

        settings = {"stepper_x": {"position_min": 0, "position_max": 350},
                    "printer": {"max_velocity": 800}}
        status = {"toolhead": {"homed_axes": "xy"},
                  "motor_control": {"motor_ready": True},
                  "gcode_move": {"position": [175, 175, 30],
                                 "gcode_position": [175, 175, 30],
                                 "speed_factor": 1., "extrude_factor": 1., "homing_origin": [0, 0, 0]},
                  "print_stats": {"state": "standby"}}
        with tempfile.TemporaryDirectory() as directory:
            mr = mock.Mock()
            service = Service(Path(directory) / "screen.cfg", mr)
            service.integration = Unlocked()
            service.connected = True
            service.fresh = mock.Mock(return_value=(status, settings))
            service.execute({"action": "jog", "axis": "x", "value": 2})
            self.assertIn("G1 X177.0000 F3000.0", mr.run_gcode.call_args.args[0])
            status["toolhead"]["homed_axes"] = ""
            from action_policy import ActionBusy
            with self.assertRaisesRegex(ActionBusy, "Home XY first"):
                service.execute({"action": "jog", "axis": "x", "value": 2})
            with self.assertRaisesRegex(ValueError, "No print in progress"):
                service.execute({"action": "tune", "key": "speed", "value": 95})
            status["print_stats"]["state"] = "printing"
            service.execute({"action": "tune", "key": "speed", "value": 95})
            mr.run_gcode.assert_called_with("M220 S95", timeout=10)

    def test_native_filament_metadata_uses_native_commands_without_motion(self):
        native = Unlocked()
        mr = mock.Mock()
        status = {"box": {"data_ready": True, "materials": {"PLA": {"target_temp": 220}},
                          "slots": [{"index": 2}, {"index": 4, "external": True}]}}
        native.save_slot(mr, status, "1C", {"name": "PLA", "type": "PLA"}, "112233", 220.)
        mr.run_gcode.assert_called_once_with(
            '_BOX_SLOT_SET SLOT=2 MATERIAL="PLA" COLOR=112233 NAME="PLA"')
        native.clear_slot(mr, status, "E")
        mr.run_gcode.assert_called_with("_BOX_SLOT_CLEAR SLOT=4")
        with self.assertRaisesRegex(ValueError, "filament slot shown"):
            native.clear_slot(mr, status, "2A")
        self.assertEqual(mr.run_gcode.call_count, 2)

    def test_live_slot_metadata_uses_guarded_per_slot_commands(self):
        native = Unlocked()
        mr = mock.Mock()
        status = native.status({"box": {
            "data_ready": True, "print_locked_slots": [0],
            "slots": [{"index": 0}, {"index": 1}],
        }}, {})
        self.assertEqual(status["k2_cfs"]["print_locked_slots"], ["1A"])
        native.save_slot(mr, status, "1B", {"name": "PLA"}, "112233", 220.)
        mr.run_gcode.assert_called_once_with(
            '_BOX_SLOT_SET SLOT=1 MATERIAL="PLA" COLOR=112233 NAME="PLA"'
            ' TARGET_TEMP=220 BRAND="" GUARD_PRINT=1')
        native.clear_slot(mr, status, "1B")
        mr.run_gcode.assert_called_with("_BOX_SLOT_CLEAR SLOT=1 GUARD_PRINT=1")

    def test_runout_refilled_profile_uses_existing_cas_api_without_gcode(self):
        native = Unlocked()
        mr = mock.Mock()
        mr.request.return_value = {"ok": True}
        status = native.status({"box": {
            "data_ready": True, "print_locked_slots": [0, 2],
            "runout_profile_editable_slots": [0, 2, 4],
            "slots": [{"index": 0, "present": True,
                       "runout_profile_revision": "rev1",
                       "runout_profile_topology": "top1"},
                      {"index": 2}, {"index": 4, "external": True}],
            "operation": {"state": "running", "source": 0, "target": 2},
        }, "print_stats": {"state": "printing"}}, {})
        self.assertEqual(status["k2_cfs"]["runout_profile_editable_slots"], ["1A"])
        self.assertFalse(action_policy.reason({"action": "slot_save", "slot": "1A"}, status, True, ()))
        self.assertTrue(action_policy.reason({"action": "slot_save", "slot": "1C"}, status, True, ()))
        self.assertEqual(status["hark_cfs_slots"]["slots"]["1A"]["runout_profile_revision"], "rev1")
        args = (mr, status, "1A", {"name": "PLA"}, "112233", 220.)
        token = {"revision": "rev1", "topology": "top1"}
        native.save_slot(*args, refill=token)
        mr.request.assert_called_once_with("/printer/box/api/profile", {"request": {
            "api_version": 1, "slot": 0, "refill": True, "if_revision": "rev1",
            "topology": "top1", "changes": {"material": "PLA", "name": "PLA",
                "color": "#112233", "brand": "", "target_temp": 220}}})
        mr.request.return_value = {"ok": False, "error": {"message": "Stored profile changed"}}
        with self.assertRaisesRegex(ValueError, "Stored profile changed"):
            native.save_slot(*args, refill=token)
        mr.run_gcode.assert_not_called()

    def test_native_external_paused_profile_authorization_reaches_policy(self):
        native = Unlocked()
        status = native.status({"box": {
            "data_ready": True, "print_locked_slots": [0, 4],
            "paused_profile_editable_slots": [0, 4, 8],
            "boxes": [{"online": True, "slots": [0]}],
            "slots": [{"index": 0}, {"index": 4, "external": True},
                      {"index": 8, "external": False}],
        }, "print_stats": {"state": "paused"},
            "print_watch": {"paused_service": "motion"}}, {})
        self.assertEqual(status["k2_cfs"]["paused_profile_editable_slots"], ["1A", "E"])
        self.assertFalse(action_policy.reason({"action": "slot_save", "slot": "E"}, status, True, ()))
        self.assertTrue(action_policy.reason({"action": "slot_clear", "slot": "E"}, status, True, ()))

    def test_native_cfs_uses_backend_id_and_topology_and_submits_once(self):
        mr=mock.Mock();client=Unlocked()
        def reply(path,body=None):
            if path.endswith('/info'):
                return {'ok':True,'api_version':1,'backend_ready':True,'session_id':'session','next_request_id':'session:1','topology':'current','capabilities':{'operations':['load']}}
            client.observe({'box_api':{'session_id':'session','results':[{'request_id':'session:1','terminal':True,'state':'succeeded'}]}})
            return {'ok':True,'api_version':1,'operation':{'terminal':False,'state':'accepted'}}
        mr.request.side_effect=reply
        client.filament(mr,'load',{'slot':'1C'})
        submit=mr.request.call_args_list[1]
        self.assertEqual(submit.args[0],'/printer/box/api/submit')
        self.assertEqual(submit.args[1]['request']['slot'],2)
        self.assertEqual(submit.args[1]['request']['request_id'],'session:1')
        self.assertEqual(submit.args[1]['request']['topology'],'current')
        self.assertEqual(mr.request.call_count,2)  # completion arrived through the existing subscription
        mr.run_gcode.assert_not_called()

    def test_external_rfid_status_identifies_unloaded_editable_spool(self):
        from service import Service

        client = Unlocked()
        box = {
            "data_ready": True,
            "filament_detected": False,
            "print_locked_slots": [0],
            "boxes": [{"online": True, "slots": [0]}],
            "slots": [{"index": 0, "present": True},
                      {"index": 4, "external": True, "rfid_identified": True,
                       "material": "PLA", "name": "Hyper PLA", "color": "#9E007E"}],
        }
        state = client.status({"box": box}, {})
        spool = state["hark_cfs_slots"]["slots"]["E"]
        self.assertTrue(spool["rfid_identified"])
        self.assertFalse(spool["loaded"])
        self.assertEqual(spool["color"], "#9E007E")
        self.assertEqual(client.metadata_slot(state, "E"), 4)
        state["print_stats"] = {"state": "paused"}
        self.assertFalse(action_policy.slot_edit_interlock(
            {"action": "slot_save", "slot": "E"}, state))
        with tempfile.TemporaryDirectory() as directory:
            service = Service(Path(directory) / "screen.cfg", mock.Mock())
            service.status = state
            projected = next(slot for slot in service.snapshot()["slots"] if slot["slot"] == "E")
            self.assertFalse(projected["loaded"])
            self.assertTrue(projected["rfid_identified"])
            self.assertEqual(projected["type"], "PLA")
            self.assertEqual(projected["color"], "#9E007E")

            # Older Klipper builds publish the saved material and color without a tag flag.
            del box["slots"][1]["rfid_identified"]
            service.status = client.status({"box": box}, state)
            projected = next(slot for slot in service.snapshot()["slots"] if slot["slot"] == "E")
            self.assertFalse(projected["rfid_identified"])
            self.assertEqual(projected["type"], "PLA")

    def test_print_change_tracks_driver_steps_without_a_screen_request(self):
        from service import Service
        box = {"data_ready": True, "boxes": [{"online": True, "slots": [0, 1]}],
               "slots": [{"index": 0, "present": True}, {"index": 1, "present": True}]}
        with tempfile.TemporaryDirectory() as directory:
            service = Service(Path(directory) / "screen.cfg", mock.Mock())
            service.merge_status({"box": box, "print_stats": {"state": "printing"}})
            for step, expected in (("heat", None), ("unload", {"action": "unload", "slot": "1A"}),
                                   ("load", {"action": "load", "slot": "1B"}),
                                   ("purge", {"action": "load", "slot": "1B"}), ("return", None)):
                operation = {"state": "running", "source": 0, "target": 1,
                             "steps": [{"name": step, "state": "active"}]}
                service.merge_status({"box": {"operation": operation}})
                self.assertEqual(service.snapshot()["filament_activity"], expected, step)
            for state, target in (("failed", 1), ("running", None), ("running", 9)):
                operation = {"state": state, "target": target,
                             "steps": [{"name": "load", "state": "active"}]}
                service.merge_status({"box": {"operation": operation}})
                self.assertIsNone(service.snapshot()["filament_activity"])

    def test_rfid_state_blocks_conflicts_but_allows_jogging_and_other_slot_edits(self):
        client = Unlocked()
        box = {
            "data_ready": True,
            "boxes": [{"online": True, "slots": [0, 1, 2]}],
            "slots": [
                {"index": 0, "present": True},
                {"index": 1, "present": True},
                {"index": 2, "present": True, "rfid_percent": 0},
            ],
        }
        api = {
            "backend_ready": True,
            "capabilities": {"operations": ["rfid_refresh"]},
            "active_request_id": "session:1",
            "results": [{"request_id": "session:1",
                         "request": {"operation": "rfid_refresh", "slot": 0}}],
        }
        state = client.status({"box": box, "box_api": api}, {})
        self.assertTrue(state["k2_cfs"]["rfid_supported"])
        self.assertEqual(state["k2_cfs"]["filament_activity"],
                         {"action": "rfid_refresh", "slot": "1A"})
        self.assertTrue(state["hark_cfs_slots"]["slots"]["1C"]["rfid_identified"])
        local_scan = {
            "action": "rfid_refresh", "slot": "1A", "label": "Reading RFID",
            "resources": action_policy.describe({"action": "rfid_refresh"}).resources,
        }
        for status, operations in ((state, ()), ({"motor_control": {"motor_ready": True}}, (local_scan,))):
            for action in ("load", "unload", "rfid_refresh", "extrude", "home",
                           "start", "motors", "save_config"):
                with self.subTest(action=action, driver_reported=not operations):
                    self.assertIn("RFID", action_policy.reason(
                        {"action": action}, status, True, operations))
            for action in ("slot_save", "slot_clear"):
                self.assertIn("RFID", action_policy.reason(
                    {"action": action, "slot": "1A"}, status, True, operations))
                self.assertEqual(action_policy.reason(
                    {"action": action, "slot": "1B"}, status, True, operations), "")
            self.assertEqual(action_policy.reason(
                {"action": "temperature", "heater": "heater_bed"}, status, True, operations), "")
            self.assertEqual(action_policy.reason(
                {"action": "firmware_restart"}, status, True, operations), "")
        mr = mock.Mock()
        for slot in ("1A", "1C"):
            with self.assertRaisesRegex(ValueError, "RFID"):
                client.clear_slot(mr, state, slot)
        mr.run_gcode.assert_not_called()
        client.clear_slot(mr, state, "1B")
        mr.run_gcode.assert_called_once_with("_BOX_SLOT_CLEAR SLOT=1")

        api["active_request_id"] = None
        idle = client.status({"box": box, "box_api": api}, {})
        with self.assertRaisesRegex(ValueError, "already identified"):
            client.filament(mr, "rfid_refresh", {"slot": "1C"}, status=idle)
        mr.request.assert_not_called()

        mr.request.side_effect = [
            dict(api, ok=True, api_version=1, next_request_id="session:2", topology="current"),
            {"ok": True, "api_version": 1,
             "operation": {"terminal": True, "state": "succeeded", "result": {"outcome": "no_tag"}}},
        ]
        result = client.filament(mr, "rfid_refresh", {"slot": "1B"}, status=idle)
        self.assertEqual(result["result"]["outcome"], "no_tag")
        request = mr.request.call_args.args[1]["request"]
        self.assertEqual((request["operation"], request["slot"]), ("rfid_refresh", 1))

    def test_rfid_failure_uses_cfs_guidance_when_no_error_message_is_available(self):
        client = Unlocked()
        status = {
            "box": {"slots": [{"index": 0, "present": True}]},
            "k2_cfs": {"rfid_supported": True},
        }
        info = {
            "ok": True, "api_version": 1, "backend_ready": True,
            "next_request_id": "session:1", "topology": "current",
            "capabilities": {"operations": ["rfid_refresh"]},
        }
        for outcome, error, expected in (
            (None, None, "The CFS operation did not report success. Check the filament before trying again."),
            ("invalid", {"message": ""}, "The CFS couldn't use the filament details from the RFID tag. Try scanning the spool again."),
            ("unmapped", None, "The CFS read the RFID tag, but its material code has no match in the printer's filament list."),
            (None, {"message": "Unload the filament and try again."}, "Unload the filament and try again."),
        ):
            with self.subTest(outcome=outcome, error=error):
                mr = mock.Mock()
                mr.request.side_effect = [info, {
                    "ok": True, "api_version": 1,
                    "operation": {
                        "terminal": True,
                        "state": "waiting_for_user" if outcome == "unmapped" else "failed",
                        "error": error,
                        "result": {"outcome": outcome},
                    },
                }]
                with self.assertRaises(RuntimeError) as raised:
                    client.filament(mr, "rfid_refresh", {"slot": "1A"}, status=status)
                self.assertEqual(str(raised.exception), expected)

    def test_native_errors_unknown_version_and_lost_response_never_fall_back(self):
        client=Unlocked()
        for response in ({'ok':False,'api_version':1,'error':{'message':'stale topology'}},{'ok':True,'api_version':2}):
            mr=mock.Mock();mr.request.return_value=response
            with self.assertRaises(RuntimeError):client.filament(mr,'load',{'slot':'0'})
            self.assertEqual(mr.request.call_count,1);mr.run_gcode.assert_not_called()
        mr=mock.Mock();mr.request.side_effect=[{'ok':True,'api_version':1,'backend_ready':True,'next_request_id':'s:7','topology':'t','capabilities':{'operations':['load']}},TimeoutError('Unknown result')]
        with self.assertRaises(TimeoutError):client.filament(mr,'load',{'slot':'0'})
        self.assertEqual(mr.request.call_count,2);mr.run_gcode.assert_not_called()
        with self.assertRaises(ValueError):client.slot('A')
        self.assertEqual(client.slot('E'),'external')

    def test_native_status_is_passive_and_does_not_mutate_input(self):
        client=Unlocked();delta={'box':{'data_ready':True,'loaded_slot':2,'boxes':[{}],'slots':[{'index':2,'present':True,'material':'PLA','color':'FFFFFF'}]}}
        result=client.status(delta,{})
        self.assertNotIn('k2_cfs',delta)
        self.assertEqual(result['k2_cfs']['active_slot'],'1C')
        self.assertEqual(result['hark_cfs_slots']['slots']['1C']['type'],'PLA')
        subscribed=client.subscription({'k2_cfs':None,'hark_cfs_slots':None,'toolhead':['homed_axes']})
        self.assertIn('box_api',subscribed);self.assertNotIn('k2_cfs',subscribed)

    def test_native_status_hides_only_offline_cfs_slots_and_restores_on_reconnect(self):
        client = Unlocked()
        present = {
            "data_ready": True, "loaded_slot": 4,
            "boxes": [{"slots": [0], "online": True},
                      {"slots": [4], "online": True}],
            "slots": [{"index": 0, "present": True}, {"index": 4, "present": True},
                      {"index": 16, "external": True}],
        }
        initial = client.status({"box": present}, {})
        self.assertEqual(initial["hark_cfs_slots"]["map_targets"], ["1A", "2A", "E"])
        offline = [{"slots": [0], "online": True}, {"slots": [4], "online": False}]
        partial = client.status({"box": {"boxes": offline}}, {"box": present})
        self.assertTrue(partial["k2_cfs"]["online"])
        self.assertEqual(partial["k2_cfs"]["active_slot"], "2A")
        self.assertEqual(partial["hark_cfs_slots"]["map_targets"], ["1A", "E"])
        state = {"box": dict(present, boxes=offline)}
        mr = mock.Mock()
        for operation in (lambda: client.clear_slot(mr, state, "2A"),
                          lambda: client.filament(mr, "load", {"slot": "2A"}, status=state)):
            with self.assertRaisesRegex(ValueError, "offline"):
                operation()
        mr.request.assert_not_called()
        mr.run_gcode.assert_not_called()
        restored = client.status({"box": {"boxes": present["boxes"]}}, state)
        self.assertEqual(restored["hark_cfs_slots"]["map_targets"], ["1A", "2A", "E"])

    def test_partial_discovery_preserves_known_slots_and_never_invents_targets(self):
        client = Unlocked()
        box = {"cfs_ready": False, "startup_phase": "initializing", "data_ready": False,
               "boxes": [{"slots": [0, 1, 2, 3], "online": True}], "slots": []}
        initial = client.status({"box": box}, {})
        self.assertTrue(initial["k2_cfs"]["fitted"])
        self.assertEqual(list(initial["hark_cfs_slots"]["slots"]), ["1A", "1B", "1C", "1D"])
        self.assertEqual(initial["hark_cfs_slots"]["map_targets"], [])
        filled = client.status({"box": {"slots": [{"index": 0, "material": "PLA",
                                                    "color": "FF0000", "present": True}]}}, initial)
        second = client.status({"box": {"boxes": [*box["boxes"], {"slots": [4, 5, 6, 7], "online": True}]}},
                               {"box": dict(box, **filled["box"])})
        records = second["hark_cfs_slots"]["slots"]
        self.assertEqual(records["1A"]["color"], "FF0000")
        self.assertFalse(records["2B"]["loaded"])
        self.assertEqual(second["hark_cfs_slots"]["map_targets"], ["1A"])
        self.assertFalse(second["k2_cfs"]["online"])
        self.assertEqual(len(records), 8)

    def test_action_profile_routes_commands_and_rejects_multiline_parameters(self):
        profile = Unlocked().profile
        self.assertEqual(profile.command("motion.home", axes=" X Y"), "G28 X Y")
        with self.assertRaisesRegex(ValueError, "Multiline"):
            profile.command("motion.home", axes=" X\nM112")
        with self.assertRaisesRegex(ValueError, "not configured"):
            profile.command("calibration.tilt", {})
        mr = mock.Mock()
        profile.request(mr, "files.delete", path="file.gcode")
        mr.request.assert_called_once_with("/server/files/gcodes/file.gcode", method="DELETE")

    def test_native_fresh_queries_use_only_native_cfs_objects(self):
        from service import Moonraker
        mr=Moonraker('http://unused');mr.integration=Unlocked()
        with mock.patch.object(mr,'request',return_value={'status':{}}) as request:
            mr.status_snapshot()
        path=request.call_args.args[0]
        self.assertIn('box_api',path);self.assertNotIn('k2_cfs',path);self.assertNotIn('hark_cfs_slots',path)

    def test_native_motor_readiness_uses_motor_control(self):

        client = Unlocked()
        request = {'motor_control': ['motor_ready'], 'webhooks': None}
        self.assertEqual(
            client.subscription(request),
            request,
        )
        for motor in ({'motor_ready': True}, {'motor_ready': False}, {}):
            with self.subTest(motor=motor):
                delta = {'motor_control': motor}
                result = client.status(delta, {})
                self.assertEqual(result['motor_control'], motor)
                self.assertEqual(delta['motor_control'], motor)

    def test_native_calibrations_are_mainstream_only(self):
        client=Unlocked()
        self.assertEqual(client.calibration('mesh',{'bed_mesh':{}}),'BED_MESH_CALIBRATE')
        for kind in ('cutter','belt'):
            with self.assertRaises(ValueError):client.calibration(kind,{})

    def test_native_observer_ignores_rejected_epoch_and_stale_status(self):
        from test_service import ServiceTests
        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        service = fixture.s
        service.integration = Unlocked()
        service.merge_status({'box_api': {'session_id': 'current'}}, eventtime=20)
        service.merge_status({'box_api': {'session_id': 'stale'}}, eventtime=10)
        self.assertEqual(service.integration.api_status['session_id'], 'current')
        service.merge_status({'box_api': {'session_id': 'wrong-epoch'}}, epoch=service.status_epoch + 1)
        self.assertEqual(service.integration.api_status['session_id'], 'current')



    def test_native_slots_preserve_four_units_and_reverse_map_requests(self):
        client = Unlocked()
        result = client.status({'box': {'boxes': [{}, {}, {}, {}], 'slots': [
            {'index': index, 'present': True} for index in range(16)]}}, {})
        records = result['hark_cfs_slots']['slots']
        self.assertEqual(len(records), 16)
        self.assertEqual({key[:-1] for key in records}, {'1', '2', '3', '4'})
        for index in range(16):
            key = '%d%s' % (index // 4 + 1, 'ABCD'[index % 4])
            self.assertEqual(client.slot(key), index)

    def test_native_print_start_uses_native_atomic_mapping(self):
        mr = mock.Mock()
        client = Unlocked()
        status = {'box': {'boxes': [{}], 'print_mapping_version': 1,
                         'slots': [{'index': 0}, {'index': 5}, {'index': 16, 'external': True}]}}
        client.start_print(mr, 'part.gcode', {0: '1A', 3: '2B'}, status)
        mr.run_gcode.assert_called_once_with('BOX_PRINT_START FILENAME="part.gcode" MAP=0:0,3:5')
        mr.request.assert_not_called()
        mr.reset_mock()
        status["virtual_sdcard"] = {"calibrate": False}
        client.start_print(mr, 'part.gcode', {0: '1A', 3: '2B'}, status, calibrate=True)
        mr.run_gcode.assert_called_once_with(
            'BOX_PRINT_START FILENAME="part.gcode" MAP=0:0,3:5 CALIBRATE=1')
        for path, mapping in [('bad\nCFS_LOAD_SLOT', {0: '1A'}), ('part.gcode', {0: '4D'})]:
            mr.reset_mock()
            with self.assertRaises(ValueError):
                client.start_print(mr, path, mapping, status)
            mr.run_gcode.assert_not_called()
        with self.assertRaises(ValueError):
            client.start_print(mr, 'part.gcode', {0: '1A'}, {'box': {}})

    def test_native_print_with_only_external_spool_uses_standard_moonraker(self):
        mr = mock.Mock()
        Unlocked().start_print(mr, 'part.gcode', {0: 'E'}, {'box': {'boxes': []}})
        mr.request.assert_called_once_with('/printer/print/start', {'filename': 'part.gcode'})
        mr.run_gcode.assert_not_called()
        mr.reset_mock()
        status = {'box': {'boxes': []}, 'virtual_sdcard': {'calibrate': False}}
        path = 'folder/Part "A"; test.gcode'
        Unlocked().start_print(mr, path, {0: 'E'}, status, calibrate=True)
        mr.run_gcode.assert_called_once_with(
            r'SDCARD_PRINT_FILE FILENAME="folder/Part \"A\"; test.gcode" CALIBRATE=1')
        mr.request.assert_not_called()
        mr.reset_mock()
        unchecked_firmware = {'box': {'boxes': []}}
        for filename, printer_status in (("part.gcode", unchecked_firmware),
                                         ("bad\nfile.gcode", status)):
            with self.assertRaises(ValueError):
                Unlocked().start_print(mr, filename, {0: 'E'}, printer_status, calibrate=True)
        mr.request.assert_not_called()
        mr.run_gcode.assert_not_called()


    def test_service_native_print_does_not_require_legacy_map_tools(self):
        from test_service import ServiceTests
        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        service = fixture.s
        service.integration = Unlocked()
        status = service.integration.status({'box': {
            'boxes': [{}], 'data_ready': True, 'loaded_slot': 0,
            'print_mapping_version': 1,
            'slots': [{'index': 0, 'present': True, 'material': 'PLA', 'color': '#FFFFFF'}],
        }}, {})
        status['filament_switch_sensor filament_sensor'] = {'filament_detected': True}
        service.metadata['part.gcode'] = {'filaments': [{'tool': 0, 'type': 'PLA'}]}
        service.start_print({'path': 'part.gcode', 'mapping': {'0': '1A'}}, status, {})
        service.mr.run_gcode.assert_called_once_with('BOX_PRINT_START FILENAME="part.gcode" MAP=0:0')
        service.mr.request.assert_not_called()

    def test_failed_native_print_never_sends_legacy_cleanup_commands(self):
        from test_service import ServiceTests
        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        service = fixture.s
        service.integration = Unlocked()
        status = service.integration.status({'box': {
            'boxes': [{}], 'data_ready': True, 'loaded_slot': 0,
            'print_mapping_version': 1,
            'slots': [{'index': 0, 'present': True, 'material': 'PLA', 'color': '#FFFFFF'}],
        }}, {})
        status['filament_switch_sensor filament_sensor'] = {'filament_detected': True}
        service.metadata['part.gcode'] = {'filaments': [{'tool': 0}]}
        service.mr.run_gcode.side_effect = RuntimeError('native refused mapping')
        with self.assertRaisesRegex(RuntimeError, 'native refused mapping'):
            service.start_print({'path': 'part.gcode', 'mapping': {'0': '1A'}}, status, {})
        self.assertEqual(service.mr.run_gcode.call_count, 1)
        self.assertNotIn('starting_file', service.platform)

    def test_native_external_feed_remains_available_for_printing(self):
        from test_service import ServiceTests
        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        service = fixture.s
        service.integration = Unlocked()
        status = service.integration.status({'box': {
            'boxes': [], 'data_ready': True, 'loaded_slot': 16,
            'filament_detected': True,
            'slots': [{'index': 16, 'external': True, 'material': 'PLA', 'color': '#FFFFFF'}],
        }}, {})
        self.assertIsNone(status['k2_cfs']['active_slot'])
        status['filament_switch_sensor filament_sensor'] = {'filament_detected': True}
        service.metadata['part.gcode'] = {'filaments': [{'tool': 0}]}
        service.start_print({'path': 'part.gcode', 'mapping': {'0': 'E'}}, status, {})
        service.mr.request.assert_called_once_with('/printer/print/start', {'filename': 'part.gcode'})
        service.mr.run_gcode.assert_not_called()

    def test_native_motor_lock_accepts_standard_stepper_enable_command(self):
        from test_service import ServiceTests
        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.s.integration = Unlocked()
        fixture.run_action('motors', enable=True)
        commands = fixture.mr.run_gcode.call_args.args[0]
        self.assertIn('SET_STEPPER_ENABLE STEPPER=stepper_x ENABLE=1', commands)


    def test_native_idle_timeout_preference_is_sent_and_saved(self):
        from test_service import ServiceTests
        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        service = fixture.s
        service.integration = Unlocked()
        service.preference({'key': 'idle', 'value': 900}, service.status, service.settings)
        service.mr.run_gcode.assert_called_once_with('SET_IDLE_TIMEOUT TIMEOUT=900')
        self.assertEqual(service.prefs['idle'], 900)
