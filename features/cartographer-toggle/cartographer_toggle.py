"""Adapter for the K2 Cartographer readiness and runtime verification."""

import time
from pathlib import Path

IDLE = {"standby", "complete", "cancelled", "error"}
DEVICE = Path("/dev/k2-cartographer")


def device_connected():
    return DEVICE.exists()


def require_device():
    if not device_connected():
        raise ValueError(
            "Please make sure Cartographer 3D is connected properly.\n"
            "Guides: k2unlocked.org"
        )




def blocked(status, connected, operations, *, saves_pending=False):
    if not connected or status.get("webhooks", {}).get("state") != "ready":
        return "Printer is not ready"
    if status.get("print_stats", {}).get("state") not in IDLE:
        return "Unavailable during printing or while print state is unknown"
    if operations:
        return "Wait for the current operation to finish"
    if status.get("idle_timeout", {}).get("state") not in ("Idle", "Ready"):
        return "Wait for printer movement to finish"
    if not saves_pending and status.get("configfile", {}).get("save_config_pending"):
        return "Wait for the pending configuration save to finish"
    cfs = status.get("k2_cfs", {})
    if cfs.get("change_pending") or (cfs.get("filament_activity") or {}).get(
        "action"
    ) in ("load", "unload"):
        return "Wait for the filament change to finish"
    return ""


def verify_runtime(mr, enabled, *, timeout=25):
    """Wait for the new host, configuration and native initialization, bounded."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status = mr.query()
            settings = mr.settings()
            if (
                status.get("webhooks", {}).get("state") == "ready"
                and ("cartographer" in settings) is enabled
                and ("mcu cartographer" in settings) is enabled
            ):
                return
        except (OSError, RuntimeError, KeyError, ValueError):
            pass
        time.sleep(0.5)
    raise RuntimeError(
        "Klipper did not return with the requested Cartographer configuration. Check printer logs before retrying."
    )
