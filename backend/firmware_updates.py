"""Read installed versions and communicate with the local firmware updater."""

import configparser
import json
import logging
import os
import platform
import re
from pathlib import Path

from system_api import SystemAPI, SystemAPIError

FIRMWARE = Path("/etc/k2-unlocked/firmware-version")
APK_DB = Path("/lib/apk/db/installed")
COMPONENT_VERSIONS = Path("/usr/share/k2-unlocked/versions")
RUNTIME = Path("/run/k2-unlocked/update")
MAX_MESSAGE = 65536
RELEASE_CHANNELS = ("stable", "beta", "alpha")


def channel_state(value):
    """Accept only a complete authoritative channel setting from K2 System."""
    if not isinstance(value, dict):
        return {}
    fields = {key: value.get(key) for key in ("installed_channel", "preferred_channel")}
    return fields if all(channel in RELEASE_CHANNELS for channel in fields.values()) else {}

def firmware_result(value):
    """Present fixed update outcomes, not arbitrary subprocess/error output."""
    stage = value.get("stage")
    if stage not in ("failed", "complete"):
        return {}
    failure = {
        "download-failed": "Firmware download failed. Check your connection and retry in Software updates.",
        "offer-changed": "The available firmware changed. Check for updates again.",
        "handoff-failed": "The firmware installer could not start. Retry in Software updates.",
        "handoff-interrupted": "The installer did not complete startup. Retry in Software updates, or share update logs.",
        "trial-identity": "The installed firmware could not be confirmed. Check Installed software and share update logs before retrying.",
        "trial-health": "Firmware booted, but printer services did not become ready. Share update logs before retrying.",
        "confirmation": "Firmware confirmation failed. Share update logs before retrying.",
        "cleanup": "Firmware was verified, but update cleanup is incomplete. Share update logs before retrying.",
        "status-unavailable": "Firmware update status could not be verified. Check Installed software and share update logs before retrying.",
    }
    reason = value.get("reason")
    if stage == "complete":
        message = ("Firmware installed and verified, but the confirmation status could not be saved."
                   if reason == "status-unavailable" else "Firmware updated.")
    else:
        message = failure.get(reason if isinstance(reason, str) else "",
                              "Firmware update stopped. Check the printer.")
    version_pattern = r"[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta)\.[0-9]+)?"
    target = value.get("target_version")
    if isinstance(target, str) and len(target) <= 48 and re.fullmatch(version_pattern, target):
        message = f"K2 Unlocked {target}\n{message}"
    current = value.get("installed_version")
    if (stage == "failed" and isinstance(current, str) and len(current) <= 48
            and re.fullmatch(version_pattern, current)):
        message += f"\nRunning firmware: {current}."
    result = {"message": message}
    attempt = value.get("attempt_id")
    if isinstance(attempt, str) and re.fullmatch(r"[A-Z2-7]{26}", attempt):
        result.update(firmware_result=stage, firmware_attempt=attempt)
    return result


CHECK_TIMING_DEFAULTS = {
    "startup_delay_seconds": 30,
    "check_interval_seconds": 43200,
    "retry_interval_seconds": 300,
}


def load_check_timing(path):
    """Seed the printer-local updater config once and read its timing."""
    config = configparser.ConfigParser(interpolation=None)
    config["firmware"] = {key: str(value) for key, value in CHECK_TIMING_DEFAULTS.items()}
    try:
        with path.open("x", encoding="utf-8") as stream:
            config.write(stream)
    except FileExistsError:
        pass
    except OSError as error:
        logging.warning("Could not create updater config %s: %s", path, error)

    config.clear()
    try:
        with path.open(encoding="utf-8") as stream:
            config.read_file(stream)
    except (OSError, ValueError, configparser.Error) as error:
        logging.warning("Could not read updater config %s: %s", path, error)
        return CHECK_TIMING_DEFAULTS.copy()

    timing = {}
    for key, default in CHECK_TIMING_DEFAULTS.items():
        try:
            seconds = config.getint("firmware", key, fallback=default)
            minimum = 0 if key == "startup_delay_seconds" else 1
            if not minimum <= seconds <= 2**31 - 1:
                raise ValueError("delay out of range")
        except ValueError:
            logging.warning("Invalid %s in %s, using %d seconds", key, path, default)
            seconds = default
        timing[key] = seconds
    return timing


QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})


def release_notes(notes):
    """Split the release's Markdown component headings into touchscreen sections."""
    notes = notes.translate(QUOTES)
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


PACKAGE_NAMES = {
    "k2-bootsplash": "Boot Splash",
    "k2-dev-wifi": "K2 Developer Wi-Fi",
    "k2-print-watch": "K2 Print Watch",
    "k2-print-watch-model-bed-debris": "Bed Debris Detection Model",
    "k2-print-watch-model-failed-print": "Failed Print Detection Model",
    "k2-timelapse": "K2 Time-lapse",
    "k2-unlocked-config": "K2 Config",
    "k2-unlocked-ngnix-config": "NGINX Config",
    "k2-unlocked-nginx-config": "NGINX Config",
}


