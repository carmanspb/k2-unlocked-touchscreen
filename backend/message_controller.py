"""Own touchscreen messages and project them for history, notices and action screens."""

import time

from gcode_prompts import GcodePrompts

STATUS_HISTORY_LIMIT = 200
ERROR_HISTORY_LIMIT = 50


class MessageController:
    def __init__(self):
        self.events = []
        self.notices = []
        self.history_id = 0
        self.prompts = GcodePrompts()

    @staticmethod
    def retained(records):
        """Keep independent RAM budgets without changing chronological order."""
        remaining = {False: STATUS_HISTORY_LIMIT, True: ERROR_HISTORY_LIMIT}
        result = []
        for record in reversed(records):
            fault = bool(record.get("fault"))
            if remaining[fault]:
                result.append(record)
                remaining[fault] -= 1
        return result[::-1]

    def event(self, title, detail="", *, fault=False, modal=False, filament_slot=None,
              history_only=False, silent=False):
        detail = str(detail).strip().lstrip("!").strip() if fault else str(detail)
        if fault and any(
            item.get("fault") and item.get("detail") == detail and
            time.time() - item["time"] < 3
            for item in (self.events if history_only else self.notices)
        ):
            return None
        self.history_id += 1
        record = {
            "id": self.history_id, "title": str(title), "detail": detail,
            "time": time.time(), "fault": fault, "silent": silent, "timed": False,
        }
        if filament_slot is not None:
            record["filament_slot"] = filament_slot
        self.events = self.retained(self.events + [record])
        if not history_only and (fault or modal or filament_slot is not None):
            self.notices = self.retained(self.notices + [record])
        return record

    def clear_errors(self):
        """A confirmed Klipper restart clears errors, preserving Status history."""
        events = [item for item in self.events if not item.get("fault")]
        notices = [item for item in self.notices if not item.get("fault")]
        if len(events) == len(self.events) and len(notices) == len(self.notices):
            return False
        self.events, self.notices = events, notices
        # Snapshot encoders use this revision to skip unchanged history lists.
        self.history_id += 1
        return True

    def acknowledge(self, identifier):
        self.notices = [item for item in self.notices if item["id"] != identifier]

    def acknowledge_errors(self):
        self.notices = [item for item in self.notices if not item.get("fault")]

    def clear_filament_slot(self, slot):
        self.notices = [item for item in self.notices if item.get("filament_slot") != slot]

    def response_line(self, line, status):
        previous = self.prompts.current
        handled = self.prompts.response(line)
        box = status.get("box") or {}
        if line in ("// action:prompt_end", "// action:prompt_show"):
            # Status identifies the current external attendance prompt.
            # Never offer a generic Continue while its status update is in flight.
            prompt = self.prompts.current
            if (prompt and "filament_prompt" in box
                    and prompt["title"] in ("Insert filament", "Pull out filament", "Change filament")
                    and [b["script"] for b in prompt["buttons"]] in (
                        ["RESUME", "CANCEL_PRINT"], ["M24", "SDCARD_RESET_FILE"])):
                self.prompts.current = None
                state = box["filament_prompt"] or {}
                if (state.get("title") != prompt["title"]
                        or state.get("start") != (prompt["buttons"][0]["script"] == "M24")):
                    return handled
            self.prompts.restore_filament(box.get("filament_prompt"))
        if line == "// action:prompt_end":
            # Web dismissal and Klipper resolution send the same event.
            # Keep Print Watch controls available until status clears the alert.
            self.prompts.restore_bed_inspection(status.get("bed_inspection", {}))
            self.prompts.restore_failed_print(status.get("print_watch", {}))
            restored = self.prompts.current
            if previous and restored and previous["title"] == restored["title"]:
                previous_actions = {button["script"] for button in previous["buttons"]}
                restored_actions = {button["script"] for button in restored["buttons"]}
                if restored_actions <= previous_actions:
                    self.prompts.current = previous
        return handled

    def restore_bed_inspection(self, status):
        before = self.prompts.current
        self.prompts.restore_bed_inspection(status)
        return before != self.prompts.current

    def restore_failed_print(self, status):
        before = self.prompts.current
        self.prompts.restore_failed_print(status)
        return before != self.prompts.current

    def reset_connection(self):
        self.prompts.current = None
        self.prompts.pending = None

    def model(self, status, connected, *, restarting=False, include_history=False):
        """One semantic contract; legacy snapshot fields remain view adapters."""
        active = [self._notice_model(event) for event in self.notices]
        inspection = status.get("bed_inspection") or {}
        if inspection.get("blocked"):
            startup = (status.get("print_watch") or {}).get("startup_retry_pending", False)
            active.append({
                "id": "bed_inspection", "source": "klipper", "severity": "action_required",
                "title": "Bed debris detected",
                "detail": "Remove the object from the bed before retrying homing",
                "actions": [
                    {"label": "Retry and continue" if startup else "Retry homing",
                     "command": "RETRY_BED_INSPECTION"},
                    {"label": "Cancel print" if startup else "Cancel homing",
                     "command": "CANCEL_PRINT" if startup else "CANCEL_BED_INSPECTION"},
                ],
                "clear_when": "bed_inspection.blocked=false", "surface": "bed_debris",
            })
        webhooks = status.get("webhooks") or {}
        if not restarting and (webhooks.get("state") in ("error", "shutdown") or
                               (not connected and webhooks.get("state") == "ready")):
            active.append({
                "id": "printer_unavailable", "source": "klipper", "severity": "blocking",
                "title": "Printer unavailable", "detail": webhooks.get("state_message") or
                "Printer controls are unavailable. You can try restarting the printer control software.",
                "actions": [{"label": "Restart Klipper", "action": "restart"},
                            {"label": "Restart firmware", "action": "firmware_restart"}],
                "clear_when": "webhooks.state=ready", "surface": "printer_status",
            })
        prompt = self.prompts.current
        if prompt and not any(message["id"] == "bed_inspection" for message in active):
            active.append({
                "id": f"gcode_prompt:{prompt['id']}", "source": "klipper",
                "severity": "action_required", "title": prompt["title"],
                "detail": prompt["detail"], "actions": prompt["buttons"],
                "clear_when": "prompt_end", "surface": "dialog",
            })
        result = {"active": active}
        if include_history:
            result["history"] = [self._event_model(event) for event in self.events]
        return result

    @classmethod
    def _notice_model(cls, event):
        message = cls._event_model(event)
        fault = event.get("fault", False)
        filament = event.get("filament_slot")
        message.update({
            "severity": "error" if fault else "action_required",
            "actions": [] if fault else [{"label": "Add details" if filament else "OK",
                                         "action": "ack", "id": event["id"]}],
            "clear_when": "error_log_opened" if fault else "acknowledged",
            "surface": "error_indicator" if fault else
                       "filament_dialog" if filament else "dialog",
        })
        return message

    @staticmethod
    def _event_model(event):
        fault = event.get("fault", False)
        title = event.get("title", "")
        source = ("klipper" if title in ("Printer error", "Klipper error") else
                  "cfs" if event.get("filament_slot") else
                  "network" if title.startswith("Wi-Fi") else "touchscreen")
        return {
            "id": f"event:{event['id']}", "source": source,
            "severity": "error" if fault else "information",
            "title": title, "detail": event.get("detail", ""),
            "actions": [], "clear_when": "history_retention",
            "surface": "error_log" if fault else "status_log",
        }
