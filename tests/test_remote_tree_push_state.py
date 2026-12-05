"""Push confirmado mantém coerente o estado de remote_tree (review da PR #20, achado 3).

Reprodução do revisor: sync → edição local → push confirmado → novo sync. O push
atualizava só state['workflows'] e o planner priorizava o registro antigo do
namespace, acusando local_modified falso. Divergência real e save incerto continuam
bloqueando; namespaces de outro profile, conexão ou projeto ficam intocados.
"""
from __future__ import annotations

import copy
import json

import pytest
import requests

from common.api import ServerError
from common.capabilities import _identity
from common.sync_state import load_state, state_path, sync_content_hash, tree_namespace_key
from n8n_cloud import diff, pull, push, remote_sync, status
from test_remote_organization_sync import PublicServer, args, project  # noqa: F401 - fixture reutilizada

OPERATIONAL = ["pinData", "staticData"]
OTHER_HOST = "https://another.invalid"


class Server(PublicServer):
    """API fake do sync com updatedAt avançando a cada save, como na API pública."""

    def __init__(self):
        super().__init__()
        del self.workflows["w2"]  # cenário do revisor: um workflow selecionado (w3 é arquivado)
        self.clock = 0
        self.reject_put = False
        for workflow in self.workflows.values():
            workflow["updatedAt"] = self.stamp()

    def stamp(self):
        self.clock += 1
        return f"2026-12-05T10:00:{self.clock:02d}.000Z"

    def request(self, method, endpoint, **kwargs):
        if method == "PUT" and self.reject_put:
            self.calls.append((method, endpoint, copy.deepcopy(kwargs)))
            raise ServerError("synthetic rejection")
        response = super().request(method, endpoint, **kwargs)
        parts = endpoint.strip("/").split("/")
        if method == "PUT" and len(parts) == 2 and parts[0] == "workflows":
            self.workflows[parts[1]]["updatedAt"] = self.stamp()
        return response

    def edit(self, **parameters):
        """Alteração remota de terceiro (UI ou outro agente) em w1."""
        self.workflows["w1"]["nodes"][0]["parameters"].update(parameters)
        self.workflows["w1"]["updatedAt"] = self.stamp()


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def root(project, server, tmp_path, monkeypatch):
    """Projeto remote_tree isolado: sem rede, sem store real e sem N8N_* do ambiente."""
    for key in ("N8N_API_KEY", "N8N_HOST", "N8N_API_URL", "N8N_MCP_URL", "N8N_MCP_TOKEN",
                "N8N_AGENT_ROOT", "N8N_AGENT_LOCAL_ONLY", "N8N_AGENT_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("rede inesperada"))
    for module in (pull, push, status, diff, remote_sync):
        monkeypatch.setattr(module, "build_client", lambda _args: server)
    return project


def sync(root, *extra, profile="dev"):
    """`cloud sync pull --write`: o mesmo planner de pull/diff/status em remote_tree."""
    return remote_sync.collect_payload(args(remote_sync, root, "pull", "--write", "--allow-all-scope", *extra, profile=profile))


def item(report, workflow_id="w1"):
    return next(entry for entry in report["actions"] if entry["id"] == workflow_id)


def edit_local(path, change):
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))
    return data


def set_parameter(**values):
    return lambda data: data["nodes"][0]["parameters"].update(values)


def records(root, namespace, profile="dev"):
    state = load_state(root, profile)
    return state["workflows"]["w1"], state["tree_namespaces"][namespace]["workflows"]["w1"]


def exported(server):
    """Export sanitizado que o sync grava para o estado remoto atual de w1."""
    return remote_sync._export(server.workflows["w1"])[0]


def puts(server):
    return sum(call[0] == "PUT" for call in server.calls)


def push_edit(root, server, change):
    """Sync inicial → edição local → push confirmado, como na reprodução do revisor."""
    first = sync(root)
    assert (first["written"], first["conflicts"], first["complete"]) == (1, 0, True)
    path = root / load_state(root, "dev")["workflows"]["w1"]["file"]
    local = edit_local(path, change)
    result = push.collect_payload(args(push, root, str(path)))
    assert (result["pushed"], result["draft_state"], result["partial"]) == (True, "saved", False)
    return first, path, local


