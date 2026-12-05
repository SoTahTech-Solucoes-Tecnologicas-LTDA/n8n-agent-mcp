"""Offline regressions for versionable exports and legacy identity resolution."""
from __future__ import annotations

import copy
import contextlib
import io
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from common.capabilities import _identity
from common.export_safety import assert_versionable_export, ExportSafetyError
from common.sync_state import load_state, state_path
from common.workflow_model import canonical_workflow, update_workflow_dto, workflow_hash
from n8n_cloud import diff, pull, remote_sync, status
import mcp_server

SECRET = "Bearer synthetic-export-secret"
INLINE = "synthetic-inline-credential-secret"


class OfflineClient:
    def __init__(self, workflows, host="https://export-one.invalid", key="synthetic-api-key"):
        self.workflows = {str(workflow["id"]): copy.deepcopy(workflow) for workflow in workflows}
        self.host, self.api_key = host, key
        self.reads = []

    def get(self, endpoint, **kwargs):
        self.reads.append(endpoint)
        if endpoint == "/workflows":
            return {"data": list(copy.deepcopy(self.workflows).values()), "nextCursor": None}
        if endpoint == "/projects/p1/folders":
            return {"data": [], "count": 0}
        if endpoint == "/projects":
            return {"data": [{"id": "p1", "type": "team", "name": "Test"}], "nextCursor": None}
        return copy.deepcopy(self.workflows[endpoint.split("/")[-1]])


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def reject(*args, **kwargs):
        pytest.fail("Network prohibited in export tests")
    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket, "create_connection", reject)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "n8n-agent.json").write_text(json.dumps({"id": "test", "name": "Test", "activeProfile": "a", "workflowsDir": "workflows",
        "profiles": {"a": {}, "b": {}}, "cloudScope": {"mode": "all"}}))
    return root


@pytest.fixture
def workflow():
    return {"id": "w1", "name": "Shared name", "nodes": [{"id": "n1", "name": "HTTP", "type": "n8n-nodes-base.httpRequest",
        "typeVersion": 4.2, "position": [0, 0], "parameters": {"unknownFutureOption": {"preserve": True}, "tokenCount": 123,
            "headerParameters": {"parameters": [{"name": "Accept", "value": "application/json"}]}},
        "credentials": {"httpHeaderAuth": {"id": "c1", "name": "Reference only"}}}],
        "connections": {}, "settings": {}, "parentFolder": None, "isArchived": False}


def args(module, root, *extra, profile="a"):
    return module.build_parser().parse_args(["--root", str(root), "--profile", profile, *extra])


def secret_workflow(workflow, shape):
    result = copy.deepcopy(workflow)
    node = result["nodes"][0]
    if shape == "header":
        node["parameters"]["headerParameters"]["parameters"].append({"name": "Authorization", "value": SECRET})
    elif shape == "inline":
        node["credentials"]["httpHeaderAuth"]["data"] = {"arbitraryPrivateField": INLINE}
    return result


@pytest.mark.parametrize("shape", ["header", "inline"])
@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--keep-meta"], ["--include-operational-data"], ["--dry-run", "--keep-meta", "--include-operational-data"]])
def test_pull_blocks_before_file_state_and_output(project, workflow, monkeypatch, capsys, shape, flags):
    client = OfflineClient([workflow])
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    original = pull.collect_payload(args(pull, project, "w1", "--path", "workflows/existing.json"))
    target = Path(original["path"])
    state = state_path(project, "a")
    before_file, before_state = target.read_bytes(), state.read_bytes()
    client.workflows["w1"] = secret_workflow(workflow, shape)
    monkeypatch.setattr(sys, "argv", ["pull", "--root", str(project), "--profile", "a", "w1", "--path", str(target), "--format", "json", *flags])
    with pytest.raises(SystemExit) as error:
        pull.main()
    output = capsys.readouterr()
    public = str(error.value) + output.out + output.err
    assert "Versionable export blocked" in public
    assert SECRET not in public and INLINE not in public and "arbitraryPrivateField" not in public
    assert target.read_bytes() == before_file and state.read_bytes() == before_state
    assert output.out == ""


