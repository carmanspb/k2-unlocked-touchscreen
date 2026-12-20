"""Feature controls exposed by the local Print Watch daemon."""

import time

from system_api import SystemAPI, SystemAPIError


FEATURES = ("bed_debris", "failed_print", "no_extrusion")


class PrintWatchClient:
    def __init__(self, path="/run/k2-unlocked/print-watch/control.sock"):
        self.api = SystemAPI(path)

    def state(self, feature):
        if feature not in FEATURES:
            raise ValueError("Unsupported Print Watch feature")
        state = self._call("print_watch.get", {"feature": feature}, timeout=4)
        if (state.get("feature") != feature or type(state.get("available")) is not bool
                or type(state.get("enabled")) is not bool):
            raise RuntimeError("Print Watch returned an invalid Print Watch state.")
        return state

    def set_enabled(self, feature, enabled):
        if feature not in FEATURES or type(enabled) is not bool:
            raise ValueError("Invalid Print Watch setting")
        state = self._call("print_watch.set", {"feature": feature, "enabled": enabled}, timeout=5)
        if (state.get("feature") != feature or state.get("available") is not True
                or state.get("enabled") is not enabled):
            raise RuntimeError("Print Watch did not apply the requested setting.")
        return state

    def _call(self, method, params, *, timeout):
        for attempt in range(6 if method == "print_watch.get" else 1):
            try:
                return self.api.call(method, params, timeout=timeout)
            except (FileNotFoundError, ConnectionRefusedError) as error:
                if method != "print_watch.get" or attempt == 5:
                    raise RuntimeError("Print Watch is unavailable. Try again in a moment.") from error
                time.sleep(0.1)
            except SystemAPIError as error:
                raise RuntimeError(str(error)) from error
            except (OSError, ValueError, RuntimeError) as error:
                raise RuntimeError("Print Watch is unavailable. Try again in a moment.") from error
