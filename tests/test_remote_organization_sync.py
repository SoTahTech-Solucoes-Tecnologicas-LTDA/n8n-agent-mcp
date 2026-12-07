from __future__ import annotations

import copy
import importlib
import json
from pathlib import Path

import pytest

from common.api import AuthError, Forbidden, N8nApiError, NotFound, ServerError
from common.capabilities import discover_capabilities
from common.project_config import load_project_config, workflow_relative_path
from common.remote_scope import fetch_selected_workflows, remote_selectors
from common.sync_state import load_state, state_path, sync_content_hash
from n8n_cloud import create, diff, folders, organization_cli, projects, pull, push, remote_sync, status, workflow
from n8n_cloud.organization import OrganizationError, folder_mutation, folder_tree, list_folders, list_projects, project_mutation, workflow_organization
import mcp_server


class PublicServer:
    host = "https://disposable.invalid"
    api_key = "synthetic-no-network"

    def __init__(self):
        self.calls = []
        self.projects = {"p1": {"id": "p1", "name": "Same", "type": "personal"}, "p2": {"id": "p2", "name": "Same", "type": "team"}}
        self.folders = {"f1": {"id": "f1", "name": "Top", "parentFolderId": None},
                        "f2": {"id": "f2", "name": "Nested", "parentFolderId": "f1"},
                        "f3": {"id": "f3", "name": "Elsewhere", "parentFolderId": None}}
        self.workflows = {}
        for wid, name, parent, archived in [("w1", "Demo", "f2", False), ("w2", "Root", None, False), ("w3", "Old", "f1", True)]:
            self.workflows[wid] = {"id": wid, "name": name, "nodes": [{"id": "n1", "name": "Trigger", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1,
                "parameters": {}, "position": [0, 0]}], "connections": {}, "settings": {}, "versionId": "v1", "activeVersionId": "v1", "active": True,
                "isArchived": archived, "parentFolder": {"id": parent} if parent else None, "shared": [{"role": "workflow:owner", "projectId": "p1"}],
                "pinData": {"Trigger": [{"json": {"private-runtime": True}}]}, "staticData": {"counter": 1}}
        self.project_error = None
        self.discovery_error = None
        self.fail_after = None
        self.fail_read_after = None
        self.page_size = 100
        self.safe_draft = True

    def discovery(self):
        paths = [("GET", "/projects"), ("POST", "/projects"), ("PUT", "/projects/{projectId}"),
                 ("GET", "/projects/{projectId}/folders"), ("POST", "/projects/{projectId}/folders"),
                 ("PATCH", "/projects/{projectId}/folders/{folderId}"), ("DELETE", "/projects/{projectId}/folders/{folderId}"),
                 ("PUT", "/workflows/{workflowId}"), ("POST", "/workflows"),
                 ("POST", "/workflows/{workflowId}/archive"), ("POST", "/workflows/{workflowId}/unarchive"), ("PUT", "/workflows/{workflowId}/transfer")]
        return {"data": {"scopes": [], "specUrl": "/api/v1/openapi.json", "resources": {"all": {"endpoints": [
            {"method": method, "path": "/api/v1" + path} for method, path in paths]}}}}

    def get(self, endpoint, **kwargs):
        return self.request("GET", endpoint, **kwargs)

    def post(self, endpoint, **kwargs):
        return self.request("POST", endpoint, **kwargs)

    def put(self, endpoint, **kwargs):
        return self.request("PUT", endpoint, **kwargs)

    def request(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint, copy.deepcopy(kwargs)))
        params, body = kwargs.get("params", {}), copy.deepcopy(kwargs.get("json", {}))
        parts = endpoint.strip("/").split("/")
        if method == "GET":
            if self.fail_read_after and endpoint == self.fail_read_after and any(c[0] != "GET" for c in self.calls):
                raise ServerError("readback unavailable")
            if endpoint == "/discover":
                if self.discovery_error: raise self.discovery_error
                return self.discovery()
            if endpoint == "/openapi.json":
                return {"paths": {"/workflows/{workflowId}": {"put": {"parameters": [{"name": "publishIfActive", "in": "query"}] if self.safe_draft else []}}}}
            if endpoint == "/projects":
                if self.project_error: raise self.project_error
                data = list(self.projects.values())
                start = int(params.get("cursor", 0)); end = start + self.page_size
                return {"data": copy.deepcopy(data[start:end]), "nextCursor": str(end) if end < len(data) else None}
            if len(parts) >= 3 and parts[0] == "projects" and parts[2] == "folders":
                project = "p1" if parts[1] == "personal" else parts[1]
                data = [{**copy.deepcopy(f), "homeProject": self.projects[project]} for f in self.folders.values()] if project == "p1" else []
                if len(parts) == 4:
                    item = next((f for f in data if f["id"] == parts[3]), None)
                    if item is None: raise NotFound("missing")
                    return item
                start = int(params.get("skip", 0)); end = start + min(int(params.get("take", 100)), self.page_size)
                return {"data": data[start:end], "count": len(data)}
            if endpoint == "/workflows":
                assert params.get("projectId") != "personal", "alias is not a workflow query contract"
                data = [copy.deepcopy(w) for w in self.workflows.values() if not params.get("projectId") or
                        any(s["projectId"] == params["projectId"] for s in w["shared"])]
                if params.get("includeParentFolder") != "true":
                    for w in data: w.pop("parentFolder", None)
                start = int(params.get("cursor", 0)); end = start + self.page_size
                return {"data": data[start:end], "nextCursor": str(end) if end < len(data) else None}
            if len(parts) == 2 and parts[0] == "workflows":
                if parts[1] not in self.workflows: raise NotFound("missing")
                return copy.deepcopy(self.workflows[parts[1]])
            raise AssertionError((method, endpoint))
        response = None
        if parts[0] == "projects" and len(parts) <= 2:
            if method == "POST":
                identity = "p" + str(len(self.projects) + 1)
                self.projects[identity] = {"id": identity, "name": body["name"], "type": "team"}
                response = copy.deepcopy(self.projects[identity])
            else:
                self.projects[parts[1]]["name"] = body["name"]
        elif parts[0] == "projects" and parts[2] == "folders":
            identity = parts[3] if len(parts) > 3 else "f" + str(len(self.folders) + 1)
            if method == "POST":
                self.folders[identity] = {"id": identity, **body}
            elif method == "PATCH":
                self.folders[identity].update(body)
            else:
                descendants = {identity}
                while True:
                    more = descendants | {fid for fid, f in self.folders.items() if f.get("parentFolderId") in descendants}
                    if more == descendants: break
                    descendants = more
                target = params.get("transferToFolderId")
                if target:
                    for f in self.folders.values():
                        if f.get("parentFolderId") == identity: f["parentFolderId"] = target if target != "0" else None
                    for w in self.workflows.values():
                        if (w.get("parentFolder") or {}).get("id") == identity: w["parentFolder"] = {"id": target} if target != "0" else None
                    del self.folders[identity]
                else:
                    for w in self.workflows.values():
                        if (w.get("parentFolder") or {}).get("id") in descendants:
                            w.update(parentFolder=None, isArchived=True, active=False, activeVersionId=None)
                    for fid in descendants: del self.folders[fid]
            response = copy.deepcopy(self.folders.get(identity))
        elif endpoint == "/workflows":
            identity = "copy" + str(len(self.workflows))
            self.workflows[identity] = {**body, "id": identity, "versionId": "v1", "activeVersionId": None, "active": False,
                "shared": [{"role": "workflow:owner", "projectId": body.pop("projectId", "p1")}], "isArchived": False,
                "parentFolder": {"id": body.pop("parentFolderId")} if body.get("parentFolderId") else None}
            self.workflows[identity].pop("parentFolderId", None)
            self.workflows[identity].pop("projectId", None)
            response = copy.deepcopy(self.workflows[identity])
        elif len(parts) == 2 and parts[0] == "workflows":
            w = self.workflows[parts[1]]
            assert "id" not in body and "activeVersionId" not in body and "parentFolder" not in body
            if "parentFolderId" in body:
                folder_id = body.pop("parentFolderId")
                w["parentFolder"] = {"id": folder_id} if folder_id else None
            w.update(body)
            w["versionId"] = "v2"
            if params.get("publishIfActive") != "false" and w["activeVersionId"]: w["activeVersionId"] = "v2"
            response = copy.deepcopy(w); response.pop("parentFolder", None)  # real PUT omits relation
        elif len(parts) == 3 and parts[0] == "workflows":
            w = self.workflows[parts[1]]
            if parts[2] == "archive": w.update(isArchived=True, active=False, activeVersionId=None)
            if parts[2] == "unarchive": w["isArchived"] = False
            if parts[2] == "transfer": w.update(shared=[{"role": "workflow:owner", "projectId": body["destinationProjectId"]}], parentFolder=None)
        else:
            raise AssertionError((method, endpoint))
        if self.fail_after == endpoint:
            raise ServerError("secret failure body")
        return response


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "consumer"; root.mkdir()
    config = {"id": "local-not-remote", "workflowsDir": "workflows", "activeProfile": "dev", "profiles": {
        "dev": {"remote": {"projectId": "p1", "recursive": True, "archived": "exclude"}},
        "DEV": {"remote": {"projectId": "p1"}}}, "sync": {"layout": "remote_tree"}, "cloudScope": {"mode": "all"}}
    (root / "n8n-agent.json").write_text(json.dumps(config))
    return root


