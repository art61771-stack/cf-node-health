"""Anonymous publication evidence; never stores payloads or response bodies."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .manager import PublicationPayloadError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ConfirmedReceiptError(OSError):
    """Remote ACK confirmed, but local evidence could not be persisted."""


def publish_with_receipt(path: Path, add_txt: str, publish: Callable[[], object],
                         write: Callable[[Path, dict], None], emit: Callable[[str], None]) -> None:
    payload = add_txt.encode("utf-8")
    lines = [line for line in add_txt.strip().splitlines() if line]
    if len(lines) != 50 or not all(line.startswith("vless://") for line in lines):
        raise PublicationPayloadError()
    attempt_id = path.stem.removeprefix("publication-")
    if not re.fullmatch(r"[0-9a-f]{32}", attempt_id):
        raise ValueError("invalid publication receipt filename")
    receipt = {
        "schema_version": 1,
        "attempt_id": attempt_id,
        "created_at": _now(),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "payload_bytes": len(payload),
        "nonempty_lines": sum(bool(line) for line in add_txt.strip().splitlines()),
        # Prepared evidence does not prove that a request was sent or applied.
        "publication_ack": "unconfirmed",
        "phase": "prepared",
    }
    # Fail closed if the pre-request evidence cannot be saved.
    if path.exists():
        raise FileExistsError("publication evidence already exists")
    write(path, receipt)
    receipt["phase"] = "attempting"
    write(path, receipt)
    emit("Publication evidence: " + " ".join(
        f"{key}={receipt[key]}" for key in
        ("attempt_id", "payload_sha256", "payload_bytes", "nonempty_lines")))
    try:
        publish()
    except Exception as exc:
        receipt["publication_ack"] = "not_sent" if isinstance(exc, PublicationPayloadError) else "unconfirmed"
        receipt["phase"] = "finished"
        receipt["updated_at"] = _now()
        code = getattr(exc, "code", None)
        receipt["code"] = code if isinstance(code, str) and re.fullmatch(r"publication_[a-z0-9_]{1,36}", code) else "publication_unconfirmed"
        try:
            write(path, receipt)
        except Exception:
            emit("Publication evidence update failed; retain pre-request evidence and reconcile remotely.")
        raise
    receipt["publication_ack"] = "confirmed"
    receipt["phase"] = "finished"
    receipt["updated_at"] = _now()
    try:
        write(path, receipt)
    except Exception:
        # A local evidence failure must never erase a confirmed remote ACK.
        emit("Publication evidence update failed; publication_ack=confirmed; do not republish.")
        raise ConfirmedReceiptError("confirmed receipt persistence failed") from None