def test_confirmed_parameter_push_advances_both_records_and_next_sync_is_clean(root, server):
    first, path, local = push_edit(root, server, set_parameter(changed=True))
    assert server.workflows["w1"]["nodes"][0]["parameters"] == {"changed": True}
    assert first["namespace"] == tree_namespace_key(_identity(server, "dev", root), "p1")  # mesma chave do planner
    expected = {"id": "w1", "name": "Demo", "file": path.relative_to(root).as_posix(), "remote_folder_id": "f2",
                "remote_project_id": "p1", "connection_identity": _identity(server, "dev", root),
                "ignored_operational_fields": OPERATIONAL, "remote_updatedAt": server.workflows["w1"]["updatedAt"],
                "remote_hash": sync_content_hash(server.workflows["w1"], OPERATIONAL), "local_hash": sync_content_hash(local)}
    top, tracked = records(root, first["namespace"])
    assert {key: tracked.get(key) for key in expected} == expected
    assert top == tracked
    following = sync(root)
    assert (following["conflicts"], following["complete"], following["partial"]) == (0, True, False)
    assert not following.get("blocked")
    assert (item(following)["action"], item(following)["conflict"]) == ("unchanged", None)
    assert json.loads(path.read_text()) == exported(server) == local
    assert records(root, first["namespace"])[1]["local_hash"] == sync_content_hash(local)


def test_confirmed_rename_push_realigns_single_managed_path_without_conflict(root, server):
    first, old, local = push_edit(root, server, lambda data: data.update(name="Demo renomeado"))
    assert server.workflows["w1"]["name"] == "Demo renomeado"
    top, tracked = records(root, first["namespace"])
    assert top == tracked
    assert (tracked["name"], tracked["file"], tracked["remote_folder_id"]) == ("Demo renomeado", old.relative_to(root).as_posix(), "f2")
    following = sync(root)
    moved = item(following)
    new = root / moved["to"]
    # A base já guarda o nome confirmado pelo push: o plano só realinha o caminho (update com from/to).
    assert (moved["action"], moved["changes"], moved["conflict"]) == ("update", [], None)
    assert moved["from"] == old.relative_to(root).as_posix()
    assert (following["conflicts"], following["written"], following["complete"]) == (0, 1, True)
    assert not following.get("blocked") and not following["partial"]
    assert new.parent == old.parent and new.name.startswith("demo-renomeado--") and not old.exists()
    assert list((root / "workflows").rglob("*.json")) == [new]
    assert json.loads(new.read_text()) == exported(server) == local
    top, tracked = records(root, first["namespace"])
    assert top == tracked and (tracked["file"], tracked["name"]) == (moved["to"], "Demo renomeado")
    assert item(sync(root))["action"] == "unchanged"


def test_remote_only_change_after_confirmed_push_updates_local_file(root, server):
    first, path, _ = push_edit(root, server, set_parameter(local=1))
    server.edit(remote=1)
    following = sync(root)
    assert (following["conflicts"], item(following)["action"], following["written"]) == (0, "update", 1)
    assert not following.get("blocked")
    assert json.loads(path.read_text()) == exported(server)
    assert exported(server)["nodes"][0]["parameters"] == {"local": 1, "remote": 1}


def test_remote_and_unsent_local_change_after_confirmed_push_still_conflict(root, server):
    first, path, _ = push_edit(root, server, set_parameter(local=1))
    server.edit(remote=1)
    edit_local(path, set_parameter(local=2))
    before = (path.read_bytes(), state_path(root, "dev").read_bytes())
    blocked = sync(root)
    assert blocked["blocked"] and (blocked["conflicts"], blocked["written"]) == (1, 0)
    assert (item(blocked)["action"], item(blocked)["conflict"]) == ("conflict", "local_modified")
    assert (path.read_bytes(), state_path(root, "dev").read_bytes()) == before


def test_push_without_force_after_remote_change_still_reports_remote_diverged(root, server):
    first, path, _ = push_edit(root, server, set_parameter(local=1))
    server.edit(remote=1)
    edit_local(path, set_parameter(local=2))
    before = (puts(server), state_path(root, "dev").read_bytes())
    result = push.collect_payload(args(push, root, str(path)))
    assert (result["pushed"], result.get("blocked"), result.get("reason")) == (False, True, "remote_diverged")
    assert (puts(server), state_path(root, "dev").read_bytes()) == before


