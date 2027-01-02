"""Exercise real fixture Git commands under hostile inherited checkout selectors."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from git_fixture_env import fixture_git_env, isolate_git_fixture


class GitFixtureIsolationTests(unittest.TestCase):
    def test_environment_restored_after_fixture(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"GIT_DIR": "caller.git", "GIT_CONFIG_COUNT": "1"}):
            fixture = unittest.TestCase()
            isolate_git_fixture(fixture)
            self.assertNotIn("GIT_DIR", os.environ)
            self.assertNotIn("GIT_CONFIG_COUNT", os.environ)
            self.assertEqual(os.environ["GIT_CONFIG_GLOBAL"], os.devnull)
            fixture.doCleanups()
            self.assertEqual(os.environ["GIT_DIR"], "caller.git")
            self.assertEqual(os.environ["GIT_CONFIG_COUNT"], "1")

    def test_real_fixtures_do_not_modify_inherited_caller_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            caller = Path(folder) / "caller"
            caller.mkdir()
            clean = fixture_git_env()

            def git(*args):
                return subprocess.check_output(["git", "-C", str(caller), *args], env=clean)

            git("init", "-qb", "caller")
            git("config", "user.name", "Caller fixture")
            git("config", "user.email", "caller@example.invalid")
            sentinel = caller / "sentinel"
            sentinel.write_text("original\n")
            git("add", "sentinel")
            git("commit", "-qm", "caller baseline")
            git("tag", "v1.2.3")
            sentinel.write_text("uncommitted caller data\n")
            control = caller / ".git"
            global_config = Path(folder) / "global-config"
            global_config.write_text("[core]\n\thooksPath = /dev/null\n")

            def snapshot():
                return (git("show-ref"), (control / "HEAD").read_bytes(),
                        (control / "config").read_bytes(), (control / "index").read_bytes(),
                        sentinel.read_bytes(), sorted(p.name for p in caller.iterdir()),
                        global_config.read_bytes())

            before = snapshot()
            hostile = {**clean, "GIT_DIR": str(control), "GIT_WORK_TREE": str(caller),
                       "GIT_INDEX_FILE": str(control / "index"),
                       "GIT_COMMON_DIR": str(control),
                       "GIT_OBJECT_DIRECTORY": str(control / "objects"),
                       "GIT_CONFIG_GLOBAL": str(global_config), "GIT_CONFIG_COUNT": "1",
                       "GIT_CONFIG_KEY_0": "core.bare", "GIT_CONFIG_VALUE_0": "false"}
            # Only this disposable caller is exposed to deliberately hostile
            # selectors. Each child runs the real fixture/action entry point.
            cases = [
                "test_ci_package.PrepareTests.test_generated_conflicts_are_rebuilt_and_merge_is_reproducible",
                "test_ci_package.PrepareTests.test_source_conflict_stops_without_resolving_user_code",
                "test_ci_package.InstallTests.test_package_reuse_tracks_runtime_inputs_and_commit_history",
                "test_ci_package.InstallTests.test_commit_contains_only_validated_package_changes",
            ]
            result = subprocess.run([sys.executable, "-B", "-m", "unittest", *cases],
                                    cwd=Path(__file__).resolve().parent, env=hostile,
                                    capture_output=True, text=True, timeout=180)
            self.assertEqual(snapshot(), before, "Fixture mutated the caller repository")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
