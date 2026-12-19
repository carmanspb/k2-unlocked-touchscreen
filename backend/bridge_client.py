"""Local Creality Bridge control socket. OpenRC stays in K2 System."""

import json
import socket
import time


_MESSAGES = {
    "registration_failed": "Registration failed. Check the .tk file and internet connection.",
    "cleanup_needed": "Registered. Remove the imported .tk file from the configuration folder.",
    "settings_failed": "Could not save Bridge settings.",
    "credentials_invalid": "The saved Cloud registration is invalid.",
    "delete_failed": "Could not remove the local Cloud registration.",
    "already_registered": "This printer is already registered.",
    "print_start_failed": "Could not start Creality Print. Check the LAN settings.",
    "cloud_start_failed": "Could not start Creality Cloud. Check the registration and Cloud settings.",
}


_KEY_ERRORS = {
    "missing": "Copy one .tk file beside creality-bridge.cfg, then try again.",
    "multiple": "Leave only one .tk file beside creality-bridge.cfg, then try again.",
    "unavailable": "Could not check the registration key. Try again.",
}


class BridgeClient:
    def __init__(self, path="/run/k2-unlocked/creality-bridge/control.sock"):
        self.path = path

    def _exchange(self, command):
        # OpenRC can report started a moment before the listener is ready.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(2 if command == "status" else 15)
            for attempt in range(6):
                try:
                    conn.connect(self.path)
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if command != "status" or attempt == 5:
                        raise
                    time.sleep(0.06)
            conn.sendall((command + "\n").encode("ascii"))
            with conn.makefile("rb") as stream:
                line = stream.readline(1024)
        if not line.endswith(b"\n"):
            raise ValueError("Incomplete Bridge response")
        return json.loads(line)

    def controls(self, action="status", enabled=None, confirm=False):
        if action in ("bridge_print_set", "bridge_cloud_set") and type(enabled) is bool:
            feature = "print" if action == "bridge_print_set" else "cloud"
            command = feature + (".on" if enabled else ".off")
        elif action == "bridge_delete" and confirm is True:
            command = "delete"
        elif action == "bridge_register":
            command = "register"
        elif action == "status":
            command = "status"
        else:
            raise ValueError("Invalid Bridge action")

        try:
            state = self._exchange(command)
        except (OSError, ValueError, RecursionError) as error:
            raise RuntimeError("Bridge controls unavailable. Reopen this page to retry.") from error
        registration = state.get("registration") if isinstance(state, dict) else None
        if (not isinstance(registration, dict)
                or type(state.get("print_enabled")) is not bool
                or type(state.get("cloud_enabled")) is not bool
                or type(registration.get("registered")) is not bool
                or registration.get("key_status") not in ("available", "missing", "multiple", "unavailable")
                or not isinstance(state.get("error", ""), str)):
            raise RuntimeError("Invalid Bridge status.")
        error = state.get("error", "")
        message = _MESSAGES.get(error, "Bridge command failed.") if error else ""
        if command == "register" and error == "registration_failed":
            message = _KEY_ERRORS.get(registration["key_status"], message)
        if (command == "register" and error in ("", "cleanup_needed")
                and registration["registered"] and not state["cloud_enabled"]):
            activated = self.controls("bridge_cloud_set", True)
            activation_error = activated["registration"]["error"]
            activated["registration"]["error"] = "\n\n".join(filter(None, (message, activation_error)))
            return activated
        return {"print_enabled": state["print_enabled"], "cloud_enabled": state["cloud_enabled"],
                "registration": {"registered": registration["registered"],
                                 "key_status": registration["key_status"], "error": message}}