@pytest.fixture
def server():
    return PublicServer()


def args(module, root, *extra, profile="dev"):
    return module.build_parser().parse_args(["--root", str(root), "--profile", profile, *extra])


def select(**kwargs):
    return {"projectId": "p1", "folderId": None, "recursive": True, "archived": "exclude", **kwargs}


def test_projects_cursor_names_are_not_identity_and_403_fallback(server, project):
    server.page_size = 1
    result = list_projects(server)
    assert result["complete"] and [p["id"] for p in result["data"]] == ["p1", "p2"]
    report = discover_capabilities(server, root=project)
    result = project_mutation(server, report, "rename", project_id="p2", name="Changed", write=True)
    assert result["written"] and server.projects["p1"]["name"] == "Same" and server.projects["p2"]["name"] == "Changed"
    server.project_error = Forbidden("private license text")
    result = list_projects(server)
    assert result["status"] == "forbidden" and result["fallback"]["projectId"] == "personal"
    assert not result["complete"] and not result["data"] and "private license text" not in json.dumps(result)


@pytest.mark.parametrize("error,status_value", [(AuthError("secret"), "unauthenticated"), (NotFound("secret"), "unsupported")])
def test_project_status_is_not_invented(error, status_value, server):
    server.project_error = error
    assert list_projects(server)["status"] == status_value


