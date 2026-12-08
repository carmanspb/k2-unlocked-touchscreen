"""Client for the local K2 System API."""

import json
import socket


class SystemAPIError(RuntimeError):
    """An error returned by the K2 System service."""


class SystemAPI:
    def __init__(self, path="/run/k2-unlocked/system.sock"):
        self.path = path

    def call(self, method, params=None, *, timeout=10):
        request = {"version": 1, "method": method}
        if params is not None:
            request["params"] = params

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(self.path)
            connection.sendall(json.dumps(request).encode() + b"\n")
            with connection.makefile("rb") as response:
                line = response.readline(64 * 1024)
        if not line.endswith(b"\n"):
            raise RuntimeError("Incomplete K2 System API response")
        payload = json.loads(line)
        if not isinstance(payload, dict):
            raise RuntimeError("Invalid K2 System API response")
        if "error" in payload:
            raise SystemAPIError(payload["error"]["message"])
        result = payload.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("Invalid K2 System API result")
        return result
