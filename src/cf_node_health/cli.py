from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path

from .checker import VlessChecker
from .manager import (CANDIDATE_URL, PublicationPayloadError, PublicationUnconfirmed, fetch_text, load_state,
                      post_maintenance, run_manager, run_rebuild_best)
from .models import RANGES
from .parser import parse_qx
from .receipt import ConfirmedReceiptError, publish_with_receipt


def _secret(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"required environment variable {name} is missing")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force-replace-failed", action="store_true")
    parser.add_argument("--rebuild-best", action="store_true",
                        help="benchmark bounded full pools and select stable/fast top ten per region")
    parser.add_argument("--rebuild-workers", type=int, default=12, help="rebuild concurrency (maximum 12)")
    parser.add_argument("--pool-limit", type=int, default=100, help="maximum candidates tested per region")
    parser.add_argument("--force-slots", default="", help="comma-separated anonymous slots, e.g. HK:02,HK:05")
    parser.add_argument("--state", default="data/state.json")
    parser.add_argument("--status", default="data/status.json")
    parser.add_argument("--receipt-dir", default="diagnostics/publication",
                        help="anonymous per-attempt publication evidence directory")
    parser.add_argument("--preflight-only", action="store_true",
                        help="validate subscription and state without probing nodes or publishing")
    args = parser.parse_args(argv)
    stage = "path_validation"
    publication_ack = "not_received"
    try:
        state_path = Path(args.state)
        status_path = Path(args.status)
        if state_path.resolve() == status_path.resolve():
            raise ValueError("state and status paths must differ")
        receipt_dir = Path(args.receipt_dir).resolve()
        for output_path in (state_path.resolve(), status_path.resolve()):
            if receipt_dir == output_path or receipt_dir in output_path.parents:
                raise ValueError("publication evidence must be separate from state and status")
        stage = "secret_loading"
        subscription_url = _secret("SUBSCRIPTION_URL")
        if args.preflight_only:
            stage = "subscription_fetch"
            subscription_text = fetch_text(subscription_url)
            stage = "subscription_parse"
            nodes = parse_qx(subscription_text)
            stage = "state_load"
            state = load_state(state_path.read_text() if state_path.exists() else None)
            print(f"Preflight passed: nodes={len(nodes)} fixed_slots=valid state_failure_slots={len(state['failures'])} rejected_hashes={len(state['rejected'])}")
            return 0
        node_uuid = _secret("NODE_UUID")
        maintenance_url = _secret("MAINT_URL")
        maintenance_token = _secret("MAINT_TOKEN")
        stage = "subscription_fetch"
        subscription_text = fetch_text(subscription_url)
        stage = "subscription_parse"
        nodes = parse_qx(subscription_text)
        stage = "state_load"
        state = load_state(state_path.read_text() if state_path.exists() else None)
        checker = VlessChecker(node_uuid)
        if args.rebuild_best:
            stage = "rebuild_checks"
            outcome = run_rebuild_best(
                nodes, lambda region: fetch_text(CANDIDATE_URL.format(region=region)),
                checker.benchmark, node_uuid, args.rebuild_workers, args.pool_limit,
            )
        else:
            stage = "dispatch_input_validation"
            force_slots = {x.strip().upper() for x in args.force_slots.split(",") if x.strip()}
            valid_force_slots = {f"{region}:{index:02d}" for region, slots in RANGES.items() for index in slots}
            if not force_slots <= valid_force_slots:
                raise ValueError("invalid force slot")
            stage = "node_health_checks"
            outcome = run_manager(nodes, state, checker.check,
                                  lambda region: fetch_text(CANDIDATE_URL.format(region=region)),
                                  node_uuid, args.force_replace_failed, force_slots=force_slots)
        if not outcome.complete:
            stage = "incomplete_status_write"
            _write_json(status_path, outcome.report)
            if args.rebuild_best:
                print("Health run incomplete: mode=rebuild_best; required regional selections not filled.", file=sys.stderr)
                for row in outcome.report.get("regions", []):
                    if row.get("selected") != 10:
                        print(f"- {row['region']}: selected={row['selected']} eligible={row['eligible']}", file=sys.stderr)
            else:
                failed_slots = [f"{row['region']}:{row['index']:02d}" for row in outcome.report.get("checks", [])
                                if not row.get("ok")]
                print(
                    "Health run incomplete: mode=ordinary "
                    f"slots={outcome.report.get('slots', 0)} "
                    f"healthy={outcome.report.get('healthy', 0)} "
                    f"failed={outcome.report.get('failed', 0)} "
                    f"replaced={outcome.report.get('replaced', 0)} "
                    f"shape_valid={outcome.report.get('shape_valid', False)} "
                    "publication_ack=not_received.",
                    file=sys.stderr,
                )
                if failed_slots:
                    print("failed_slots=" + ",".join(failed_slots), file=sys.stderr)
            for region, count in sorted(outcome.report.get("shortages", {}).items()):
                print(f"- {region}: {count} unfilled replacement slot(s)", file=sys.stderr)
            return 2
        # The maintenance endpoint is the authoritative published configuration.
        # Do not advance local failure/rejection state unless its POST succeeds.
        if args.rebuild_best:
            checked = sum(row.get("pool_checked", 0) for row in outcome.report.get("regions", []))
            eligible = sum(row.get("eligible", 0) for row in outcome.report.get("regions", []))
            print(f"Health results ready: mode=rebuild_best pools_checked={checked} eligible={eligible} selected={len(outcome.nodes)} publication_ack=not_received.", file=sys.stderr)
        else:
            failed_slots = [f"{row['region']}:{row['index']:02d}" for row in outcome.report.get("checks", [])
                            if not row.get("ok")]
            summary = (
                "Health results ready: mode=ordinary "
                f"slots={outcome.report.get('slots', len(outcome.nodes))} "
                f"healthy={outcome.report.get('healthy', 0)} "
                f"failed={outcome.report.get('failed', 0)} "
                f"replaced={outcome.report.get('replaced', 0)} "
                f"shape_valid={outcome.report.get('shape_valid', True)} "
                "publication_ack=not_received."
            )
            print(summary, file=sys.stderr)
            if failed_slots:
                print("failed_slots=" + ",".join(failed_slots), file=sys.stderr)
        stage = "publication_evidence"
        receipt_path = receipt_dir / f"publication-{uuid.uuid4().hex}.json"

        def publish():
            nonlocal stage, publication_ack
            stage = "maintenance_publication"
            publication_ack = "unconfirmed"
            return post_maintenance(maintenance_url, maintenance_token, outcome.add_txt, outcome.report)

        publish_with_receipt(receipt_path, outcome.add_txt, publish, _write_json,
                             lambda message: print(message, file=sys.stderr))
        publication_ack = "confirmed"
        stage = "state_persistence"
        _write_json(state_path, outcome.state)
        stage = "status_persistence"
        _write_json(status_path, outcome.report)
        stage = "success_reporting"
        if args.rebuild_best:
            print("Full-pool rebuild complete: " + ", ".join(
                f"{row['region']} checked={row['pool_checked']} eligible={row['eligible']} selected={row['selected']}"
                for row in outcome.report["regions"]
            ))
        else:
            print(f"Health run complete: healthy={outcome.report['healthy']} failed={outcome.report['failed']} replaced={outcome.report['replaced']}")
            for row in outcome.report["replacements"]:
                print(f"- {row['region']}/{row['index']:02d}: " + ("replaced" if row["replaced"] else "unfilled"))
        return 0
    except ConfirmedReceiptError:
        print("Health run failed at stage=publication_evidence publication_ack=confirmed; do not republish.", file=sys.stderr)
        return 1
    except PublicationPayloadError as exc:
        code = exc.code if isinstance(exc.code, str) and re.fullmatch(r"publication_[a-z0-9_]{1,36}", exc.code) else "publication_payload_invalid"
        print(f"Health run failed safely at stage=maintenance_publication publication_ack=not_sent code={code}.",
              file=sys.stderr)
        return 1
    except PublicationUnconfirmed as exc:
        code = exc.code if re.fullmatch(r"publication_[a-z0-9_]{1,36}", exc.code) else "publication_unconfirmed"
        print(f"Publication status is unconfirmed at stage={stage} publication_ack=unconfirmed code={code}. Check the remote configuration/digest before rerunning.",
              file=sys.stderr)
        return 1
    except Exception as exc:
        code = getattr(exc, "code", None)
        safe_code = code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,48}", code) else None
        suffix = f" code={safe_code}" if safe_code else ""
        print(f"Health run failed safely at stage={stage} publication_ack={publication_ack}: {type(exc).__name__}{suffix}.", file=sys.stderr)
        return 1


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the destination and atomically replace it to avoid truncated JSON.
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


if __name__ == "__main__":
    raise SystemExit(main())
