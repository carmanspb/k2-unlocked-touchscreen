#!/usr/bin/env python3
"""Assemble a versioned ARM runtime package from an already completed build."""

import argparse
import gzip
import tarfile
import hashlib
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT / "installation"))
from validate_package import fingerprint, source_inputs, validate


def copy_png(source, destination):
    """Copy PNG chunks verbatim except build-time timestamp metadata."""
    data = source.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Invalid PNG signature: {source}")
    output = bytearray(data[:8])
    offset = 8
    while offset + 12 <= len(data):
        length = struct.unpack_from(">I", data, offset)[0]
        kind = data[offset + 4:offset + 8]
        end = offset + 12 + length
        if end > len(data):
            raise ValueError(f"Truncated PNG chunk: {source}")
        timestamp = kind == b"tIME"
        if kind in (b"tEXt", b"zTXt", b"iTXt"):
            keyword = data[offset + 8:offset + 8 + length].split(b"\0", 1)[0].lower()
            timestamp = keyword.startswith(b"date:") or keyword in (b"creation time", b"modification time")
        if not timestamp:
            output.extend(data[offset:end])
        offset = end
        if kind == b"IEND":
            if length or offset != len(data):
                raise ValueError(f"Invalid PNG end: {source}")
            destination.write_bytes(output)
            return
    raise ValueError(f"Missing PNG end: {source}")


