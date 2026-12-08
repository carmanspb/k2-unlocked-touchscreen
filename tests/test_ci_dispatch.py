"""Metadata edits must not queue another expensive package validation."""

import json
import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js is required to exercise workflow JavaScript")
class DispatchTests(unittest.TestCase):
    def dispatch(self, event, action=None, changes=None, files=None, changed_files=None, base="main", contexts=False, pushed=None, deleted=False, target_branch=None, run_repository="owner/repo", run_event="push", conclusion="success"):
        source = (ROOT / ".github/workflows/refresh-pr-packages.yml").read_text()
        script = textwrap.dedent(source.split("          script: |\n", 1)[1])
        payload = {"script": script, "event": event, "action": action, "changes": changes, "files": files, "changed_files": changed_files, "base": base, "contexts": contexts, "pushed": pushed or base, "deleted": deleted, "target_branch": target_branch, "run_repository": run_repository, "run_event": run_event, "conclusion": conclusion}
        harness = r'''
const fs = require('node:fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const calls = [];
const files = input.files || [{filename: 'src/view.c'}];
const pr = {changed_files: input.changed_files ?? files.length, number: 16, state: 'open', draft: false, base: {ref: input.base}, head: {sha: 'a'.repeat(40)}};
const github = {
  paginate: async method => method === github.rest.pulls.listFiles ? files : [{number: pr.number}],
  rest: {
    pulls: {get: async () => ({data: pr}), list: () => {}, listFiles: () => {}},
    repos: {createCommitStatus: async data => calls.push(input.contexts ? data.context : data.state)},
    actions: {createWorkflowDispatch: async data => calls.push(data.inputs.pr_number)}
  }
};
const context = {eventName: input.event, repo: {owner: 'owner', repo: 'repo'},
  payload: {action: input.action, changes: input.changes, pull_request: {number: 16},
            ref: 'refs/heads/' + input.pushed, deleted: input.deleted, inputs: {target_branch: input.target_branch},
            workflow_run: {event: input.run_event, conclusion: input.conclusion,
              head_branch: input.pushed, head_repository: {full_name: input.run_repository}}}};
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
new AsyncFunction('github', 'context', input.script)(github, context)
  .then(() => process.stdout.write(JSON.stringify(calls)))
  .catch(error => {console.error(error); process.exitCode = 1;});
'''
        result = subprocess.run(["node", "-e", harness], input=json.dumps(payload),
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_body_and_title_edits_do_not_change_status_or_dispatch(self):
        for field in ("body", "title"):
            with self.subTest(field=field):
                self.assertEqual(self.dispatch("pull_request_target", "edited", {field: {"from": "old"}}), [])

    def test_base_change_dispatches_validation(self):
        self.assertEqual(self.dispatch("pull_request_target", "edited", {"base": {"ref": {"from": "other"}}}), ["pending", "16"])

    def test_source_push_dispatches_validation(self):
        self.assertEqual(self.dispatch("pull_request_target", "synchronize"), ["pending", "16"])

    def test_every_main_push_dispatches_validation(self):
        self.assertEqual(self.dispatch("push"), ["pending", "16"])

    def test_stacked_target_push_refreshes_child_pr(self):
        self.assertEqual(self.dispatch("workflow_run", base="feature/dependency",
                                       pushed="feature/dependency"), ["pending", "16"])

    def test_unrelated_branch_push_does_not_refresh_pr(self):
        self.assertEqual(self.dispatch("push", base="feature/dependency", pushed="develop"), [])
        self.assertEqual(self.dispatch("push", base="main", pushed="fix/other"), [])

    def test_dependency_notification_is_scoped_and_trusted(self):
        self.assertEqual(self.dispatch("workflow_run", base="feature/dependency", pushed="feature/other"), [])
        self.assertEqual(self.dispatch("workflow_run", base="feature/dependency", run_repository="fork/repo"), [])
        self.assertEqual(self.dispatch("workflow_run", base="feature/dependency", run_event="pull_request"), [])
        self.assertEqual(self.dispatch("workflow_run", base="feature/dependency", conclusion="failure"), ["pending", "16"])

    def test_deleted_target_branch_does_not_dispatch(self):
        self.assertEqual(self.dispatch("push", base="feature/dependency", deleted=True), [])

    def test_bot_target_refresh_respects_scope_and_paths(self):
        self.assertEqual(self.dispatch("workflow_dispatch", base="feature/dependency",
            target_branch="feature/dependency"), ["pending", "16"])
        self.assertEqual(self.dispatch("workflow_dispatch", base="feature/dependency",
            target_branch="main"), [])
        self.assertEqual(self.dispatch("workflow_dispatch", base="feature/dependency",
            target_branch="feature/dependency", files=[{"filename": "README.md"}]), ["success"])

    def test_bot_package_commit_dispatches_parent_and_stacked_children(self):
        source = (ROOT / ".github/workflows/arm-package.yml").read_text()
        step = source.split("      - name: Validate the final bot commit in a fresh run\n", 1)[1]
        script = textwrap.dedent(step.split("          script: |\n", 1)[1].split("\n  report:", 1)[0])
        harness = r"""
const fs = require('node:fs');
const calls = [];
const github = {rest: {actions: {createWorkflowDispatch: async data => calls.push(data)}}};
const context = {repo: {owner: 'owner', repo: 'repo'}};
process.env.PR_NUMBER = '16';
process.env.PR_BRANCH = 'feature/dependency';
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
new AsyncFunction('github', 'context', fs.readFileSync(0, 'utf8'))(github, context)
  .then(() => process.stdout.write(JSON.stringify(calls)))
  .catch(error => {console.error(error); process.exitCode = 1;});
"""
        result = subprocess.run(["node", "-e", harness], input=script,
                                capture_output=True, text=True, check=True)
        calls = json.loads(result.stdout)
        self.assertEqual([(row["workflow_id"], row["inputs"]) for row in calls],
                         [("arm-package.yml", {"pr_number": "16"}),
                          ("refresh-pr-packages.yml", {"target_branch": "feature/dependency"})])

    def test_documentation_only_reports_required_success_without_build(self):
        files = [{"filename": "README.md"}, {"filename": "docs/guide.txt"}]
        self.assertEqual(self.dispatch("pull_request_target", "synchronize", files=files), ["success"])

    def test_ci_only_does_not_dispatch_arm_package(self):
        files = [{"filename": ".github/workflows/prepare-release.yml"},
                 {"filename": "tests/test_ci_dispatch.py"},
                 {"filename": "developer-tools/ci_prepare_package.py"}]
        self.assertEqual(self.dispatch("pull_request_target", "synchronize", files=files), ["success"])

    def test_runtime_rename_to_workflow_still_dispatches_package(self):
        files = [{"filename": ".github/workflows/example.yml", "previous_filename": "src/view.c"}]
        self.assertEqual(self.dispatch("pull_request_target", "synchronize", files=files), ["pending", "16"])

    def test_source_rename_to_docs_still_builds(self):
        files = [{"filename": "docs/view.c", "previous_filename": "src/view.c"}]
        self.assertEqual(self.dispatch("pull_request_target", "synchronize", files=files), ["pending", "16"])

    def test_manual_dispatch_forces_documentation_build(self):
        self.assertEqual(self.dispatch("workflow_dispatch", files=[{"filename": "README.md"}]), ["pending", "16"])

    def test_incomplete_file_list_still_builds(self):
        self.assertEqual(self.dispatch("push", files=[{"filename": "README.md"}], changed_files=2), ["pending", "16"])

    def test_runtime_markdown_still_requires_package_validation(self):
        self.assertEqual(self.dispatch("pull_request_target", "synchronize", files=[{"filename": "runtime/FIRMWARE-UPDATER.md"}]), ["pending", "16"])

    def test_main_push_fetches_detail_for_documentation_pr(self):
        self.assertEqual(self.dispatch("push", files=[{"filename": "README.md"}]), ["success"])

    def test_develop_pr_dispatches_validation(self):
        self.assertEqual(self.dispatch("pull_request_target", "synchronize", base="develop"), ["pending", "16"])

    def test_develop_documentation_pr_reports_success(self):
        self.assertEqual(self.dispatch("push", files=[{"filename": "README.md"}], base="develop"), ["success"])

    def test_stacked_dependency_pr_dispatches_validation(self):
        self.assertEqual(self.dispatch("pull_request_target", "synchronize", base="feature/dependency"), ["pending", "16"])

    def test_documentation_success_and_pending_status_are_target_specific(self):
        for base, expected in [('main', 'touchscreen/package/main'),
                               ('develop', 'touchscreen/package/develop'),
                               ('feature/integration', 'touchscreen/package/pr-16')]:
            with self.subTest(base=base):
                self.assertEqual(self.dispatch('pull_request_target', 'synchronize', base=base,
                    files=[{'filename': 'README.md'}], contexts=True), [expected])
                self.assertEqual(self.dispatch('pull_request_target', 'synchronize', base=base,
                    contexts=True)[0], expected)
