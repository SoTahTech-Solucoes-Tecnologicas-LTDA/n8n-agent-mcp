#!/usr/bin/env python3
"""Offline journal for an explicitly authorized disposable live validation.

This tool never calls an API or deletes resources. Record an intent BEFORE each
create and its returned ID immediately afterwards. Interrupted/unknown intents
remain visible for manual reconciliation. Keep journals outside version control.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
import uuid


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def save(path: Path, journal: dict) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".n8n-live-journal-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(journal, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def inventory(journal: dict) -> dict:
    entries = journal["entries"]
    # Archived objects still exist. Unknown create outcomes need reconciliation,
    # never a blind retry or broad deletion by name/prefix.
    return {"run_id": journal["run_id"], "prefix": journal["prefix"], "executes_remote": False,
            "identity": journal["identity"],
            "cleanup_candidates": [item for item in entries if item.get("id") and item["state"] != "deleted"],
            "reconcile_before_cleanup": [item for item in entries if not item.get("id") and item["state"] != "not_created"],
            "deleted": [item for item in entries if item["state"] == "deleted"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create a plan/journal; never runs live tests.")
    init.add_argument("--authorized-disposable", action="store_true", required=True)
    init.add_argument("--prefix", required=True)
    init.add_argument("--rest-url", required=True, help="Disposable server URL, without credentials/query.")
    intent = commands.add_parser("intent", help="Persist before submitting a create request.")
    intent.add_argument("--kind", choices=("workflow", "folder", "project", "tag", "data-table", "credential"), required=True)
    intent.add_argument("--name", required=True)
    created = commands.add_parser("created", help="Record only the ID returned by this intent's create.")
    created.add_argument("--intent", required=True)
    created.add_argument("--id", required=True)
    state = commands.add_parser("state", help="Record observed outcome; archive does not mean deleted.")
    state.add_argument("--intent", required=True)
    state.add_argument("--value", choices=("unknown", "not_created", "archived", "cleanup_failed", "deleted"), required=True)
    commands.add_parser("show", help="Print cleanup inventory; does not execute cleanup.")
    args = parser.parse_args()
    path = args.journal.expanduser().resolve()
    try:
        if args.command == "init":
            if path.exists():
                raise ValueError("Journal already exists; preserved.")
            url = urlsplit(args.rest_url)
            if url.scheme not in ("https", "http") or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("Use a server URL without credentials, query or fragment.")
            if not args.prefix.strip() or len(args.prefix) < 8:
                raise ValueError("Use a unique prefix of at least eight characters.")
            journal = {"version": 1, "run_id": uuid.uuid4().hex, "created_at": timestamp(),
                       "authorization": "operator explicitly declared disposable environment authorized",
                       "prefix": args.prefix, "rest_url": args.rest_url,
                       "identity": {"rest": "unverified", "native_mcp": "unverified", "cross_connection_ids": False},
                       "entries": []}
            # Exclusive creation also protects a concurrent or accidental init.
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(journal, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        else:
            journal = json.loads(path.read_text(encoding="utf-8"))
            if args.command == "intent":
                if not args.name.startswith(journal["prefix"]):
                    raise ValueError("Fixture name must start with this run's prefix.")
                journal["entries"].append({"intent": uuid.uuid4().hex, "kind": args.kind,
                                           "name": args.name, "state": "unknown", "at": timestamp()})
            elif args.command in ("created", "state"):
                entry = next((item for item in journal["entries"] if item["intent"] == args.intent), None)
                if entry is None:
                    raise ValueError("Unknown intent; existing resources cannot be adopted.")
                if args.command == "created":
                    if entry.get("id") or entry["state"] != "unknown":
                        raise ValueError("Intent already resolved; resource ID preserved.")
                    if not args.id.strip() or any(item.get("id") == args.id and item["kind"] == entry["kind"] for item in journal["entries"]):
                        raise ValueError("Empty/duplicate resource ID.")
                    entry.update(id=args.id, state="created", at=timestamp())
                else:
                    if args.value in ("deleted", "archived", "cleanup_failed") and not entry.get("id"):
                        raise ValueError("Reconcile the unknown create and record its ID first.")
                    if args.value == "not_created" and entry.get("id"):
                        raise ValueError("Recorded resource still needs cleanup.")
                    if entry["state"] == "deleted":
                        raise ValueError("Deleted fixture is terminal; create a new intent.")
                    entry.update(state=args.value, at=timestamp())
            if args.command != "show":
                save(path, journal)
        print(json.dumps(inventory(journal), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
