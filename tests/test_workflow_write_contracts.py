from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from common import api
from common.api import Conflict, Forbidden, N8nClient, NotFound, ServerError
from common.capabilities import _identity
from common.sync_state import load_state, upsert_workflow_state, sync_content_hash
from common.workflow_model import canonical_workflow, create_workflow_dto, publication_status, update_workflow_dto, workflow_hash
from n8n_cloud import create, diff, pull, push
from n8n_cloud.workflow_write import discover_write_contract, publication, reconcile_save
from n8n_local._shared import structural_diff_data


@pytest.fixture
def remote():
    return {"id": "w1", "name": "Demo", "description": None, "nodes": [{"id": "n1", "name": "Trigger", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1,
            "parameters": {"futureParameter": {"preserved": True}}, "position": [0, 0], "createdAt": "readonly"}],
            "connections": {}, "settings": {}, "nodeGroups": [{"id": "g1", "name": "Group", "nodeIds": ["n1"]}],
            "pinData": {"Trigger": [{"json": {"operational": "private"}}]}, "staticData": {"lastExecution": "private"},
            "versionId": "v1", "activeVersionId": "v1", "activeVersion": {"nodes": ["readonly"]}, "active": True,
            "isArchived": False, "triggerCount": 1, "createdAt": "yesterday", "updatedAt": "today", "versionCounter": 4,
            "parentFolder": {"id": "folder", "name": "Folder"}, "tags": [{"id": "t1", "name": "tag"}], "shared": [], "meta": {"private": True}}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "n8n-agent.json").write_text(json.dumps({"id": "consumer", "name": "Consumer", "workflowsDir": "n8n-workflows", "profiles": {"test": {}}, "defaultProfile": "test"}))
    return root


def arguments(module, root, *extra):
    return module.build_parser().parse_args(["--root", str(root), "--profile", "test", *extra])


class WorkflowServer:
    host = "https://test.invalid"
    api_key = "synthetic-test-key"

    def __init__(self, workflow):
        self.workflow = copy.deepcopy(workflow)
        self.calls = []
        self.fail_update = None
        self.fail_publish = None
        self.deny_reconcile = False
        self.discover = True
        self.safe_draft = True

    def get(self, endpoint, **kwargs):
        self.calls.append(("GET", endpoint, copy.deepcopy(kwargs)))
        if endpoint == "/discover":
            if not self.discover:
                raise NotFound("no discovery")
            return {"data": {"scopes": [], "specUrl": "/api/v1/openapi.json", "resources": {"workflow": {"endpoints": [
                {"method": "PUT", "path": "/workflows/{id}", "requestSchema": {"properties": {"settings": {"type": "object"}}}},
                {"method": "POST", "path": "/workflows/{id}/publish", "requestSchema": {"properties": {"versionId": {"type": "string"}}}},
                {"method": "POST", "path": "/workflows/{id}/unpublish"}]}}}}
        if endpoint == "/openapi.json":
            return {"paths": {"/api/v1/workflows/{id}": {"put": {"parameters": [{"$ref": "#/components/parameters/draft"}] if self.safe_draft else []}}},
                    "components": {"parameters": {"draft": {"name": "publishIfActive", "in": "query", "schema": {"type": "boolean"}}}}}
        if endpoint == "/workflows/w1":
            if self.deny_reconcile and any(call[0] == "PUT" for call in self.calls):
                raise Forbidden("HTTP 403", status_code=403)
            return copy.deepcopy(self.workflow)
        raise AssertionError(endpoint)

    def put(self, endpoint, **kwargs):
        self.calls.append(("PUT", endpoint, copy.deepcopy(kwargs)))
        assert endpoint == "/workflows/w1"
        data = kwargs["json"]
        assert "activeVersionId" not in data and "id" not in data
        assert data["settings"] == {}
        next_version = "v" + str(int(self.workflow["versionId"].removeprefix("v")) + 1)
        self.workflow.update(copy.deepcopy(data), versionId=next_version)
        if kwargs.get("params", {}).get("publishIfActive") != "false" and self.workflow.get("activeVersionId"):
            self.workflow["activeVersionId"] = next_version  # reproduce unsafe server default
        if self.fail_update:
            raise self.fail_update
        return copy.deepcopy(self.workflow)

    def post(self, endpoint, **kwargs):
        self.calls.append(("POST", endpoint, copy.deepcopy(kwargs)))
        if self.fail_publish:
            raise self.fail_publish
        if endpoint.endswith(("/publish", "/activate")):
            self.workflow["activeVersionId"] = kwargs.get("json", {}).get("versionId") or self.workflow["versionId"]
            self.workflow["active"] = True
        elif endpoint.endswith(("/unpublish", "/deactivate")):
            self.workflow["activeVersionId"] = None
            self.workflow["active"] = False
        else:
            assert endpoint == "/workflows"
            self.workflow.update(copy.deepcopy(kwargs["json"]), id="w1")
        return copy.deepcopy(self.workflow)


