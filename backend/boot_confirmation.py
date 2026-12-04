"""Read the platform's boot confirmation status away from the renderer."""

from pathlib import Path
import time

from firmware_updates import read_object

STATUS = Path("/run/k2-unlocked/update/installation.json")


def read_status(path):
    document = read_object(path)
    attempt = document.get("attempt_id")
    kind = document.get("kind")
    state = document.get("state")
    if (
        not isinstance(attempt, str) or not 0 < len(attempt) <= 128
        or kind not in ("install", "update")
        or state not in ("pending", "confirmed", "failed")
    ):
        raise ValueError("Invalid boot confirmation status")
    status = {"attempt_id": attempt, "kind": kind, "state": state}
    for key in ("message", "report_path", "fallback"):
        value = document.get(key)
        if isinstance(value, str):
            status[key] = value[:512]
    status["fallback_verified"] = document.get("fallback_verified") is True
    return status


def watch(publish, path=STATUS):
    """Wait briefly for initial publication, then follow an active attempt."""
    deadline = time.monotonic() + 120
    previous = None
    state = None
    while state == "pending" or time.monotonic() < deadline:
        try:
            info = path.stat()
            stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
            if stamp != previous:
                status = read_status(path)
                previous = stamp
                state = status["state"]
                publish(status)
                if state != "pending":
                    return
        except (OSError, ValueError):
            pass
        time.sleep(2)
