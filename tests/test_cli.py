import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cf_node_health import cli


class CliCommitOrderingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.state = root / "state.json"
        self.status = root / "status.json"
        self.state.write_text('{"old":"state"}\n', encoding="utf-8")
        self.status.write_text('{"old":"status"}\n', encoding="utf-8")
        self.outcome = SimpleNamespace(
            complete=True,
            state={"version": 2, "failures": {}},
            report={"complete": True, "healthy": 50, "failed": 0, "replaced": 0,
                    "checks": [], "replacements": [], "shortages": {}},
            add_txt="replacement payload\n",
        )
        self.env = patch.dict(os.environ, {
            "SUBSCRIPTION_URL": "https://subscription.invalid",
            "NODE_UUID": "00000000-0000-0000-0000-000000000000",
            "MAINT_URL": "https://maintenance.invalid",
            "MAINT_TOKEN": "test-token",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.patches = [
            patch.object(cli, "fetch_text", return_value="subscription"),
            patch.object(cli, "parse_qx", return_value=[]),
            patch.object(cli, "VlessChecker"),
            patch.object(cli, "run_manager", return_value=self.outcome),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def args(self):
        return ["--state", str(self.state), "--status", str(self.status)]

    def test_post_failure_does_not_advance_state_or_status(self):
        with patch.object(cli, "post_maintenance", side_effect=RuntimeError("network failure")):
            self.assertEqual(1, cli.main(self.args()))
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))
        self.assertEqual('{"old":"status"}\n', self.status.read_text(encoding="utf-8"))

    def test_unconfirmed_publication_warns_before_rerun(self):
        output = io.StringIO()
        with patch.object(cli, "post_maintenance", side_effect=cli.PublicationUnconfirmed("opaque")):
            with contextlib.redirect_stderr(output):
                self.assertEqual(1, cli.main(self.args()))
        self.assertIn("Check the remote configuration/digest before rerunning.", output.getvalue())
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))
        self.assertEqual('{"old":"status"}\n', self.status.read_text(encoding="utf-8"))

    def test_success_publishes_before_persisting_state(self):
        with patch.object(cli, "post_maintenance") as post:
            self.assertEqual(0, cli.main(self.args()))
        post.assert_called_once()
        self.assertEqual(self.outcome.state, json.loads(self.state.read_text(encoding="utf-8")))
        self.assertEqual(self.outcome.report, json.loads(self.status.read_text(encoding="utf-8")))

    def test_same_state_and_status_path_is_rejected_before_fetch(self):
        with patch.object(cli, "fetch_text") as fetch:
            self.assertEqual(1, cli.main(["--state", str(self.state), "--status", str(self.state)]))
        fetch.assert_not_called()
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))

    def test_out_of_range_force_slot_is_rejected_before_health_checks(self):
        with patch.object(cli, "run_manager") as run_manager:
            self.assertEqual(1, cli.main(self.args() + ["--force-slots", "HK:99"]))
        run_manager.assert_not_called()
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))

    def test_incomplete_run_keeps_state_and_skips_post(self):
        self.outcome.complete = False
        self.outcome.report = {"complete": False, "shortages": {"HK": 1}}
        with patch.object(cli, "post_maintenance") as post:
            self.assertEqual(2, cli.main(self.args()))
        post.assert_not_called()
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))
        self.assertEqual(self.outcome.report, json.loads(self.status.read_text(encoding="utf-8")))

    def test_atomic_json_write_replaces_complete_document(self):
        cli._write_json(self.state, {"complete": True, "values": [1, 2]})
        self.assertEqual({"complete": True, "values": [1, 2]},
                         json.loads(self.state.read_text(encoding="utf-8")))
        self.assertEqual([self.state.name, self.status.name], sorted(p.name for p in self.state.parent.iterdir()))


if __name__ == "__main__":
    unittest.main()
