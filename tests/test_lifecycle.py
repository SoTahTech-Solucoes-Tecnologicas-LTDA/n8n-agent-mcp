from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from common.api import Forbidden, N8nClient, NotFound, ServerError
from common.dependencies import collect_dependencies
from common.execution_model import execution_metadata
from n8n_cloud import executions, lifecycle as lc

SENSITIVE = "synthetic-operational-value-not-for-default-output"
NODE = {"id": "node-fixture", "name": "Manual", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1, "position": [0, 0], "parameters": {}}
WORKFLOW = {"id": "w1", "name": "Customer Flow", "description": "Workflow docs", "nodes": [NODE], "connections": {}, "settings": {},
            "versionId": "v2", "activeVersionId": "v1", "active": True, "updatedAt": "fixture-time", "pinData": {"Manual": [{"json": {"value": SENSITIVE}}]},
            "staticData": {"value": SENSITIVE}, "shared": [], "parentFolder": {"id": "fixture-folder"}}
VERSION = {"workflowId": "w1", "versionId": "v0", "name": "Release stable v1", "description": "Publish label", "nodes": [dict(NODE, parameters={"historical": True})], "connections": {}, "nodeGroups": [], "authors": SENSITIVE, "createdAt": "fixture-time"}


class FixtureAPI:
    host = "https://fixture.invalid"
    api_key = "fixture-key-not-real"

    def __init__(self):
        self.calls = []
        self.workflow = copy.deepcopy(WORKFLOW)
        self.version = copy.deepcopy(VERSION)
        self.discovery = True
        self.draft_parameter = True
        self.run_failure = None
        self.save_failure = None
        self.deny_reconcile = False
        self.states = ["running", "success"]
        self.observations = 0
        self.dependencies = [{"type": "credential", "id": "c1", "name": "Fixture reference", "data": {"value": SENSITIVE}}]
        self.inaccessible = 0
        self.saved = False
        self.before_save_change = False
        self.current_reads = 0

    def report(self):
        return {"data": {"resources": {"workflows": {"endpoints": [
            {"method": "POST", "path": "/workflows/{id}/run", "requestSchema": {"type": "object", "required": ["runData", "destinationNode"], "properties": {"runData": {"type": "object"}, "destinationNode": {"type": "object", "required": ["nodeName", "mode"], "properties": {"nodeName": {"type": "string"}, "mode": {"enum": ["inclusive", "exclusive"]}}}, "dirtyNodeNames": {"type": "array", "items": {"type": "string"}}}, "additionalProperties": False}},
            *({"method": "GET", "path": "/workflows/{id}/" + suffix} for suffix in ["history", "versions/{versionId}", "dependencies"]),
            {"method": "PUT", "path": "/workflows/{id}"}]}}, "scopes": [], "specUrl": "/api/v1/openapi.json"}}

    def request(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint, copy.deepcopy(kwargs)))
        params = kwargs.get("params", {})
        if endpoint == "/discover":
            if not self.discovery:
                raise NotFound("private response", status_code=404)
            return self.report()
        if endpoint == "/openapi.json":
            return {"paths": {"/api/v1/workflows/{id}": {"put": {"parameters": [{"in": "query", "name": "publishIfActive"}] if self.draft_parameter else []}}}}
        if endpoint == "/workflows/w1":
            if method == "GET":
                self.current_reads += 1
                if self.saved and self.deny_reconcile:
                    raise Forbidden("private response", status_code=403)
                if self.before_save_change and self.current_reads == 2:
                    self.workflow["versionId"] = "concurrent-version"
                return copy.deepcopy(self.workflow)
            assert method == "PUT"
            body = kwargs["json"]
            assert body["settings"] == {}
            assert not {"id", "active", "versionId", "activeVersionId", "updatedAt", "parentFolder", "shared"} & body.keys()
            self.workflow.update(copy.deepcopy(body), versionId="v3")
            if params.get("publishIfActive") != "false" and self.workflow["active"]:
                self.workflow["activeVersionId"] = "v3"
            self.saved = True
            if self.save_failure:
                raise self.save_failure
            return copy.deepcopy(self.workflow)
        if endpoint.endswith("/versions/v0"):
            return copy.deepcopy(self.version)
        if endpoint.endswith("/history"):
            return self.page([self.version, {"versionId": "v1", "workflowId": "w1", "name": "Published fixture"}], params)
        if endpoint.endswith("/dependencies"):
            return {**self.page(self.dependencies, params), "inaccessibleCount": self.inaccessible}
        if endpoint.endswith("/run"):
            assert method == "POST"
            if self.run_failure:
                raise self.run_failure
            assert kwargs["json"]["destinationNode"]["mode"] in {"inclusive", "exclusive"}
            return {"executionId": "e1"}
        if endpoint == "/executions":
            return self.page([self.execution("e1", "waiting"), self.execution("e2", "future-terminal")], params)
        if endpoint.startswith("/executions/"):
            status = self.states[min(self.observations, len(self.states) - 1)]
            self.observations += 1
            return self.execution(endpoint.split("/")[-1], status)
        raise AssertionError((method, endpoint, kwargs))

    def get(self, endpoint, **kwargs):
        return self.request("GET", endpoint, **kwargs)

    def post(self, endpoint, **kwargs):
        return self.request("POST", endpoint, **kwargs)

    def put(self, endpoint, **kwargs):
        return self.request("PUT", endpoint, **kwargs)

    @staticmethod
    def page(items, params):
        offset = int(params.get("cursor", 0))
        limit = int(params.get("limit", 100))
        return {"data": copy.deepcopy(items[offset:offset+limit]), "nextCursor": str(offset+limit) if offset+limit < len(items) else None}

    @staticmethod
    def execution(execution_id, status):
        return {"id": execution_id, "workflowId": "w1", "status": status, "finished": status in {"success", "error", "future-terminal"},
                "data": {"resultData": {"error": {"message": SENSITIVE} if status == "error" else None, "runData": {"Manual": [{"data": {"main": [[{"json": {"value": SENSITIVE}}]]}}]}}},
                "workflowData": {"credentials": {"data": SENSITIVE}}, "mode": "manual"}


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "consumer"
    root.mkdir()
    (root / "n8n-agent.json").write_text(json.dumps({"id": "fixture-consumer", "name": "Fixture consumer"}))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("N8N_AGENT_LOCAL_ONLY", raising=False)
    return root