def bind(monkeypatch, server):
    for module in (create, pull, push, diff):
        monkeypatch.setattr(module, "build_client", lambda args: server)


def test_read_canonical_and_write_dtos_are_distinct(remote):
    source = copy.deepcopy(remote)
    canonical = canonical_workflow(remote)
    assert canonical["settings"] == {}
    assert "description" not in canonical
    assert canonical["pinData"] == remote["pinData"]
    assert canonical["nodeGroups"] == remote["nodeGroups"]
    assert canonical["nodes"][0]["parameters"] == remote["nodes"][0]["parameters"]
    for dto in (create_workflow_dto(remote), update_workflow_dto(remote)):
        assert set(dto) == {"name", "nodes", "connections", "settings", "nodeGroups", "pinData", "staticData"}
        assert "createdAt" not in dto["nodes"][0]
    assert remote == source
    remote.update(projectId="team", parentFolderId=None)
    assert create_workflow_dto(remote)["projectId"] == "team"
    assert "projectId" not in update_workflow_dto(remote)
    assert update_workflow_dto(remote)["parentFolderId"] is None


def test_metadata_hash_and_true_content_changes(remote):
    changed = copy.deepcopy(remote)
    changed.update(versionId="v300", activeVersionId="v100", active=False, isArchived=True, triggerCount=23, parentFolder={"id": "other"}, publicationStatus={"status": "failed"})
    changed["nodes"][0]["createdAt"] = "tomorrow"
    assert workflow_hash(changed) == workflow_hash(remote)
    changed["nodes"][0]["parameters"]["futureParameter"]["preserved"] = False
    assert workflow_hash(changed) != workflow_hash(remote)
    assert workflow_hash({"name": "Old", "nodes": [], "connections": {}}) == workflow_hash({"name": "Old", "nodes": [], "connections": {}, "settings": {}})


def test_unsupported_extension_fails_loudly_and_schema_extension_is_preserved(remote):
    remote["futureEditable"] = {"safe": True}
    with pytest.raises(ValueError, match="futureEditable"):
        update_workflow_dto(remote)
    assert update_workflow_dto(remote, {"properties": {"futureEditable": {"type": "object"}}})["futureEditable"] == {"safe": True}


def test_full_pull_edit_diff_push_publish_sequence(project, remote, monkeypatch):
    server = WorkflowServer(remote)
    bind(monkeypatch, server)
    result = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))
    path = result["path"]
    local = json.loads(path.read_text())
    assert "pinData" not in local and "staticData" not in local and "id" not in local
    assert set(result["excluded_operational_fields"]) == {"pinData", "staticData"}
    local["name"] = "Draft v2"
    path.write_text(json.dumps(local))
    difference = diff.collect_payload(arguments(diff, project, "w1", "--against", str(path)))
    assert difference["diff"]["workflow_fields_changed"][0]["path"] == "name"
    assert difference["publication"]["published_version_id"] == "v1"
    result = push.collect_payload(arguments(push, project, str(path)))
    assert result["pushed"] is True and result["draft_state"] == "saved"
    assert server.workflow["versionId"] == "v2"
    assert server.workflow["activeVersionId"] == "v1"
    assert result["publication"]["has_unpublished_changes"] is True
    assert server.workflow["pinData"] == remote["pinData"]
    assert server.workflow["staticData"] == remote["staticData"]
    assert "pinData" not in json.loads(path.read_text())  # write reconciliation must not pollute export
    published = publication(server, "w1", publish=True, version_id="v2", root=project, profile="test")
    assert published["publication_confirmed"] is True
    assert server.workflow["activeVersionId"] == "v2"
    local["name"] = "Draft v3"
    path.write_text(json.dumps(local))
    draft_v3 = push.collect_payload(arguments(push, project, str(path)))
    assert draft_v3["pushed"] and server.workflow["versionId"] == "v3"
    assert server.workflow["activeVersionId"] == "v2"
    result = publication(server, "w1", publish=False, root=project, profile="test")
    assert result["publication_confirmed"] is True and server.workflow["activeVersionId"] is None


