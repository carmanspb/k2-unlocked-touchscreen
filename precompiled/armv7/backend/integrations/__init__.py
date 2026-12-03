"""Select the assembly-provided touchscreen integration."""
import json
from pathlib import Path

from .unlocked import Unlocked


def select(config, root=None):
    root = Path(root) if root else Path(__file__).resolve().parents[2]
    path = root / "integration.json"
    packaged = json.loads(path.read_text()) if path.exists() else None
    configured = config.get("integration", "profile", fallback=None)
    name = configured or (packaged or {}).get("profile", "unlocked")
    if name not in ("unlocked", "openklipper"):
        raise ValueError("Unknown touchscreen integration profile")
    if packaged and (packaged.get("api_version") != 1 or packaged.get("profile") != name):
        raise ValueError("Touchscreen package and configured integration do not match")
    if name == "unlocked":
        return Unlocked(packaged)
    from .openklipper import OpenKlipper
    return OpenKlipper()
