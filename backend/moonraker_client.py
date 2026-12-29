"""All touchscreen HTTP transport and response timeouts for Moonraker."""

import base64
import hashlib
import http.client
import json
import math
import os
import select
import socket
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, fields


DEFAULT = object()
RESTART_PATHS = {"/printer/restart", "/printer/firmware_restart"}


@dataclass(frozen=True)
class MoonrakerTimeouts:
    read: float = 10
    quick_setting: float = 10
    media: float = 15
    upload: float = 30
    restart: float = 120
    long_command: float = 0  # Zero disables the response limit.
    bed_adjustment: float = 900
    bed_mesh: float = 3600
    cleanup: float = 30
    startup: float = 120
    stream_connect: float = 5
    stream_handshake: float = 3
    stream_idle: float = 15

    @classmethod
    def from_config(cls, config):
        values = {}
        for field in fields(cls):
            value = config.getfloat("moonraker_timeouts", field.name,
                                    fallback=field.default)
            valid = math.isfinite(value) and 0 <= value <= 7200
            if not valid or (value == 0 and field.name != "long_command"):
                raise ValueError("Invalid Moonraker timeout: " + field.name)
            values[field.name] = value
        return cls(**values)


DEFAULT_TIMEOUTS = MoonrakerTimeouts()


def response_timeout(path, timeout, timeouts, *, mutation=False):
    if timeout is not DEFAULT:
        return timeout
    if path in RESTART_PATHS:
        return timeouts.restart
    if path in ("/printer/gcode/script", "/printer/print/start", "/printer/print/cancel"):
        return timeouts.long_command or None
    return timeouts.quick_setting if mutation else timeouts.read


def request_json(base, path, body=None, *, method=None, timeout=DEFAULT,
                 accept_disconnect=False, timeouts=DEFAULT_TIMEOUTS):
    payload = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        base.rstrip("/") + path, payload, {"Content-Type": "application/json"}, method=method
    )
    try:
        mutation = body is not None or method in ("POST", "DELETE")
        with urllib.request.urlopen(
            request, timeout=response_timeout(path, timeout, timeouts, mutation=mutation)
        ) as response:
            return json.load(response)["result"]
    except urllib.error.HTTPError as error:
        try:
            message = json.load(error).get("error", {}).get("message", str(error))
        finally:
            error.close()
        raise RuntimeError(message) from None
    except urllib.error.URLError as error:
        if (path in RESTART_PATHS or accept_disconnect) and isinstance(
            error.reason, (TimeoutError, ConnectionResetError, http.client.RemoteDisconnected)
        ):
            return {}
        raise
    except (http.client.RemoteDisconnected, http.client.IncompleteRead,
            ConnectionResetError, TimeoutError):
        if path in RESTART_PATHS or accept_disconnect:
            # Moonraker may close its response while Klipper restarts. The
            # screen continues watching readiness instead of claiming failure.
            return {}
        raise


def read_bytes(base, path, *, headers=None, limit, media=False, timeouts=DEFAULT_TIMEOUTS):
    request = urllib.request.Request(base.rstrip("/") + path, headers=headers or {})
    with urllib.request.urlopen(
        request, timeout=timeouts.media if media else timeouts.read
    ) as response:
        return response.read(limit), response.status

OBJECTS = (
    "webhooks",
    "bed_inspection",
    "print_watch",
    "pause_resume",
    "print_stats",
    "virtual_sdcard",
    "display_status",
    "extruder",
    "heater_bed",
    "heater_generic chamber_heater",
    "hark_chamber",
    "temperature_sensor chamber_temperature",
    "fan",
    "fan_generic auxiliary_fan",
    "fan_generic exhaust_fan",
    "heater_fan hotend_fan",
    "output_pin chamber_led",
    "stepper_enable",
    "toolhead",
    "gcode_move",
    "exclude_object",
    "bed_mesh",
    "k2_cfs",
    "hark_cfs_slots",
    "gcode_macro START_PRINT",
    "pa_pressure_log",
    "gcode_macro _PA_STATIC_SAVE",
    "filament_switch_sensor filament_sensor",
    "idle_timeout",
    "configfile",
    "motor_control",
)

