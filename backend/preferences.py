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
    legacy = path.with_name("native-screen-settings.json")
    try:
        result = json.loads(legacy.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            return {}
        save(path, result)
        return result
    except (OSError, ValueError):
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
