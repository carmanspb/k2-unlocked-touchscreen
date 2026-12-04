"""Versioned routing for validated touchscreen actions."""
import string


class ActionProfile:
    def __init__(self, definition):
        if definition.get("action_api_version") != 1:
            raise ValueError("Unsupported touchscreen action profile version")
        self.actions = definition.get("actions")
        if not isinstance(self.actions, dict) or not self.actions:
            raise ValueError("Touchscreen action profile is empty")
        for name, entry in self.actions.items():
            if not isinstance(entry, dict):
                raise ValueError(f"Invalid touchscreen action: {name}")
            routes = {"gcode", "path", "unsupported"} & entry.keys()
            if len(routes) != 1 or any(not isinstance(entry[key], str)
                                       or not entry[key] for key in routes):
                raise ValueError(f"Invalid routing for touchscreen action: {name}")
            if "path" in routes and (
                    not entry["path"].startswith(("/printer/", "/server/", "/machine/"))
                    or entry.get("method") not in {"GET", "POST", "DELETE"}):
                raise ValueError(f"Invalid Moonraker route for touchscreen action: {name}")

    def entry(self, name, settings=None):
        entry = self.actions.get(name)
        if not entry:
            raise ValueError(f"No routing for touchscreen action: {name}")
        if "unsupported" in entry:
            raise ValueError(entry["unsupported"])
        if entry.get("requires") and entry["requires"] not in (settings or {}):
            raise ValueError("Calibration is not configured")
        return entry

    @staticmethod
    def render(template, values):
        for _, field, _, conversion in string.Formatter().parse(template):
            if field is not None and (not field.isidentifier() or conversion):
                raise ValueError("Invalid touchscreen action parameter")
        if any("\r" in value or "\n" in value for value in values.values()
               if isinstance(value, str)):
            raise ValueError("Multiline touchscreen action parameter")
        return template.format_map(values)

    def command(self, action, settings=None, **values):
        return self.render(self.entry(action, settings)["gcode"], values)

    def request(self, moonraker, name, body=None, **values):
        entry = self.entry(name)
        path = self.render(entry["path"], values)
        method = entry["method"]
        # Moonraker's client uses POST when a body is present and GET otherwise.
        if method == "POST":
            return moonraker.request(path, {} if body is None else body)
        if method == "GET":
            return moonraker.request(path)
        return moonraker.request(path, method=method)