def collect(monkeypatch, project, api, action, *options):
    monkeypatch.setattr(lc, "build_client", lambda _: api)
    return lc.collect_payload(lc.build_parser().parse_args([action, "--root", str(project), *options]))


def test_async_manual_run_uses_contract_and_safe_observations(monkeypatch, project):
    api = FixtureAPI()
    result = collect(monkeypatch, project, api, "run", "--workflow-id", "w1", "--destination-node", "Manual", "--write", "--wait", "--poll-interval", "0")
    assert result["executionId"] == "e1" and result["state"] == "started"
    assert result["observed_draft_version_id"] == "v2" and result["runs"] == "latest_saved_draft"
    assert result["publication"]["published_version_id"] == "v1"
    assert result["observation"]["execution"]["terminal"] is True
    assert result["observation"]["execution"]["status"] == "success"
    assert SENSITIVE not in json.dumps(result)
    posts = [call for call in api.calls if call[0] == "POST"]
    assert len(posts) == 1 and posts[0][2]["json"] == {"runData": {}, "destinationNode": {"nodeName": "Manual", "mode": "inclusive"}}


@pytest.mark.parametrize("status,outcome", [("error", "failed"), ("crashed", "failed"), ("canceled", "cancelled"), ("future-terminal", "unknown")])
def test_error_and_new_terminal_states_remain_observable(status, outcome):
    api = FixtureAPI()
    api.states = [status]
    result = lc.watch_execution(api, "e1", poll_interval=0)
    assert result["state"] == "terminal" and result["execution"]["status"] == status
    assert result["execution"]["outcome"] == outcome and result["ok"] is False
    assert SENSITIVE not in json.dumps(result)


def test_waiting_status_times_out_without_claiming_remote_cancel():
    api = FixtureAPI()
    api.states = ["waiting"]
    result = lc.watch_execution(api, "e1", wait_timeout=0.01, poll_interval=0.005)
    assert result["state"] == "timeout" and result["execution"]["status"] == "waiting"
    assert result["remote_cancel_requested"] is False
    assert all(call[0] == "GET" for call in api.calls)


def test_cancel_before_observation_is_local_only():
    api = FixtureAPI()
    cancelled = threading.Event()
    cancelled.set()
    result = lc.watch_execution(api, "e1", cancel_event=cancelled)
    assert result["state"] == "local_cancelled" and result["remote_cancel_requested"] is False
    assert api.calls == []


def test_deadline_and_cancellation_interrupt_a_slow_read():
    class Slow:
        def get(self, *args, **kwargs):
            time.sleep(0.3)
            return {"status": "running"}
    started = time.monotonic()
    result = lc.watch_execution(Slow(), "e1", wait_timeout=0.02)
    assert result["state"] == "timeout" and time.monotonic() - started < 0.2
    cancelled = threading.Event()
    threading.Timer(0.01, cancelled.set).start()
    started = time.monotonic()
    result = lc.watch_execution(Slow(), "e1", wait_timeout=1, cancel_event=cancelled)
    assert result["state"] == "local_cancelled" and time.monotonic() - started < 0.2


