"""Read installed versions and communicate with the local firmware updater."""

import json
import os
import platform
import socket
from pathlib import Path

FIRMWARE = Path("/etc/k2-unlocked/firmware-version")
COMPONENTS = FIRMWARE.with_name("firmware-components.json")
RUNTIME = Path("/run/k2-unlocked/update")
MAX_MESSAGE = 65536
COMPONENT_NAMES = {
    "touchscreen": "Touchscreen",
    "klipper": "Klipper",
    "moonraker": "Moonraker",
    "mainsail": "Mainsail",
    "fluidd": "Fluidd",
    "camera": "Camera",
    "creality-bridge": "Creality Bridge",
    "cartographer": "Cartographer",
}


def read_version(path):
    try:
        return path.read_text(encoding="utf-8").strip()[:128]
    except (OSError, UnicodeError):
        return ""


def read_object(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_MESSAGE + 1)
    if len(data) > MAX_MESSAGE:
        raise ValueError("Firmware metadata exceeds the size limit")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Invalid firmware metadata")
    return value


def installed_components(version, screen_root):
    items = [{"name": "K2 Unlocked", "version": version}] if version else []
    try:
        versions = read_object(COMPONENTS)
    except (OSError, ValueError):
        versions = {}
    if "touchscreen" not in versions:
        screen_version = read_version(screen_root / "VERSION")
        if screen_version:
            versions["touchscreen"] = screen_version
    for component, value in versions.items():
        if component not in {"platform", "config"} and isinstance(value, str) and value:
            items.append(
                {
                    "name": COMPONENT_NAMES.get(component, component[:80]),
                    "version": value[:128],
                }
            )
    try:
        release = platform.freedesktop_os_release()
        linux = release.get("PRETTY_NAME") or release.get("VERSION_ID") or "Unavailable"
    except (AttributeError, OSError):
        linux = "Unavailable"
    items.extend((
        {"name": "Linux version", "version": linux[:128]},
        {"name": "Kernel version", "version": os.uname().release[:128]},
    ))
    return items


def exchange(request, *, subscribe=False, timeout=5):
    """A command returns one JSON object; a subscription streams state changes."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(str(RUNTIME / "updater.sock"))
        connection.sendall(json.dumps(request).encode() + b"\n")
        with connection.makefile("rb") as stream:
            while True:
                line = stream.readline(MAX_MESSAGE + 1)
                if not line:
                    raise OSError("Firmware updater disconnected")
                if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
                    raise ValueError("Invalid firmware updater response")
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError("Invalid firmware updater response")
                yield value
                if not subscribe:
                    return
                connection.settimeout(None)


def command(action, **fields):
    messages = exchange(dict(action=action, **fields), timeout=30 if action == "check" else 5)
    try:
        response = next(messages)
    finally:
        messages.close()
    if response.get("ok") is not True:
        raise ValueError(str(response.get("error") or "Firmware updater rejected the request")[:512])
    return response
