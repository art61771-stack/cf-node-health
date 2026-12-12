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
from cf_node_health.models import Node, REGIONS
from cf_node_health.parser import InputValidationError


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
            nodes=[],
            state={"version": 2, "failures": {}},
            report={"complete": True, "slots": 50, "shape_valid": True,
                    "healthy": 50, "failed": 0, "replaced": 0,
                    "checks": [], "replacements": [], "shortages": {}},
            add_txt="vless://test-only-placeholder\n" * 50,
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
        return ["--state", str(self.state), "--status", str(self.status),
                "--receipt-dir", str(self.state.parent / "receipts")]

    def test_post_failure_does_not_advance_state_or_status(self):
        output = io.StringIO()
        with patch.object(cli, "post_maintenance", side_effect=RuntimeError("secret marker must not leak")):
            with contextlib.redirect_stderr(output):
                self.assertEqual(1, cli.main(self.args()))
        self.assertIn("stage=maintenance_publication publication_ack=unconfirmed: RuntimeError", output.getvalue())
        self.assertNotIn("secret marker", output.getvalue())
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))
        self.assertEqual('{"old":"status"}\n', self.status.read_text(encoding="utf-8"))

    def test_unconfirmed_publication_warns_before_rerun(self):
        output = io.StringIO()
        with patch.object(cli, "post_maintenance", side_effect=cli.PublicationUnconfirmed("publication_timeout")):
            with contextlib.redirect_stderr(output):
                self.assertEqual(1, cli.main(self.args()))
        self.assertIn("Publication status is unconfirmed at stage=maintenance_publication publication_ack=unconfirmed code=publication_timeout.", output.getvalue())
        self.assertIn("Check the remote configuration/digest before rerunning.", output.getvalue())
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))
        self.assertEqual('{"old":"status"}\n', self.status.read_text(encoding="utf-8"))

    def test_preflight_only_reads_subscription_and_state_without_checks_or_writes(self):
        nodes = [Node(f"edge-{i}.example:443", f"/path/{i}", region, i)
                 for group, region in enumerate(REGIONS)
                 for i in range(group * 10 + 1, group * 10 + 11)]
        self.state.write_text('{"failures":{"HK:01":1},"rejected":[]}', encoding="utf-8")
        cli.parse_qx.return_value = nodes
        output = io.StringIO()
        with patch.object(cli, "_secret", wraps=cli._secret) as secret:
            with patch.object(cli, "VlessChecker") as checker:
                with patch.object(cli, "run_manager") as manager:
                    with patch.object(cli, "run_rebuild_best") as rebuild:
                        with patch.object(cli, "post_maintenance") as post:
                            with patch.object(cli, "_write_json") as write_json:
                                with contextlib.redirect_stdout(output):
                                    self.assertEqual(0, cli.main(self.args() + ["--preflight-only"]))
        self.assertEqual([("SUBSCRIPTION_URL",)], [call.args for call in secret.call_args_list])
        self.assertIn("Preflight passed: nodes=50 fixed_slots=valid state_failure_slots=1 rejected_hashes=0", output.getvalue())
        for mock in (checker, manager, rebuild, post, write_json):
            mock.assert_not_called()
        self.assertEqual('{"failures":{"HK:01":1},"rejected":[]}', self.state.read_text(encoding="utf-8"))

    def test_subscription_parse_failure_reports_safe_stage_and_code(self):
        cli.parse_qx.side_effect = InputValidationError("endpoint_invalid")
        output = io.StringIO()
        with patch.object(cli, "post_maintenance") as post:
            with contextlib.redirect_stderr(output):
                self.assertEqual(1, cli.main(self.args()))
        self.assertIn("stage=subscription_parse publication_ack=not_received: InputValidationError code=endpoint_invalid", output.getvalue())
        self.assertNotIn("subscription.invalid", output.getvalue())
        post.assert_not_called()
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))

    def test_success_publishes_before_persisting_state(self):
        output = io.StringIO()
        with patch.object(cli, "post_maintenance") as post:
            with contextlib.redirect_stderr(output):
                self.assertEqual(0, cli.main(self.args()))
        post.assert_called_once()
        self.assertIn("Health results ready: mode=ordinary slots=50 healthy=50 failed=0 replaced=0 shape_valid=True publication_ack=not_received.", output.getvalue())
        self.assertNotIn("replacement payload", output.getvalue())
        self.assertEqual(self.outcome.state, json.loads(self.state.read_text(encoding="utf-8")))
        self.assertEqual(self.outcome.report, json.loads(self.status.read_text(encoding="utf-8")))

    def test_state_load_failure_reports_safe_stage_and_code(self):
        self.state.write_text('{"failures":{"HK:01":"secret-marker"},"rejected":[]}', encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            self.assertEqual(1, cli.main(self.args()))
        self.assertIn("stage=state_load publication_ack=not_received: StateValidationError code=state_failure_counter_invalid", output.getvalue())
        self.assertNotIn("secret-marker", output.getvalue())

    def test_state_persistence_failure_is_labeled_after_confirmed_publication(self):
        output = io.StringIO()
        write_json = cli._write_json
        def write(path, value):
            if path == self.state:
                raise OSError("private local path")
            return write_json(path, value)
        with patch.object(cli, "post_maintenance") as post:
            with patch.object(cli, "_write_json", side_effect=write):
                with contextlib.redirect_stderr(output):
                    self.assertEqual(1, cli.main(self.args()))
        post.assert_called_once()
        self.assertIn("stage=state_persistence publication_ack=confirmed: OSError", output.getvalue())
        self.assertNotIn("private local path", output.getvalue())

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
        self.outcome.report = {
            "complete": False, "shortages": {}, "slots": 50, "healthy": 0, "failed": 50,
            "replaced": 0, "shape_valid": False,
            "checks": [{"region": "HK", "index": 1, "ok": False}],
        }
        output = io.StringIO()
        with patch.object(cli, "post_maintenance") as post:
            with contextlib.redirect_stderr(output):
                self.assertEqual(2, cli.main(self.args()))
        post.assert_not_called()
        self.assertIn("slots=50 healthy=0 failed=50 replaced=0 shape_valid=False publication_ack=not_received", output.getvalue())
        self.assertIn("failed_slots=HK:01", output.getvalue())
        self.assertNotIn("endpoint", output.getvalue())
        self.assertEqual('{"old":"state"}\n', self.state.read_text(encoding="utf-8"))
        self.assertEqual(self.outcome.report, json.loads(self.status.read_text(encoding="utf-8")))

    def test_receipt_directory_alias_with_status_is_rejected_before_fetch(self):
        with patch.object(cli, "fetch_text") as fetch:
            self.assertEqual(1, cli.main(self.args() + ["--receipt-dir", str(self.status.parent)]))
        fetch.assert_not_called()

    def test_evidence_write_failure_blocks_post(self):
        with patch.object(cli, "_write_json", side_effect=OSError("private-marker")):
            with patch.object(cli, "post_maintenance") as post:
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(1, cli.main(self.args()))
        post.assert_not_called()
        self.assertEqual('{"old":"state"}\n', self.state.read_text())

    def test_confirmed_receipt_failure_does_not_advance_state(self):
        write_json = cli._write_json
        def write(path, value):
            if value.get("publication_ack") == "confirmed":
                raise OSError("private-marker")
            return write_json(path, value)
        output = io.StringIO()
        with patch.object(cli, "_write_json", side_effect=write):
            with patch.object(cli, "post_maintenance") as post:
                with contextlib.redirect_stderr(output):
                    self.assertEqual(1, cli.main(self.args()))
        post.assert_called_once()
        self.assertIn("publication_ack=confirmed", output.getvalue())
        self.assertNotIn("private-marker", output.getvalue())
        self.assertEqual('{"old":"state"}\n', self.state.read_text())
        self.assertEqual('{"old":"status"}\n', self.status.read_text())

    def test_successive_attempts_keep_separate_evidence(self):
        with patch.object(cli, "post_maintenance"):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, cli.main(self.args()))
                self.assertEqual(0, cli.main(self.args()))
        receipts = list((self.state.parent / "receipts").glob("publication-*.json"))
        self.assertEqual(2, len(receipts))
        for path in receipts:
            value = json.loads(path.read_text())
            self.assertEqual("confirmed", value["publication_ack"])
            self.assertEqual("publication-" + value["attempt_id"], path.stem)

    def test_status_write_failure_preserves_confirmed_receipt(self):
        write_json = cli._write_json
        def write(path, value):
            if path == self.status:
                raise OSError("private-marker")
            return write_json(path, value)
        output = io.StringIO()
        with patch.object(cli, "_write_json", side_effect=write):
            with patch.object(cli, "post_maintenance", return_value={"secret": "private-marker"}) as post:
                with contextlib.redirect_stderr(output):
                    self.assertEqual(1, cli.main(self.args()))
        post.assert_called_once()
        self.assertIn("stage=status_persistence publication_ack=confirmed", output.getvalue())
        receipt = next((self.state.parent / "receipts").glob("publication-*.json"))
        self.assertEqual("confirmed", json.loads(receipt.read_text())["publication_ack"])
        self.assertNotIn("private-marker", receipt.read_text() + output.getvalue())
        self.assertEqual(self.outcome.state, json.loads(self.state.read_text()))
        self.assertEqual('{"old":"status"}\n', self.status.read_text())

    def test_payload_error_log_rejects_unsafe_code(self):
        error = cli.PublicationPayloadError()
        error.code = "private-marker\nsecret-token"
        output = io.StringIO()
        with patch.object(cli, "post_maintenance", side_effect=error):
            with contextlib.redirect_stderr(output):
                self.assertEqual(1, cli.main(self.args()))
        self.assertIn("publication_ack=not_sent code=publication_payload_invalid", output.getvalue())
        self.assertNotIn("private-marker", output.getvalue())

    def test_atomic_json_write_replaces_complete_document(self):
        cli._write_json(self.state, {"complete": True, "values": [1, 2]})
        self.assertEqual({"complete": True, "values": [1, 2]},
                         json.loads(self.state.read_text(encoding="utf-8")))
        self.assertEqual([self.state.name, self.status.name], sorted(p.name for p in self.state.parent.iterdir()))


if __name__ == "__main__":
    unittest.main()