def test_keyboard_interrupt_is_reported_as_local_cancellation(monkeypatch):
    api = FixtureAPI()
    api.states = ["running"]
    monkeypatch.setattr(lc.time, "sleep", lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
    result = lc.watch_execution(api, "e1")
    assert result["state"] == "local_cancelled" and result["executionId"] == "e1"


def test_observation_error_does_not_echo_server_body():
    class Failed:
        def get(self, *args, **kwargs):
            raise Forbidden(SENSITIVE, status_code=403)
    result = lc.watch_execution(Failed(), "e1")
    assert result["state"] == "observation_failed" and result["error"]["http_status"] == 403
    assert SENSITIVE not in json.dumps(result)


@pytest.mark.parametrize("discovery", [False, "missing-route"])
def test_run_refuses_absent_or_unknown_capability(monkeypatch, project, discovery):
    api = FixtureAPI()
    if discovery is False:
        api.discovery = False
    else:
        report = api.report()
        report["data"]["resources"]["workflows"]["endpoints"] = []
        api.report = lambda: report
    result = collect(monkeypatch, project, api, "run", "--workflow-id", "w1", "--destination-node", "Manual", "--write")
    assert result["blocked"] and result["reason"] in {"capability_unknown", "capability_not_advertised"}
    assert not any(call[0] == "POST" for call in api.calls)


def test_run_preflight_version_and_destination(monkeypatch, project):
    api = FixtureAPI()
    result = collect(monkeypatch, project, api, "run", "--workflow-id", "w1", "--destination-node", "Manual", "--expected-version-id", "v1", "--write")
    assert result["reason"] == "remote_version_changed"
    result = collect(monkeypatch, project, api, "run", "--workflow-id", "w1", "--destination-node", "Missing", "--write")
    assert result["reason"] == "destination_node_not_found"
    assert not any(call[0] == "POST" for call in api.calls)


def test_input_is_explicit_and_not_echoed_in_plans(monkeypatch, project):
    api = FixtureAPI()
    monkeypatch.setenv("FIXTURE_RUN_DATA", json.dumps({"Manual": [{"json": {"value": SENSITIVE}}]}))
    result = collect(monkeypatch, project, api, "run", "--workflow-id", "w1", "--destination-node", "Manual", "--run-data-env", "FIXTURE_RUN_DATA", "--dirty-node", "Manual", "--mode", "exclusive", "--dry-run")
    assert result["network"] is False and api.calls == [] and SENSITIVE not in json.dumps(result)
    result = collect(monkeypatch, project, api, "run", "--workflow-id", "w1", "--destination-node", "Manual", "--run-data-env", "FIXTURE_RUN_DATA", "--dirty-node", "Manual", "--mode", "exclusive", "--write")
    body = [call for call in api.calls if call[0] == "POST"][0][2]["json"]
    assert body["runData"]["Manual"][0]["json"]["value"] == SENSITIVE and body["dirtyNodeNames"] == ["Manual"]
    assert body["destinationNode"]["mode"] == "exclusive" and SENSITIVE not in json.dumps(result)


def test_draft_rollback_preserves_workflow_identity_empty_settings_and_live_version(monkeypatch, project):
    api = FixtureAPI()
    result = collect(monkeypatch, project, api, "rollback", "--workflow-id", "w1", "--version-id", "v0", "--expected-version-id", "v2", "--write")
    assert result["ok"] and result["draft_state"] == "saved" and result["publication_unchanged"] is True
    assert result["publication"]["draft_version_id"] == "v3" and result["publication"]["published_version_id"] == "v1"
    assert "settings" in result["preserved_current_fields"] and "nodes" in result["restored_fields"]
    assert result["published_by_this_operation"] is False and api.workflow["nodes"][0]["parameters"] == {"historical": True}
    assert api.workflow["pinData"] == WORKFLOW["pinData"] and api.workflow["staticData"] == WORKFLOW["staticData"]
    put = next(call for call in api.calls if call[0] == "PUT")
    assert put[2]["params"] == {"publishIfActive": "false"} and put[2]["json"]["settings"] == {}
    assert put[2]["json"]["name"] == api.workflow["name"] == "Customer Flow"
    assert put[2]["json"]["description"] == api.workflow["description"] == "Workflow docs"
    assert result["selected_version"]["named_version_name"] == "Release stable v1"
    assert result["selected_version"]["named_version_description"] == "Publish label"
    assert result["restored_fields"] == ["nodes", "connections", "nodeGroups"]
    assert result["preserved_current_fields"] == ["name", "description", "settings"]
    assert not any(call[0] == "POST" for call in api.calls)
    assert SENSITIVE not in json.dumps(result)


@pytest.mark.parametrize("mutation", ["stale-version", "concurrent", "unsafe-draft", "wrong-version", "no-content"])
def test_rollback_preconditions_prevent_writes(monkeypatch, project, mutation):
    api = FixtureAPI()
    expected = "stale" if mutation == "stale-version" else "v2"
    api.before_save_change = mutation == "concurrent"
    api.draft_parameter = mutation != "unsafe-draft"
    if mutation == "wrong-version":
        api.version["versionId"] = "other"
    if mutation == "no-content":
        api.version.pop("nodes")
    result = collect(monkeypatch, project, api, "rollback", "--workflow-id", "w1", "--version-id", "v0", "--expected-version-id", expected, "--write")
    assert result["blocked"] and not any(call[0] == "PUT" for call in api.calls)


@pytest.mark.parametrize("denied,state", [(False, "saved"), (True, "unknown")])
def test_rollback_reconciles_partial_or_unknown_save(monkeypatch, project, denied, state):
    api = FixtureAPI()
    api.save_failure = ServerError(SENSITIVE, status_code=500)
    api.deny_reconcile = denied
    result = collect(monkeypatch, project, api, "rollback", "--workflow-id", "w1", "--version-id", "v0", "--expected-version-id", "v2", "--write")
    assert result["ok"] is False and result["partial"] is True and result["draft_state"] == state
    assert len([call for call in api.calls if call[0] == "PUT"]) == 1
    assert SENSITIVE not in json.dumps(result)


def test_history_and_version_distinguish_draft_and_published(monkeypatch, project):
    api = FixtureAPI()
    history = collect(monkeypatch, project, api, "history", "--workflow-id", "w1", "--limit", "1", "--max-results", "1")
    assert history["complete"] and history["response"]["collected"] == 2
    assert history["response"]["presentation_truncated"] and history["publication"]["draft_version_id"] == "v2"
    assert history["publication"]["published_version_id"] == "v1" and SENSITIVE not in json.dumps(history)
    assert history["response"]["data"][0]["named_version_name"] == "Release stable v1"
    assert history["response"]["data"][0]["named_version_description"] == "Publish label"
    metadata = collect(monkeypatch, project, api, "version", "--workflow-id", "w1", "--version-id", "v0")
    assert metadata["content_omitted"] and "content" not in metadata and "settings" not in metadata["restorable_fields"]
    assert "authors" not in metadata["version"]
    assert metadata["version"]["named_version_name"] == "Release stable v1"
    assert metadata["version"]["named_version_description"] == "Publish label"
    assert not {"name", "description"} & metadata["version"].keys()
    assert metadata["restorable_fields"] == ["nodes", "connections", "nodeGroups"]
    content = collect(monkeypatch, project, api, "version", "--workflow-id", "w1", "--version-id", "v0", "--include-data")
    assert content["content"]["nodes"][0]["parameters"] == {"historical": True}
    assert set(content["content"]) == {"nodes", "connections", "nodeGroups"}


@pytest.mark.parametrize("label", [None, ""])
def test_rollback_never_uses_empty_version_labels_as_workflow_content(monkeypatch, project, label):
    api = FixtureAPI()
    api.version.update(name=label, description=label)
    result = collect(monkeypatch, project, api, "rollback", "--workflow-id", "w1", "--version-id", "v0", "--expected-version-id", "v2", "--write")
    assert result["ok"] and result["publication_unchanged"]
    assert api.workflow["name"] == "Customer Flow" and api.workflow["description"] == "Workflow docs"
    assert result["selected_version"]["named_version_name"] == label
    assert result["selected_version"]["named_version_description"] == label


def test_rollback_restores_empty_settings_only_when_returned_by_history(monkeypatch, project):
    api = FixtureAPI()
    api.workflow["settings"] = {"timezone": "America/Sao_Paulo"}
    api.version["settings"] = {}
    result = collect(monkeypatch, project, api, "rollback", "--workflow-id", "w1", "--version-id", "v0", "--expected-version-id", "v2", "--write")
    assert result["ok"] and result["publication_unchanged"] and api.workflow["settings"] == {}
    assert "settings" in result["restored_fields"] and "settings" not in result["preserved_current_fields"]


@pytest.mark.parametrize("action,restriction", [
    (action, restriction)
    for action in ("run", "rollback")
    for restriction in ("project", "folder", "archive", "detail-project", "detail-folder", "late-project", "late-folder", "allowed")
    if action == "rollback" or not restriction.startswith("late-")
])
def test_lifecycle_mutations_respect_profile_remote_source(monkeypatch, project, action, restriction):
    remote = {"projectId": "p1", "folderId": "selected-folder", "recursive": False}
    if restriction == "archive":
        remote["archived"] = "only"
    (project / "n8n-agent.json").write_text(json.dumps({"id": "fixture-consumer", "activeProfile": "dev", "profiles": {"dev": {"remote": remote}}}))
    class ScopedAPI(FixtureAPI):
        def request(self, method, endpoint, **kwargs):
            if endpoint in {"/workflows", "/projects/p1/folders"}:
                self.calls.append((method, endpoint, copy.deepcopy(kwargs)))
                if endpoint == "/projects/p1/folders":
                    return {"data": [{"id": "selected-folder", "name": "Selected"}], "count": 1}
                assert kwargs["params"]["projectId"] == "p1"
                listed = copy.deepcopy(self.workflow)
                listed["isArchived"] = False
                listed["parentFolder"] = {"id": "outside-folder" if restriction == "folder" else "selected-folder"}
                return self.page([] if restriction == "project" else [listed], kwargs["params"])
            if endpoint == "/workflows/w1" and self.current_reads == 1:
                if restriction == "late-project":
                    self.workflow["shared"] = [{"projectId": "p2"}]
                if restriction == "late-folder":
                    self.workflow["parentFolder"] = {"id": "outside-folder"}
            return super().request(method, endpoint, **kwargs)
    api = ScopedAPI()
    api.workflow.update(parentFolder={"id": "outside-folder" if restriction == "detail-folder" else "selected-folder"},
                        shared=[{"projectId": "p2" if restriction == "detail-project" else "p1"}])
    options = ["--workflow-id", "w1", "--profile", "dev", "--write", "--expected-version-id", "v2"]
    options += ["--destination-node", "Manual"] if action == "run" else ["--version-id", "v0"]
    if restriction == "allowed":
        result = collect(monkeypatch, project, api, action, *options)
        assert result["ok"]
        assert len([call for call in api.calls if call[0] in {"POST", "PUT"}]) == 1
    else:
        with pytest.raises(ValueError, match="selecionad|Projeto|Pasta|projeto"):
            collect(monkeypatch, project, api, action, *options)
        assert not any(call[0] in {"POST", "PUT"} for call in api.calls)
        if restriction in {"project", "folder", "archive"}:
            assert not any(call[1] == "/workflows/w1" or "/versions/" in call[1] for call in api.calls)


def test_dependency_inaccessible_and_missing_metadata_are_pending(monkeypatch, project):
    api = FixtureAPI()
    api.inaccessible = 3
    result = collect(monkeypatch, project, api, "dependencies", "--workflow-id", "w1")
    assert result["complete"] is False and result["response"]["accessible_complete"] is True
    assert result["response"]["inaccessibleCount"] == 3 and SENSITIVE not in json.dumps(result)
    class NoAccessMetadata:
        def get(self, *args, **kwargs):
            return {"data": [], "nextCursor": None}
    result = collect_dependencies(NoAccessMetadata(), "/workflows/w1/dependencies")
    assert result["complete"] is False and result["inaccessibleCount"] is None
    assert result["pagination"]["reason"] == "missing_access_metadata"


def test_history_page_cap_is_never_reported_complete(monkeypatch, project):
    result = collect(monkeypatch, project, FixtureAPI(), "history", "--workflow-id", "w1", "--limit", "1", "--max-pages", "1")
    assert result["ok"] is False and result["complete"] is False and result["response"]["nextCursor"] == "1"


def test_executions_new_statuses_and_metadata_default(monkeypatch, project):
    api = FixtureAPI()
    monkeypatch.setattr(executions, "build_client", lambda _: api)
    args = executions.build_parser().parse_args(["--root", str(project), "--status", "future-terminal", "--limit", "1"])
    result = executions.collect_payload(args)
    assert result["complete"] and result["total"] == 2 and SENSITIVE not in json.dumps(result)
    assert api.calls[0][2]["params"]["status"] == "future-terminal"
    args = executions.build_parser().parse_args(["--root", str(project), "--detail", "e1"])
    result = executions.collect_payload(args)
    assert result["operational_data_omitted"] and SENSITIVE not in json.dumps(result)
    assert api.calls[-1][2]["params"]["includeData"] == "false"
    args.include_data = True
    result = executions.collect_payload(args)
    assert not result["operational_data_omitted"] and SENSITIVE in json.dumps(result)


def test_operational_export_requires_outside_root_and_explicit_flag(monkeypatch, project, tmp_path):
    api = FixtureAPI()
    for extra in [["--output", str(project / "version.json"), "--export-data"], ["--output", str(tmp_path / "version.json")]]:
        with pytest.raises(ValueError, match="Operational output"):
            collect(monkeypatch, project, api, "version", "--workflow-id", "w1", "--version-id", "v0", "--include-data", *extra)
    assert not api.calls


def test_guards_and_dry_run_make_no_network_calls(monkeypatch, project):
    monkeypatch.setattr(lc, "build_client", lambda _: pytest.fail("must not construct network client"))
    monkeypatch.setenv("N8N_AGENT_LOCAL_ONLY", "1")
    args = lc.build_parser().parse_args(["run", "--root", str(project), "--workflow-id", "w1", "--destination-node", "Manual", "--dry-run"])
    assert lc.collect_payload(args)["network"] is False
    args.dry_run = False
    assert lc.collect_payload(args)["reason"] == "write_required"
    monkeypatch.undo()
    monkeypatch.setenv("N8N_AGENT_LOCAL_ONLY", "1")
    monkeypatch.setattr(N8nClient, "from_env", lambda **kwargs: pytest.fail("guard before credentials/network"))
    args.write = True
    with pytest.raises(SystemExit, match="local-only"):
        lc.collect_payload(args)


@pytest.mark.parametrize("action,include_data", [
    *((action, False) for action in lc.ACTIONS),
    *((action, True) for action in ("run", "watch", "version")),
])
def test_cli_dry_run_output_never_writes_or_builds_client(project, tmp_path, action, include_data):
    # Exercise the public CLI dispatch in a fresh interpreter, with no real connection.
    command = ["cloud", "lifecycle", action, "--root", str(project), "--workflow-id", "w1",
               "--execution-id", "e1", "--version-id", "v0", "--expected-version-id", "v2",
               "--destination-node", "Manual", "--dry-run", "--format", "json"]
    destination = (tmp_path if include_data else project) / "not-created" / "nested" / "plan.json"
    command.extend(["--output", str(destination)])
    if include_data:
        command.extend(["--include-data", "--export-data"])
        if action == "run":
            command.append("--wait")
    bootstrap = """
import socket
import sys
from n8n_cloud import lifecycle, _shared
from n8n_agent.cli import main
def forbidden(*args, **kwargs):
    raise AssertionError('dry-run attempted client construction or network')
lifecycle.build_client = forbidden
_shared.build_client = forbidden
socket.socket.connect = forbidden
socket.socket.connect_ex = forbidden
socket.create_connection = forbidden
socket.getaddrinfo = forbidden
sys.argv = ['n8n-agent', *sys.argv[1:]]
main()
"""
    env = {key: value for key, value in os.environ.items() if not key.startswith("N8N_")}
    env.update(N8N_AGENT_LOCAL_ONLY="1", N8N_HOST="https://fixture.invalid", N8N_API_KEY="fixture-key-not-real",
               PYTHONDONTWRITEBYTECODE="1", XDG_CONFIG_HOME=str(tmp_path / "config"), XDG_CACHE_HOME=str(tmp_path / "cache"))
    def snapshot():
        return {str(path.relative_to(tmp_path)): path.read_bytes() if path.is_file() else None
                for path in tmp_path.rglob("*")}
    before = snapshot()
    result = subprocess.run([sys.executable, "-B", "-c", bootstrap, *command], cwd=project,
                            env=env, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert snapshot() == before
    assert not destination.exists() and not destination.parent.parent.exists()
    plan = json.loads(result.stdout)
    assert plan["state"] == "local_plan" and plan["network"] is False and plan["action"] == action


def test_mcp_dry_run_parity_preserves_local_only_session(monkeypatch, project, tmp_path):
    import mcp_server
    guard = tmp_path / "network-guard"
    guard.mkdir()
    # The real MCP subprocess inherits this guard before importing its CLI module.
    (guard / "sitecustomize.py").write_text("""
import socket
from n8n_cloud import lifecycle, _shared
def forbidden(*args, **kwargs):
    raise AssertionError('MCP dry-run attempted client construction or network')
lifecycle.build_client = forbidden
_shared.build_client = forbidden
socket.socket.connect = forbidden
socket.socket.connect_ex = forbidden
socket.create_connection = forbidden
socket.getaddrinfo = forbidden
""")
    for key in list(os.environ):
        if key.startswith("N8N_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PYTHONPATH", str(guard))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("N8N_AGENT_ROOT", str(project))
    monkeypatch.setenv("N8N_HOST", "https://fixture.invalid")
    monkeypatch.setenv("N8N_API_KEY", "fixture-key-not-real")
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", project)
    monkeypatch.setattr(mcp_server, "PYTHON", sys.executable)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", False)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY_REASON", "")
    def call(name, **arguments):
        return mcp_server._handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments}})["result"]
    def snapshot():
        return {str(path.relative_to(tmp_path)): path.read_bytes() if path.is_file() else None
                for path in tmp_path.rglob("*")}
    before = snapshot()
    assert not call("project_mode_set", mode="local-only", scope="session")["isError"]
    for action, include_data in [(action, False) for action in lc.ACTIONS] + [(action, True) for action in ("run", "watch", "version")]:
        result = call("n8n_cloud_lifecycle", action=action, workflow_id="w1", execution_id="e1", version_id="v0",
                      expected_version_id="v2", destination_node="Manual", dry_run=True, format="json",
                      include_data=include_data, wait=action == "run" and include_data)
        assert not result["isError"], result
        plan = json.loads(result["content"][0]["text"])
        assert plan["state"] == "local_plan" and plan["network"] is False and plan["action"] == action
    # A validation error is returned as an MCP error without killing the session.
    assert call("n8n_cloud_lifecycle", action="watch", dry_run=True)["isError"]
    assert not call("project_config_read")["isError"]
    assert "session_local_only: true" in call("project_mode_read")["content"][0]["text"]
    assert "N8N_AGENT_LOCAL_ONLY" not in os.environ
    assert snapshot() == before


