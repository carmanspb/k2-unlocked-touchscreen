#!/usr/bin/env python3
"""Install only missing tools for the CI stage that actually uses them."""
import argparse
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys


TOOLS = {
    "host": {"gcc": "gcc", "make": "make", "cmake": "cmake", "clang-format": "clang-format"},
    "assets": {"convert": "imagemagick", "rsvg-convert": "librsvg2-bin"},
    "arm": {"arm-linux-gnueabihf-gcc": "gcc-arm-linux-gnueabihf"},
}


def missing_packages(stage):
    packages = [package for tool, package in TOOLS[stage].items() if not shutil.which(tool)]
    if stage == "arm" and not Path("/usr/arm-linux-gnueabihf/lib/libc.a").is_file():
        packages.append("libc6-dev-armhf-cross")
    return sorted(set(packages))


def install(stage):
    packages = missing_packages(stage)
    if packages:
        print("Installing missing %s tools: %s" % (stage, ", ".join(packages)), flush=True)
        subprocess.run(["sudo", "apt-get", "update"], check=True)
        subprocess.run([
            "sudo", "env", "DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=a",
            "apt-get", "install", "--no-install-recommends", "--no-upgrade", "-y", *packages,
        ], check=True)
    else:
        print("Using existing %s tools; apt setup skipped" % stage, flush=True)
    if stage == "host" and importlib.util.find_spec("PIL") is None:
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "pillow"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=TOOLS)
    install(parser.parse_args().stage)
