"""State for Klipper's ``// action:prompt_*`` G-code response protocol."""


class GcodePrompts:
    def __init__(self):
        self.current = None
        self.pending = None
        self.generation = 0

    def response(self, line):
        if not isinstance(line, str) or not line.startswith("// action:prompt_"):
            return False
        command, _, value = line[10:].partition(" ")
        if command == "prompt_begin":
            self.pending = {"title": value[:120], "detail": "", "buttons": []}
        elif command == "prompt_text" and self.pending is not None:
            self.pending["detail"] = value[:1000]
        elif command in ("prompt_button", "prompt_footer_button") and self.pending is not None:
            label, separator, rest = value.partition("|")
            script, _, style = rest.partition("|")
            if (separator and label and script and len(script) <= 256 and
                    len(self.pending["buttons"]) < 4):
                self.pending["buttons"].append({
                    "label": label[:80], "script": script, "style": style[:32]
                })
        elif command == "prompt_show":
            if self.pending:
                self.generation += 1
                self.pending["id"] = self.generation
                self.current = self.pending
            self.pending = None
        elif command == "prompt_end":
            self.generation += 1
            self.current = None
            self.pending = None
        return True

    def restore_filament(self, state):
        current = self.current or {}
        if not state:
            if current.get("filament"):
                self.current = None
                return True
            return False
        if current and current["title"] != state["title"] and not current.get("filament"):
            return False
        if current.get("filament") == state:
            return False
        if current.get("title") != state["title"]:
            self.generation += 1
            self.current = {"id": self.generation, "title": state["title"],
                            "detail": state["detail"], "buttons": [
                {"label": "Continue print", "style": "primary",
                 "script": "M24" if state["start"] else "RESUME"},
                {"label": "Cancel print", "style": "error",
                 "script": "SDCARD_RESET_FILE" if state["start"] else "CANCEL_PRINT"}]}
        self.current["detail"] = state["detail"]
        self.current["filament"] = state
        return True

    def restore_bed_inspection(self, status):
        if status.get("blocked"):
            if self.current is None:
                self.generation += 1
                self.current = {
                    "id": self.generation,
                    "title": "Bed debris detected",
                    "detail": "Remove the object from the bed before retrying homing",
                    "buttons": [{"label": "Retry homing", "script": "RETRY_BED_INSPECTION",
                                 "style": "primary"},
                                {"label": "Cancel homing", "script": "CANCEL_BED_INSPECTION",
                                 "style": "error"}],
                }
        elif self.current and any(button["script"] == "RETRY_BED_INSPECTION"
                                  for button in self.current["buttons"]):
            self.generation += 1
            self.current = None

    def restore_failed_print(self, status):
        alerts = {
            "Print needs attention": (
                "failed_prompt_active",
                "Something appears to have gone wrong with the print. Check it before continuing",
            ),
            "Filament may not be extruding": (
                "no_extrusion_prompt_active",
                "Oh-oh… It looks like filament isn't extruding as expected. "
                "Check whether the nozzle or extruder is blocked.",
            ),
        }
        printing = status.get("print_active")
        if self.current and self.current.get("title") in alerts:
            flag, _ = alerts[self.current["title"]]
            controls = {button["script"] for button in self.current["buttons"]}
            if (not printing or not status.get(flag)) and controls >= {"RESUME", "CANCEL_PRINT"}:
                self.generation += 1
                self.current = None
        if not printing or self.current is not None:
            return
        for title, (flag, detail) in alerts.items():
            if status.get(flag):
                self.generation += 1
                self.current = {
                    "id": self.generation, "title": title, "detail": detail,
                    "buttons": [
                        {"label": "Continue print", "script": "RESUME", "style": "primary"},
                        {"label": "Cancel print", "script": "CANCEL_PRINT", "style": "error"},
                    ],
                }
                return