@pytest.fixture
def http_fixture():
    api = FixtureAPI()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def route(self):
            parsed = urlsplit(self.path)
            kwargs = {"params": {key: values[0] for key, values in parse_qs(parsed.query).items()}}
            size = int(self.headers.get("Content-Length", 0))
            if size:
                kwargs["json"] = json.loads(self.rfile.read(size))
            try:
                response = api.request(self.command, parsed.path.removeprefix("/api/v1"), **kwargs)
                status = 200
            except (Forbidden, NotFound, ServerError) as exc:
                response, status = {"message": SENSITIVE}, exc.status_code or 500
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())
        do_GET = do_POST = do_PUT = route
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield api, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_http_run_500_is_never_retried(monkeypatch, project, http_fixture):
    api, host = http_fixture
    api.run_failure = ServerError(SENSITIVE, status_code=500)
    result = collect(monkeypatch, project, N8nClient(host, "fixture-key"), "run", "--workflow-id", "w1", "--destination-node", "Manual", "--write")
    assert result["state"] == "unknown" and result["retry_safe"] is False and SENSITIVE not in json.dumps(result)
    assert len([call for call in api.calls if call[0] == "POST"]) == 1


def test_real_http_cli_and_mcp_use_same_implementation(monkeypatch, project, tmp_path, http_fixture):
    api, host = http_fixture
    monkeypatch.setenv("N8N_HOST", host)
    monkeypatch.setenv("N8N_API_KEY", "fixture-key")
    monkeypatch.setenv("N8N_AGENT_ROOT", str(project))
    def cli(*argv, command="lifecycle"):
        result = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "cloud", command, *argv, "--root", str(project), "--format", "json"], cwd=tmp_path, env=os.environ.copy(), text=True, capture_output=True, timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout) if result.stdout else None
    run = cli("run", "--workflow-id", "w1", "--destination-node", "Manual", "--write", "--wait", "--poll-interval", "0")
    assert run["observation"]["state"] == "terminal" and SENSITIVE not in json.dumps(run)
    history = cli("history", "--workflow-id", "w1")
    assert history["publication"]["draft_version_id"] == "v2" and history["publication"]["published_version_id"] == "v1"
    import mcp_server
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", project)
    watched = json.loads(mcp_server.TOOLS["n8n_cloud_lifecycle"].handler({"action": "watch", "execution_id": "e1", "format": "json", "poll_interval": 0}))
    assert watched["state"] == run["observation"]["state"] and watched["executionId"] == "e1"
    restored = json.loads(mcp_server.TOOLS["n8n_cloud_lifecycle"].handler({"action": "rollback", "workflow_id": "w1", "version_id": "v0", "expected_version_id": "v2", "write": True, "format": "json"}))
    assert restored["draft_state"] == "saved" and restored["publication"]["published_version_id"] == "v1"
    detail = json.loads(mcp_server.TOOLS["n8n_cloud_executions"].handler({"detail": "e1", "format": "json"}))
    assert detail["operational_data_omitted"] and SENSITIVE not in json.dumps(detail)
    destination = tmp_path / "external-operational-export.json"
    cli("--detail", "e1", "--include-data", "--export-data", "--output", str(destination), command="executions")
    assert SENSITIVE in destination.read_text() and destination.stat().st_mode & 0o777 == 0o600
    assert not list(project.glob("*execution*.json"))