def rootfs_archive(package, output):
    """Distribution component tree; no host paths, identities or installer execution."""
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('wb') as raw, gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as compressed:
        with tarfile.open(fileobj=compressed,mode='w') as archive:
            for source in sorted(package.rglob('*')):
                if not source.is_file():continue
                info=tarfile.TarInfo('usr/share/k2-unlocked-touchscreen/'+source.relative_to(package).as_posix())
                info.size=source.stat().st_size
                info.mode=0o755 if source.name in ('openklipper-screen','start.sh') else 0o644
                with source.open('rb') as data:archive.addfile(info,data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=ROOT / "out/arm")
    parser.add_argument("--integration-root", type=Path, help="K2-OpenKlipper checkout when building the standalone touchscreen repository")
    parser.add_argument("--integration", choices=("unlocked","openklipper"),default="unlocked")
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    if args.integration=="openklipper" and not args.integration_root:
        parser.error("OpenKlipper packaging requires --integration-root")
    if args.integration=="unlocked" and args.integration_root:
        parser.error("Unlocked packages use component source, not an OpenKlipper installer context")
    integration = args.integration_root.resolve() if args.integration_root else REPO
    component_repo = ROOT
    binary = args.build / "openklipper-screen"
    header = binary.read_bytes()[:20]
    if (
        header[:6] != b"\x7fELF\x01\x01"
        or struct.unpack_from("<H", header, 18)[0] != 40
    ):
        raise SystemExit("Expected a 32-bit little-endian ARM executable")
    revision = subprocess.check_output(
        ["git", "-C", str(component_repo), "rev-parse", "HEAD"], text=True
    ).strip()
    inputs = source_inputs(ROOT, integration,args.integration)
    for name, digest in inputs.items():
        context_file = name in ("VERSION", "install.sh")
        repo = integration if context_file else component_repo
        git_path = name.removeprefix("touchscreen/") if not context_file else name
        recorded = subprocess.run(
            ["git", "-C", str(repo), "show", "HEAD:" + git_path], capture_output=True, check=False
        )
        if recorded.returncode or hashlib.sha256(recorded.stdout).hexdigest() != digest:
            raise SystemExit(
                "Commit build/runtime source inputs before packaging: " + name
            )
    cache = (args.build / "CMakeCache.txt").read_text()
    if "SCREEN_BED_SCREW_ADJUST:BOOL=" not in cache:
        raise SystemExit("Reconfigure the build with an explicit experimental feature setting")
    bed_screws = "SCREEN_BED_SCREW_ADJUST:BOOL=ON" in cache
    profile=json.loads((args.build/"integration.json").read_text())
    if profile.get("profile") != args.integration:
        raise SystemExit("Build and package integration targets do not match; reconfigure CMake")
    package = args.output or (ROOT/"precompiled/armv7" if args.integration=="unlocked" else ROOT/"out/packages/openklipper/armv7")
    if package.exists():
        shutil.rmtree(package)
    (package / "assets").mkdir(parents=True)
    (package / "licenses").mkdir()
    shutil.copy2(binary, package / binary.name)
    (package / binary.name).chmod(0o755)
    for source in (ROOT / "assets/generated").glob("*.png"):
        copy_png(source, package / "assets" / source.name)
    for source in (ROOT / "assets").glob("printer-*.png"):
        copy_png(source, package / "assets" / source.name)
    shutil.copy2(ROOT / "LICENSE", package / "licenses/Touchscreen-LICENSE")
    for source in (ROOT / "assets").glob("*-LICENSE"):
        shutil.copy2(source, package / "licenses" / source.name)
    for source in (args.build / "licenses").glob("*"):
        shutil.copy2(source, package / "licenses" / source.name)
    if (
        not (package / "licenses/LVGL-LICENSE").exists()
        or not (package / "licenses/cJSON-LICENSE").exists()
    ):
        raise SystemExit(
            "Dependency licences missing; reconfigure CMake before packaging"
        )
    digest = fingerprint(inputs)
    version = ((ROOT if args.integration=="unlocked" else integration) / "VERSION").read_text().strip() + "+native." + digest[:12]
    (package / "VERSION").write_text(version + "\n")
    (package/"integration.json").write_text(json.dumps(profile,indent=2)+"\n")
    backend_ignored = ["__pycache__"]
    if args.integration == "unlocked":
        backend_ignored.append("openklipper.py")
    shutil.copytree(ROOT/"backend", package/"backend",
                    ignore=shutil.ignore_patterns(*backend_ignored))
    if args.integration == "openklipper":
        default_profile = Path("integration-profiles/unlocked.json")
        (package / default_profile).parent.mkdir()
        shutil.copy2(ROOT / default_profile, package / default_profile)
    shutil.copytree(ROOT/"features/cartographer-toggle",package/"features/cartographer-toggle",ignore=shutil.ignore_patterns("__pycache__","tests","screenshots","*.c","*.h","*.md"))
    if bed_screws:
        shutil.copytree(ROOT/"features/bed_screw_adjust",package/"features/bed_screw_adjust",ignore=shutil.ignore_patterns("__pycache__","verification","ui","*.md"))
        shutil.copy2(ROOT/"features/__init__.py",package/"features/__init__.py")
    for name in ("launch.py",):shutil.copy2(ROOT/"runtime"/name,package/name)
    shutil.copy2(ROOT/"runtime"/("start-unlocked.sh" if args.integration=="unlocked" else "start.sh"),package/"start.sh")
    cfg=(ROOT/"runtime"/("native-screen.cfg.example" if args.integration=="unlocked" else "openklipper-screen.cfg.example")).read_text()
    cfg=cfg.replace('name: OpenKlipper','name: '+profile['brand']).replace('http://127.0.0.1:7126',profile['moonraker'])
    (package/"native-screen.cfg.example").write_text(cfg)
    manifest = {
        "integration": {"profile": args.integration,"api_version":1},
        "build_features": {"bed_screw_adjust": bed_screws},
        "format": 1,
        "built_from_commit": revision,
        "source_inputs": inputs,
        "source_fingerprint": digest,
        "target": "armv7-linux-gnueabihf",
        "files": {},
    }
    for source in sorted(package.rglob("*")):
        if source.is_file():
            manifest["files"][str(source.relative_to(package))] = hashlib.sha256(
                source.read_bytes()
            ).hexdigest()
    (package / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    validate(ROOT, package, integration,args.integration)
    print(package)
    if args.integration=="unlocked":
        archive=ROOT/"out/packages/unlocked/touchscreen-rootfs.tar.gz"
        rootfs_archive(package,archive)
        print(archive)


if __name__ == "__main__":
    main()