def package_name(package):
    if package in PACKAGE_NAMES:
        return PACKAGE_NAMES[package]
    # Keep the K2 prefix on native services and the product names of bundled apps.
    return package.removeprefix("k2-unlocked-").replace("-", " ").title()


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


def installed_version(package, apk_version):
    """Use the component release only when its marker belongs to the installed APK."""
    if "/" in package or "\x00" in package:
        return apk_version
    try:
        marker = read_object(COMPONENT_VERSIONS / f"{package}.json")
    except (OSError, ValueError):
        return apk_version
    version = marker.get("component_version")
    if (marker.get("apk_version") == apk_version and isinstance(version, str)
            and 0 < len(version) <= 128 and version.isprintable() and not version.isspace()):
        return version
    return apk_version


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
                    packages.append({"name": package_name(package),
                                     "version": installed_version(package, line[2:].strip())})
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
    return {"package_id": plan, "packages": review_rows(items, state.get("releases", []))}


def review_rows(items, releases):
    """Collapse display rows only. Installation still uses the original plan ID."""
    rows = {}
    for item in items:
        name = item["name"]
        row = dict(item)
        if name.startswith("k2-"):
            row.update(name=package_name(name), new=not item["installed"])
        if row.get("notes"):
            row["notes"] = row["notes"].translate(QUOTES)
        rows[(name, item["version"])] = row
    for release in releases:
        members = [(item["name"], item["version"]) for item in release["packages"]]
        if not members or any(key not in rows or rows[key] is None for key in members):
            continue
        notes = release["notes"].translate(QUOTES)
        if len(members) == 1:
            rows[members[0]]["notes"] = notes
            continue
        repo = release["repository"].split("/")[-1]
        name = "K2 Platform Services" if repo == "k2-unlocked-platform-services" else package_name(repo)
        details = []
        for key in members:
            item = rows[key]
            before = item["installed"]
            label = before + " → " if before else "New package  ·  "
            details.append({"name": item["name"], "change": label + item["version"]})
        # Keep the group at the first member's position in the original review.
        first = next(key for key in rows if key in members)
        for key in members:
            rows[key] = None
        rows[first] = {"name": name, "version": release["tag"], "members": details,
                       "notes": notes}
    return [row for row in rows.values() if row is not None]


def install_wait_reason(status, connected, operation=False, *, package=False):
    if not connected and package:
        return "Wait for the current operation to finish before updating." if operation else ""
    if not package and (not connected or status.get("webhooks", {}).get("state") != "ready"):
        return "Wait for the printer connection and Klipper to be ready."
    state = status.get("print_stats", {}).get("state")
    if state == "printing":
        return "Wait for the print to finish before updating."
    if state == "paused":
        return "Finish or cancel the paused print before updating."
    if state == "error":
        return "Clear the print error before updating."
    motor = status.get("motor_control", {})
    if motor.get("is_homing"):
        return "Wait for homing to finish before updating."
    if not package and motor.get("motor_ready") is False:
        return "Wait for the printer motors to become ready before updating."
    cfs = status.get("k2_cfs", {})
    if cfs.get("change_pending") or (cfs.get("filament_activity") or {}).get("action") in {"load", "unload"}:
        return "Wait for the filament change to finish before updating."
    if ((not package and state not in {"standby", "complete", "cancelled"})
            or status.get("idle_timeout", {}).get("state") == "Printing" or operation):
        return "Wait for the current operation to finish before updating."
    return ""


def command(action, **fields):
    methods = {"update_packages": "packages.start", "check": "packages.check",
               "status": "packages.status", "set_automatic": "packages.automatic"}
    if action in methods:
        try:
            return SystemAPI().call(methods[action], fields or None,
                                    timeout=48 if action == "check" else 15 if action == "update_packages" else 6)
        except SystemAPIError as error:
            raise ValueError(str(error)) from error
        except (OSError, RuntimeError, ValueError) as error:
            # A dropped start reply is ambiguous. Never send a second start.
            if action == "update_packages":
                raise OSError("Checking update status after losing contact with K2 System.") from error
            raise OSError("K2 System is unavailable.") from error
    return firmware_command(action, **fields)


def firmware_command(action, **fields):
    if action == "install":
        fields["confirmed"] = True
    try:
        return SystemAPI().call("firmware." + action, fields or None,
                                timeout=48 if action in {"check", "install"} else 6)
    except SystemAPIError as error:
        raise ValueError(str(error)) from error
    except (OSError, RuntimeError, ValueError) as error:
        raise OSError("Could not reach the firmware updater.") from error