@pytest.mark.parametrize(
    ("error", "project_id", "status_value", "marker"),
    [
        (AuthError("secret"), "personal", "unauthenticated", ""),
        (Forbidden("secret"), "personal", "forbidden", "folder:list"),
        (NotFound("secret"), "personal", "not_found", "alias 'personal'"),
        (NotFound("secret"), "p1", "not_found", "projectId"),
    ],
)
def test_list_folders_distinguishes_http_errors(error, project_id, status_value, marker, server, monkeypatch):
    def fail(endpoint, **kw):
        raise error
    monkeypatch.setattr(server, "get", fail)
    result = list_folders(server, project_id)
    assert not result["complete"] and not result["data"]
    assert result["status"] == status_value
    assert result["pagination"]["reason"] == status_value
    assert "secret" not in json.dumps(result)
    if marker:
        assert marker in result["diagnostic"]


def test_folders_offset_tree_create_move_rename_and_readback(server, project):
    server.page_size = 1
    result = list_folders(server, "personal")
    assert result["complete"] and result["collected"] == 3 and result["pagination"]["pages"] == 3
    assert folder_tree(result["data"])[1]["children"][0]["id"] == "f2"
    report = discover_capabilities(server, root=project)
    result = folder_mutation(server, report, "create", project_id="personal", name="New", write=True)
    assert result["written"] and result["body"]["parentFolderId"] == "0"
    fid = result["folder_id"]
    assert folder_mutation(server, report, "move", project_id="personal", folder_id=fid, parent_id="f1", write=True)["written"]
    assert folder_mutation(server, report, "rename", project_id="personal", folder_id=fid, name="Renamed", write=True)["written"]
    assert folder_mutation(server, report, "move", project_id="personal", folder_id=fid, parent_id="0", write=True)["written"]
    assert not any("select" in call[2].get("params", {}) for call in server.calls)


@pytest.mark.parametrize("name", ["", "a|b", ".hidden", "../outside", "a:b", "a?b", "x"*129])
def test_invalid_folder_name_never_mutates(name, server, project):
    with pytest.raises(OrganizationError):
        folder_mutation(server, discover_capabilities(server, root=project), "create", project_id="p1", name=name, write=True)
    assert not any(call[0] != "GET" for call in server.calls)


def test_folder_cycle_and_delete_policy_transfer_and_archive(server, project):
    report = discover_capabilities(server, root=project)
    with pytest.raises(OrganizationError, match="descendente"):
        folder_mutation(server, report, "move", project_id="p1", folder_id="f1", parent_id="f2", write=True)
    with pytest.raises(OrganizationError, match="delete-policy"):
        folder_mutation(server, report, "delete", project_id="p1", folder_id="f1", write=True)
    result = folder_mutation(server, report, "delete", project_id="p1", folder_id="f1", delete_policy="transfer", transfer_to="f3", write=True)
    assert result["written"] and result["child_effects"] == "verified" and not result["partial"]
    assert server.folders["f2"]["parentFolderId"] == "f3" and server.workflows["w1"]["parentFolder"]["id"] == "f2"
    assert server.workflows["w3"]["parentFolder"]["id"] == "f3"
    result = folder_mutation(server, report, "delete", project_id="p1", folder_id="f3", delete_policy="archive", write=True)
    assert result["written"] and result["child_effects"] == "verified"
    assert server.workflows["w1"]["isArchived"] and server.workflows["w1"]["parentFolder"] is None


def test_folder_tree_cycle_is_blocked():
    with pytest.raises(OrganizationError, match="Ciclo"):
        folder_tree([{"id": "a", "parentFolderId": "b"}, {"id": "b", "parentFolderId": "a"}])
    with pytest.raises(OrganizationError, match="ancestral"):
        folder_tree([{"id": "a", "parentFolderId": "missing"}])


def test_unadvertised_mutations_block_and_dry_run_never_writes(server, project):
    with pytest.raises(OrganizationError, match="não comprovada"):
        project_mutation(server, {"status": "unsupported", "resources": {}}, "create", name="New", write=True)
    result = folder_mutation(server, discover_capabilities(server, root=project), "create", project_id="p1", name="New", write=False)
    assert result["dry_run"] and not result["written"]
    assert not any(c[0] != "GET" for c in server.calls)


def test_workflow_rename_and_root_move_are_verified_drafts_despite_put_omission(server, project):
    result = workflow_organization(server, action="rename", workflow_id="w1", root=project, name="Renamed", write=True)
    assert result["confirmed"] and result["publication_preserved"] and server.workflows["w1"]["activeVersionId"] == "v1"
    assert (server.workflows["w1"]["parentFolder"] or {})["id"] == "f2"
    put_call = next(c for c in server.calls if c[0] == "PUT")
    assert "parentFolderId" not in put_call[2]["json"] and put_call[2]["params"] == {"publishIfActive": "false"}
    result = workflow_organization(server, action="move", workflow_id="w1", root=project, to_root=True, write=True)
    assert result["confirmed"] and server.workflows["w1"]["parentFolder"] is None
    assert [c for c in server.calls if c[0] == "PUT"][-1][2]["json"]["parentFolderId"] is None
    assert not any(c[1].endswith(("publish", "activate")) for c in server.calls)


def test_workflow_organization_refuses_unsafe_draft_and_reports_partial(server, project):
    server.safe_draft = False
    with pytest.raises(OrganizationError, match="rascunho"):
        workflow_organization(server, action="rename", workflow_id="w1", root=project, name="New", write=True)
    server.safe_draft = True; server.fail_after = "/workflows/w1"
    result = workflow_organization(server, action="rename", workflow_id="w1", root=project, name="Saved", write=True)
    assert result["written"] and result["partial"] and "secret failure body" not in json.dumps(result)
    assert len([c for c in server.calls if c[0] == "PUT"]) == 1


