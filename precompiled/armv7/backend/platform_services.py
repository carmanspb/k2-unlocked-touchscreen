"""Printer metadata transformations used by the touchscreen."""

import json
import re

def file_filaments(meta):
    """The filaments a print file uses, from Moonraker's metadata, as
    [{"tool": n, "colour": "RRGGBB" or "", "type": "PLA" or ""}]. OrcaSlicer
    lists every filament of the project; the ones with no weight in
    filament_weights are not printed and left out."""

    def as_list(value):
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value]
        value = str(value or "").strip()
        if value.startswith("["):
            try:
                return [str(v) for v in json.loads(value)]
            except ValueError:
                value = value.strip("[]")
        return [v.strip(" \"'") for v in re.split(r"[;,]", value)]

    colours = [
        c.strip().lstrip("#")[:6].upper()
        for c in as_list(meta.get("filament_colors") or meta.get("extruder_colors"))
    ]
    colours = [c if re.fullmatch(r"[0-9A-F]{6}", c) else "" for c in colours]
    kinds = [k.strip().upper() for k in as_list(meta.get("filament_type"))]
    while colours and not colours[-1]:
        colours.pop()
    while kinds and not kinds[-1]:
        kinds.pop()
    count = max(len(colours), len(kinds))
    weights = meta.get("filament_weights")
    used = list(range(count))
    if isinstance(weights, (list, tuple)) and len(weights) == count:
        try:
            picked = [i for i in used if float(weights[i] or 0) > 0]
        except (TypeError, ValueError):
            picked = []
        used = picked or used
    return [
        {
            "tool": i,
            "colour": colours[i] if i < len(colours) else "",
            "type": kinds[i] if i < len(kinds) else "",
        }
        for i in used
    ]
