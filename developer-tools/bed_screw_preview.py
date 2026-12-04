#!/usr/bin/env python3
"""Launch the isolated native interaction study. All values are synthetic."""
import argparse
import os
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCREENS = {"intro": 0, "prepare": 1, "heating": 2, "survey": 3, "baseline": 4,
           "adjust": 5, "settle": 6, "checking": 7, "next-screw": 8, "verify": 11}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--probe", action="store_true", help="PR Touch without live guidance")
    modes.add_argument("--mode", choices=["cartographer", "prtouch"], default="prtouch")
    acknowledgements = parser.add_mutually_exclusive_group()
    acknowledgements.add_argument("--confirmed", action="store_true", help="Show the Cartographer setup confirmation checked")
    acknowledgements.add_argument("--unconfirmed", action="store_true", help="Leave confirmation unchecked: use the PR Touch fallback")
    parser.add_argument("--model", choices=["K2", "K2 Pro", "K2 Plus"], default="K2 Plus")
    parser.add_argument("--scenario", choices=["normal", "small", "overshoot", "wrong", "unstable", "curvature"], default="normal")
    parser.add_argument("--screen", choices=[*SCREENS, "calibration", "options", "live", "broader", "done", "cancel"], default="calibration")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--geometry", type=Path)
    parser.add_argument("--record-commands", type=Path)
    args = parser.parse_args()
    binary = Path(os.environ.get("SCREEN_BINARY", ROOT / "out/host-experimental/k2-unlocked-screen"))
    if not binary.exists():
        parser.error("Build with -DBED_SCREW_PREVIEW=ON first; see developer-tools/BED-SCREW-PREVIEW.md")
    with tempfile.TemporaryDirectory(prefix="bed-screw-preview-") as tmp:
        tmp = Path(tmp)
        fixture, actions = tmp / "state.json", tmp / "actions.json"
        subprocess.run(["python3", str(ROOT / "developer-tools/demo_snapshot.py"), str(fixture), "--case", "idle"], check=True, stdout=subprocess.DEVNULL)
        steps = ["screw:open", "screw:options", "screw:model:" + str(["K2", "K2 Pro", "K2 Plus"].index(args.model)),
                 "screw:outcome:" + str(["normal", "small", "overshoot", "wrong", "unstable", "curvature"].index(args.scenario)), "screw:resume"]
        steps.append("screw:probe" if args.probe or args.mode == "prtouch" else "screw:cart")
        screen = args.screen
        if screen in SCREENS:
            steps += ["screw:next"] * SCREENS[screen]
        elif screen == "live":
            steps += ["screw:next"] * 5 + ["screw:turn", {"advance_ms": 5000}]
        elif screen == "options":
            steps.append("screw:options")
        elif screen == "broader":
            steps += ["screw:options", "screw:outcome:4", "screw:resume"] + ["screw:next"] * 8
        elif screen in ("done"):
            steps += ["screw:next"] * 12

        elif screen == "cancel":
            steps += ["screw:next"] * 5 + ["screw:cancel"]
        elif screen == "calibration":
            steps.append("screw:exit")
        if not args.unconfirmed and (args.confirmed or args.screen not in ("intro", "prepare", "calibration", "options")) and "screw:next" in steps:
            steps.insert(steps.index("screw:next")+1, "screw:confirm_cart")
        actions.write_text(json.dumps(steps))
        command = [str(binary), "--assets", str(ROOT / "assets/generated"), "--fixture", str(fixture),
                   "--page", "calibration", "--actions", str(actions)]
        for option, value in [("--snapshot", args.snapshot), ("--geometry", args.geometry), ("--record-commands", args.record_commands)]:
            if value:
                value = value.resolve(); value.parent.mkdir(parents=True, exist_ok=True)
                command += [option, str(value)]
        subprocess.run(command, check=True)

if __name__ == "__main__":
    main()