# The filament catalog is queried separately from live slot telemetry.
SLOT_FIELDS = (
    "slots", "revision", "tool_map", "tool_map_set", "tool_map_file",
    "tool_map_external", "map_tools", "map_targets",
)


class Moonraker:
    def __init__(self, base, timeouts=DEFAULT_TIMEOUTS):
        self.base = base.rstrip("/")
        self.timeouts = timeouts

    def request(self, path, body=None, timeout=DEFAULT, method=None,
                accept_disconnect=False):
        return request_json(
            self.base, path, body, timeout=timeout, method=method,
            accept_disconnect=accept_disconnect, timeouts=self.timeouts
        )

    def read_bytes(self, path, *, headers=None, limit, media=False):
        return read_bytes(self.base, path, headers=headers, limit=limit, media=media,
                          timeouts=self.timeouts)

    def status_snapshot(self, objects=None, timeout=DEFAULT):
        objects = objects if objects is not None else {
            name: list(SLOT_FIELDS) if name == "hark_cfs_slots" else
                  ["save_config_pending"] if name == "configfile" else None for name in OBJECTS
        }
        if hasattr(self, "integration"):
            objects = self.integration.subscription(objects)
        path = "/printer/objects/query?" + "&".join(
            urllib.parse.quote(name)
            + ("=" + ",".join(fields) if fields is not None else "")
            for name, fields in objects.items()
        )
        if timeout is not DEFAULT:
            return self.request(path, timeout=timeout)
        return self.request(path)

    def query(self):
        return self.status_snapshot()["status"]

    def settings(self):
        settings = self.request("/printer/objects/query?configfile=settings")["status"][
            "configfile"
        ]["settings"]
        if getattr(self, "integration", None):
            return self.integration.settings(settings)
        return settings

    def run_gcode(self, script, timeout=DEFAULT):
        if script.strip() == "SAVE_CONFIG":
            return self.request("/printer/gcode/script", {"script": script},
                                self.timeouts.restart if timeout is DEFAULT else timeout,
                                accept_disconnect=True)
        limit = (self.timeouts.long_command or None) if timeout is DEFAULT else timeout
        return self.request("/printer/gcode/script", {"script": script}, limit)

    def files(self, root="gcodes"):
        if hasattr(self, "integration") and root in {"gcodes", "timelapse"}:
            action = "files.list" if root == "gcodes" else "recordings.list"
            return self.integration.profile.request(self, action)
        return self.request("/server/files/list?root=" + root)

    def metadata(self, path):
        return self.request(
            "/server/files/metadata?filename=" + urllib.parse.quote(path, safe="")
        )

    def upload_file(self, source, basename, *, root="gcodes", path="usb_imports"):
        boundary = "native-screen-" + uuid.uuid4().hex
        fields = [
            ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
             % (boundary, key, value)).encode()
            for key, value in (("root", root), ("path", path))
        ]
        fields.append(
            ('--%s\r\nContent-Disposition: form-data; name="file"; '
             'filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n'
             % (boundary, basename)).encode()
        )
        prefix = b"".join(fields)
        suffix = ("\r\n--%s--\r\n" % boundary).encode()
        url = urllib.parse.urlsplit(self.base)
        connection_type = (http.client.HTTPSConnection if url.scheme == "https"
                           else http.client.HTTPConnection)
        connection = connection_type(url.hostname, url.port, timeout=self.timeouts.upload)
        try:
            with source.open("rb") as handle:
                size = os.fstat(handle.fileno()).st_size
                connection.putrequest("POST", url.path.rstrip("/") + "/server/files/upload")
                connection.putheader("Content-Type", "multipart/form-data; boundary=" + boundary)
                connection.putheader("Content-Length", str(len(prefix) + size + len(suffix)))
                connection.endheaders()
                connection.send(prefix)
                remaining = size
                while remaining:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise RuntimeError("USB file changed during import.")
                    connection.send(chunk)
                    remaining -= len(chunk)
                connection.send(suffix)
            response = connection.getresponse()
            payload = json.loads(response.read())
            if response.status >= 400:
                raise RuntimeError(payload.get("error", {}).get("message", "USB import failed"))
            return payload["result"]["item"]["path"]
        finally:
            connection.close()