@pytest.mark.parametrize("failure", [Forbidden("HTTP 403", status_code=403), Conflict("HTTP 409", status_code=409), ServerError("HTTP 500", status_code=500), TimeoutError("synthetic timeout")])
def test_save_error_reconciles_and_reports_partial(project, remote, monkeypatch, failure):
    server = WorkflowServer(remote)
    bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))["path"]
    data = json.loads(path.read_text()); data["name"] = "Saved despite error"; path.write_text(json.dumps(data))
    server.fail_update = failure
    result = push.collect_payload(arguments(push, project, str(path)))
    assert result["pushed"] is True and result["partial"] is True
    assert result["draft_state"] == "saved" and result["error"]
    assert len([call for call in server.calls if call[0] == "PUT"]) == 1
    record = load_state(project, "test")["workflows"]["w1"]
    assert record["ignored_operational_fields"] == ["pinData", "staticData"]
    assert record["remote_hash"] == sync_content_hash(server.workflow, record["ignored_operational_fields"])


def test_reconciliation_denied_does_not_advance_sync_state(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))["path"]
    before = copy.deepcopy(load_state(project, "test"))
    server.deny_reconcile = True
    result = push.collect_payload(arguments(push, project, str(path)))
    assert result["draft_state"] == "unknown" and not result["pushed"]
    assert load_state(project, "test") == before


def test_known_concurrent_change_blocks_write_and_force_is_explicit(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))["path"]
    server.workflow["name"] = "Changed by someone else"
    result = push.collect_payload(arguments(push, project, str(path)))
    assert result["blocked"] is True and result["reason"] == "remote_diverged"
    assert not [call for call in server.calls if call[0] == "PUT"]
    result = push.collect_payload(arguments(push, project, str(path), "--force"))
    assert result["pushed"] is True


def test_connection_identity_change_blocks_without_force(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))["path"]
    server.api_key = "another-synthetic-key"
    result = push.collect_payload(arguments(push, project, str(path)))
    assert result["reason"] == "missing_sync_base_for_connection"


def test_legacy_published_draft_is_blocked_and_unpublished_is_safe(project, remote, monkeypatch):
    server = WorkflowServer(remote); server.discover = False; bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))["path"]
    assert push.collect_payload(arguments(push, project, str(path)))["reason"] == "safe_draft_save_not_proven"
    assert not [call for call in server.calls if call[0] == "PUT"]
    assert publication(server, "w1", publish=False, root=project, profile="test")["route"] == "deactivate"
    assert push.collect_payload(arguments(push, project, str(path)))["pushed"] is True


def test_publish_failure_after_save_is_partial_and_old_flag_is_explicit(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))["path"]
    server.fail_publish = Forbidden("HTTP 403", status_code=403)
    result = push.collect_payload(arguments(push, project, str(path), "--activate-after"))
    assert result["pushed"] and result["partial"] and not result["activated"]
    assert server.workflow["activeVersionId"] == "v1"
    assert result["publish_result"]["state"] == "verified"
    assert "deprecated" in result["deprecation"]


