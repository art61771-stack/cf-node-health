from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from .checker import VlessChecker
from .manager import (CANDIDATE_URL, PublicationUnconfirmed, fetch_text, load_state,
                      post_maintenance, run_manager, run_rebuild_best)
from .models import RANGES
from .parser import parse_qx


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
    args = parser.parse_args(argv)
    try:
        state_path = Path(args.state)
        status_path = Path(args.status)
        if state_path.resolve() == status_path.resolve():
            raise ValueError("state and status paths must differ")
        subscription_url = _secret("SUBSCRIPTION_URL")
        node_uuid = _secret("NODE_UUID")
        maintenance_url = _secret("MAINT_URL")
        maintenance_token = _secret("MAINT_TOKEN")
        nodes = parse_qx(fetch_text(subscription_url))
        state = load_state(state_path.read_text() if state_path.exists() else None)
        checker = VlessChecker(node_uuid)
        if args.rebuild_best:
            outcome = run_rebuild_best(
                nodes, lambda region: fetch_text(CANDIDATE_URL.format(region=region)),
                checker.benchmark, node_uuid, args.rebuild_workers, args.pool_limit,
            )
        else:
            force_slots = {x.strip().upper() for x in args.force_slots.split(",") if x.strip()}
            valid_force_slots = {f"{region}:{index:02d}" for region, slots in RANGES.items() for index in slots}
            if not force_slots <= valid_force_slots:
                raise ValueError("invalid force slot")
            outcome = run_manager(nodes, state, checker.check,
                                  lambda region: fetch_text(CANDIDATE_URL.format(region=region)),
                                  node_uuid, args.force_replace_failed, force_slots=force_slots)
        if not outcome.complete:
            _write_json(status_path, outcome.report)
            print("Health run incomplete: one or more anonymous region slots could not be filled.", file=sys.stderr)
            for region, count in sorted(outcome.report["shortages"].items()):
                print(f"- {region}: {count} slot(s)", file=sys.stderr)
            return 2
        # The maintenance endpoint is the authoritative published configuration.
        # Do not advance local failure/rejection state unless its POST succeeds.
        post_maintenance(maintenance_url, maintenance_token, outcome.add_txt, outcome.report)
        _write_json(state_path, outcome.state)
        _write_json(status_path, outcome.report)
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
    except PublicationUnconfirmed:
        print("Publication status is unconfirmed. Check the remote configuration/digest before rerunning.",
              file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Health run failed safely: {type(exc).__name__}. See implementation/tests; sensitive details suppressed.", file=sys.stderr)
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