@pytest.mark.parametrize("field", ["Authorization", "Cookie", "Set-Cookie", "X-API-Key", "apiKey", "clientSecret", "accessToken", "refreshToken", "password", "private_key"])
@pytest.mark.parametrize("shape", ["direct", "name", "key"])
def test_recognized_shapes_reject_only_literal_strings(field, shape):
    content = {field: SECRET} if shape == "direct" else {shape: field, "value": SECRET}
    with pytest.raises(ExportSafetyError) as error:
        assert_versionable_export({"nodes": [{"parameters": {"controlled-field-containing-secret": content}}]})
    assert SECRET not in str(error.value) and field not in str(error.value)
    assert "controlled-field-containing-secret" not in str(error.value)
    for permitted in ("", "  ", None, 42, False, "={{ $env.API_SECRET }}", "Bearer {{ $credentials.apiKey }}", "={{ $json.token }}", "${API_SECRET}"):
        data = {field: permitted} if shape == "direct" else {shape: field, "value": permitted}
        assert_versionable_export({"nodes": [{"parameters": data}]})


def test_quoted_secret_expression_is_not_runtime_reference():
    with pytest.raises(ExportSafetyError):
        assert_versionable_export({"password": "={{ 'synthetic-literal' }}"})


def test_guard_preserves_workflow_dto_hash_and_unknown_fields(project, workflow, monkeypatch):
    client = OfflineClient([workflow])
    before = copy.deepcopy(workflow)
    canonical, hashed, dto = canonical_workflow(workflow), workflow_hash(workflow), update_workflow_dto(workflow)
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    result = pull.collect_payload(args(pull, project, "w1"))
    exported = json.loads(Path(result["path"]).read_text())
    assert exported["nodes"][0]["parameters"] == workflow["nodes"][0]["parameters"]
    assert exported["nodes"][0]["credentials"] == workflow["nodes"][0]["credentials"]
    assert "***" not in json.dumps(exported)
    assert workflow == before and canonical_workflow(workflow) == canonical
    assert workflow_hash(workflow) == hashed and update_workflow_dto(workflow) == dto
    unsafe = secret_workflow(workflow, "inline")
    unsafe_before = copy.deepcopy(unsafe)
    assert update_workflow_dto(unsafe)["nodes"][0]["credentials"]["httpHeaderAuth"]["data"]["arbitraryPrivateField"] == INLINE
    with pytest.raises(ExportSafetyError):
        assert_versionable_export(unsafe)
    assert unsafe == unsafe_before


@pytest.mark.parametrize("field", ["pinData", "staticData"])
def test_guard_uses_effective_export_and_opt_in_is_not_secret_authorization(project, workflow, monkeypatch, field):
    workflow[field] = {"apiKey": SECRET}
    client = OfflineClient([workflow])
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    result = pull.collect_payload(args(pull, project, "w1"))
    target = Path(result["path"])
    assert field not in json.loads(target.read_text()) and SECRET not in target.read_text()
    before = target.read_bytes(), state_path(project, "a").read_bytes()
    for extra in (["--include-operational-data"], ["--keep-meta", "--include-operational-data"]):
        with pytest.raises(ExportSafetyError):
            pull.collect_payload(args(pull, project, "w1", *extra))
    assert before == (target.read_bytes(), state_path(project, "a").read_bytes())


def test_existing_unsafe_file_cannot_leak_in_pull_diff(project, workflow, monkeypatch):
    target = project / "workflows" / "old.json"
    target.parent.mkdir()
    target.write_text(json.dumps(secret_workflow(workflow, "header")))
    before = target.read_bytes()
    monkeypatch.setattr(pull, "build_client", lambda _: OfflineClient([workflow]))
    with pytest.raises(ExportSafetyError) as error:
        pull.collect_payload(args(pull, project, "w1", "--path", str(target), "--dry-run"))
    assert SECRET not in str(error.value) and target.read_bytes() == before
    assert not state_path(project, "a").exists()


