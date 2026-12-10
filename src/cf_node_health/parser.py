from __future__ import annotations

import ipaddress
import re
import urllib.parse

from .models import Node, RANGES

_FIELDS = re.compile(r"\s*,\s*")
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_REGION_WORDS = {
    "HK": ("香港", "hong kong", " hk", "hk ", "🇭🇰"),
    "TW": ("台湾", "台灣", "taiwan", " tw", "tw ", "🇹🇼"),
    "SG": ("新加坡", "singapore", " sg", "sg ", "🇸🇬"),
    "US": ("美国", "美國", "united states", " usa", " us", "us ", "🇺🇸"),
    "DE": ("德国", "德國", "germany", " de", "de ", "🇩🇪"),
}


class InputValidationError(ValueError):
    """A safe, stable validation code that never includes rejected input."""

    def __init__(self, code: str) -> None:
        if not re.fullmatch(r"[a-z0-9_]{1,48}", code):
            raise ValueError("invalid internal validation code")
        self.code = code
        super().__init__(code)


def _region_and_index(tag: str) -> tuple[str, int]:
    lower = f" {tag.lower()} "
    region = next((r for r, words in _REGION_WORDS.items() if any(w in lower for w in words)), "")
    numbers = [int(x) for x in re.findall(r"(?<!\d)(\d{1,2})(?!\d)", tag)]
    # The leading two-digit number is the global slot (01..50). Region suffixes
    # such as TW-01 are human-readable local numbers and must not override it.
    index = numbers[0] if numbers else 0
    if not region and index:
        region = next((r for r, values in RANGES.items() if index in values), "")
    if region and not index:
        raise InputValidationError("tag_missing_index")
    if not region or index not in RANGES[region]:
        raise InputValidationError("tag_slot_invalid")
    return region, index


def parse_qx(text: str) -> list[Node]:
    nodes: list[Node] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")) or not line.lower().startswith("vless ="):
            continue
        parts = _FIELDS.split(line)
        endpoint = parts[0].split("=", 1)[1].strip()
        try:
            split_endpoint(endpoint)  # Reject malformed hosts/ports before any network probe.
        except ValueError:
            raise InputValidationError("endpoint_invalid") from None
        fields: dict[str, str] = {}
        for part in parts[1:]:
            if not part:
                continue
            if "=" not in part:
                raise InputValidationError("field_malformed")
            key, value = part.split("=", 1)
            key, value = key.strip().lower(), value.strip()
            if not key or key in fields:
                raise InputValidationError("field_duplicate_or_empty")
            fields[key] = value
        if fields.get("obfs", "").lower() != "wss":
            raise InputValidationError("obfs_unsupported")
        for required in ("password", "obfs-host", "obfs-uri", "tag"):
            if not fields.get(required):
                raise InputValidationError(f"field_missing_{required.replace('-', '_')}")
        path = fields["obfs-uri"]
        if ("#" in path or not path.startswith("/") or
                any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7f for char in path)):
            raise InputValidationError("websocket_path_invalid")
        region, index = _region_and_index(fields["tag"])
        nodes.append(Node(endpoint, path, region, index, fields["tag"]))
    if len(nodes) != 50:
        raise InputValidationError("subscription_node_count_invalid")
    expected = {(region, index) for region, values in RANGES.items() for index in values}
    actual = {(n.region, n.index) for n in nodes}
    endpoint_keys = {endpoint_key(node.endpoint) for node in nodes}
    if actual != expected or len(actual) != len(nodes):
        raise InputValidationError("subscription_slots_invalid")
    if len(endpoint_keys) != len(nodes):
        raise InputValidationError("subscription_endpoint_duplicate")
    return sorted(nodes, key=lambda n: n.index)


def split_endpoint(endpoint: str) -> tuple[str, int]:
    value = endpoint.strip()
    if not value or any(char.isspace() or ord(char) < 0x20 for char in value):
        raise ValueError("invalid endpoint")
    if value.endswith(":"):
        raise ValueError("invalid endpoint port")
    try:
        parsed = urllib.parse.urlsplit("//" + value)
        host = parsed.hostname
        parsed_port = parsed.port
        port = 443 if parsed_port is None else parsed_port
    except ValueError as exc:
        raise ValueError("invalid endpoint") from exc
    if not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("invalid endpoint host")
    if parsed.path or parsed.query or parsed.fragment or not 1 <= port <= 65535:
        raise ValueError("invalid endpoint address")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if re.fullmatch(r"[0-9.]+", host):
            raise ValueError("invalid IP address")
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("invalid endpoint host") from exc
        ascii_name = ascii_host[:-1] if ascii_host.endswith(".") else ascii_host
        labels = ascii_name.split(".")
        if (len(ascii_name) > 253 or not labels or
                any(not label or not _DNS_LABEL.fullmatch(label) for label in labels)):
            raise ValueError("invalid endpoint host")
    return host, port


def endpoint_key(endpoint: str) -> tuple[str, int]:
    host, port = split_endpoint(endpoint)
    try:
        normalized = ipaddress.ip_address(host).compressed.lower()
    except ValueError:
        normalized = host[:-1].encode("idna").decode("ascii").lower() if host.endswith(".") else host.encode("idna").decode("ascii").lower()
    return normalized, port
