"""Load the K2 Unlocked action profile installed with the touchscreen."""
import json
from pathlib import Path

from .unlocked import Unlocked


def select(config, root=None):
    root = Path(root) if root else Path(__file__).resolve().parents[2]
    path = root / "integration.json"
    packaged = json.loads(path.read_text()) if path.exists() else None
    configured = config.get("integration", "profile", fallback="unlocked")
    if configured != "unlocked" or (packaged is not None and (
            packaged.get("api_version") != 1 or packaged.get("profile") != "unlocked")):
        raise ValueError("Touchscreen package and configured integration do not match")
    return Unlocked(packaged)
