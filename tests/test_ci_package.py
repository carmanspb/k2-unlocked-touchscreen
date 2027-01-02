"""Real Git merges and artifact boundaries for pre-merge package automation."""

import hashlib
import importlib.util
import json
import shutil
import tempfile
import unittest

from git_fixture_env import isolate_git_fixture
from pathlib import Path

import test_package_installation as package_tests

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_package", ROOT / "developer-tools/ci_prepare_package.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class PrepareTests(unittest.TestCase):
    def setUp(self):
        isolate_git_fixture(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        ci.git(self.repo, "init", "-b", "main")
        (self.repo / "src").mkdir()
        (self.repo / "src/value").write_text("original\n")
        (self.repo / ci.PACKAGE).mkdir(parents=True)
        (self.repo / ci.PACKAGE / "VERSION").write_text("original\n")
        self.initial = self.save("initial")
        ci.git(self.repo, "branch", "pr")

    def save(self, message):
        ci.git(self.repo, "add", ".")
        ci.commit(self.repo, message)
        return ci.git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def diverge(self, source_conflict=False):
        ci.git(self.repo, "checkout", "pr")
        (self.repo / "src" / ("value" if source_conflict else "pr")).write_text("PR source\n")
        (self.repo / ci.PACKAGE / "VERSION").write_text("PR package\n")
        head = self.save("PR changes")
        ci.git(self.repo, "checkout", "main")
        (self.repo / "src" / ("value" if source_conflict else "main")).write_text("main source\n")
        (self.repo / ci.PACKAGE / "VERSION").write_text("main package\n")
        base = self.save("main changes")
        return head, base

    def test_generated_conflicts_are_rebuilt_and_merge_is_reproducible(self):
        head, base = self.diverge()
        other = Path(self.tmp.name) / "publication"
        ci.git(self.repo, "clone", "--no-hardlinks", str(self.repo), str(other))
        source = ci.prepare(self.repo, head, base)
        self.assertEqual(source, ci.prepare(other, head, base))
        self.assertEqual((self.repo / "src/pr").read_text(), "PR source\n")
        self.assertEqual((self.repo / "src/main").read_text(), "main source\n")
        self.assertEqual((self.repo / ci.PACKAGE / "VERSION").read_text(), "PR package\n")
        parents = ci.git(self.repo, "show", "-s", "--format=%P", "HEAD").stdout.split()
        self.assertEqual(parents, [head, base])
        self.assertEqual(ci.git(self.repo, "status", "--porcelain").stdout, "")

    def test_diverged_source_only_branches_merge_without_package_paths(self):
        ci.git(self.repo, "rm", "-r", "--", ci.PACKAGE)
        self.save("remove generated bundle")
        ci.git(self.repo, "branch", "-f", "pr", "HEAD")
        (self.repo / "src/main").write_text("main source")
        base = self.save("target source change")
        ci.git(self.repo, "checkout", "pr")
        (self.repo / "src/pr").write_text("PR source")
        head = self.save("PR source change")
        source = ci.prepare(self.repo, head, base)

        self.assertEqual(ci.git(self.repo, "show", "-s", "--format=%P", source).stdout.split(), [head, base])
        self.assertFalse((self.repo / ci.PACKAGE).exists())
        self.assertTrue((self.repo / "src/main").is_file())
        self.assertTrue((self.repo / "src/pr").is_file())

    def test_source_conflict_stops_without_resolving_user_code(self):
        head, base = self.diverge(source_conflict=True)
        with self.assertRaisesRegex(ValueError, "Source conflict"):
            ci.prepare(self.repo, head, base)
        self.assertEqual(ci.git(self.repo, "rev-parse", "HEAD").stdout.strip(), head)
        self.assertEqual((self.repo / "src/value").read_text(), "PR source\n")
        self.assertEqual(ci.git(self.repo, "status", "--porcelain").stdout, "")

    def test_current_branch_does_not_create_a_sync_commit(self):
        self.assertEqual(ci.prepare(self.repo, self.initial, self.initial), self.initial)

    def test_dirty_checkout_is_preserved(self):
        (self.repo / "src/value").write_text("unsaved user edit\n")
        with self.assertRaisesRegex(ValueError, "clean checkout"):
            ci.prepare(self.repo, self.initial, self.initial)
        self.assertEqual((self.repo / "src/value").read_text(), "unsaved user edit\n")


    def test_only_merge_commits_preserve_a_built_packages_source_ancestry(self):
        ci.git(self.repo, 'checkout', 'pr')
        (self.repo / 'src/value').write_text('updated runtime\n')
        recorded = self.save('build source')
        (self.repo / ci.PACKAGE / 'manifest.json').write_text(json.dumps({'built_from_commit': recorded}))
        self.save('record validated package')
        ci.git(self.repo, 'checkout', '-b', 'develop-squash', self.initial)
        ci.git(self.repo, 'merge', '--squash', 'pr')
        self.save('squashed feature')
        self.assertNotEqual(ci.git(self.repo, 'merge-base', '--is-ancestor', recorded, 'HEAD', check=False).returncode, 0)
        ci.git(self.repo, 'checkout', '-b', 'develop-merge', self.initial)
        ci.git(self.repo, *ci.BOT, 'merge', '--no-ff', '--no-edit', 'pr')
        self.assertEqual(ci.git(self.repo, 'merge-base', '--is-ancestor', recorded, 'HEAD', check=False).returncode, 0)
        rules = json.loads((ROOT / '.github/rulesets/k2-develop-protection.json').read_text())['rules']
        policy = next(rule['parameters'] for rule in rules if rule['type'] == 'pull_request')
        self.assertEqual(policy['allowed_merge_methods'], ['merge'])


class InstallTests(unittest.TestCase):
    write_manifest = package_tests.PackageChecks.write_manifest

    def setUp(self):
        isolate_git_fixture(self)
        package_tests.PackageChecks.setUp(self)
        ci.git(self.source, "init", "-b", "pr")
        ci.git(self.source, "add", ".")
        ci.commit(self.source, "source fixture")
        self.recorded = ci.git(self.source, "rev-parse", "HEAD").stdout.strip()
        self.manifest["built_from_commit"] = self.recorded
        self.write_manifest()
        ci.git(self.source, "add", ".")
        ci.commit(self.source, "record package provenance")
        self.head = ci.git(self.source, "rev-parse", "HEAD").stdout.strip()
        self.artifact = self.project / "download"
        shutil.copytree(self.package, self.artifact)
        (self.artifact / "k2-unlocked-screen").chmod(0o644)

    def update_artifact(self):
        path = self.artifact / "assets/nav-house-56.png"
        path.write_text("new generated resource\n")
        manifest = json.loads((self.artifact / "manifest.json").read_text())
        manifest["files"]["assets/nav-house-56.png"] = hashlib.sha256(path.read_bytes()).hexdigest()
        (self.artifact / "manifest.json").write_text(json.dumps(manifest))

    def test_package_reuse_tracks_runtime_inputs_and_commit_history(self):
        check = package_tests.package_check
        original = check.fingerprint(check.source_inputs(self.source))
        (self.source / "tests").mkdir()
        (self.source / "tests/test_ui.py").write_text("# regression coverage")
        ci.git(self.source, "add", "tests")
        ci.commit(self.source, "tests only")
        self.assertEqual(check.fingerprint(check.source_inputs(self.source)), original)
        check.validate_provenance(self.source, check.validate(self.source, self.package))

        self.manifest["built_from_commit"] = "f" * 40
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "current source history"):
            check.validate_provenance(self.source, check.validate(self.source, self.package))

        (self.source / "src/main.c").write_text("changed native code")
        self.assertNotEqual(check.fingerprint(check.source_inputs(self.source)), original)
        with self.assertRaisesRegex(ValueError, "needs rebuilding"):
            check.validate(self.source, self.package)

    def test_unchanged_package_is_a_noop_after_artifact_permission_loss(self):
        self.assertEqual(ci.install(self.source, self.artifact), self.head)
        self.assertEqual(ci.git(self.source, "status", "--porcelain").stdout, "")

    def test_downloaded_openrc_permissions_are_restored_before_validation(self):
        package_tests.PackageChecks.add_openrc_services(self)
        ci.git(self.source, "add", ".")
        ci.commit(self.source, "add OpenRC service inputs")
        self.manifest["built_from_commit"] = ci.git(self.source, "rev-parse", "HEAD").stdout.strip()
        self.write_manifest()
        ci.git(self.source, "add", ".")
        ci.commit(self.source, "record OpenRC package provenance")
        head = ci.git(self.source, "rev-parse", "HEAD").stdout.strip()
        shutil.rmtree(self.artifact)
        shutil.copytree(self.package, self.artifact)
        for service in package_tests.package_check.OPENRC_SERVICES:
            (self.artifact / "openrc" / service).chmod(0o644)
        self.assertEqual(ci.install(self.source, self.artifact), head)
        for service in package_tests.package_check.OPENRC_SERVICES:
            self.assertEqual((self.artifact / "openrc" / service).stat().st_mode & 0o777, 0o755)

    def test_commit_contains_only_validated_package_changes(self):
        self.update_artifact()
        result = ci.install(self.source, self.artifact)
        self.assertNotEqual(result, self.head)
        paths = ci.git(self.source, "diff", "--name-only", self.head, result).stdout.splitlines()
        self.assertTrue(paths)
        self.assertTrue(all(path.startswith(ci.PACKAGE + "/") for path in paths))
        self.assertEqual(ci.install(self.source, self.artifact), result)

    def test_unexpected_artifact_files_are_rejected_without_modifying_checkout(self):
        (self.artifact / "payload.py").write_text("raise RuntimeError('must not execute')")
        with self.assertRaisesRegex(ValueError, "unexpected files"):
            ci.install(self.source, self.artifact)
        self.assertEqual(ci.git(self.source, "status", "--porcelain").stdout, "")

    def test_symlinks_and_corrupted_payload_are_rejected(self):
        icon = self.artifact / "assets/nav-house-56.png"
        icon.unlink()
        icon.symlink_to(self.project / "install.sh")
        with self.assertRaisesRegex(ValueError, "non-regular"):
            ci.install(self.source, self.artifact)
        icon.unlink()
        icon.write_text("corrupted")
        with self.assertRaisesRegex(ValueError, "checksum"):
            ci.install(self.source, self.artifact)

    def test_build_provenance_must_be_in_the_pr_history(self):
        manifest = json.loads((self.artifact / "manifest.json").read_text())
        manifest["built_from_commit"] = "0" * 40
        (self.artifact / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "PR history"):
            ci.install(self.source, self.artifact)
