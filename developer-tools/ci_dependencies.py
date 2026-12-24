#!/usr/bin/env python3
"""Install only missing tools for the CI stage that actually uses them."""
import argparse
import hashlib
import importlib.util
import os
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


INSTALL = ["install", "--no-install-recommends", "--no-upgrade", "-y"]


def arm_archives(packages):
    """Ask APT for exact filenames and signed-index hashes, including transitive dependencies."""
    result = subprocess.run([
        "apt-get", "--print-uris", "--download-only", "-o", "Acquire::ForceHash=SHA256",
        *INSTALL, *packages,
    ], check=True, text=True, capture_output=True)
    archives = {}
    for line in result.stdout.splitlines():
        if line.startswith("'"):
            _, name, _, digest = line.split()
            if digest.startswith("SHA256:") and Path(name).name == name:
                archives[name] = digest.removeprefix("SHA256:")
    return archives


def plan_arm():
    packages = missing_packages("arm")
    if not packages:
        return
    subprocess.run(["sudo", "apt-get", "update"], check=True)
    archives = arm_archives(packages)
    if archives:
        key = hashlib.sha256(str(sorted(archives.items())).encode()).hexdigest()
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("key=" + key, file=output)


def verified_archives(directory, expected):
    # APT may trust an existing archive by size. Check every restored file first.
    directory.mkdir(exist_ok=True)
    for path in directory.glob("*.deb"):
        if (path.is_symlink() or path.name not in expected
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected[path.name]):
            path.unlink()
    return ["-o", f"Dir::Cache::archives={directory}"]


def install(stage, planned=False):
    packages = missing_packages(stage)
    if packages:
        print("Installing missing %s tools: %s" % (stage, ", ".join(packages)), flush=True)
        options = []
        if planned:
            directory = Path(os.environ["RUNNER_TEMP"]) / "arm-debs"
            options = verified_archives(directory, arm_archives(packages))
        else:
            subprocess.run(["sudo", "apt-get", "update"], check=True)
        subprocess.run([
            "sudo", "env", "DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_MODE=a",
            "apt-get", *options, *INSTALL, *packages,
        ], check=True)
    else:
        print("Using existing %s tools; apt setup skipped" % stage, flush=True)
    if stage == "host" and importlib.util.find_spec("PIL") is None:
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "pillow"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=TOOLS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="Update APT and emit the ARM cache key")
    mode.add_argument("--install-plan", action="store_true", help="Check restored ARM downloads and install")
    args = parser.parse_args()
    if (args.plan or args.install_plan) and args.stage != "arm":
        parser.error("Only ARM setup uses a download cache")
    if args.plan:
        plan_arm()
    else:
        install(args.stage, args.install_plan)