@pytest.mark.parametrize("dry_run", [False, True])
def test_bulk_later_block_preflights_before_any_write(project, workflow, monkeypatch, dry_run):
    unsafe = secret_workflow(workflow, "header")
    unsafe["id"], unsafe["name"] = "w2", "Unsafe second"
    client = OfflineClient([workflow, unsafe])
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    with pytest.raises(ExportSafetyError):
        pull.collect_payload(args(pull, project, "--scope", "--allow-all-scope", *(["--dry-run"] if dry_run else [])))
    assert client.reads.index("/workflows/w1") < client.reads.index("/workflows/w2")
    assert not list(project.rglob("workflows/*.json")) and not state_path(project, "a").exists()


def test_bulk_equal_names_get_distinct_preflight_paths(project, workflow, monkeypatch):
    other = copy.deepcopy(workflow)
    other["id"] = "w2"
    monkeypatch.setattr(pull, "build_client", lambda _: OfflineClient([workflow, other]))
    result = pull.collect_payload(args(pull, project, "--scope", "--allow-all-scope"))
    paths = [record["path"] for record in result["workflows"]]
    assert result["written"] == 2 and len(set(paths)) == 2
    assert all(Path(path).exists() for path in paths)


@pytest.mark.parametrize("write", [False, True])
@pytest.mark.parametrize("shape", ["header", "inline"])
def test_remote_tree_later_block_has_safe_public_report_and_no_mutation(project, workflow, write, shape):
    unsafe = secret_workflow(workflow, shape)
    unsafe["id"] = "w2"
    config = json.loads((project / "n8n-agent.json").read_text())
    config["sync"] = {"layout": "remote_tree"}
    (project / "n8n-agent.json").write_text(json.dumps(config))
    client = OfflineClient([workflow, unsafe])
    result = remote_sync.sync_remote_tree(project, client, profile="a", selectors={"projectId": "p1", "folderId": None, "recursive": True, "archived": "exclude"}, allow_all_scope=True, write=write)
    public = json.dumps(result)
    assert not result["complete"] and result["written"] == 0
    assert any(item["action"] == "blocked" and item["reason"] == "unsafe_versionable_export" for item in result["actions"])
    assert SECRET not in public and INLINE not in public and "arbitraryPrivateField" not in public and '"payload"' not in public
    assert not (project / "workflows").exists() and not state_path(project, "a").exists()


@pytest.mark.parametrize("profile,host,key", [
    ("a", "https://export-two.invalid", "synthetic-api-key"),
    ("a", "https://export-one.invalid", "synthetic-other-key"),
    ("b", "https://export-two.invalid", "synthetic-other-key"),
    ("b", "https://export-one.invalid", "synthetic-api-key"),
])
@pytest.mark.parametrize("embedded_id", [False, True])
def test_status_diff_reject_foreign_state_id_and_name(project, workflow, monkeypatch, profile, host, key, embedded_id):
    source = OfflineClient([workflow])
    monkeypatch.setattr(pull, "build_client", lambda _: source)
    target = Path(pull.collect_payload(args(pull, project, "w1"))["path"])
    if embedded_id:
        exported = json.loads(target.read_text()); exported["id"] = "w1"
        target.write_text(json.dumps(exported))
    before = {path: path.read_bytes() for path in project.rglob("*.json")}
    other = OfflineClient([workflow], host, key)
    assert _identity(source, "a", project) != _identity(other, profile, project)
    for module, extra in ((status, []), (diff, ["--scope"])):
        monkeypatch.setattr(module, "build_client", lambda _: other)
        result = module.collect_payload(args(module, project, *extra, profile=profile))
        assert result["workflows"][0]["status"] == "identity_mismatch"
        assert result["workflows"][0]["mapping_status"] == "identity_mismatch"
    single = diff.collect_payload(args(diff, project, "w1", profile=profile))
    assert single["status"] == "identity_mismatch" and single["diff"] == {}
    explicit = diff.collect_payload(args(diff, project, "w1", "--against", str(target), profile=profile))
    assert explicit["local"] == target and "diff" in explicit
    assert before == {path: path.read_bytes() for path in project.rglob("*.json")}


