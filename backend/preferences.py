"""Editable touchscreen preferences."""

import configparser
import json
import os
import tempfile
from pathlib import Path


BOOL_KEYS = {"first_run_complete", "calibration_completion_unknown"}
INT_KEYS = {"brightness", "sleep_after", "idle"}


def load(path):
    path = Path(path)
    if path.exists():
        try:
            config = configparser.ConfigParser(interpolation=None)
            with path.open(encoding="utf-8") as stream:
                config.read_file(stream)
            if "preferences" not in config:
                return {}
            result = dict(config["preferences"])
            for key in BOOL_KEYS & result.keys():
                result[key] = config["preferences"].getboolean(key)
            for key in INT_KEYS & result.keys():
                result[key] = config["preferences"].getint(key)
            return result
        except (OSError, ValueError, configparser.Error):
            return {}
    return {}


def save(path, values):
    path = Path(path)
    config = configparser.ConfigParser(interpolation=None)
    config["preferences"] = {key: str(value).lower() if isinstance(value, bool) else str(value)
                             for key, value in values.items()}
    temporary = path.with_suffix(path.suffix + ".new")
    with temporary.open("w", encoding="utf-8") as stream:
        config.write(stream)
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def save_setup(path, completed):
    """Publish a complete record even if power is lost during an update."""
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump({"setup_version": 1, "completed": completed}, stream)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def setup_complete(path, prefs):
    legacy = prefs.get("first_run_complete") is True
    if path is None:
        return legacy
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if legacy:
            save_setup(path, True)
        return legacy
    except (ValueError, OSError):
        return False
    return (isinstance(record, dict) and record.get("setup_version") == 1
            and record.get("completed") is True)