def test_operational_opt_in_and_explicit_local_edit_are_preserved(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json", "--include-operational-data"))["path"]
    data = json.loads(path.read_text())
    assert data["pinData"] == remote["pinData"]
    data["staticData"] = None
    path.write_text(json.dumps(data))
    assert push.collect_payload(arguments(push, project, str(path)))["pushed"]
    assert server.workflow["staticData"] is None


def test_dry_run_preserves_disk_and_sync_state(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    result = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json", "--dry-run"))
    assert not result["written"] and not result["path"].exists()
    assert not (project / ".n8n-agent" / "state").exists()


def test_readiness_uses_publication_service_and_omits_error_text(remote):
    assert publication_status(remote)["readiness"] == "unknown"
    remote["publicationStatus"] = {"status": "partial", "liveVersionId": "v1", "pendingVersionId": "v2", "errorMessage": "private",
                                   "triggers": [{"nodeId": "private-node", "status": "failed", "errorMessage": "private"}]}
    result = publication_status(remote)
    assert result["readiness"] == "partial" and result["reported_publication_status"]["triggers_failed"] == 1
    assert "private" not in json.dumps(result)


def test_folder_move_reconciliation_uses_authoritative_get(remote):
    server = WorkflowServer(remote)
    intended = update_workflow_dto(remote); intended["parentFolderId"] = "folder"
    assert reconcile_save(server, "w1", intended)[1] == "saved"
    intended["parentFolderId"] = None
    assert reconcile_save(server, "w1", intended)[1] == "different"


def test_openapi_local_refs_prove_draft_parameter_but_external_ref_does_not(project, remote, monkeypatch):
    server = WorkflowServer(remote)
    assert discover_write_contract(server, root=project, profile="test")["draft_parameter"]
    server.safe_draft = False
    assert not discover_write_contract(server, root=project, profile="test")["draft_parameter"]


def test_transport_never_retries_post_even_if_server_persisted(monkeypatch):
    calls = []
    def request(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(status_code=500, text="SECRET_RESPONSE", headers={})
    monkeypatch.setattr(api.requests, "request", request)
    with pytest.raises(ServerError) as failure:
        N8nClient("https://test.invalid", "SYNTHETIC_KEY").post("/workflows", json={"name": "created"})
    assert len(calls) == 1
    assert failure.value.ambiguous and failure.value.status_code == 500
    assert "SECRET_RESPONSE" not in str(failure.value)


def test_transport_get_honors_bounded_retry_after_and_verbose_is_stderr(monkeypatch, capsys):
    statuses = iter([429, 503, 200]); sleeps = []
    monkeypatch.setattr(api.requests, "request", lambda *a, **kw: SimpleNamespace(status_code=next(statuses), text='{"ok":true}', headers={"Retry-After": "1000"}))
    monkeypatch.setattr(api.time, "sleep", sleeps.append)
    assert N8nClient("https://test.invalid", "SYNTHETIC_KEY", verbose=True).get("/workflows", params={"sensitive": "secret"}) == {"ok": True}
    captured = capsys.readouterr()
    assert captured.out == "" and "secret" not in captured.err and "SYNTHETIC_KEY" not in captured.err
    assert sleeps == [30, 30]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_transport_write_timeout_is_normalized_and_not_retried(monkeypatch, method):
    calls = []
    def request(*args, **kwargs):
        calls.append(args)
        raise api.requests.exceptions.Timeout("https://secret.invalid/token?key=SECRET")
    monkeypatch.setattr(api.requests, "request", request)
    with pytest.raises(ServerError) as failure:
        N8nClient("https://test.invalid", "SYNTHETIC_KEY").request(method, "/workflows")
    assert len(calls) == 1 and failure.value.ambiguous
    assert "SECRET" not in str(failure.value)


def test_transport_rejects_foreign_urls_and_disables_redirects(monkeypatch):
    client = N8nClient("https://test.invalid", "SYNTHETIC_KEY")
    for url in ("https://foreign.invalid/api/v1/workflows", "https://test.invalid/rest/workflows", "//foreign.invalid/api/v1/workflows"):
        with pytest.raises(ValueError): client.get(url)
    calls = []
    monkeypatch.setattr(api.requests, "request", lambda *a, **kw: calls.append(kw) or SimpleNamespace(status_code=200, text="{}", headers={}))
    client.get("/workflows")
    assert calls[0]["allow_redirects"] is False


def test_explicit_incomplete_profile_never_falls_back(monkeypatch, project):
    import common.project_config as config
    monkeypatch.setattr(config, "resolve_project_credentials", lambda *a, **kw: {"host": "https://test.invalid", "api_key": None})
    monkeypatch.setattr(api, "get_n8n_credentials", lambda *a: pytest.fail("cross-profile fallback"))
    with pytest.raises(RuntimeError, match="test"):
        N8nClient.from_env(root=project, profile="test")


def test_unknown_create_failure_does_not_write_local_id_or_retry(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    server.fail_publish = ServerError("HTTP 500", status_code=500)
    path = project / "n8n-workflows" / "new.json"; path.parent.mkdir()
    data = canonical_workflow(remote); path.write_text(json.dumps(data))
    result = create.collect_payload(arguments(create, project, str(path)))
    assert result["state"] == "unknown" and "id" not in json.loads(path.read_text())
    assert len([call for call in server.calls if call[0] == "POST"]) == 1


def test_blocked_push_main_has_failure_exit(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["push", "demo.json", "--format", "json"])
    monkeypatch.setattr(push, "collect_payload", lambda args: {"pushed": False, "blocked": True, "file": "demo.json", "reason": "remote_diverged"})
    with pytest.raises(SystemExit) as failure: push.main()
    assert failure.value.code == 1
    assert json.loads(capsys.readouterr().out)["blocked"]


class UrlResponse:
    status = 200
    headers = {}
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return b'{"ok":true}'


def test_urllib_get_retries_bounded_but_post_500_never_repeats(monkeypatch):
    from urllib.error import HTTPError
    from io import BytesIO
    monkeypatch.setattr(api, "requests", None)
    calls, sleeps = [], []
    def open_request(request, timeout):
        calls.append(request.method)
        if len(calls) == 1:
            raise HTTPError(request.full_url, 429, "secret", {"Retry-After": "0"}, BytesIO(b"SECRET_BODY"))
        return UrlResponse()
    monkeypatch.setattr(api, "build_opener", lambda *args: SimpleNamespace(open=open_request))
    monkeypatch.setattr(api.time, "sleep", sleeps.append)
    assert N8nClient("https://test.invalid", "SYNTHETIC_KEY").get("/workflows") == {"ok": True}
    assert calls == ["GET", "GET"] and sleeps == [0]
    calls.clear()
    def persisted_but_failed(request, timeout):
        calls.append(request.method)
        raise HTTPError(request.full_url, 500, "secret", {}, BytesIO(b"SECRET_BODY"))
    monkeypatch.setattr(api, "build_opener", lambda *args: SimpleNamespace(open=persisted_but_failed))
    with pytest.raises(ServerError) as failure:
        N8nClient("https://test.invalid", "SYNTHETIC_KEY").post("/workflows", json={})
    assert calls == ["POST"] and failure.value.status_code == 500 and failure.value.ambiguous
    assert "SECRET_BODY" not in str(failure.value)


def test_urllib_write_timeout_does_not_retry(monkeypatch):
    calls = []
    monkeypatch.setattr(api, "requests", None)
    def timed_out(request, timeout):
        calls.append(request.method)
        raise TimeoutError("SECRET_URL")
    monkeypatch.setattr(api, "build_opener", lambda *args: SimpleNamespace(open=timed_out))
    with pytest.raises(ServerError) as failure:
        N8nClient("https://test.invalid", "SYNTHETIC_KEY").put("/workflows/w1", json={})
    assert calls == ["PUT"] and "SECRET_URL" not in str(failure.value)


def test_profile_state_filenames_do_not_collide(project):
    from common.sync_state import save_state, state_path
    save_state(project, {"profile": "a_b", "workflows": {"w1": {"id": "w1"}}}, "a_b")
    assert state_path(project, "a_b") != state_path(project, "a-b")
    assert not load_state(project, "a-b")["workflows"]
    # A legacy filename is imported only for the exact profile recorded in it.
    state_path(project, "a_b").unlink()
    (project / ".n8n-agent" / "state" / "a-b.json").write_text(json.dumps({"profile": "a_b", "workflows": {"w1": {}}}))
    assert load_state(project, "a_b")["workflows"] == {"w1": {}}
    assert not load_state(project, "a-b")["workflows"]


def test_metadata_only_changes_leave_structural_diff_empty(remote):
    modified = copy.deepcopy(remote)
    modified.update(versionId="v99", activeVersionId="v33", triggerCount=999)
    modified["nodes"][0]["updatedAt"] = "tomorrow"
    result = structural_diff_data(canonical_workflow(remote), canonical_workflow(modified))
    assert not any(value for key, value in result.items() if key != "compare")


def test_mcp_write_wrappers_use_cli_and_never_expose_api_key(monkeypatch):
    import mcp_server
    calls = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda script, args, cmd: calls.append((script, cmd)) or "ok")
    mcp_server.TOOLS["n8n_cloud_push"].handler({"workflow": "demo.json", "profile": "test", "force": True})
    assert calls[-1] == ("n8n_cloud/push.py", ["--profile", "test", "demo.json", "--force"])
    mcp_server.TOOLS["n8n_cloud_publish"].handler({"workflow_id": "w1", "version_id": "v2"})
    assert calls[-1] == ("n8n_cloud/publish.py", ["w1", "--version-id", "v2"])
    for name in ("n8n_cloud_push", "n8n_cloud_create", "n8n_cloud_publish"):
        assert "api_key" not in mcp_server.TOOLS[name].input_schema["properties"]


@pytest.mark.parametrize("endpoint", ["/workflows/../../rest", "/workflows/%2e%2e/%2e%2e/rest", "/workflows/%252e%252e/rest", "/workflows/./w1", "/workflows/../w1", "/workflows/w1?unexpected=1", "/workflows/w1#secret", "/workflows/%5c..%5crest", "https://test.invalid/api/v1/../rest", "https://test.invalid/api/v1/%2e%2e/rest"])
def test_api_endpoint_injection_is_rejected_before_transport(monkeypatch, endpoint):
    monkeypatch.setattr(api.requests, "request", lambda *a, **kw: pytest.fail("Unsafe URL reached transport with key"))
    with pytest.raises(ValueError):
        N8nClient("https://test.invalid", "SYNTHETIC_KEY").get(endpoint)


def test_publish_capability_failure_after_save_still_reports_partial(project, remote, monkeypatch):
    server = WorkflowServer(remote); bind(monkeypatch, server)
    path = pull.collect_payload(arguments(pull, project, "w1", "--path", "n8n-workflows/demo.json"))["path"]
    monkeypatch.setattr(push, "discover_write_contract", lambda *a, **kw: {"report": {"status": "supported", "resources": {}}, "draft_parameter": True})
    result = push.collect_payload(arguments(push, project, str(path), "--activate-after"))
    assert result["pushed"] and result["partial"]
    assert result["publish_result"]["state"] == "not_attempted"
    assert server.workflow["activeVersionId"] == "v1"


@pytest.mark.parametrize("settings", [[], ["wrong"], False, "wrong", 42])
def test_invalid_settings_fails_clearly_before_write(remote, settings):
    remote["settings"] = settings
    with pytest.raises(ValueError, match="settings must be a JSON object"):
        update_workflow_dto(remote)


def test_local_and_cloud_text_diff_show_content_and_connection_changes():
    from n8n_local.diff import render_text as local_text
    from n8n_cloud.diff import render_text as cloud_text
    difference = structural_diff_data({"name": "one", "nodes": [], "connections": {}}, {"name": "two", "nodes": [], "connections": {}})
    local = local_text({"workflow": "demo.json", "against": "HEAD", "diff": difference})
    cloud = cloud_text({"workflow_id": "w1", "local": "demo.json", "diff": difference})
    assert "workflow_fields_changed: 1" in local and "connections_changed: 0" in local
    assert "workflow_fields_changed: 1" in cloud and "connections_changed: 0" in cloud


@pytest.mark.parametrize('folder_id', [None, 'new-folder'])
def test_reconciliation_verifies_folder_from_get_relation_not_put_shape(remote, folder_id):
    intended = update_workflow_dto(remote)
    intended['parentFolderId'] = folder_id
    observed = copy.deepcopy(remote)
    observed['parentFolder'] = {'id': folder_id} if folder_id else None
    observed['versionId'] = 'v2'
    # The public update response may omit the relation; only the following GET is evidence.
    client = SimpleNamespace(get=lambda endpoint: copy.deepcopy(observed))
    _, state = reconcile_save(client, 'w1', intended)
    assert state == 'saved'
    observed['parentFolder'] = {'id': 'unexpected-folder'}
    assert reconcile_save(client, 'w1', intended)[1] == 'different'
    observed.pop('parentFolder')
    assert reconcile_save(client, 'w1', intended)[1] == 'unknown'
    observed['parentFolderId'] = folder_id
    assert reconcile_save(client, 'w1', intended)[1] == 'saved'
