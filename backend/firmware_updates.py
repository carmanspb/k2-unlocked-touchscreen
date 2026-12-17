"""Read installed versions and communicate with the local firmware updater."""

import json
import os
import platform
import socket
from pathlib import Path

FIRMWARE = Path("/etc/k2-unlocked/firmware-version")
APK_DB = Path("/lib/apk/db/installed")
RUNTIME = Path("/run/k2-unlocked/update")
MAX_MESSAGE = 65536


def package_name(package):
    name = package.removeprefix("k2-").removeprefix("unlocked-")
    return name.replace("-", " ").title()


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


def installed_components():
    """Read the running root's APK inventory, including packages added after assembly."""
    try:
        release = platform.freedesktop_os_release()
    except (AttributeError, OSError):
        release = {}
    system = [
        ("K2 Unlocked", read_version(FIRMWARE)),
        ("Platform", release.get("K2_PLATFORM_VERSION")),
        ("Kernel", os.uname().release),
        ("Alpine Linux", release.get("VERSION_ID")),
    ]
    items = [{"name": name, "version": value or "Unavailable", "system": True}
             for name, value in system]
    packages = []
    try:
        with APK_DB.open(encoding="utf-8", errors="replace") as stream:
            package = ""
            for line in stream:
                if line.startswith("P:"):
                    package = line[2:].strip()
                elif line.startswith("V:") and package.startswith("k2-"):
                    packages.append({"name": package_name(package), "version": line[2:].strip()})
                    package = ""
    except OSError:
        return items + [{"name": "Package list unavailable", "version": ""}]
    return items + sorted(packages, key=lambda item: item["name"].casefold())


def package_update(state):
    """Keep the updater's complete transaction together, including dependencies."""
    items = state.get("packages", [])
    if not items:
        return {}
    plan = state.get("package_id")
    if not isinstance(plan, str) or not 0 < len(plan) <= 128 or not isinstance(items, list):
        raise ValueError("Invalid package update")
    for item in items:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) and len(item[key]) <= 128
            and (item[key] or key == "installed") for key in ("name", "version", "installed")
        ):
            raise ValueError("Incomplete package update")
    return {"package_id": plan, "packages": items}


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