def test_duplicate_archive_unarchive_and_transfer_use_real_readback(server, project):
    result = workflow_organization(server, action="duplicate", workflow_id="w1", root=project, name="Copy", write=True)
    assert result["written"] and result["workflow_id"] != "w1" and not result["published"]
    copy_workflow = server.workflows[result["workflow_id"]]
    assert "pinData" not in copy_workflow and "staticData" not in copy_workflow and copy_workflow["parentFolder"]["id"] == "f2"
    assert workflow_organization(server, action="archive", workflow_id="w1", root=project, write=True)["written"]
    # Selecting archived sources is explicit; the default exclude policy must
    # not silently expand when unarchive is requested.
    config = json.loads((project / "n8n-agent.json").read_text())
    config["profiles"]["dev"]["remote"]["archived"] = "include"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    assert workflow_organization(server, action="unarchive", workflow_id="w1", root=project, write=True)["written"]
    assert workflow_organization(server, action="transfer", workflow_id="w1", root=project, project_id="p2", write=True)["written"]
    assert server.workflows["w1"]["shared"][0]["projectId"] == "p2"


def test_remote_selectors_project_server_filter_folder_recursion_root_archived(server, project):
    selectors = remote_selectors(project, profile="dev")
    assert selectors["projectId"] == "p1" and load_project_config(project)["id"] == "local-not-remote"
    direct = fetch_selected_workflows(server, project, selectors=select(folderId="f1", recursive=False))
    assert not direct["data"]  # direct workflow is archived, explicit exclude
    recursive = fetch_selected_workflows(server, project, selectors=select(folderId="f1", recursive=True))
    assert [w["id"] for w in recursive["data"]] == ["w1"]
    root = fetch_selected_workflows(server, project, selectors=select(folderId="0", recursive=False))
    assert [w["id"] for w in root["data"]] == ["w2"]
    old = fetch_selected_workflows(server, project, selectors=select(folderId="f1", archived="only"))
    assert [w["id"] for w in old["data"]] == ["w3"]
    requests = [c for c in server.calls if c[1] == "/workflows"]
    assert all(c[2]["params"]["projectId"] == "p1" and c[2]["params"]["includeParentFolder"] == "true" for c in requests)
    with pytest.raises(ValueError, match="pertence"):
        fetch_selected_workflows(server, project, selectors=select(folderId="foreign"))


def test_personal_alias_resolves_only_from_selected_tree_or_blocks(server, project):
    result = fetch_selected_workflows(server, project, selectors=select(projectId="personal"), require_folders=True)
    assert result["selectors"]["projectId"] == "p1"
    server.folders.clear()
    with pytest.raises(ValueError, match="ID pessoal"):
        fetch_selected_workflows(server, project, selectors=select(projectId="personal"), require_folders=True)


def test_sync_plan_dry_run_and_pull_rename_move_keep_one_id(server, project):
    planned = remote_sync.build_sync_plan(project, server, profile="dev", selectors=select(), allow_all_scope=True)
    assert planned["complete"] and planned["deletions"] == 0 and planned["written"] == 0
    assert not (project / ".n8n-agent").exists() and not (project / "workflows").exists()
    assert "private-runtime" not in json.dumps(planned) and "counter" not in json.dumps(planned)
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert result["written"] == 2
    records = load_state(project, "dev")["workflows"]
    first = project / records["w1"]["file"]
    assert first.exists() and "pinData" not in json.loads(first.read_text())
    server.workflows["w1"].update(name="RENAMED", parentFolder={"id": "f3"})
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    item = next(a for a in result["actions"] if a["id"] == "w1")
    assert item["action"] == "move" and set(item["changes"]) == {"rename", "move"}
    assert not first.exists()
    state = load_state(project, "dev")
    assert (project / state["workflows"]["w1"]["file"]).exists()
    assert len(list((project / "workflows").rglob("*.json"))) == 2
    assert set(state["tree_namespaces"][result["namespace"]]["workflows"]) == {"w1", "w2"}


def test_sync_folder_rename_profiles_hosts_and_projects_isolate_equal_names(server, project):
    first = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    old_path = load_state(project, "dev")["workflows"]["w1"]["file"]
    server.folders["f1"]["name"] = "Renamed folder"
    second = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert not (project / old_path).exists()
    assert any(a["id"] == "w1" and a["action"] == "move" for a in second["actions"])
    other = remote_sync.sync_remote_tree(project, server, profile="DEV", selectors=select(), allow_all_scope=True, write=True)
    assert first["namespace"] != other["namespace"]
    assert load_state(project, "dev")["workflows"]["w1"]["file"] != load_state(project, "DEV")["workflows"]["w1"]["file"]
    assert state_path(project, "dev") != state_path(project, "DEV")
    server.host = "https://another.invalid"
    changed = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert changed["namespace"] not in {first["namespace"], other["namespace"]}
    assert changed["written"] == 2


def test_sync_scope_exit_is_retained_and_empty_all_guards_survive(server, project):
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    path = project / load_state(project, "dev")["workflows"]["w1"]["file"]
    server.workflows["w1"]["parentFolder"] = None
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(folderId="f1"), allow_all_scope=True, write=True)
    assert path.exists() and any(a["id"] == "w1" and a["action"] == "out_of_scope" and a["retained"] for a in result["actions"])
    with pytest.raises(Exception, match="mode=all"):
        remote_sync.build_sync_plan(project, server, profile="dev", selectors=select())
    config = json.loads((project / "n8n-agent.json").read_text()); config["cloudScope"] = {"mode": "manifest"}
    (project / "n8n-agent.json").write_text(json.dumps(config))
    with pytest.raises(Exception, match="vazio"):
        remote_sync.build_sync_plan(project, server, profile="dev", selectors=select())


