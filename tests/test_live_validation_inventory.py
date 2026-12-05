"""Interrupted live plans retain enough evidence for narrowly scoped cleanup.

The harness itself only edits a temporary journal; these tests never run n8n.
"""
import json
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_validation_inventory.py"


def call(journal, *args, ok=True):
    result = subprocess.run([sys.executable, str(SCRIPT), str(journal), *args],
                            text=True, capture_output=True, timeout=10)
    assert (result.returncode == 0) == ok, result.stderr
    return json.loads(result.stdout) if ok else result


def initialize(journal):
    return call(journal, "init", "--authorized-disposable", "--prefix", "audit-test-unique-",
                "--rest-url", "https://disposable.example.test")


def test_interrupted_create_is_visible_and_archive_remains_for_cleanup(tmp_path):
    journal = tmp_path / "inventory.json"
    initial = initialize(journal)
    assert initial["identity"]["cross_connection_ids"] is False
    pending = call(journal, "intent", "--kind", "workflow", "--name", "audit-test-unique-workflow")
    intent = pending["reconcile_before_cleanup"][0]["intent"]
    # Simulate termination after submitting create, before recording returned ID.
    recovered = call(journal, "show")
    assert recovered["reconcile_before_cleanup"] == pending["reconcile_before_cleanup"]
    assert recovered["cleanup_candidates"] == []
    call(journal, "state", "--intent", intent, "--value", "deleted", ok=False)
    created = call(journal, "created", "--intent", intent, "--id", "synthetic-new-id")
    assert created["cleanup_candidates"][0]["id"] == "synthetic-new-id"
    archived = call(journal, "state", "--intent", intent, "--value", "archived")
    assert archived["cleanup_candidates"][0]["state"] == "archived"
    failed = call(journal, "state", "--intent", intent, "--value", "cleanup_failed")
    assert failed["cleanup_candidates"][0]["id"] == "synthetic-new-id"
    deleted = call(journal, "state", "--intent", intent, "--value", "deleted")
    assert deleted["cleanup_candidates"] == []
    assert deleted["deleted"][0]["id"] == "synthetic-new-id"


def test_journal_rejects_adoption_overwrite_and_names_outside_prefix(tmp_path):
    journal = tmp_path / "inventory.json"
    initialize(journal)
    before = journal.read_bytes()
    call(journal, "init", "--authorized-disposable", "--prefix", "other-prefix-",
         "--rest-url", "https://other.example.test", ok=False)
    call(journal, "created", "--intent", "unrecorded", "--id", "existing-id", ok=False)
    call(journal, "intent", "--kind", "workflow", "--name", "preexisting-workflow", ok=False)
    assert journal.read_bytes() == before
    pending = call(journal, "intent", "--kind", "tag", "--name", "audit-test-unique-tag")
    intent = pending["reconcile_before_cleanup"][0]["intent"]
    call(journal, "created", "--intent", intent, "--id", "new-tag")
    before = journal.read_bytes()
    call(journal, "created", "--intent", intent, "--id", "replacement", ok=False)
    call(journal, "state", "--intent", intent, "--value", "not_created", ok=False)
    assert journal.read_bytes() == before


def test_live_plan_requires_authorization_and_rejects_url_secrets(tmp_path):
    journal = tmp_path / "inventory.json"
    call(journal, "init", "--prefix", "audit-test-unique-",
         "--rest-url", "https://disposable.example.test", ok=False)
    assert not journal.exists()
    result = call(journal, "init", "--authorized-disposable", "--prefix", "audit-test-unique-",
                  "--rest-url", "https://user:synthetic-secret@example.test?token=synthetic-secret", ok=False)
    assert "synthetic-secret" not in result.stderr
    assert not journal.exists()
