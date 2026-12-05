from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from common.api import Conflict, ServerError
from common.cli import emit_result
from n8n_cloud import tags


class Client:
    def __init__(self, pages=None, posts=None, put_error=None):
        self.pages = list(pages or [{"data": [], "nextCursor": None}])
        self.posts = list(posts or [])
        self.put_error = put_error
        self.calls = []
        self.observed = []

    def get(self, endpoint, **kwargs):
        self.calls.append(("GET", endpoint, kwargs))
        return self.pages.pop(0) if endpoint == "/tags" else self.observed

    def post(self, endpoint, **kwargs):
        self.calls.append(("POST", endpoint, kwargs))
        response = self.posts.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def put(self, endpoint, **kwargs):
        self.calls.append(("PUT", endpoint, kwargs))
        if self.put_error:
            raise self.put_error
        return kwargs["json"]


def collect(monkeypatch, client, *argv):
    monkeypatch.setattr(tags, "build_client", lambda _: client)
    return tags.collect_payload(tags.build_parser().parse_args(list(argv)))


def test_apply_paginated_existing_new_and_duplicate(monkeypatch):
    old = {"id": "old", "name": "first", "createdAt": "volatile"}
    later = {"id": "later", "name": "second", "updatedAt": "volatile"}
    new = {"id": "new", "name": "new", "createdAt": "volatile"}
    client = Client(pages=[{"data": [old], "nextCursor": "page2"}, {"data": [later], "nextCursor": None}], posts=[new])
    result = collect(monkeypatch, client, "--apply", "wf", "first", "second", "new", "new")
    assert result["ok"] is True
    assert result["created"] == [new]
    assert client.calls[1][2]["params"]["cursor"] == "page2"
    assert client.calls[-1] == ("PUT", "/workflows/wf/tags", {"json": [{"id": "old"}, {"id": "later"}, {"id": "new"}]})
    assert len([call for call in client.calls if call[0] == "POST"]) == 1
    assert "created: 1" in tags.render_text(result, summary_only=False)


def test_deduplicate_ids_and_clear_explicit(monkeypatch):
    client = Client(pages=[{"data": [{"id": "same", "name": "a"}, {"id": "same", "name": "b"}], "nextCursor": None}])
    collect(monkeypatch, client, "--apply", "wf", "a", "b")
    assert client.calls[-1][2] == {"json": [{"id": "same"}]}
    client = Client()
    result = collect(monkeypatch, client, "--clear", "wf")
    assert client.calls == [("PUT", "/workflows/wf/tags", {"json": []})]
    assert result["operation"] == "clear" and result["ok"] is True


@pytest.mark.parametrize("argv", [["--create", ""], ["--create", " "], ["--create", "x" * 25], ["--apply", "wf", "ok", "x" * 25], ["--apply", "wf"], ["--list", "--max-results", "-1"]])
def test_validate_before_client(monkeypatch, argv):
    monkeypatch.setattr(tags, "build_client", lambda _: pytest.fail("network client must not be built"))
    with pytest.raises(SystemExit):
        tags.collect_payload(tags.build_parser().parse_args(argv))


def test_create_24_and_wrapped_response(monkeypatch):
    result = collect(monkeypatch, Client(posts=[{"data": {"id": "24", "name": "x" * 24}}]), "--create", "x" * 24)
    assert result["ok"] is True and result["created"]["id"] == "24"


@pytest.mark.parametrize("fmt", ["text", "json", "toon"])
@pytest.mark.parametrize("argv", [["--list"], ["--create", "new"], ["--apply", "wf", "new"], ["--clear", "wf"]])
def test_render_shapes(monkeypatch, capsys, fmt, argv):
    args = tags.build_parser().parse_args([*argv, "--format", fmt])
    monkeypatch.setattr(tags, "build_client", lambda _: Client(posts=[{"id": "new", "name": "new"}]))
    payload = tags.collect_payload(args)
    emit_result(args, payload, lambda data: tags.render_text(data, summary_only=False))
    text = capsys.readouterr().out
    assert text.strip()
    if fmt == "json":
        assert json.loads(text)["operation"] == payload["operation"]
    elif fmt == "toon":
        assert "operation:" in text


def test_list_display_limit_keeps_completeness(monkeypatch):
    client = Client(pages=[{"data": [{"id": "1", "name": "a"}], "nextCursor": "c"}, {"data": [{"id": "2", "name": "b"}], "nextCursor": None}])
    result = collect(monkeypatch, client, "--list", "--max-results", "1")
    assert result["complete"] is True
    assert result["collected"] == result["total"] == 2
    assert result["shown"] == 1 and result["truncated"] is True


def test_incomplete_never_mutates(monkeypatch):
    monkeypatch.setattr(tags, "_list_tags", lambda _: {"data": [], "complete": False, "pagination": {"reason": "limit"}})
    client = Client()
    result = collect(monkeypatch, client, "--apply", "wf", "missing")
    assert result["ok"] is False and result["association_state"] == "not_attempted"
    assert not client.calls


def test_partial_create_failure_preserves_confirmed_state_and_no_secret(monkeypatch):
    client = Client(posts=[{"id": "one", "name": "one"}, Conflict("secret server body Tag already exists")])
    result = collect(monkeypatch, client, "--apply", "wf", "one", "two")
    assert result["ok"] is False
    assert result["created"] == [{"id": "one", "name": "one"}]
    assert result["association_state"] == "not_attempted"
    assert "409" in result["error"]["message"] and "não comprova" in result["error"]["message"]
    assert "secret" not in json.dumps(result)
    assert all(call[0] != "PUT" for call in client.calls)