def test_sync_collisions_local_edits_and_partial_are_not_silenced(server, project, monkeypatch):
    server.workflows["w2"]["name"] = "DEMO"
    server.workflows["w2"]["parentFolder"] = {"id": "f2"}
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    paths = [project / r["file"] for r in load_state(project, "dev")["workflows"].values()]
    assert len({str(p).casefold() for p in paths}) == 2
    local = json.loads(paths[0].read_text()); local["name"] = "Local edit"; paths[0].write_text(json.dumps(local))
    before = paths[0].read_bytes()
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert result["blocked"] and result["conflicts"] == 1 and paths[0].read_bytes() == before
    real_save = remote_sync.save_state
    monkeypatch.setattr(remote_sync, "save_state", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True, force=True)
    assert result["partial"] and any(a["action"] == "partial" for a in result["actions"])
    assert not any(c[0] != "GET" for c in server.calls)


def test_sync_unknown_relation_does_not_become_flat_or_complete(server, project, monkeypatch):
    original = server.get
    def get(endpoint, **kwargs):
        result = original(endpoint, **kwargs)
        if endpoint == "/workflows/w1": result.pop("parentFolder", None)
        return result
    monkeypatch.setattr(server, "get", get)
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert not result["complete"] and result["blocked"] and result["written"] == 0
    assert not (project / "workflows").exists()


def test_existing_pull_status_diff_use_remote_tree_and_server_filter(server, project, monkeypatch):
    for module in (pull, status, diff): monkeypatch.setattr(module, "build_client", lambda args: server)
    result = pull.collect_payload(args(pull, project, "--scope", "--allow-all-scope"))
    assert result["remote_tree"] and result["written"] == 2
    server.workflows["w1"]["name"] = "Changed remotely"
    assert status.collect_payload(args(status, project))["remote_tree"]
    assert diff.collect_payload(args(diff, project, "--scope"))["remote_tree"]
    assert all(c[2]["params"]["projectId"] == "p1" for c in server.calls if c[1] == "/workflows")
    assert "remote_tree" in pull.render_text(result)


def test_legacy_layouts_and_operational_changes_do_not_false_diverge(server, project, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text()); config["sync"] = {"layout": "flat"}
    (project / "n8n-agent.json").write_text(json.dumps(config))
    for module in (pull, push): monkeypatch.setattr(module, "build_client", lambda args: server)
    path = pull.collect_payload(args(pull, project, "w1", "--path", "workflows/demo.json"))["path"]
    record = load_state(project, "dev")["workflows"]["w1"]
    assert record["ignored_operational_fields"] == ["pinData", "staticData"]
    server.workflows["w1"]["staticData"]["counter"] = 99
    local = json.loads(path.read_text()); local["nodes"][0]["parameters"] = {"changed": True}; path.write_text(json.dumps(local))
    result = push.collect_payload(args(push, project, str(path)))
    assert result["pushed"] and server.workflows["w1"]["staticData"]["counter"] == 99
    local = json.loads(path.read_text()); local["pinData"] = {}; path.write_text(json.dumps(local))
    result = push.collect_payload(args(push, project, str(path)))
    assert result["blocked"] and result["reason"] == "operational_field_requires_explicit_sync_base"
    assert workflow_relative_path(project, {"name": "Old flat"}).as_posix() == "old-flat.json"


def test_mcp_new_options_are_safe_and_route_to_shared_modules(monkeypatch):
    captured = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda path, args, cmd: captured.append((path, cmd)) or "ok")
    mcp_server._cloud_organization({"action": "create", "name": "--write", "project_id": "personal", "write": False}, "folders")
    assert captured[-1] == ("n8n_cloud/folders.py", ["create", "--name=--write", "--project-id=personal"])
    with pytest.raises(ValueError):
        mcp_server._cloud_organization({"action": "rename", "resource_id": "--write"}, "workflow")
    mcp_server._cloud_sync({"action": "plan", "remote_project_id": "p1", "recursive": False, "archived": "only"})
    assert "--remote-project-id=p1" in captured[-1][1] and "--no-recursive" in captured[-1][1]
    for name in ("n8n_cloud_projects", "n8n_cloud_folders", "n8n_cloud_workflow", "n8n_cloud_sync"):
        assert name in mcp_server.TOOLS


@pytest.mark.parametrize("changed", ["folder", "projectId", "homeProject", "shared"])
def test_sync_list_get_race_blocks_export_in_wrong_scope(changed, project, server, monkeypatch):
    original = server.get
    def changed_read(endpoint, **kwargs):
        result = original(endpoint, **kwargs)
        if endpoint == "/workflows/w1":
            if changed == "folder": result["parentFolder"] = {"id": "f3"}
            elif changed == "projectId": result["projectId"] = "p2"
            elif changed == "homeProject": result["homeProject"] = {"id": "p2"}
            else: result["shared"] = [{"role": "workflow:owner", "projectId": "p2"}]
        return result
    monkeypatch.setattr(server, "get", changed_read)
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert not result["complete"] and result["blocked"] and result["written"] == 0
    assert not (project / "workflows").exists()


def test_sync_preserves_path_rules_inside_profile_namespace(project, server):
    config = json.loads((project / "n8n-agent.json").read_text())
    config["sync"]["pathRules"] = [{"match": "Demo", "path": "custom/review"}]
    (project / "n8n-agent.json").write_text(json.dumps(config))
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    record = load_state(project, "dev")["workflows"]["w1"]
    assert "/custom/review/" in record["file"] and (project / record["file"]).exists()
    assert result["written"] == 2


