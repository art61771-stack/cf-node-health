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


if __name__ == "__main__":
    unittest.main()
