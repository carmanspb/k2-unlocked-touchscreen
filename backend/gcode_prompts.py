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

    def restore_bed_inspection(self, status):
        if status.get("blocked"):
            if self.current is None:
                self.generation += 1
                self.current = {
                    "id": self.generation,
                    "title": "Bed debris detected",
                    "detail": "Remove the object from the bed before retrying homing.",
                    "buttons": [{"label": "Retry homing", "script": "RETRY_BED_INSPECTION",
                                 "style": "primary"}],
                }
        elif self.current and any(button["script"] == "RETRY_BED_INSPECTION"
                                  for button in self.current["buttons"]):
            self.generation += 1
            self.current = None