def test_sync_legacy_state_migrates_only_exact_connection_and_preserves_other_profiles(project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text()); config["sync"]["layout"] = "flat"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(pull, "build_client", lambda args: server)
    original = pull.collect_payload(args(pull, project, "w1", "--path", "workflows/legacy.json"))["path"]
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert not original.exists()
    assert next(a for a in result["actions"] if a["id"] == "w1")["from"] == "workflows/legacy.json"
    other = remote_sync.sync_remote_tree(project, server, profile="DEV", selectors=select(), allow_all_scope=True, write=True)
    assert all(a["from"] is None for a in other["actions"])


def test_create_accepts_remote_project_folder_and_confirms_get(project, server, monkeypatch):
    local = project / "workflows" / "new.json"; local.parent.mkdir()
    data = {"name": "New", "nodes": [], "connections": {}, "settings": {}}
    local.write_text(json.dumps(data))
    monkeypatch.setattr(create, "build_client", lambda args: server)
    result = create.collect_payload(args(create, project, str(local), "--project-id", "p2", "--parent-folder-id", "f3"))
    assert result["created"] and result["state"] == "saved"
    posted = next(c for c in server.calls if c[0] == "POST")
    assert posted[2]["json"]["projectId"] == "p2" and posted[2]["json"]["parentFolderId"] == "f3"
    assert server.workflows[result["id"]]["parentFolder"]["id"] == "f3"
    from common.sync_state import load_state
    assert load_state(project, "dev")["workflows"][result["id"]].get("host")  # host gravado como no pull/push


def test_legacy_list_uses_profile_remote_project_filter(project, server, monkeypatch):
    listing = importlib.import_module("n8n_cloud.list")
    monkeypatch.setattr(listing, "build_client", lambda args: server)
    result = listing.collect_payload(args(listing, project))
    assert result["total"] == 2
    request = next(c for c in server.calls if c[1] == "/workflows")
    assert request[2]["params"]["projectId"] == "p1"


def test_organization_cli_dry_run_and_local_only_guard(project, server, monkeypatch):
    monkeypatch.setattr(organization_cli, "build_client", lambda args: server)
    result = folders.collect_payload(args(folders, project, "create", "--name", "Dry"))
    assert result["dry_run"] and not result["written"]
    monkeypatch.undo()
    monkeypatch.setenv("N8N_AGENT_LOCAL_ONLY", "1")
    with pytest.raises(SystemExit, match="local-only"):
        remote_sync.collect_payload(args(remote_sync, project, "plan", "--allow-all-scope"))


def test_folder_catalog_sanitizes_unneeded_account_metadata_and_creation_yields_project_id(server, project):
    server.folders["f1"]["projectRelations"] = [{"user": {"email": "private-user@example.invalid"}}]
    server.projects["p1"]["users"] = [{"token": "never-echo"}]
    listing = list_folders(server, "personal")
    assert "projectRelations" not in json.dumps(listing) and "never-echo" not in json.dumps(listing)
    assert set(listing["data"][0]["homeProject"]) == {"id", "name", "type"}
    result = folder_mutation(server, discover_capabilities(server, root=project), "create", project_id="personal", name="Explicit creation", write=True)
    assert result["resolved_project_id"] == "p1"
    from n8n_cloud.organization import resolve_personal_project_id
    assert resolve_personal_project_id([]) is None
    assert resolve_personal_project_id({"homeProject": {"id": "p1"}}) == "p1"
    assert resolve_personal_project_id([{"homeProject": {"id": "p1"}}, {"homeProject": {"id": "p2"}}]) is None


def test_legacy_pull_keeps_existing_identity_on_rename_and_avoids_other_profile_path(project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text()); config["sync"]["layout"] = "flat"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(pull, "build_client", lambda args: server)
    first = pull.collect_payload(args(pull, project, "w1"))["path"]
    server.workflows["w1"]["name"] = "Renamed remote"
    renamed = pull.collect_payload(args(pull, project, "w1"))["path"]
    assert first == renamed and len(list((project / "workflows").rglob("*.json"))) == 1
    other = pull.collect_payload(args(pull, project, "w1", profile="DEV"))["path"]
    assert other != first and first.exists() and other.exists()
    before = first.read_bytes()
    server.host = "https://another.invalid"
    third = pull.collect_payload(args(pull, project, "w1"))["path"]
    assert third not in {first, other} and first.read_bytes() == before


def test_by_profile_honors_explicit_profile_over_active_and_environment(project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text()); config["sync"]["layout"] = "by_profile"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(pull, "build_client", lambda args: server)
    monkeypatch.setenv("N8N_AGENT_PROFILE", "dev")
    assert workflow_relative_path(project, {"name": "A"}, profile="Prod").parts[0] == "prod"
    result = pull.collect_payload(args(pull, project, "w1", profile="DEV"))
    assert result["path"].parent.name == "dev"
    assert load_state(project, "DEV")["workflows"]["w1"]["file"] == result["path"].relative_to(project).as_posix()
    # Both names slug to dev; a second profile gets a distinct ID/connection path.
    other = pull.collect_payload(args(pull, project, "w1", profile="dev"))
    assert other["path"] != result["path"]


def test_cancelled_remote_mutation_reconciles_without_second_write(project, server, monkeypatch):
    original = server.request
    def cancelled(method, endpoint, **kwargs):
        response = original(method, endpoint, **kwargs)
        if method != "GET": raise KeyboardInterrupt
        return response
    monkeypatch.setattr(server, "request", cancelled)
    result = folder_mutation(server, discover_capabilities(server, root=project), "rename", project_id="p1", folder_id="f1", name="Saved", write=True)
    assert result["written"] and result["partial"]
    assert len([c for c in server.calls if c[0] != "GET"]) == 1