def test_failed_apply_reads_state_without_repeating_mutation(monkeypatch):
    client = Client(posts=[{"id": "new", "name": "new"}], put_error=ServerError("private details"))
    client.observed = [{"id": "new", "name": "new"}]
    result = collect(monkeypatch, client, "--apply", "wf", "new")
    assert result["ok"] is False and result["association_state"] == "unknown"
    assert result["reconciliation"]["state"] == "matches_requested"
    assert len([call for call in client.calls if call[0] == "PUT"]) == 1
    assert "private details" not in json.dumps(result)


def test_cli_failure_emits_state_and_nonzero(monkeypatch, capsys):
    monkeypatch.setattr(tags, "build_client", lambda _: Client(posts=[Conflict("private")]))
    monkeypatch.setattr(sys, "argv", ["tags", "--create", "demo", "--format", "json"])
    with pytest.raises(SystemExit) as caught:
        tags.main()
    assert caught.value.code == 1
    assert json.loads(capsys.readouterr().out)["state"] == "unknown"


def test_mcp_wrapper_parity(monkeypatch):
    import mcp_server
    calls = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda script, args, cmd: calls.append((script, args, cmd)) or "ok")
    for action, extra, expected in [
        ("list", {}, ["--list"]),
        ("create", {"name": "new"}, ["--create=new"]),
        ("apply", {"workflow_id": "wf", "names": ["a", "b"]}, ["--apply", "wf", "--tag-name=a", "--tag-name=b"]),
        ("clear", {"workflow_id": "wf"}, ["--clear", "wf"]),
    ]:
        args = {"action": action, "profile": "isolated", "allow_cloud": True, **extra}
        assert mcp_server.TOOLS["n8n_cloud_tags"].handler(args) == "ok"
        assert calls[-1] == ("n8n_cloud/tags.py", args, ["--allow-cloud", "--profile", "isolated", *expected])


def test_invalid_tag_items_never_mutate_or_break_render(monkeypatch):
    client = Client(pages=[{"data": [None, {"id": "missing-name"}], "nextCursor": None}])
    result = collect(monkeypatch, client, "--list")
    assert result["complete"] is False and result["pagination"]["reason"] == "invalid_tag"
    assert "complete: false" in tags.render_text(result, summary_only=False)
    client = Client(pages=[{"data": [None], "nextCursor": None}])
    result = collect(monkeypatch, client, "--apply", "wf", "new")
    assert result["ok"] is False
    assert all(call[0] == "GET" for call in client.calls)


def test_tags_guards_root_local_only_and_profile(monkeypatch, tmp_path):
    from common.api import N8nClient
    from common.project_config import ProjectRootError
    uninitialized = tags.build_parser().parse_args(["--root", str(tmp_path), "--list"])
    with pytest.raises(ProjectRootError):
        tags.collect_payload(uninitialized)
    (tmp_path / "n8n-agent.json").write_text(json.dumps({"schemaVersion": 1, "name": "consumer"}))
    args = tags.build_parser().parse_args(["--root", str(tmp_path), "--profile", "isolated", "--list"])
    monkeypatch.setenv("N8N_AGENT_LOCAL_ONLY", "1")
    monkeypatch.setattr(N8nClient, "from_env", lambda **kwargs: pytest.fail("credential lookup blocked"))
    with pytest.raises(SystemExit, match="local-only"):
        tags.collect_payload(args)
    monkeypatch.delenv("N8N_AGENT_LOCAL_ONLY")
    client = Client()
    seen = []
    monkeypatch.setattr(N8nClient, "from_env", lambda **kwargs: seen.append(kwargs) or client)
    result = tags.collect_payload(args)
    assert result["ok"] is True and seen[0]["profile"] == "isolated"
    assert seen[0]["root"] == tmp_path


def test_option_like_tag_names_are_data(monkeypatch):
    import mcp_server
    calls = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda script, args, cmd: calls.append(cmd) or "ok")
    mcp_server._cloud_tags({"action": "apply", "workflow_id": "wf", "names": ["--profile", "other"]})
    assert calls[-1] == ["--apply", "wf", "--tag-name=--profile", "--tag-name=other"]
    client = Client(posts=[{"id": "one", "name": "--profile"}, {"id": "two", "name": "other"}])
    result = collect(monkeypatch, client, *calls[-1])
    assert result["ok"] is True
    assert client.calls[-1][2] == {"json": [{"id": "one"}, {"id": "two"}]}


def test_server_extras_are_not_echoed(monkeypatch):
    client = Client(pages=[{"data": [{"id": "a", "name": "a", "secret": "private"}], "nextCursor": None}], posts=[{"id": "new", "name": "new", "secret": "private"}])
    result = collect(monkeypatch, client, "--apply", "wf", "a", "new")
    assert "private" not in json.dumps(result)
    client = Client(put_error=ServerError("private"))
    client.observed = [{"id": "a", "name": "a", "secret": "private"}]
    result = collect(monkeypatch, client, "--clear", "wf")
    assert "private" not in json.dumps(result)