@pytest.mark.parametrize("embedded_id", [False, True])
def test_unmanaged_local_fallback_and_matching_owned_state_remain_valid(project, workflow, monkeypatch, embedded_id):
    target = project / "workflows" / "local.json"
    target.parent.mkdir()
    exported = canonical_workflow(workflow)
    if embedded_id:
        exported["id"] = "w1"
    target.write_text(json.dumps(exported))
    client = OfflineClient([workflow])
    for module, extra in ((status, []), (diff, ["--scope"])):
        monkeypatch.setattr(module, "build_client", lambda _: client)
        result = module.collect_payload(args(module, project, *extra))
        assert result["workflows"][0]["status"] == "in-sync"
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    pull.collect_payload(args(pull, project, "w1", "--path", str(target)))
    # Exact connection/profile managed association remains usable.
    assert status.collect_payload(args(status, project))["workflows"][0]["status"] == "in-sync"
    assert diff.collect_payload(args(diff, project, "--scope"))["workflows"][0]["status"] == "in-sync"


def test_mcp_pull_executes_same_guard_as_cli(project, workflow, monkeypatch):
    monkeypatch.setattr(pull, "build_client", lambda _: OfflineClient([secret_workflow(workflow, "header")]))
    outcomes = []
    def execute(command, **kwargs):
        stdout, stderr = io.StringIO(), io.StringIO()
        with monkeypatch.context() as patch, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            patch.setattr(sys, "argv", ["pull", *command[2:]])
            with pytest.raises(SystemExit) as error:
                pull.main()
        outcomes.append((str(error.value), stdout.getvalue(), stderr.getvalue()))
        return subprocess.CompletedProcess(command, 1, stdout.getvalue(), str(error.value))
    monkeypatch.setattr(mcp_server.subprocess, "run", execute)
    with pytest.raises(RuntimeError) as error:
        mcp_server._cloud_pull({"root": str(project), "profile": "a", "workflow_id": "w1", "write": False})
    assert outcomes and "Versionable export blocked" in str(error.value)
    assert SECRET not in str(error.value) and not (project / "workflows").exists()
    assert not state_path(project, "a").exists()


@pytest.mark.parametrize("literal", ["={{ 'synthetic-$env.KEY' }}", '={{ "synthetic-$json.token" }}', "={{ `synthetic-$credentials.apiKey` }}"])
def test_quoted_dollar_signs_do_not_bypass_literal_detection(literal):
    with pytest.raises(ExportSafetyError):
        assert_versionable_export({"password": literal})


@pytest.mark.parametrize("shape", ["header", "inline"])
@pytest.mark.parametrize("side", ["remote", "local"])
@pytest.mark.parametrize("scoped", [False, True])
def test_diff_blocks_known_secrets_before_public_structural_diff(project, workflow, monkeypatch, shape, side, scoped):
    target = project / "workflows" / "local.json"
    target.parent.mkdir()
    local = secret_workflow(workflow, shape) if side == "local" else workflow
    remote = secret_workflow(workflow, shape) if side == "remote" else workflow
    target.write_text(json.dumps(canonical_workflow(local)))
    before = target.read_bytes()
    monkeypatch.setattr(diff, "build_client", lambda _: OfflineClient([remote]))
    def forbidden_diff(*args, **kwargs):
        pytest.fail("Unsafe workflow reached public structural diff")
    monkeypatch.setattr(diff, "structural_diff_data", forbidden_diff)
    with pytest.raises(ExportSafetyError) as error:
        diff.collect_payload(args(diff, project, *(["--scope"] if scoped else ["w1", "--against", str(target)])))
    assert SECRET not in str(error.value) and INLINE not in str(error.value)
    assert isinstance(error.value.paths, tuple)
    assert target.read_bytes() == before and not state_path(project, "a").exists()


