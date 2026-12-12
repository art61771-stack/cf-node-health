import hashlib
import json
import random
import unittest
from unittest.mock import Mock, patch

from cf_node_health.manager import (PublicationPayloadError, PublicationUnconfirmed, StateValidationError,
                                    load_state, parse_candidates, post_maintenance, run_manager)
from cf_node_health.models import CheckResult, Node, REGIONS

UUID = "00000000-0000-0000-0000-000000000000"
ADD_TXT = "".join(f"vless://node-{index:02d}\n" for index in range(1, 51))


def nodes():
    return [Node(f"old-{i}.example:443", f"/old/{i}", region, i)
            for block, region in enumerate(REGIONS)
            for i in range(block * 10 + 1, block * 10 + 11)]


class ManagerTests(unittest.TestCase):
    def test_load_state_reports_only_safe_validation_codes(self):
        cases = [
            ("not-json-secret-marker", "state_json_invalid"),
            ("[]", "state_object_invalid"),
            ('{"failures": [], "rejected": []}', "state_shape_invalid"),
            ('{"failures": {"HK:01": "secret-marker"}, "rejected": []}',
             "state_failure_counter_invalid"),
        ]
        for payload, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(StateValidationError) as raised:
                    load_state(payload)
                self.assertEqual(expected, raised.exception.code)
                self.assertNotIn("secret-marker", str(raised.exception))

    def test_legacy_state_is_normalized_without_dropping_valid_hashes(self):
        legacy = hashlib.sha256(b"old-endpoint:443").hexdigest()
        state = load_state(json.dumps({"version": 1, "failures": {"HK:01": "1"}, "rejected": [legacy]}))
        self.assertEqual(2, state["version"])
        self.assertEqual(1, state["failures"]["HK:01"])
        self.assertEqual([legacy], state["rejected"])

    def test_ordinary_health_accepts_shared_entry_with_distinct_paths(self):
        original = nodes()
        original[1] = Node(original[0].endpoint, "/old/2", "HK", 2)
        out = run_manager(original, {"failures": {}}, lambda node: CheckResult(True),
                          lambda region: "", UUID)
        self.assertTrue(out.complete)
        self.assertTrue(out.report["shape_valid"])
        self.assertEqual(50, out.report["slots"])
        self.assertEqual(50, len(out.add_txt.strip().splitlines()))
        self.assertEqual(49, len({node.endpoint.lower() for node in out.nodes}))
        self.assertEqual(50, len({(node.endpoint.lower(), node.path) for node in out.nodes}))

    def test_two_round_replacement_and_shape(self):
        original = nodes()
        bad_key = "HK:01"
        state = {"version": 1, "failures": {bad_key: 1}}

        def checker(node):
            return CheckResult(not node.endpoint.startswith("old-1."))

        def loader(region):
            marker = {"HK": "HKG", "TW": "TPE", "SG": "SIN", "US": "LAX", "DE": "FRA"}[region]
            return "\n".join(f"198.51.{block}.{i}:443 {marker}" for block, i in [(1, 1), (1, 2)])

        out = run_manager(original, state, checker, loader, UUID, rng=random.Random(1))
        self.assertTrue(out.complete)
        self.assertEqual(1, out.report["replaced"])
        self.assertNotEqual(original[0].endpoint, out.nodes[0].endpoint)
        self.assertEqual(50, len(out.add_txt.strip().splitlines()))
        self.assertIn("path=%2Fold%2F1", out.add_txt)
        self.assertEqual(original[0].path, out.nodes[0].path)

    def test_proxy_path_preserved_and_ipv4_443_preferred(self):
        from cf_node_health.manager import render_add
        from urllib.parse import urlsplit, parse_qs
        original = nodes()
        path = '/region-auto/HK01/proxyip=203.0.113.9:443'
        original[0] = Node(original[0].endpoint, path, 'HK', 1)
        loader = lambda region: '198.51.100.9:8443 HKG\n198.51.100.10:443 HKG'
        out = run_manager(original, {'failures': {}}, lambda n: CheckResult(True), loader, UUID,
                          force_slots={'HK:01'})
        self.assertEqual('198.51.100.10:443', out.nodes[0].endpoint)
        self.assertEqual(path, out.nodes[0].path)
        first = render_add(out.nodes, UUID).splitlines()[0]
        self.assertEqual(path, parse_qs(urlsplit(first).query)['path'][0])

    def test_first_failure_not_replaced(self):
        original = nodes()
        out = run_manager(original, {"failures": {}}, lambda n: CheckResult(n.index != 1),
                          lambda r: "", UUID)
        self.assertTrue(out.complete)
        self.assertEqual(original[0], out.nodes[0])
        self.assertEqual(1, out.state["failures"]["HK:01"])
        self.assertNotIn(original[0].endpoint, json.dumps(out.state))

    def test_shortage_blocks_update(self):
        original = nodes()
        state = {"failures": {"HK:01": 1}}
        out = run_manager(original, state, lambda n: CheckResult(n.index != 1), lambda r: "", UUID)
        self.assertFalse(out.complete)
        self.assertEqual("", out.add_txt)

    def test_force_slot_replaces_even_when_runner_passes(self):
        original = nodes()
        def loader(region):
            marker = {"HK": "HKG", "TW": "TPE", "SG": "SIN", "US": "LAX", "DE": "FRA"}[region]
            return f"198.51.100.9:443 {marker}"
        out = run_manager(original, {"failures": {}}, lambda n: CheckResult(True), loader, UUID,
                          rng=random.Random(1), force_slots={"HK:02"})
        self.assertTrue(out.complete)
        self.assertEqual(1, out.report["replaced"])
        self.assertNotEqual(original[1].endpoint, out.nodes[1].endpoint)
        self.assertTrue(next(x for x in out.report["checks"] if x["index"] == 2)["forced"])

    def test_protected_anchor_not_auto_replaced_but_force_can_override(self):
        original = nodes()
        def loader(region): return "198.51.100.9:443 HKG"
        out = run_manager(original, {"failures": {}}, lambda n: CheckResult(n.index != 6), loader, UUID,
                          force_replace_failed=True, rng=random.Random(1))
        self.assertEqual(original[5].endpoint, out.nodes[5].endpoint)
        row = next(x for x in out.report["checks"] if x["index"] == 6)
        self.assertTrue(row["protected"])
        forced = run_manager(original, {"failures": {}}, lambda n: CheckResult(True), loader, UUID,
                             force_slots={"HK:06"}, rng=random.Random(1))
        self.assertNotEqual(original[5].endpoint, forced.nodes[5].endpoint)

    def test_rejected_endpoint_is_not_reused(self):
        original = nodes()
        rejected = hashlib.sha256(b"198.51.100.9:443").hexdigest()
        state = {"failures": {"HK:01": 1}, "rejected": [rejected]}
        def loader(region): return "198.51.100.9:443 HKG\n198.51.100.10:443 HKG"
        out = run_manager(original, state, lambda n: CheckResult(not n.endpoint.startswith("old-1.")),
                          loader, UUID, rng=random.Random(1))
        self.assertEqual("198.51.100.10:443", out.nodes[0].endpoint)
        self.assertIn(rejected, out.state["rejected"])

    def test_candidate_region_marker(self):
        values = parse_candidates("1.1.1.1:443 HKG\n2.2.2.2:443 LAX", "HK")
        self.assertEqual(["1.1.1.1:443"], values)
        self.assertEqual(["1.1.1.1:443", "2.2.2.2:443"], parse_candidates("1.1.1.1 HKG\n2.2.2.2 LAX", "US"))

    def test_candidate_dedupes_normalized_addresses(self):
        values = parse_candidates("[2001:0db8::1]:443 HKG\n[2001:db8::1]:443 HKG", "HK")
        self.assertEqual(["[2001:0db8::1]:443"], values)
        values = parse_candidates("edge.example.com:443 HKG\nEDGE.EXAMPLE.COM.:443 HKG", "HK")
        self.assertEqual(["edge.example.com:443"], values)

    def test_legacy_rejected_hash_remains_compatible(self):
        original = nodes()
        legacy_hash = hashlib.sha256(b"198.51.100.9:443").hexdigest()
        state = {"failures": {"HK:01": 1}, "rejected": [legacy_hash]}

        def loader(region):
            return "198.51.100.9:443 HKG\n198.51.100.10:443 HKG"

        out = run_manager(original, state,
                          lambda node: CheckResult(not node.endpoint.startswith("old-1.")),
                          loader, UUID, rng=random.Random(1))
        self.assertEqual("198.51.100.10:443", out.nodes[0].endpoint)
        self.assertIn(legacy_hash, out.state["rejected"])
        self.assertEqual(3, len(out.state["rejected"]))

    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_rejects_incomplete_payload_before_network(self, request):
        with self.assertRaises(PublicationPayloadError) as raised:
            post_maintenance("https://maintenance.invalid", "secret", "vless://only-one\\n", {"complete": True})
        self.assertEqual("publication_payload_invalid", raised.exception.code)
        request.assert_not_called()

    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_payload_and_acknowledgement(self, request):
        response = Mock(status_code=200)
        response.raise_for_status.return_value = None
        digest = hashlib.sha256(ADD_TXT.encode()).hexdigest()
        response.json.return_value = {"success": True, "count": 50, "sha256": digest}
        request.return_value = response
        acknowledgement = post_maintenance("https://maintenance.invalid", "secret", ADD_TXT, {"complete": True})
        self.assertEqual(digest, acknowledgement["sha256"])
        payload = request.call_args.kwargs["json"]
        self.assertEqual(digest, payload["expected_sha256"])
        self.assertEqual("Bearer secret", request.call_args.kwargs["headers"]["Authorization"])
        self.assertIs(False, request.call_args.kwargs["allow_redirects"])

    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_rejects_unsafe_urls_before_network(self, request):
        urls = [
            "http://maintenance.invalid/private-marker",
            "https:///private-marker",
            "https://user:private-marker@maintenance.invalid",
            "https://user@maintenance.invalid/private-marker",
            "https://@maintenance.invalid/private-marker",
            "https://maintenance.invalid/#private-marker",
            "https://maintenance.invalid/private-marker#",
            "https://[invalid-private-marker",
            "https://maintenance.invalid/\nprivate-marker",
            "//maintenance.invalid/private-marker",
        ]
        for url in urls:
            with self.subTest(url=url):
                with self.assertRaises(PublicationPayloadError) as raised:
                    post_maintenance(url, "secret", ADD_TXT, {"complete": True})
                self.assertEqual("publication_url_invalid", raised.exception.code)
                self.assertEqual("publication_url_invalid", str(raised.exception))
                self.assertNotIn("private-marker", str(raised.exception))
                request.assert_not_called()

    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_rejects_redirects_without_following_or_reading_ack(self, request):
        digest = hashlib.sha256(ADD_TXT.encode()).hexdigest()
        for status in (301, 302, 307, 308):
            with self.subTest(status=status):
                request.reset_mock()
                response = Mock(status_code=status)
                response.headers = {"Location": "http://private-marker.invalid/secret"}
                response.json.return_value = {"success": True, "count": 50, "sha256": digest}
                request.return_value = response
                with self.assertRaises(PublicationUnconfirmed) as raised:
                    post_maintenance("https://maintenance.invalid", "secret", ADD_TXT, {"complete": True})
                self.assertEqual(f"publication_http_{status}", raised.exception.code)
                self.assertEqual(f"publication_http_{status}", str(raised.exception))
                self.assertNotIn("private-marker", str(raised.exception))
                request.assert_called_once()
                self.assertIs(False, request.call_args.kwargs["allow_redirects"])
                response.raise_for_status.assert_not_called()
                response.json.assert_not_called()

    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_rejects_unconfirmed_payload(self, request):
        response = Mock(status_code=200)
        response.raise_for_status.return_value = None
        response.json.return_value = {"success": True, "count": 50, "sha256": "0" * 64}
        request.return_value = response
        with self.assertRaises(PublicationUnconfirmed) as raised:
            post_maintenance("https://maintenance.invalid", "secret", ADD_TXT, {"complete": True})
        self.assertEqual("publication_ack_mismatch", raised.exception.code)


    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_transport_failure_is_not_retried(self, request):
        import requests
        request.side_effect = requests.Timeout("synthetic timeout")
        with self.assertRaises(PublicationUnconfirmed) as raised:
            post_maintenance("https://maintenance.invalid", "secret", ADD_TXT, {"complete": True})
        self.assertEqual("publication_timeout", raised.exception.code)
        self.assertEqual(1, request.call_count)

    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_http_error_reports_status_without_retry(self, request):
        import requests
        response = Mock(status_code=503)
        error = requests.HTTPError("synthetic private response")
        error.response = Mock(status_code=503)
        response.raise_for_status.side_effect = error
        request.return_value = response
        with self.assertRaises(PublicationUnconfirmed) as raised:
            post_maintenance("https://maintenance.invalid", "secret", ADD_TXT, {"complete": True})
        self.assertEqual("publication_http_503", raised.exception.code)
        self.assertEqual(1, request.call_count)

    @patch("cf_node_health.manager.requests.post")
    def test_maintenance_rejects_non_json_acknowledgement(self, request):
        response = Mock(status_code=200)
        response.raise_for_status.return_value = None
        response.json.side_effect = ValueError("invalid JSON")
        request.return_value = response
        with self.assertRaises(PublicationUnconfirmed) as raised:
            post_maintenance("https://maintenance.invalid", "secret", ADD_TXT, {"complete": True})
        self.assertEqual("publication_ack_invalid_json", raised.exception.code)


if __name__ == "__main__":
    unittest.main()