@pytest.mark.parametrize("failure,draft_state", [("readback_unavailable", "unknown"), ("rejected_put", "different")])
def test_uncertain_save_never_advances_records_and_next_sync_still_conflicts(root, server, failure, draft_state):
    first = sync(root)
    path = root / load_state(root, "dev")["workflows"]["w1"]["file"]
    edit_local(path, set_parameter(unsent=True))
    before = state_path(root, "dev").read_bytes()
    if failure == "readback_unavailable":
        server.fail_after = server.fail_read_after = "/workflows/w1"  # PUT pode ter persistido; releitura falha
    else:
        server.reject_put = True  # PUT recusado; a releitura mostra o conteúdo anterior
    result = push.collect_payload(args(push, root, str(path)))
    assert (result["pushed"], result["draft_state"], bool(result.get("error"))) == (False, draft_state, True)
    assert puts(server) == 1 and state_path(root, "dev").read_bytes() == before
    server.fail_after = server.fail_read_after = None
    server.reject_put = False
    following = sync(root)
    assert following["blocked"] and (item(following)["action"], item(following)["conflict"]) == ("conflict", "local_modified")


def test_status_diff_and_pull_plan_after_confirmed_push_have_no_false_conflict(root, server):
    first, path, _ = push_edit(root, server, set_parameter(changed=True))
    before = (path.read_bytes(), state_path(root, "dev").read_bytes())
    reports = [status.collect_payload(args(status, root)), status.collect_payload(args(status, root, "--scope")),
               diff.collect_payload(args(diff, root, "w1")), diff.collect_payload(args(diff, root, "--scope")),
               pull.collect_payload(args(pull, root, "w1", "--dry-run"))]
    for report in reports:
        assert report["remote_tree"] and report["namespace"] == first["namespace"]
        assert (report["conflicts"], report["complete"], bool(report.get("blocked"))) == (0, True, False)
        assert (item(report)["action"], item(report)["conflict"]) == ("unchanged", None)
    assert (path.read_bytes(), state_path(root, "dev").read_bytes()) == before


def test_push_leaves_same_id_in_other_profile_untouched(root, server):
    sync(root, profile="DEV")
    other_state = state_path(root, "DEV").read_bytes()
    other_file = root / load_state(root, "DEV")["workflows"]["w1"]["file"]
    other_bytes = other_file.read_bytes()
    first, path, _ = push_edit(root, server, set_parameter(changed=True))
    assert path != other_file and state_path(root, "dev") != state_path(root, "DEV")
    assert (state_path(root, "DEV").read_bytes(), other_file.read_bytes()) == (other_state, other_bytes)
    following = sync(root, profile="DEV")
    assert (following["conflicts"], item(following)["action"]) == (0, "update")
    assert json.loads(other_file.read_text()) == exported(server)


def test_push_updates_only_namespace_of_same_connection(root, server):
    host = server.host
    server.host = OTHER_HOST
    foreign = sync(root)
    foreign_record = copy.deepcopy(load_state(root, "dev")["tree_namespaces"][foreign["namespace"]])
    foreign_file = root / foreign_record["workflows"]["w1"]["file"]
    foreign_bytes = foreign_file.read_bytes()
    server.host = host
    first, path, local = push_edit(root, server, set_parameter(changed=True))
    assert first["namespace"] != foreign["namespace"] and path != foreign_file
    assert load_state(root, "dev")["tree_namespaces"][foreign["namespace"]] == foreign_record
    assert foreign_file.read_bytes() == foreign_bytes
    pushed_bytes = path.read_bytes()
    # Uma conexão nova não adota o registro legado gravado pelo push de outra conexão.
    server.host = "https://third.invalid"
    fresh = sync(root)
    assert (item(fresh)["action"], item(fresh)["from"], fresh["conflicts"]) == ("create", None, 0)
    assert path.read_bytes() == pushed_bytes
    # A outra conexão continua com sua base: sem conflito, só a atualização remota.
    server.host = OTHER_HOST
    again = sync(root)
    assert (again["conflicts"], item(again)["action"]) == (0, "update")
    assert json.loads(foreign_file.read_text()) == exported(server) == local