@pytest.mark.parametrize("storage", ["namespace", "legacy_file"])
@pytest.mark.parametrize("profile,host,key", [
    ("a", "https://export-two.invalid", "synthetic-api-key"),
    ("a", "https://export-one.invalid", "synthetic-other-key"),
    ("b", "https://export-two.invalid", "synthetic-other-key"),
    ("b", "https://export-one.invalid", "synthetic-api-key"),
])
def test_identity_matrices_cover_namespaced_and_legacy_state(project, workflow, monkeypatch, storage, profile, host, key):
    source = OfflineClient([workflow])
    monkeypatch.setattr(pull, "build_client", lambda _: source)
    target = Path(pull.collect_payload(args(pull, project, "w1"))["path"])
    state_file = state_path(project, "a")
    state = json.loads(state_file.read_text())
    if storage == "namespace":
        state["tree_namespaces"] = {"synthetic": {"profile": "a", "connection_identity": _identity(source, "a", project),
                                                 "workflows": state.pop("workflows")}}
        state_file.write_text(json.dumps(state))
    else:
        state_file.rename(state_file.with_name("a.json"))
    before = {path: path.read_bytes() for path in project.rglob("*.json")}
    other = OfflineClient([workflow], host, key)
    for module, extra in ((status, []), (diff, ["--scope"])):
        monkeypatch.setattr(module, "build_client", lambda _: other)
        result = module.collect_payload(args(module, project, *extra, profile=profile))
        assert result["workflows"][0]["status"] == "identity_mismatch"
    assert diff.collect_payload(args(diff, project, "w1", "--against", str(target), profile=profile))["local"] == target
    assert before == {path: path.read_bytes() for path in project.rglob("*.json")}


@pytest.mark.parametrize("conflicting_field", ["connection_identity", "profile"])
def test_namespace_metadata_cannot_be_overridden_by_matching_record(project, workflow, monkeypatch, conflicting_field):
    client = OfflineClient([workflow])
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    pull.collect_payload(args(pull, project, "w1"))
    state_file = state_path(project, "a")
    state = json.loads(state_file.read_text())
    namespace = {"profile": "a", "connection_identity": _identity(client, "a", project), "workflows": state.pop("workflows")}
    namespace[conflicting_field] = "foreign"
    state["tree_namespaces"] = {"synthetic": namespace}
    state_file.write_text(json.dumps(state))
    for module, extra in ((status, []), (diff, ["--scope"])):
        monkeypatch.setattr(module, "build_client", lambda _: client)
        assert module.collect_payload(args(module, project, *extra))["workflows"][0]["status"] == "identity_mismatch"


@pytest.mark.parametrize("record_identity", [True, False])
def test_exact_namespace_identity_selects_by_state_without_name_or_id_fallback(project, workflow, monkeypatch, record_identity):
    client = OfflineClient([workflow])
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    target = Path(pull.collect_payload(args(pull, project, "w1"))["path"])
    data = json.loads(target.read_text()); data["name"] = "Locally renamed"
    target.write_text(json.dumps(data))
    state_file = state_path(project, "a")
    state = json.loads(state_file.read_text())
    state["tree_namespaces"] = {"synthetic": {"profile": "a", "connection_identity": _identity(client, "a", project),
                                             "workflows": state.pop("workflows")}}
    if not record_identity:
        state["tree_namespaces"]["synthetic"]["workflows"]["w1"].pop("connection_identity")
    state_file.write_text(json.dumps(state))
    monkeypatch.setattr(diff, "build_client", lambda _: client)
    result = diff.collect_payload(args(diff, project, "w1"))
    assert result["local"] == target and result["diff"]


@pytest.mark.parametrize("field", ["pinData", "staticData"])
def test_diff_omits_remote_operational_snapshot_absent_from_export(project, workflow, monkeypatch, field):
    client = OfflineClient([workflow])
    monkeypatch.setattr(pull, "build_client", lambda _: client)
    pull.collect_payload(args(pull, project, "w1"))
    client.workflows["w1"][field] = {"password": SECRET}
    monkeypatch.setattr(diff, "build_client", lambda _: client)
    single = diff.collect_payload(args(diff, project, "w1"))
    assert SECRET not in json.dumps(single, default=str)
    assert all(not value for key, value in single["diff"].items() if key != "compare")
    assert diff.collect_payload(args(diff, project, "--scope"))["workflows"][0]["status"] == "in-sync"


@pytest.mark.parametrize("shape", ["direct", "paired"])
def test_secret_arrays_are_checked_at_static_index_paths(shape):
    content = {"apiKey": ["", SECRET]} if shape == "direct" else {"name": "Authorization", "values": ["", SECRET]}
    with pytest.raises(ExportSafetyError) as error:
        assert_versionable_export({"nodes": [{"parameters": content}]})
    assert any(path.endswith("[1]") for path in error.value.paths)
    assert SECRET not in str(error.value)
