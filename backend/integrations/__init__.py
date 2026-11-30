"""Explicit integration selection; importing a profile performs no printer IO."""
import json
from pathlib import Path

from .openklipper import OpenKlipper
from .unlocked import Unlocked

PROFILES = {'unlocked': Unlocked, 'openklipper': OpenKlipper}


def select(config, root=None):
    root = Path(root) if root else Path(__file__).resolve().parents[2]
    path = root / 'integration.json'
    packaged = json.loads(path.read_text()) if path.exists() else None
    configured = config.get('integration', 'profile', fallback=None)
    # Existing source-run OpenKlipper configurations remain explicit legacy clients.
    name = configured or (packaged or {}).get('profile', 'openklipper')
    if name not in PROFILES:
        raise ValueError('Unknown touchscreen integration profile')
    if packaged and (packaged.get('api_version') != 1 or packaged.get('profile') != name):
        raise ValueError('Touchscreen package and configured integration do not match')
    return PROFILES[name]()