def test_push_never_adopts_sync_base_of_another_connection(root, server):
    host = server.host
    server.host = OTHER_HOST
    sync(root)
    path = root / load_state(root, "dev")["workflows"]["w1"]["file"]
    edit_local(path, set_parameter(changed=True))
    server.host = host
    before = state_path(root, "dev").read_bytes()
    result = push.collect_payload(args(push, root, str(path)))
    assert (result["pushed"], result.get("blocked"), result.get("reason")) == (False, True, "missing_sync_base_for_connection")
    assert puts(server) == 0 and state_path(root, "dev").read_bytes() == before


def test_push_updates_only_namespace_of_same_project(root, server):
    server.workflows["w1"].update(parentFolder=None, shared=[{"role": "workflow:owner", "projectId": "p1"},
                                                            {"role": "workflow:editor", "projectId": "p2"}])
    other = sync(root, "--remote-project-id", "p2")
    other_record = copy.deepcopy(load_state(root, "dev")["tree_namespaces"][other["namespace"]])
    other_file = root / other_record["workflows"]["w1"]["file"]
    other_bytes = other_file.read_bytes()
    first, path, local = push_edit(root, server, set_parameter(changed=True))
    assert first["namespace"] != other["namespace"] and path != other_file
    assert load_state(root, "dev")["tree_namespaces"][other["namespace"]] == other_record
    assert other_file.read_bytes() == other_bytes
    top, tracked = records(root, first["namespace"])
    assert top == tracked and (tracked["remote_project_id"], tracked["remote_folder_id"]) == ("p1", "0")
    assert tracked["local_hash"] == sync_content_hash(local)
    assert sync(root)["conflicts"] == 0
    again = sync(root, "--remote-project-id", "p2")
    assert (again["conflicts"], item(again)["action"]) == (0, "update")
    assert json.loads(other_file.read_text()) == exported(server)


def test_legacy_pull_into_tree_managed_file_keeps_namespace_coherent(root, server):
    config = json.loads((root / "n8n-agent.json").read_text())
    config["sync"]["layout"] = "flat"  # `cloud sync` independe do layout; o pull legado reutiliza o arquivo gerenciado
    (root / "n8n-agent.json").write_text(json.dumps(config))
    first = sync(root)
    path = root / load_state(root, "dev")["workflows"]["w1"]["file"]
    server.edit(remote=1)
    assert pull.collect_payload(args(pull, root, "w1"))["path"] == path
    top, tracked = records(root, first["namespace"])
    assert top == tracked and tracked["local_hash"] == sync_content_hash(json.loads(path.read_text()))
    assert (tracked["remote_project_id"], tracked["remote_folder_id"]) == ("p1", "f2")  # preservados do namespace
    following = sync(root)
    assert (following["conflicts"], item(following)["action"]) == (0, "unchanged")
    assert json.loads(path.read_text()) == exported(server)


def test_push_of_stale_copy_from_another_project_namespace_is_blocked(root, server):
    """Mesmo workflow em dois namespaces (p1 e p2) da mesma conexão: a base do push é a do arquivo enviado."""
    server.workflows["w1"].update(parentFolder=None, shared=[{"role": "workflow:owner", "projectId": "p1"},
                                                            {"role": "workflow:editor", "projectId": "p2"}])
    first = sync(root)
    p1_file = root / load_state(root, "dev")["workflows"]["w1"]["file"]
    other = sync(root, "--remote-project-id", "p2")
    p2_file = root / load_state(root, "dev")["tree_namespaces"][other["namespace"]]["workflows"]["w1"]["file"]
    assert first["namespace"] != other["namespace"] and p1_file != p2_file
    edit_local(p2_file, set_parameter(p2_edit=1))
    confirmed = push.collect_payload(args(push, root, str(p2_file)))
    assert (confirmed["pushed"], confirmed["draft_state"]) == (True, "saved")
    before, state_before = puts(server), load_state(root, "dev")
    edit_local(p1_file, set_parameter(p1_edit=1))  # cópia p1 com base antiga
    stale = push.collect_payload(args(push, root, str(p1_file), "--id", "w1"))
    assert (stale["pushed"], stale["reason"]) == (False, "remote_diverged") and puts(server) == before
    assert load_state(root, "dev") == state_before
    assert server.workflows["w1"]["nodes"][0]["parameters"].get("p2_edit") == 1
    again = sync(root, "--remote-project-id", "p2")
    assert (again["conflicts"], item(again)["action"]) == (0, "unchanged")
    assert json.loads(p2_file.read_text())["nodes"][0]["parameters"].get("p2_edit") == 1