class WebSocket:
    """Small RFC6455 client for Moonraker's local JSON-RPC status stream.

    HTTP queries are retained for startup, reconnect and command validation.
    Fragmented messages and ping/close frames are handled; frame sizes bounded.
    """

    def __init__(self, base, timeouts=DEFAULT_TIMEOUTS):
        self.timeouts = timeouts
        self.wake = None
        self.on_wake = None
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme != "http":
            raise ValueError(
                "WebSocket stream requires local HTTP; use bounded polling for HTTPS"
            )
        host, port = parsed.hostname, parsed.port or 80
        self.sock = socket.create_connection((host, port), timeout=timeouts.stream_connect)
        try:
            self.sock.settimeout(timeouts.stream_handshake)
            key = base64.b64encode(os.urandom(16)).decode()
            path = parsed.path.rstrip("/") + "/websocket"
            self.sock.sendall(
                (
                    "GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
                    "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                    "Sec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)
                ).encode()
            )
            self.buffer = b""
            while b"\r\n\r\n" not in self.buffer:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise EOFError("Moonraker closed the WebSocket handshake")
                self.buffer += chunk
                if len(self.buffer) > 16384:
                    raise RuntimeError("Invalid WebSocket handshake")
            header, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
                ).digest()
            )
            if not header.startswith(b"HTTP/1.1 101") or accept not in header:
                raise RuntimeError("Moonraker rejected WebSocket upgrade")
        except Exception:
            self.sock.close()
            raise

    def send(self, value, opcode=1):
        payload = json.dumps(value).encode() if opcode == 1 else value
        mask = os.urandom(4)
        length = len(payload)
        head = bytes([0x80 | opcode, 0x80 | (length if length < 126 else 126)])
        if length >= 126:
            head += struct.pack("!H", length)
        self.sock.sendall(
            head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        )

    def read(self, count):
        idle_since = time.monotonic()
        while len(self.buffer) < count:
            try:
                if self.wake is not None:
                    readable, _, _ = select.select(
                        [self.sock, self.wake.reader], [], [], self.timeouts.stream_handshake
                    )
                    if self.wake.reader in readable:
                        self.wake.drain()
                        self.on_wake()
                    if self.sock not in readable:
                        if readable:
                            continue
                        raise socket.timeout()
                chunk = self.sock.recv(65536)
            except socket.timeout:
                if time.monotonic() - idle_since > self.timeouts.stream_idle:
                    raise TimeoutError("Moonraker status stream timed out")
                self.send(b"", 9)
                continue
            idle_since = time.monotonic()
            if not chunk:
                raise EOFError("Moonraker disconnected")
            self.buffer += chunk
        result, self.buffer = self.buffer[:count], self.buffer[count:]
        return result

    def receive(self):
        fragments = []
        while True:
            first, second = self.read(2)
            length = second & 127
            if length == 126:
                length = struct.unpack("!H", self.read(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self.read(8))[0]
            if length > 2 * 1024 * 1024:
                raise RuntimeError("Oversize status frame")
            if second & 128:
                raise RuntimeError("Masked server frame")
            payload = self.read(length)
            opcode = first & 15
            if opcode == 8:
                raise EOFError("Moonraker closed stream")
            if opcode == 9:
                self.send(payload, 10)
                continue
            if opcode == 10:
                continue
            fragments.append(payload)
            if sum(map(len, fragments)) > 2 * 1024 * 1024:
                raise RuntimeError("Oversize status message")
            if first & 128:
                return json.loads(b"".join(fragments))

    def close(self):
        self.sock.close()

