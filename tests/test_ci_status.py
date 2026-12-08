"""Exercise the real status-reporting script with cancelled and completed runs."""

import json
import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js is required to exercise workflow JavaScript")
class StatusReportingTests(unittest.TestCase):
    def report(self, build="success", publish="success", *, changed="false", moved=False, stale_pr_base=False, main_moved=False, base_ref="main", retargeted=False, head_branch="fix/change", package_changed="false"):
        workflow = (ROOT / ".github/workflows/arm-package.yml").read_text()
        report_job = workflow.split("\n  report:\n", 1)[1]
        script = textwrap.dedent(report_job.split("          script: |\n", 1)[1])
        head, base = "a" * 40, "b" * 40
        payload = {
            "script": script,
            "env": {"PR_NUMBER": "16", "EXPECTED_HEAD": head, "EXPECTED_BASE": base, "EXPECTED_BASE_REF": base_ref,
                    "BUILD_RESULT": build, "PUBLISH_RESULT": publish,
                    "CHANGED": changed, "SAME_REPO": "true",
                    "HEAD_BRANCH": head_branch, "PACKAGE_CHANGED": package_changed},
            "pr": {"state": "open", "head": {"sha": "c" * 40 if moved else head},
                   "base": {"ref": "other" if retargeted else base_ref, "sha": "c" * 40 if stale_pr_base else base}},
            "main": "c" * 40 if main_moved else base, "base_ref": base_ref,
        }
        harness = r'''
const fs = require('node:fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
Object.assign(process.env, input.env);
const statuses = [];
const github = {rest: {
  pulls: {get: async () => ({data: input.pr})},
  git: {getRef: async args => { if (args.ref !== `heads/${input.base_ref}`) throw Error('wrong base ref'); return {data: {object: {sha: input.main}}}; }},
  repos: {createCommitStatus: async status => statuses.push(status)}
}};
const context = {repo: {owner: 'owner', repo: 'repo'}, serverUrl: 'https://github.com', runId: 123};
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
new AsyncFunction('github', 'context', input.script)(github, context)
  .then(() => process.stdout.write(JSON.stringify(statuses)))
  .catch(error => {console.error(error); process.exitCode = 1;});
'''
        result = subprocess.run(["node", "-e", harness], input=json.dumps(payload),
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_cancelled_build_does_not_overwrite_replacement_status(self):
        self.assertEqual(self.report(build="cancelled", publish="cancelled"), [])

    def test_cancelled_publication_does_not_report_failure(self):
        self.assertEqual(self.report(publish="cancelled"), [])

    def test_real_build_failure_is_reported(self):
        statuses = self.report(build="failure", publish="skipped")
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0]["state"], "failure")

    def test_unchanged_validated_head_succeeds(self):
        statuses = self.report()
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0]["state"], "success")
        self.assertEqual(statuses[0]["sha"], "a" * 40)

    def test_replaced_head_is_not_updated(self):
        self.assertEqual(self.report(moved=True), [])

    def test_stale_pr_base_does_not_block_validated_live_main(self):
        statuses = self.report(stale_pr_base=True)
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0]["state"], "success")

    def test_real_main_advance_suppresses_stale_report(self):
        self.assertEqual(self.report(main_moved=True), [])

    def test_develop_uses_live_develop_ref(self):
        self.assertEqual(self.report(base_ref="develop")[0]["state"], "success")

    def test_retargeted_pr_does_not_receive_stale_status(self):
        self.assertEqual(self.report(retargeted=True), [])

    def test_protected_promotion_validates_without_mutating_develop(self):
        statuses = self.report(publish="skipped", head_branch="develop")
        self.assertEqual(statuses[0]["state"], "success")

    def test_protected_head_with_stale_package_requires_feature_pr_update(self):
        statuses = self.report(publish="skipped", head_branch="develop", package_changed="true")
        self.assertEqual(statuses[0]["state"], "failure")

    def test_skipped_publication_does_not_bypass_feature_branch_refresh(self):
        statuses = self.report(publish="skipped")
        self.assertEqual(statuses[0]["state"], "failure")

    def test_another_target_cannot_overwrite_a_failed_promotion_gate(self):
        failed = self.report(build='failure', publish='skipped', base_ref='main')[0]
        integration = self.report(base_ref='feature/integration')[0]
        develop = self.report(base_ref='develop')[0]
        self.assertEqual(failed['state'], 'failure')
        self.assertEqual(integration['state'], 'success')
        self.assertEqual(failed['sha'], integration['sha'])
        self.assertEqual(failed['context'], 'touchscreen/package/main')
        self.assertEqual(develop['context'], 'touchscreen/package/develop')
        self.assertEqual(integration['context'], 'touchscreen/package/pr-16')
        self.assertEqual(len({failed['context'], develop['context'], integration['context']}), 3)
