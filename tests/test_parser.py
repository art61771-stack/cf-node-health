import unittest

from cf_node_health.parser import parse_qx, split_endpoint


class ParserTests(unittest.TestCase):
    def test_complete_qx_subscription(self):
        labels = {"HK": "香港", "TW": "台湾", "SG": "新加坡", "US": "美国", "DE": "德国"}
        lines = []
        for block, region in enumerate(("HK", "TW", "SG", "US", "DE")):
            for index in range(block * 10 + 1, block * 10 + 11):
                lines.append(
                    f"vless = edge-{index}.example.com:443, password=00000000-0000-0000-0000-000000000000, "
                    f"obfs=wss, obfs-host=quiet-meadow-pages-qx.pages.dev, obfs-uri=/old/{index}, tag={labels[region]} {index:02d}"
                )
        nodes = parse_qx("\n".join(lines))
        self.assertEqual(50, len(nodes))
        self.assertEqual(("HK", 1), (nodes[0].region, nodes[0].index))
        self.assertEqual(("DE", 50), (nodes[-1].region, nodes[-1].index))

    def test_rejects_malformed_endpoint_ports_and_hosts(self):
        for value in (
            "", "host.example:", "host.example:0", "host.example:65536",
            "host.example:abc", "256.1.1.1:443", "-bad.example:443",
            "edge..example.com:443", "edge.example.com..:443",
            "[2001:db8::1]suffix:443", "host.example/path", "user@host.example:443",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    split_endpoint(value)

    def test_default_and_explicit_ports(self):
        self.assertEqual(("edge.example.com", 443), split_endpoint("edge.example.com"))
        self.assertEqual(("edge.example.com", 8443), split_endpoint("edge.example.com:8443"))
        with self.assertRaises(ValueError):
            split_endpoint("edge.example.com:0")

    def test_same_entry_endpoint_with_distinct_paths_is_allowed(self):
        labels = {"HK": "香港", "TW": "台湾", "SG": "新加坡", "US": "美国", "DE": "德国"}
        lines = []
        for block, region in enumerate(("HK", "TW", "SG", "US", "DE")):
            for index in range(block * 10 + 1, block * 10 + 11):
                host = "same.example.com" if index in (1, 2) else f"edge-{index}.example.com"
                lines.append(
                    f"vless = {host}:443, password=00000000-0000-0000-0000-000000000000, "
                    f"obfs=wss, obfs-host=quiet-meadow-pages-qx.pages.dev, obfs-uri=/old/{index}, tag={labels[region]} {index:02d}"
                )
        self.assertEqual(50, len(parse_qx("\n".join(lines))))

    def test_duplicate_logical_node_rejected(self):
        labels = {"HK": "香港", "TW": "台湾", "SG": "新加坡", "US": "美国", "DE": "德国"}
        lines = []
        for block, region in enumerate(("HK", "TW", "SG", "US", "DE")):
            for index in range(block * 10 + 1, block * 10 + 11):
                host = "same.example.com" if index in (1, 2) else f"edge-{index}.example.com"
                path = "/old/1" if index == 2 else f"/old/{index}"
                lines.append(
                    f"vless = {host}:443, password=00000000-0000-0000-0000-000000000000, "
                    f"obfs=wss, obfs-host=quiet-meadow-pages-qx.pages.dev, obfs-uri={path}, tag={labels[region]} {index:02d}"
                )
        with self.assertRaisesRegex(ValueError, "subscription_node_duplicate"):
            parse_qx("\n".join(lines))

    def test_rejects_duplicate_and_malformed_fields(self):
        # Keep a full-size valid input and corrupt its first node's fields.
        labels = {"HK": "香港", "TW": "台湾", "SG": "新加坡", "US": "美国", "DE": "德国"}
        lines = []
        for block, region in enumerate(("HK", "TW", "SG", "US", "DE")):
            for index in range(block * 10 + 1, block * 10 + 11):
                lines.append(
                    f"vless = edge-{index}.example.com:443, password=uuid, obfs=wss, "
                    f"obfs-host=host.example, obfs-uri=/old/{index}, tag={labels[region]} {index:02d}"
                )
        lines[0] += ", obfs=wss"
        with self.assertRaisesRegex(ValueError, "field_duplicate_or_empty"):
            parse_qx("\n".join(lines))
        lines[0] = lines[0].removesuffix(", obfs=wss").replace(", obfs=wss, obfs-host", ", malformed, obfs-host")
        with self.assertRaisesRegex(ValueError, "field_malformed"):
            parse_qx("\n".join(lines))

    def test_rejects_invalid_websocket_path(self):
        labels = {"HK": "香港", "TW": "台湾", "SG": "新加坡", "US": "美国", "DE": "德国"}
        lines = []
        for block, region in enumerate(("HK", "TW", "SG", "US", "DE")):
            for index in range(block * 10 + 1, block * 10 + 11):
                path = "bad-path" if index == 1 else f"/old/{index}"
                lines.append(
                    f"vless = edge-{index}.example.com:443, password=uuid, obfs=wss, "
                    f"obfs-host=host.example, obfs-uri={path}, tag={labels[region]} {index:02d}"
                )
        with self.assertRaisesRegex(ValueError, "websocket_path_invalid"):
            parse_qx("\n".join(lines))

    def test_parser_reports_safe_endpoint_code_without_echoing_input(self):
        labels = {"HK": "香港", "TW": "台湾", "SG": "新加坡", "US": "美国", "DE": "德国"}
        lines = []
        for block, region in enumerate(("HK", "TW", "SG", "US", "DE")):
            for index in range(block * 10 + 1, block * 10 + 11):
                endpoint = "private-host.invalid:abc-secret-marker" if index == 1 else f"edge-{index}.example.com:443"
                lines.append(
                    f"vless = {endpoint}, password=uuid, obfs=wss, obfs-host=host.example, "
                    f"obfs-uri=/old/{index}, tag={labels[region]} {index:02d}"
                )
        with self.assertRaisesRegex(ValueError, "endpoint_invalid") as raised:
            parse_qx("\n".join(lines))
        self.assertNotIn("secret-marker", str(raised.exception))

    def test_endpoint_normalization(self):
        from cf_node_health.parser import endpoint_key
        self.assertEqual(endpoint_key("edge.example.com:443"), endpoint_key("EDGE.EXAMPLE.COM.:443"))
        self.assertEqual(endpoint_key("[2001:0db8::1]:443"), endpoint_key("[2001:db8::1]:443"))

    def test_rejects_websocket_fragment_in_path(self):
        labels = {"HK": "香港", "TW": "台湾", "SG": "新加坡", "US": "美国", "DE": "德国"}
        lines = []
        for block, region in enumerate(("HK", "TW", "SG", "US", "DE")):
            for index in range(block * 10 + 1, block * 10 + 11):
                path = "/bad#fragment" if index == 1 else f"/old/{index}"
                lines.append(
                    f"vless = edge-{index}.example.com:443, password=uuid, obfs=wss, "
                    f"obfs-host=host.example, obfs-uri={path}, tag={labels[region]} {index:02d}"
                )
        with self.assertRaisesRegex(ValueError, "websocket_path_invalid"):
            parse_qx("\n".join(lines))

    def test_endpoint_split_ipv6(self):
        self.assertEqual(("2001:db8::1", 8443), split_endpoint("[2001:db8::1]:8443"))


if __name__ == "__main__":
    unittest.main()