def test_mcp_contract_excludes_inline_operational_data_and_all_actions_parse(monkeypatch):
    import mcp_server
    calls = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda script, args, cmd: calls.append((script, args, cmd)) or "ok")
    for action in lc.ACTIONS:
        arguments = {"action": action, "workflow_id": "w1", "profile": "fixture", "write": True, "dry_run": True, "allow_cloud": True}
        assert mcp_server.TOOLS["n8n_cloud_lifecycle"].handler(arguments) == "ok"
        parsed = lc.build_parser().parse_args(calls[-1][2])
        assert parsed.action == action and parsed.profile == "fixture" and parsed.dry_run and parsed.write and parsed.allow_cloud
    schema = mcp_server.TOOLS["n8n_cloud_lifecycle"].input_schema
    assert "run_data" not in schema["properties"] and schema["additionalProperties"] is False
    assert "enum" not in mcp_server.TOOLS["n8n_cloud_executions"].input_schema["properties"]["status"]


def test_reference_diagnostics_and_schema_candidates_do_not_export_values(monkeypatch, project):
    api = FixtureAPI()
    api.workflow["nodes"][0]["credentials"] = {"httpHeaderAuth": {"id": "c1", "name": "Fixture reference", "data": {"value": SENSITIVE}}}
    api.workflow["nodes"].extend([
        {"type": "n8n-nodes-base.executeWorkflow", "parameters": {"workflowId": {"mode": "id", "value": "missing-workflow"}}},
        {"type": "n8n-nodes-base.dataTable", "parameters": {"dataTableId": {"value": "t1"}}},
        {"type": "n8n-nodes-base.executeWorkflow", "parameters": {"workflowId": "={{ $json.private }}"}},
    ])
    api.dependencies.append({"type": "dataTable", "id": "t1", "name": "Fixture table", "rows": [SENSITIVE]})
    api.inaccessible = 1
    result = collect(monkeypatch, project, api, "dependencies", "--workflow-id", "w1", "--max-results", "0")
    diagnostic = result["reference_diagnostics"]
    assert diagnostic["explicit_references_checked"] == 3 and diagnostic["dynamic_references_not_evaluated"] == 1
    assert diagnostic["pending"] == [{"type": "subWorkflow", "id": "missing-workflow", "state": "unresolved", "reason": "not_in_accessible_dependencies"}]
    assert diagnostic["schema_export_candidates"] == [{"id": "t1", "action": "cloud data-tables schema-export", "schema_only": True}]
    assert diagnostic["dependency_catalog_complete"] is False and SENSITIVE not in json.dumps(result)
    assert result["response"]["presented"] == 0  # Diagnostics use the full collected list, not presentation truncation.


