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
    incomplete = {"trial-identity", "trial-health", "confirmation", "cleanup", "status-unavailable"}
    raw_reason = value.get("reason")
    reason = raw_reason if isinstance(raw_reason, str) else ""
    target, current = value.get("target_version"), value.get("installed_version")
    if (reason in incomplete or (stage == "complete" and
            (raw_reason not in (None, "") or (current not in (None, "") and current != target)))):
        title = "Firmware upgrade incomplete"
        message = "The firmware upgrade could not be completed. Please report this issue on GitHub."
    elif stage == "complete":
        title = "Firmware upgrade status"
        message = "Firmware upgraded."
    elif reason == "download-failed":
        title = "Firmware download failed"
        message = "Check your connection and retry."
    else:
        title = "Firmware upgrade failed"
        message = ("The firmware installer could not start. Please report this issue on GitHub."
                   if reason in ("handoff-failed", "handoff-interrupted") else
                   "The firmware upgrade could not be completed. Please report this issue on GitHub.")
    version_pattern = r"[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta)\.[0-9]+)?"
    if (stage == "complete" and title == "Firmware upgrade status" and isinstance(target, str) and len(target) <= 48
            and re.fullmatch(version_pattern, target)):
        message = f"K2 Unlocked {target}\n{message}"
    result = {"message": message}
    attempt = value.get("attempt_id")
    if isinstance(attempt, str) and re.fullmatch(r"[A-Z2-7]{26}", attempt):
        result.update(firmware_result=stage, firmware_attempt=attempt, firmware_result_title=title)
        if (stage == "complete" and raw_reason in (None, "") and isinstance(target, str)
                and len(target) <= 48 and re.fullmatch(version_pattern, target)
                and current == target):
            # The system confirms the signed target, then reports actual running identity.
            # Leave older or incomplete receipts on the ordinary result dialog.
            result["firmware_installed_version"] = current
    return result


# Worker results with an actual failed transaction. Busy deferrals, explicit
# restart instructions and installed-but-unhealthy outcomes stay informational.
PACKAGE_FAILURE_RESULTS = {
    "Package update failed.",
    "Package update failed. Check the printer and installed versions.",
    "Package update interrupted. Check the printer before trying again.",
    "Could not start the package update.",
    "Update storage is unavailable.",
    "Cannot prepare update storage.",
    "Could not verify the update. Check for updates again.",
    "Could not confirm enough space for the update.",
    "Could not pause print submissions.",
}


def package_failure(state):
    job = state.get("package_job")
    result = state.get("package_result")
    if (not state.get("package_updating") and isinstance(job, str) and 0 < len(job) <= 128
            and isinstance(result, str) and result in PACKAGE_FAILURE_RESULTS):
        return job
    return ""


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


def release_text(body):
    """Render the release's Markdown as plain text for the native screen."""
    body = re.sub(r"(?m)^>[ \t]*\[![A-Z]+\][ \t]*\n?", "", body)
    body = re.sub(r"(?m)^>[ \t]?", "", body)
    body = re.sub(r"(?m)^###[ \t]+[^\w\n]*(.+)\n\n", r"\1\n", body)
    body = re.sub(r"(?m)^#{1,6}[ \t]+[^\w\n]*(.+)$", r"\1", body)
    body = re.sub(r"(?m)^- ", "• ", body)
    body = re.sub(r"\[([^\]\n]+)\]\(https?://[^)\n]+\)", r"\1", body)
    return body.replace("**", "").replace(chr(96), "").strip()


def release_preamble(body):
    """Preserve source order and distinguish H1/quoted notices from prose."""
    blocks = []
    for paragraph in re.split(r"\n[ \t]*\n", body.strip()):
        if not paragraph.strip():
            continue
        for part in re.split(r"(?m)(^#[ \t]+[^\n]+$)", paragraph):
            if not part.strip():
                continue
            heading = re.match(r"^#[ \t]+(.+)$", part.strip())
            notice = re.match(r"^>[ \t]*\[!([A-Z]+)\]", part.strip())
            text = release_text(part)
            if text:
                if notice:
                    text = f"{notice.group(1).title()}: {text}"
                blocks.append({"kind": "heading" if heading else "text", "text": text})
    return blocks


def release_notes(notes):
    """Keep the introductory Markdown in place and every H2 as a section."""
    notes = notes.translate(QUOTES).replace("\r\n", "\n")
    parts = re.split(r"(?m)^##[ \t]+(.+)$", notes)
    if len(parts) > 1 + 2 * 64:  # Bound the number of native rows.
        return {"notes": release_text(notes)}
    if len(parts) == 1:
        if re.search(r"(?m)^#[ \t]+|^>[ \t]*\[![A-Z]+\]", notes):
            return {"preamble": release_preamble(notes)}
        return {"notes": release_text(notes)}
    sections = []
    for title, body in zip(parts[1::2], parts[2::2]):
        name, _, version = title.strip().partition(" — ")
        sections.append({"name": name, "version": version, "text": release_text(body)})
    return {"preamble": release_preamble(parts[0]), "sections": sections}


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
    change = "updating" if package else "upgrading the firmware"
    if not connected and package:
        return f"Wait for the current operation to finish before {change}." if operation else ""
    if not package and (not connected or status.get("webhooks", {}).get("state") != "ready"):
        return "Wait for the printer connection and Klipper to be ready."
    state = status.get("print_stats", {}).get("state")
    if state == "printing":
        return f"Wait for the print to finish before {change}."
    if state == "paused":
        return f"Finish or cancel the paused print before {change}."
    if state == "error":
        return f"Clear the print error before {change}."
    motor = status.get("motor_control", {})
    if motor.get("is_homing"):
        return f"Wait for homing to finish before {change}."
    if not package and motor.get("motor_ready") is False:
        return f"Wait for the printer motors to become ready before {change}."
    cfs = status.get("k2_cfs", {})
    if cfs.get("change_pending") or (cfs.get("filament_activity") or {}).get("action") in {"load", "unload"}:
        return f"Wait for the filament change to finish before {change}."
    if ((not package and state not in {"standby", "complete", "cancelled"})
            or status.get("idle_timeout", {}).get("state") == "Printing" or operation):
        return f"Wait for the current operation to finish before {change}."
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
                raise OSError("Checking package update status after losing contact with K2 System.") from error
            raise OSError("K2 System is unavailable.") from error
    return firmware_command(action, **fields)


class FirmwareOfferChanged(ValueError):
    """The selected signed firmware offer is no longer current."""


def firmware_command(action, **fields):
    if action == "install":
        fields["confirmed"] = True
    try:
        return SystemAPI().call("firmware." + action, fields or None,
                                timeout=48 if action in {"check", "install"} else 6)
    except SystemAPIError as error:
        if action == "install" and error.code == "stale":
            raise FirmwareOfferChanged(str(error)) from error
        raise ValueError(str(error)) from error
    except (OSError, RuntimeError, ValueError) as error:
        raise OSError("Could not reach the firmware upgrade service.") from error
