"""Common message state keeps existing view adapters and semantic records aligned."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from message_controller import MessageController
import test_service


class MessageControllerTests(unittest.TestCase):
    def test_filament_dialog_waits_for_matching_status(self):
        messages = MessageController()
        status = {"box": {"filament_prompt": {"title": "Pull out filament",
                                               "ready": True, "start": False}}}
        for line in ("begin Insert filament", "button Continue print|RESUME|primary",
                     "button Cancel print|CANCEL_PRINT|error", "show"):
            messages.response_line("// action:prompt_" + line, status)
        self.assertIsNone(messages.prompts.current)

    def test_reconnect_restores_authoritative_external_insert_detail(self):
        messages = MessageController()
        state = {"kind": "insert", "title": "Insert filament", "start": False,
                 "ready": False, "detail": "Filament ran out. Insert filament from the spool holder "
                                           "until the sensor detects it."}
        status = {"box": {"filament_prompt": state}}
        for line in ("begin Insert filament", "text Old generic detail",
                     "button Continue print|RESUME|primary",
                     "button Cancel print|CANCEL_PRINT|error", "show"):
            messages.response_line("// action:prompt_" + line, status)
        self.assertEqual(messages.model(status, True)["active"][0]["detail"], state["detail"])
        messages.reset_connection()
        self.assertTrue(messages.prompts.restore_filament(state))
        prompt = messages.prompts.current
        self.assertEqual(prompt["detail"], state["detail"])
        self.assertEqual([button["script"] for button in prompt["buttons"]],
                         ["RESUME", "CANCEL_PRINT"])
        self.assertTrue(messages.prompts.restore_filament({}))
        self.assertIsNone(messages.prompts.current)

    def test_information_error_and_acknowledgement(self):
        messages = MessageController()
        messages.event("Connected")
        fault = messages.event("Printer error", "!! Heater fault", fault=True)
        self.assertEqual(messages.events[0]["title"], "Connected")
        self.assertEqual(messages.model({}, True, include_history=True)["history"][0]["surface"],
                         "status_log")
        self.assertEqual(fault["detail"], "Heater fault")
        self.assertIsNone(messages.event("Printer error", "!! Heater fault", fault=True))
        active = messages.model({}, True)["active"]
        self.assertEqual((active[0]["source"], active[0]["severity"], active[0]["surface"]),
                         ("klipper", "error", "error_indicator"))
        messages.acknowledge_errors()
        self.assertEqual(messages.notices, [])
        self.assertEqual(len(messages.events), 2)

    def test_conditions_define_actions_and_clearing(self):
        messages = MessageController()
        status = {"bed_inspection": {"blocked": True},
                  "webhooks": {"state": "shutdown", "state_message": "Heater fault"}}
        active = messages.model(status, True)["active"]
        self.assertEqual([item["id"] for item in active],
                         ["bed_inspection", "printer_unavailable"])
        self.assertEqual(active[0]["actions"][0]["command"], "RETRY_BED_INSPECTION")
        self.assertEqual(active[0]["actions"][1]["command"], "CANCEL_BED_INSPECTION")
        self.assertEqual(active[0]["clear_when"], "bed_inspection.blocked=false")
        self.assertEqual(active[1]["actions"][1]["action"], "firmware_restart")
        self.assertEqual(messages.model({"webhooks": {"state": "ready"}}, True)["active"], [])
        status["print_watch"] = {"startup_retry_pending": True}
        self.assertEqual(messages.model(status, True)["active"][0]["actions"][1]["command"],
                         "CANCEL_PRINT")

    def test_unknown_gcode_prompt_uses_same_action_contract(self):
        messages = MessageController()
        for line in ("// action:prompt_begin Check printer",
                     "// action:prompt_text Inspect the machine.",
                     "// action:prompt_button Retry|RETRY_TEST|primary",
                     "// action:prompt_show"):
            messages.response_line(line, {})
        prompt = messages.model({}, True)["active"][0]
        self.assertEqual(prompt["source"], "klipper")
        self.assertEqual(prompt["severity"], "action_required")
        self.assertEqual(prompt["clear_when"], "prompt_end")
        messages.response_line("// action:prompt_end", {})
        self.assertEqual(messages.model({}, True)["active"], [])


class ServiceMessageModelTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_snapshot_projects_the_controller_without_copying_history(self):
        self.s.event("Connected")
        self.s.event("Printer error", "Probe fault", fault=True)
        snapshot = self.s.snapshot()
        self.assertEqual(len(snapshot["events"]), 2)
        self.assertNotIn("history", snapshot["messages"])
        self.assertEqual(snapshot["messages"]["active"][0]["surface"], "error_indicator")
        self.s.submit({"action": "ack_errors"})
        self.assertEqual(self.s.snapshot()["messages"]["active"], [])
