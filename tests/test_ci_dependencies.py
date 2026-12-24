"""CI setup must not install unused toolchains or replace existing runner tools."""
import hashlib
import importlib.util
import tempfile
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_dependencies", ROOT / "developer-tools/ci_dependencies.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class Dependencies(unittest.TestCase):
    def test_warm_host_setup_needs_no_package_manager(self):
        with mock.patch.object(ci.shutil, "which", return_value="/tool"), \
             mock.patch.object(ci.importlib.util, "find_spec", return_value=object()), \
             mock.patch.object(ci.subprocess, "run") as run:
            ci.install("host")
        run.assert_not_called()

    def test_missing_host_formatter_does_not_install_cross_or_image_tools(self):
        with mock.patch.object(ci.shutil, "which", side_effect=lambda tool: None if tool == "clang-format" else "/tool"), \
             mock.patch.object(ci.importlib.util, "find_spec", return_value=object()), \
             mock.patch.object(ci.subprocess, "run") as run:
            ci.install("host")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0][-1], "clang-format")
        self.assertIn("--no-upgrade", run.call_args.args[0])
        self.assertNotIn("gcc-arm-linux-gnueabihf", run.call_args.args[0])

    def test_asset_and_arm_requirements_are_separate(self):
        with mock.patch.object(ci.shutil, "which", return_value=None), \
             mock.patch.object(ci.Path, "is_file", return_value=False):
            self.assertEqual(ci.missing_packages("assets"), ["imagemagick", "librsvg2-bin"])
            self.assertEqual(ci.missing_packages("arm"), ["gcc-arm-linux-gnueabihf", "libc6-dev-armhf-cross"])

    def test_setup_failure_is_not_silently_ignored(self):
        with mock.patch.object(ci, "missing_packages", return_value=["gcc"]), \
             mock.patch.object(ci.subprocess, "run", side_effect=ci.subprocess.CalledProcessError(1, "apt")):
            with self.assertRaises(ci.subprocess.CalledProcessError):
                ci.install("host")

    def test_missing_pillow_installs_only_python_dependency(self):
        with mock.patch.object(ci, "missing_packages", return_value=[]), \
             mock.patch.object(ci.importlib.util, "find_spec", return_value=None), \
             mock.patch.object(ci.subprocess, "run") as run:
            ci.install("host")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][-1], "pillow")

    def test_arm_cache_key_tracks_dependency_hashes_and_ignores_mirror(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(ci.os.environ, {"GITHUB_OUTPUT": str(Path(tmp) / "output")}), \
             mock.patch.object(ci, "missing_packages", return_value=["gcc-arm-linux-gnueabihf"]), \
             mock.patch.object(ci.subprocess, "run") as run:
            for mirror, digest in (("a", "1"), ("b", "1"), ("b", "2")):
                run.return_value.stdout = (
                    "Reading package lists...\n"
                    f"'https://{mirror}/gcc.deb' gcc.deb 42 SHA256:{'a' * 64}\n"
                    f"'https://{mirror}/lib.deb' lib.deb 12 SHA256:{digest * 64}\n"
                )
                ci.plan_arm()
            first, mirror, changed = (Path(tmp) / "output").read_text().splitlines()
            self.assertEqual(first, mirror)
            self.assertNotEqual(first, changed)
            self.assertIn("Acquire::ForceHash=SHA256", run.call_args.args[0])

    def test_only_matching_arm_archives_reach_apt(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(ci.os.environ, {"RUNNER_TEMP": tmp}), \
             mock.patch.object(ci, "missing_packages", return_value=["gcc-arm-linux-gnueabihf"]), \
             mock.patch.object(ci.subprocess, "run") as run:
            directory = Path(tmp) / "arm-debs"
            directory.mkdir()
            (directory / "good.deb").write_bytes(b"good")
            (directory / "bad.deb").write_bytes(b"evil")
            (directory / "old.deb").write_bytes(b"old")
            (directory / "link.deb").symlink_to("good.deb")
            digest = hashlib.sha256(b"good").hexdigest()
            expected = dict.fromkeys(["good.deb", "bad.deb", "link.deb", "missing.deb"], digest)
            with mock.patch.object(ci, "arm_archives", return_value=expected):
                ci.install("arm", planned=True)
            self.assertEqual(list(directory.iterdir()), [directory / "good.deb"])
            self.assertIn(f"Dir::Cache::archives={directory}", run.call_args.args[0])
            self.assertIn("gcc-arm-linux-gnueabihf", run.call_args.args[0])

    def test_installed_arm_tools_skip_planning_and_downloads(self):
        with mock.patch.object(ci, "missing_packages", return_value=[]), \
             mock.patch.object(ci.subprocess, "run") as run:
            ci.plan_arm()
            ci.install("arm", planned=True)
        run.assert_not_called()
