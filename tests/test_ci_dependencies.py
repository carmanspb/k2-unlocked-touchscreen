"""CI setup must not install unused toolchains or replace existing runner tools."""
import importlib.util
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
