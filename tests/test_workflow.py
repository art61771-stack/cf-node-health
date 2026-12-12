import unittest
from pathlib import Path


class WorkflowInputSafetyTests(unittest.TestCase):
    def test_manual_preflight_is_read_only_and_has_only_subscription_secret(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "preflight.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("SUBSCRIPTION_URL: ${{ secrets.SUBSCRIPTION_URL }}", workflow)
        self.assertNotIn("NODE_UUID", workflow)
        self.assertNotIn("MAINT_URL", workflow)
        self.assertNotIn("MAINT_TOKEN", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("cf-node-health --preflight-only", workflow)

    def test_pull_request_validation_is_read_only_and_never_uses_secrets(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "validate.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("pull_request:", workflow)
        self.assertIn("branches: [main]", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("cf-node-health", workflow)
        self.assertIn("actions/checkout@08eba0b27e820071cde6df949e0beb9ba4906955", workflow)
        self.assertIn("persist-credentials: false", workflow)

    def test_actions_are_pinned_to_verified_full_commit_shas(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "health.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("actions/checkout@08eba0b27e820071cde6df949e0beb9ba4906955", workflow)
        self.assertIn("actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065", workflow)
        self.assertIn("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", workflow)
        self.assertNotIn("actions/upload-artifact@v", workflow)
        self.assertNotIn("actions/checkout@v", workflow)
        self.assertNotIn("actions/setup-python@v", workflow)

    def test_force_slots_is_passed_via_environment_not_shell_interpolation(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "health.yml").read_text(
            encoding="utf-8"
        )
        test_job = workflow.split("  test:\n", 1)[1].split("\n  health:\n", 1)[0]
        health_job = workflow.split("\n  health:\n", 1)[1]
        self.assertIn("FORCE_SLOTS: ${{ inputs.force_slots || '' }}", workflow)
        self.assertIn('if [[ -n "$FORCE_SLOTS" ]]', workflow)
        self.assertIn('args+=(--force-slots "$FORCE_SLOTS")', workflow)
        self.assertNotIn('${{ inputs.force_slots }}', workflow)
        self.assertIn("Run offline regression tests", test_job)
        self.assertNotIn("secrets.", test_job)
        self.assertIn("permissions:\n      contents: read", test_job)
        self.assertIn("needs: test", health_job)
        self.assertIn("permissions:\n      contents: write", health_job)
        self.assertLess(workflow.index("Run health manager"), workflow.index("SUBSCRIPTION_URL: ${{ secrets.SUBSCRIPTION_URL }}"))


    def test_publication_receipts_are_uploaded_even_on_failure_before_commit(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "health.yml").read_text(
            encoding="utf-8"
        )
        health_job = workflow.split("\n  health:\n", 1)[1]
        steps = health_job.split("\n      - ")
        run_step = next(step for step in steps if step.startswith("name: Run health manager\n"))
        upload_steps = [step for step in steps if "uses: actions/upload-artifact@" in step]
        self.assertEqual(len(upload_steps), 1)
        upload_step = upload_steps[0]
        self.assertIn('cf-node-health --receipt-dir diagnostics/publication "${args[@]}"', run_step)
        self.assertIn("\n        if: always()\n", upload_step)
        self.assertIn(
            "uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2",
            upload_step,
        )
        options = dict(
            line.strip().split(": ", 1)
            for line in upload_step.splitlines()
            if line.startswith("          ") and ": " in line
        )
        self.assertEqual(options, {
            "name": "publication-receipts-${{ github.run_id }}-${{ github.run_attempt }}",
            "path": "diagnostics/publication/publication-*.json",
            "retention-days": "7",
            "if-no-files-found": "ignore",
        })
        self.assertNotIn("secrets.", upload_step)
        self.assertNotIn("data/", upload_step)
        self.assertNotIn(".log", upload_step)
        self.assertLess(health_job.index(run_step), health_job.index(upload_step))
        self.assertLess(health_job.index(upload_step), health_job.index("name: Commit changed state"))
        commit_step = next(step for step in steps if step.startswith("name: Commit changed state"))
        git_add_lines = [line.strip() for line in commit_step.splitlines()
                         if line.strip().startswith("git add ")]
        self.assertEqual(git_add_lines, ["git add data/state.json data/status.json"])
        self.assertNotIn("diagnostics", commit_step)
        self.assertNotIn("receipt", commit_step)
        self.assertNotIn("if: always()", commit_step)


if __name__ == "__main__":
    unittest.main()