def test_invalid_dependency_reference_does_not_claim_complete():
    class Malformed:
        def get(self, *args, **kwargs):
            return {"data": [{"id": "x", "data": SENSITIVE}], "nextCursor": None, "inaccessibleCount": 0}
    result = collect_dependencies(Malformed(), "/workflows/w1/dependencies")
    assert result["complete"] is False and result["accessible_complete"] is False
    assert result["pagination"]["reason"] == "invalid_dependency_reference" and SENSITIVE not in json.dumps(result)


def test_missing_historical_settings_preserves_nonempty_current_settings(monkeypatch, project):
    api = FixtureAPI()
    api.workflow["settings"] = {"timezone": "America/Sao_Paulo", "executionOrder": "v1"}
    # Fixture's PUT assertion intentionally checks the original empty-settings scenario.
    def put(endpoint, **kwargs):
        assert kwargs["json"]["settings"] == {"timezone": "America/Sao_Paulo", "executionOrder": "v1"}
        api.calls.append(("PUT", endpoint, copy.deepcopy(kwargs)))
        api.workflow.update(kwargs["json"], versionId="v3")
    api.put = put
    result = collect(monkeypatch, project, api, "rollback", "--workflow-id", "w1", "--version-id", "v0", "--expected-version-id", "v2", "--write")
    assert result["ok"] and "settings" in result["preserved_current_fields"]