def test_cancelled_sync_stops_after_current_resource_without_remote_mutations(project, server, monkeypatch):
    def cancelled(*args, **kwargs): raise KeyboardInterrupt
    monkeypatch.setattr(remote_sync, "save_state", cancelled)
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    assert result["partial"] and result["cancelled"]
    assert result["actions"][0]["action"] == "cancelled" and result["written"] == 0
    assert len(list((project / "workflows").rglob("*.json"))) == 1
    assert not any(c[0] != "GET" for c in server.calls)


@pytest.mark.parametrize("module", [pull, diff])
@pytest.mark.parametrize("restriction", ["project", "folder", "archive"])
def test_legacy_explicit_id_respects_profile_remote_universe(module, restriction, project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text()); config["sync"]["layout"] = "flat"
    if restriction == "project": config["profiles"]["dev"]["remote"]["projectId"] = "p2"
    if restriction == "folder": config["profiles"]["dev"]["remote"].update(folderId="f1", recursive=False)
    if restriction == "archive": config["profiles"]["dev"]["remote"]["archived"] = "only"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(module, "build_client", lambda args: server)
    with pytest.raises(ValueError, match="ID não pertence"):
        module.collect_payload(args(module, project, "w1"))
    assert not (project / "workflows").exists()
    assert not any(c[1] == "/workflows/w1" for c in server.calls)


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("restriction", ["project", "folder", "archive"])
def test_push_rejects_sync_record_outside_changed_profile_scope(force, restriction, project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text())
    config["sync"]["layout"] = "flat"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(pull, "build_client", lambda args: server)
    monkeypatch.setattr(push, "build_client", lambda args: server)
    path = pull.collect_payload(args(pull, project, "w1"))["path"]
    local = json.loads(path.read_text())
    local["name"] = "Local edit after profile scope changed"
    path.write_text(json.dumps(local))
    if restriction == "project":
        config["profiles"]["dev"]["remote"]["projectId"] = "p2"
    elif restriction == "folder":
        config["profiles"]["dev"]["remote"].update(folderId="f1", recursive=False)
    else:
        config["profiles"]["dev"]["remote"]["archived"] = "only"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    before = copy.deepcopy(server.workflows["w1"])
    server.calls.clear()
    with pytest.raises(ValueError, match="ID não pertence"):
        push.collect_payload(args(push, project, str(path), *(["--force"] if force else [])))
    assert server.workflows["w1"] == before
    assert not any(method != "GET" or endpoint == "/workflows/w1" for method, endpoint, _ in server.calls)


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("changed", ["project", "folder", "archive"])
def test_push_rechecks_detail_scope_before_write_even_with_force(force, changed, project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text())
    config["sync"]["layout"] = "flat"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(pull, "build_client", lambda args: server)
    monkeypatch.setattr(push, "build_client", lambda args: server)
    path = pull.collect_payload(args(pull, project, "w1"))["path"]
    original = server.get
    def changed_detail(endpoint, **kwargs):
        result = original(endpoint, **kwargs)
        if endpoint == "/workflows/w1":
            if changed == "project": result["shared"] = [{"role": "workflow:owner", "projectId": "p2"}]
            elif changed == "folder": result["parentFolder"] = {"id": "f3"}
            else: result["isArchived"] = True
        return result
    monkeypatch.setattr(server, "get", changed_detail)
    server.calls.clear()
    with pytest.raises(ValueError, match="Projeto|projeto|Pasta|Arquivamento"):
        push.collect_payload(args(push, project, str(path), *(["--force"] if force else [])))
    assert not any(method != "GET" for method, _, _ in server.calls)


def test_push_with_unchanged_profile_scope_still_saves_draft(project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text())
    config["sync"]["layout"] = "flat"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(pull, "build_client", lambda args: server)
    monkeypatch.setattr(push, "build_client", lambda args: server)
    path = pull.collect_payload(args(pull, project, "w1"))["path"]
    local = json.loads(path.read_text())
    local["name"] = "Allowed draft update"
    path.write_text(json.dumps(local))
    result = push.collect_payload(args(push, project, str(path)))
    assert result["pushed"]
    assert server.workflows["w1"]["name"] == "Allowed draft update"
    assert server.workflows["w1"]["activeVersionId"] == "v1"


@pytest.mark.parametrize("action", ["rename", "move", "archive", "unarchive", "duplicate", "transfer"])
def test_workflow_organization_refuses_source_outside_profile_selection(action, project, server):
    config = json.loads((project / "n8n-agent.json").read_text())
    config["profiles"]["dev"]["remote"]["projectId"] = "p2"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    before = copy.deepcopy(server.workflows)
    with pytest.raises(ValueError, match="ID não pertence"):
        workflow_organization(server, action=action, workflow_id="w1", root=project,
                              profile="dev", name="Explicit rename/copy", to_root=True,
                              project_id="p2", write=True)
    assert server.workflows == before
    assert not any(method != "GET" or endpoint == "/workflows/w1" for method, endpoint, _ in server.calls)


def test_workflow_transfer_checks_source_and_allows_explicit_destination_outside_profile(project, server):
    result = workflow_organization(server, action="transfer", workflow_id="w1", root=project,
                                   profile="dev", project_id="p2", write=True)
    assert result["written"] and result["confirmed"]
    assert server.workflows["w1"]["shared"][0]["projectId"] == "p2"
    mutations = [(method, endpoint) for method, endpoint, _ in server.calls if method != "GET"]
    assert mutations == [("PUT", "/workflows/w1/transfer")]


