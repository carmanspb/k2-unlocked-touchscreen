#!/usr/bin/env python3
"""Check the shipped ARM package against its source inputs before installation."""

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
from pathlib import Path

OPENRC_SERVICES = ("k2-touchscreen", "k2-touchscreen-backend")


def source_inputs(source):
    source = Path(source)
    paths = []
    for folder in ("src", "backend", "features", "runtime", "build", "installation", "assets", "integration-profiles", "openrc"):
        paths.extend(
            p
            for p in (source / folder).rglob("*")
            if p.is_file()
            and not (folder == "features" and "verification" in p.relative_to(source).parts)
            and not any(
                part in ("__pycache__", "generated")
                for part in p.relative_to(source).parts
            )
            and (folder != "features" or (
                "tests" not in p.relative_to(source).parts
                and p.suffix in (".py", ".json", ".c", ".h")
            ))
        )
    paths += [
        source / "developer-tools" / name
        for name in (
            "build.sh",
            "build_assets.py",
            "build_printer_layers.py",
            "package_arm.py",
            "package.json",
            "package-lock.json",
        )
    ]
    paths.append(source / "LICENSE")
    return {
        "touchscreen/" + p.relative_to(source).as_posix(): hashlib.sha256(
            p.read_bytes()
        ).hexdigest()
        for p in sorted(paths)
    }


def fingerprint(inputs):
    return hashlib.sha256(
        json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def validate(source, package):
    source, package = Path(source), Path(package)
    manifest = json.loads((package / "manifest.json").read_text())
    if manifest.get("format") != 1 or manifest.get("target") != "armv7-linux-gnueabihf":
        raise ValueError("Unsupported native touchscreen package")
    target = manifest.get("integration", {}).get("profile")
    if target != "unlocked":
        raise ValueError("Wrong integration target for this package")
    if "integration" in manifest and manifest["integration"].get("api_version") != 1:
        raise ValueError("Unsupported integration contract version")
    inputs = source_inputs(source)
    if manifest.get("source_inputs") != inputs or manifest.get(
        "source_fingerprint"
    ) != fingerprint(inputs):
        raise ValueError(
            "Precompiled touchscreen needs rebuilding for these source inputs"
        )
    files = manifest.get("files", {})
    if "integration" in manifest:
        identity=json.loads((package/"integration.json").read_text())
        if identity.get("profile") != target or identity.get("api_version") != 1:
            raise ValueError("Package integration identity does not match its manifest")
        if target=="unlocked" and not {"backend/service.py","start.sh","touchscreen.cfg.example","integration.json"} <= files.keys():
            raise ValueError("Incomplete Unlocked runtime")
        if target == "unlocked" and (
            identity.get("action_api_version") != 1
            or not isinstance(identity.get("actions"), dict)
            or not identity["actions"]
        ):
            raise ValueError("Unlocked runtime needs a versioned Unlocked action profile")
        if not manifest.get("build_features",{}).get("bed_screw_adjust",False) and (package/"features/bed_screw_adjust").exists():
            raise ValueError("Disabled experimental feature was included in runtime")
    required = {
        "k2-unlocked-screen",
        "VERSION",
        "assets/nav-house-56.png",
        "assets/printer-with-cfs-base.png",
        "assets/status-printer-base.png",
        "assets/package-28.png",
        "assets/package-delivery-136.png",
        "assets/status-debris-overlay.png",
        "assets/status-connection-overlay.png",
        "assets/printer-spool-1.png",
        "assets/printer-spool-2.png",
        "assets/printer-spool-3.png",
        "assets/printer-spool-4.png",
        "licenses/Touchscreen-LICENSE",
        "licenses/LVGL-LICENSE",
        "licenses/cJSON-LICENSE",
        "licenses/Liberation-LICENSE",
        "licenses/Noto-LICENSE",
        "licenses/Lucide-LICENSE",
    }
    service_paths = {f"openrc/{service}" for service in OPENRC_SERVICES}
    source_services = {name for name in service_paths if f"touchscreen/{name}" in inputs}
    if source_services and source_services != service_paths:
        raise ValueError("Incomplete OpenRC source definitions")
    if service_paths.intersection(files) != source_services:
        raise ValueError("Package OpenRC services do not match source definitions")
    if not required <= files.keys():
        raise ValueError("Incomplete touchscreen runtime package")
    for name, expected in files.items():
        path = package / name
        if (
            not name
            or Path(name).is_absolute()
            or ".." in Path(name).parts
            or path.is_symlink()
            or package.resolve() not in path.resolve().parents
        ):
            raise ValueError("Invalid package path")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("Package checksum mismatch: " + name)
    for name in source_services:
        path = package / name
        if not os.access(path, os.X_OK):
            raise ValueError("OpenRC service is not executable: " + name)
        if path.read_bytes() != (source / name).read_bytes():
            raise ValueError("OpenRC service differs from its source: " + name)
    if not os.access(package / "k2-unlocked-screen", os.X_OK):
        raise ValueError("Native touchscreen binary is not executable")
    binary = (package / "k2-unlocked-screen").read_bytes()
    if re.search(rb"/(?:home|Users|root)/", binary) or os.fsencode(source.resolve()) in binary:
        raise ValueError("Native touchscreen binary contains a personal build path")
    header = binary[:20]
    if (
        len(header) < 20
        or header[:6] != b"\x7fELF\x01\x01"
        or struct.unpack_from("<H", header, 18)[0] != 40
    ):
        raise ValueError("Expected a little-endian 32-bit ARM executable")
    return manifest


def validate_provenance(source, manifest):
    """Reject a matching but stale package from a squashed or unrelated branch."""
    revision = manifest.get("built_from_commit", "")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Missing exact package source commit")
    result = subprocess.run(
        ["git", "-C", str(source), "merge-base", "--is-ancestor", revision, "HEAD"],
        capture_output=True, check=False,
    )
    if result.returncode:
        raise ValueError("Package was not built from the current source history")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--require-ancestor", action="store_true", help="Require package provenance in the local Git history")
    args = parser.parse_args()
    try:
        manifest = validate(args.source, args.package)
        if args.require_ancestor:
            validate_provenance(args.source, manifest)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, "Native touchscreen package invalid: " + str(error) + "\n")
    print("Precompiled touchscreen verified: " + manifest["source_fingerprint"][:12])


if __name__ == "__main__":
    main()
