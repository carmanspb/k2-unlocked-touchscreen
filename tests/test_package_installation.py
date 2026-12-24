"""Precompiled runtime integrity, source matching and release selection."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "native_package", ROOT / "installation/validate_package.py"
)
package_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package_check)


class PackageProvenance(unittest.TestCase):
    def test_stale_squash_merged_package_is_rejected_before_reuse(self):
        source = Path("/fixture")
        manifest = {"built_from_commit": "a" * 40}
        with mock.patch.object(package_check.subprocess, "run") as git:
            git.return_value.returncode = 0
            package_check.validate_provenance(source, manifest)
            git.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, "current source history"):
                package_check.validate_provenance(source, manifest)
            git.assert_called_with(["git", "-C", str(source), "merge-base", "--is-ancestor",
                                    "a" * 40, "HEAD"], capture_output=True, check=False)

    def test_invalid_provenance_is_rejected_without_running_git(self):
        with mock.patch.object(package_check.subprocess, "run") as git:
            with self.assertRaisesRegex(ValueError, "Missing exact package source commit"):
                package_check.validate_provenance(Path("/fixture"), {"built_from_commit": "main"})
            git.assert_not_called()


class PackageChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)
        self.source = self.project / "touchscreen"
        self.package = self.source / "precompiled/armv7"
        for path in (
            "LICENSE",
            "src/main.c",
            "runtime/start.sh",
            "developer-tools/build.sh",
            "developer-tools/build_assets.py",
            "developer-tools/build_printer_layers.py",
            "developer-tools/package_arm.py",
            "developer-tools/package.json",
            "developer-tools/package-lock.json",
        ):
            destination = self.source / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text("source input\n")
        files = (
            "k2-unlocked-screen",
            "integration.json",
            "backend/service.py",
            "touchscreen.cfg.example",
            "start.sh",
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
        )
        self.manifest = {
            "format": 1,
            "target": "armv7-linux-gnueabihf",
            "source_inputs": package_check.source_inputs(self.source),
            "files": {},
        }
        self.manifest["integration"] = {"profile": "unlocked", "api_version": 1}
        self.manifest["build_features"] = {"bed_screw_adjust": False}
        self.manifest["source_fingerprint"] = package_check.fingerprint(
            self.manifest["source_inputs"]
        )
        for name in files:
            destination = self.package / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if name == "k2-unlocked-screen":
                data = bytearray(20)
                data[:6] = b"\x7fELF\x01\x01"
                struct.pack_into("<H", data, 18, 40)
                destination.write_bytes(data)
                destination.chmod(0o755)
            else:
                destination.write_text("packaged resource\n")
            self.manifest["files"][name] = hashlib.sha256(
                destination.read_bytes()
            ).hexdigest()
        profile = self.package / "integration.json"
        profile.write_text(json.dumps({
            **self.manifest["integration"], "action_api_version": 1,
            "actions": {"motion.home": {"gcode": "G28"}},
        }))
        self.manifest["files"]["integration.json"] = hashlib.sha256(profile.read_bytes()).hexdigest()
        self.write_manifest()

    def write_manifest(self):
        (self.package / "manifest.json").write_text(json.dumps(self.manifest))

    def add_openrc_services(self):
        for service in package_check.OPENRC_SERVICES:
            name = f"openrc/{service}"
            source = self.source / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("#!/sbin/openrc-run\n")
            source.chmod(0o755)
            destination = self.package / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source.read_bytes())
            destination.chmod(0o755)
            self.manifest["files"][name] = hashlib.sha256(destination.read_bytes()).hexdigest()
        self.manifest["source_inputs"] = package_check.source_inputs(self.source)
        self.manifest["source_fingerprint"] = package_check.fingerprint(self.manifest["source_inputs"])
        self.write_manifest()

    def test_openrc_services_are_source_matched_and_executable(self):
        self.add_openrc_services()
        for service in package_check.OPENRC_SERVICES:
            with self.subTest(service=service):
                name = f"openrc/{service}"
                self.assertIn("touchscreen/" + name, self.manifest["source_inputs"])
                path = self.package / name
                path.chmod(0o644)
                with self.assertRaisesRegex(ValueError, "OpenRC service is not executable"):
                    package_check.validate(self.source, self.package)
                path.chmod(0o755)
        package_check.validate(self.source, self.package)

    def test_openrc_manifest_cannot_substitute_an_unmatched_service(self):
        self.add_openrc_services()
        name = f"openrc/{package_check.OPENRC_SERVICES[0]}"
        path = self.package / name
        path.write_text("different definition\n")
        self.manifest["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "differs from its source"):
            package_check.validate(self.source, self.package)

    def test_openrc_source_requires_both_known_services(self):
        self.add_openrc_services()
        name = f"openrc/{package_check.OPENRC_SERVICES[0]}"
        (self.source / name).unlink()
        self.manifest["source_inputs"] = package_check.source_inputs(self.source)
        self.manifest["source_fingerprint"] = package_check.fingerprint(self.manifest["source_inputs"])
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Incomplete OpenRC source"):
            package_check.validate(self.source, self.package)

    def test_component_inputs_are_self_contained(self):
        values = package_check.source_inputs(self.source)
        self.assertIn('touchscreen/LICENSE', values)
        self.assertNotIn('touchscreen/VERSION', values)
        self.assertNotIn('install.sh', values)

    def test_native_binary_cannot_leak_personal_build_paths(self):
        name = "k2-unlocked-screen"
        path = self.package / name
        path.write_bytes(path.read_bytes() + b"/home/fixture/development")
        self.manifest["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "personal build path"):
            package_check.validate(self.source, self.package)


    def native_package(self):
        self.manifest["integration"] = {"profile": "unlocked", "api_version": 1}
        self.manifest["source_inputs"] = package_check.source_inputs(self.source)
        self.manifest["source_fingerprint"] = package_check.fingerprint(self.manifest["source_inputs"])
        for name, content in {
            "integration.json": json.dumps({
                **self.manifest["integration"], "action_api_version": 1,
                "actions": {"motion.home": {"gcode": "G28"}},
            }),
            "backend/service.py": "# native backend",
            "start.sh": "# native launcher",
            "touchscreen.cfg.example": "[integration]\nprofile: unlocked\n",
        }.items():
            path = self.package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            self.manifest["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.write_manifest()

    def test_native_runtime_validates_without_installer_context(self):
        self.native_package()
        package_check.validate(self.source, self.package)

    def test_native_identity_and_contract_mismatch_are_rejected(self):
        self.native_package()
        (self.package / "integration.json").write_text(json.dumps({"profile": "unknown", "api_version": 1}))
        with self.assertRaisesRegex(ValueError, "identity"):
            package_check.validate(self.source, self.package)
        self.manifest["integration"]["api_version"] = 2
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "contract version"):
            package_check.validate(self.source, self.package)

    def test_native_runtime_cannot_include_disabled_experimental_feature(self):
        self.native_package()
        (self.package / "features/bed_screw_adjust").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "Disabled experimental"):
            package_check.validate(self.source, self.package)

    def test_valid_package_and_documentation_only_change(self):
        package_check.validate(self.source, self.package)
        (self.source / "README.md").write_text("Documentation only")
        package_check.validate(self.source, self.package)

    def test_standalone_source_has_the_same_canonical_fingerprint(self):
        standalone = self.project / "standalone"
        import shutil
        shutil.copytree(self.source, standalone)
        self.assertEqual(package_check.source_inputs(standalone), self.manifest["source_inputs"])
        package_check.validate(standalone, standalone / "precompiled/armv7")

    def test_source_change_requires_package_update(self):
        (self.source / "src/main.c").write_text("changed runtime")
        with self.assertRaisesRegex(ValueError, "rebuilding"):
            package_check.validate(self.source, self.package)

    def test_corrupted_or_missing_files_fail(self):
        icon = self.package / "assets/nav-house-56.png"
        icon.write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            package_check.validate(self.source, self.package)
        icon.unlink()
        with self.assertRaises(OSError):
            package_check.validate(self.source, self.package)

    def test_invalid_package_path_is_rejected(self):
        self.manifest["files"]["../escape"] = "invalid"
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "path"):
            package_check.validate(self.source, self.package)

    def test_non_arm_and_non_executable_runtime_fail(self):
        binary = self.package / "k2-unlocked-screen"
        binary.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "executable"):
            package_check.validate(self.source, self.package)
        binary.chmod(0o755)
        binary.write_bytes(b"wrong architecture")
        self.manifest["files"]["k2-unlocked-screen"] = hashlib.sha256(
            binary.read_bytes()
        ).hexdigest()
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "ARM"):
            package_check.validate(self.source, self.package)