@pytest.mark.parametrize("state", ["error", "waiting"])
def test_http_execution_error_and_timeout_keep_execution_id(monkeypatch, project, http_fixture, state):
    api, host = http_fixture
    api.states = [state]
    result = collect(monkeypatch, project, N8nClient(host, "fixture-key"), "run", "--workflow-id", "w1", "--destination-node", "Manual", "--write", "--wait", "--wait-timeout", "0.03", "--poll-interval", "0.01")
    assert result["executionId"] == "e1" and result["observation"]["executionId"] == "e1"
    assert result["observation"]["state"] == ("terminal" if state == "error" else "timeout")
    assert result["ok"] is False and result["observation"]["remote_cancel_requested"] is False
    assert len([call for call in api.calls if call[0] == "POST"]) == 1 and SENSITIVE not in json.dumps(result)


def test_http_cancellation_only_interrupts_observation(http_fixture):
    api, host = http_fixture
    api.states = ["running"]
    cancelled = threading.Event()
    threading.Timer(0.03, cancelled.set).start()
    result = lc.watch_execution(N8nClient(host, "fixture-key"), "e1", cancel_event=cancelled, poll_interval=0.1)
    assert result["state"] == "local_cancelled" and result["remote_cancel_requested"] is False
    assert api.calls and all(call[0] == "GET" for call in api.calls)


