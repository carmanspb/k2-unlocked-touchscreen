"""Editable touchscreen preferences with one-time legacy JSON import."""

import configparser
import json
import os
from pathlib import Path


BOOL_KEYS = {"first_run_complete", "calibration_completion_unknown"}
INT_KEYS = {"brightness", "sleep_after", "idle"}


def load(path):
    path = Path(path)
    if path.exists():
        config = configparser.ConfigParser(interpolation=None)
        with path.open(encoding="utf-8") as stream:
            config.read_file(stream)
        if "preferences" not in config:
            raise ValueError(f"Missing [preferences] section in {path}")
        result = dict(config["preferences"])
        for key in BOOL_KEYS & result.keys():
            result[key] = config["preferences"].getboolean(key)
        for key in INT_KEYS & result.keys():
            result[key] = config["preferences"].getint(key)
        return result
    legacy = path.with_name("native-screen-settings.json")
    if legacy.exists():
        result = json.loads(legacy.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError(f"Invalid preferences in {legacy}")
        save(path, result)
        return result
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
