"""Read installed versions and communicate with the local firmware updater."""

import json
import os
import platform
import re
import socket
from pathlib import Path

from system_api import SystemAPI, SystemAPIError

FIRMWARE = Path("/etc/k2-unlocked/firmware-version")
APK_DB = Path("/lib/apk/db/installed")
RUNTIME = Path("/run/k2-unlocked/update")
MAX_MESSAGE = 65536


def release_notes(notes):
    """Split the release's Markdown component headings into touchscreen sections."""
    notes = notes.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'}))
    notes = notes.replace("\r\n", "\n")
    parts = re.split(r"(?m)^##[ \t]+(.+)$", notes)
    if len(parts) == 1 or len(parts) > 1 + 2 * 64:  # Bound the number of native rows.
        return {"notes": notes}
    sections = []
    if parts[0].strip():
        sections.append({"name": "Overview", "text": parts[0].strip()})
    for title, body in zip(parts[1::2], parts[2::2]):
        name, _, version = title.strip().partition(" — ")
        body = re.sub(r"(?m)^###[ \t]+[^\w\n]*(.+)\n\n", r"\1\n", body)
        body = re.sub(r"(?m)^- ", "• ", body)
        body = re.sub(r"\[([^\]\n]+)\]\(https?://[^)\n]+\)", r"\1", body)
        body = body.replace("**", "").replace(chr(96), "").strip()
        sections.append({"name": "Overview" if name == "K2 Unlocked" else name,
                         "version": version, "text": body})
    return {"sections": sections}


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
    return {"package_id": plan, "packages": [
        dict(item, name=package_name(item["name"]), new=not item["installed"])
        if item["name"].startswith("k2-") else item
        for item in items
    ]}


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
    methods = {"update_packages": "packages.start", "check": "packages.check",
               "status": "packages.status", "set_automatic": "packages.automatic"}
    if action in methods:
        try:
            return SystemAPI().call(methods[action], fields or None,
                                    timeout=48 if action == "check" else 6)
        except SystemAPIError as error:
            raise ValueError(str(error)) from error
        except (OSError, RuntimeError, ValueError) as error:
            # A dropped start reply is ambiguous. Never send a second start.
            if action == "update_packages":
                raise OSError("Checking update status after losing contact with K2 System.") from error
            raise OSError("K2 System is unavailable.") from error
    return firmware_command(action, **fields)


def firmware_command(action, **fields):
    messages = exchange(dict(action=action, **fields), timeout=30 if action == "check" else 5)
    try:
        response = next(messages)
    finally:
        messages.close()
    if response.get("ok") is not True:
        raise ValueError(str(response.get("error") or "Firmware updater rejected the request")[:512])
    return response