def test_optional_execution_data_can_be_absent():
    assert executions._summarize_run_data({"data": None}) == {}
    assert executions._summarize_run_data({"data": {"resultData": None}}) == {}
    assert executions._summarize_run_data({"data": {"resultData": {"runData": {"Node": [None, {"data": None}]}}}}) == {"Node": [{"executionTime": None, "items": 0}, {"executionTime": None, "items": 0}]}


@pytest.mark.parametrize("returned_id", [None, "another-execution"])
def test_watch_requires_correlated_execution_id(returned_id):
    class WrongExecution:
        def get(self, *args, **kwargs):
            return {"id": returned_id, "status": "success", "data": SENSITIVE}
    result = lc.watch_execution(WrongExecution(), "e1", include_data=True)
    assert result["ok"] is False and result["state"] == "invalid_response"
    assert result["reason"] == "execution_id_mismatch" and result["executionId"] == "e1"
    assert "execution" not in result and "detail" not in result


@pytest.mark.parametrize("returned_id", [None, 123, "   "])
def test_run_requires_a_nonempty_execution_id(returned_id):
    api = FixtureAPI()
    api.post = lambda *args, **kwargs: {"executionId": returned_id}
    result = lc.run_workflow(api, "w1", destination_node="Manual")
    assert result["ok"] is False and result["state"] == "unknown"
    assert result["reason"] == "missing_execution_id" and result["retry_safe"] is False