def test_workflow_archive_revalidates_source_detail_after_catalogue(project, server, monkeypatch):
    original = server.get
    def changed_detail(endpoint, **kwargs):
        result = original(endpoint, **kwargs)
        if endpoint == "/workflows/w1":
            result["shared"] = [{"role": "workflow:owner", "projectId": "p2"}]
        return result
    monkeypatch.setattr(server, "get", changed_detail)
    with pytest.raises(ValueError, match="projeto"):
        workflow_organization(server, action="archive", workflow_id="w1", root=project, profile="dev", write=True)
    assert not any(method != "GET" for method, _, _ in server.calls)


def test_workflow_unarchive_requires_explicit_archived_source_selection(project, server):
    with pytest.raises(ValueError, match="ID não pertence"):
        workflow_organization(server, action="unarchive", workflow_id="w3", root=project, profile="dev", write=True)
    config = json.loads((project / "n8n-agent.json").read_text())
    config["profiles"]["dev"]["remote"]["archived"] = "only"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    result = workflow_organization(server, action="unarchive", workflow_id="w3", root=project, profile="dev", write=True)
    assert result["written"] and server.workflows["w3"]["isArchived"] is False


def test_workflow_cli_source_override_unarchives_without_editing_profile(project, server, monkeypatch):
    monkeypatch.setattr(organization_cli, "build_client", lambda args: server)
    original = (project / "n8n-agent.json").read_bytes()
    with pytest.raises(ValueError, match="ID não pertence"):
        workflow.collect_payload(args(workflow, project, "unarchive", "w3", "--write"))
    result = workflow.collect_payload(args(workflow, project, "unarchive", "w3", "--remote-project-id", "p1",
                                          "--remote-folder-id", "f1", "--no-recursive", "--archived", "only", "--write"))
    assert result["written"] and server.workflows["w3"]["isArchived"] is False
    assert (project / "n8n-agent.json").read_bytes() == original


@pytest.mark.parametrize("transport", ["cli", "mcp"])
def test_workflow_source_overrides_keep_transfer_destination_separate(transport, project, server, monkeypatch):
    from jsonschema import validate
    monkeypatch.setattr(organization_cli, "build_client", lambda args: server)
    config = json.loads((project / "n8n-agent.json").read_text())
    config["profiles"]["dev"]["remote"]["projectId"] = "p2"
    (project / "n8n-agent.json").write_text(json.dumps(config))
    if transport == "cli":
        result = workflow.collect_payload(args(workflow, project, "transfer", "w3", "--remote-project-id", "p1",
                                              "--remote-folder-id", "f1", "--no-recursive", "--archived", "only",
                                              "--project-id", "p2", "--write"))
    else:
        def run_workflow(script, arguments, extra):
            assert script == "n8n_cloud/workflow.py"
            parsed = workflow.build_parser().parse_args([*extra, "--root", str(project)])
            return json.dumps(workflow.collect_payload(parsed))
        monkeypatch.setattr(mcp_server, "_run_script", run_workflow)
        arguments = {"action": "transfer", "resource_id": "w3", "profile": "dev", "remote_project_id": "p1",
                     "remote_folder_id": "f1", "recursive": False, "archived": "only", "project_id": "p2", "write": True}
        validate(arguments, mcp_server.TOOLS["n8n_cloud_workflow"].input_schema)
        response = mcp_server._handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": "n8n_cloud_workflow", "arguments": arguments}})
        assert not response["result"]["isError"]
        result = json.loads(response["result"]["content"][0]["text"])
    assert result["written"] and server.workflows["w3"]["shared"][0]["projectId"] == "p2"
    mutation = next(call for call in server.calls if call[0] != "GET")
    assert mutation[0:2] == ("PUT", "/workflows/w3/transfer")
    assert mutation[2]["json"] == {"destinationProjectId": "p2"}


def test_case_only_workflow_rename_is_reported_without_duplicate_path(project, server):
    remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    before = load_state(project, "dev")["workflows"]["w1"]["file"]
    server.workflows["w1"]["name"] = "DEMO"
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(), allow_all_scope=True, write=True)
    action = next(a for a in result["actions"] if a["id"] == "w1")
    assert action["action"] == "rename" and action["changes"] == ["rename"]
    assert load_state(project, "dev")["workflows"]["w1"]["file"] == before


@pytest.mark.parametrize("policy,workflow_id,archived", [("exclude", "w1", True), ("only", "w3", False)])
def test_sync_archive_race_blocks_export(project, server, monkeypatch, policy, workflow_id, archived):
    original = server.get
    def changed_read(endpoint, **kwargs):
        result = original(endpoint, **kwargs)
        if endpoint == f"/workflows/{workflow_id}":
            result["isArchived"] = archived
        return result
    monkeypatch.setattr(server, "get", changed_read)
    result = remote_sync.sync_remote_tree(project, server, profile="dev", selectors=select(archived=policy),
                                          allow_all_scope=True, write=True)
    assert not result["complete"] and result["blocked"] and result["written"] == 0
    assert not (project / "workflows").exists()


@pytest.mark.parametrize("module", [pull, diff])
def test_legacy_explicit_id_honors_archive_only_profile_without_project(module, project, server, monkeypatch):
    config = json.loads((project / "n8n-agent.json").read_text())
    config["sync"]["layout"] = "flat"
    config["profiles"]["dev"]["remote"] = {"archived": "only"}
    (project / "n8n-agent.json").write_text(json.dumps(config))
    monkeypatch.setattr(module, "build_client", lambda args: server)
    with pytest.raises(ValueError, match="ID não pertence"):
        module.collect_payload(args(module, project, "w1"))
    assert not any(c[1] == "/workflows/w1" for c in server.calls)
    assert not (project / "workflows").exists()
