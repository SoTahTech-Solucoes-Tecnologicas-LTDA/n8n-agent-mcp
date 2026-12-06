"""Fase 4, trilha S-sync: defeitos da verificação adversarial final.

Na 227cd92 o arquivo exportado não tinha 'id': dois workflows de slug igual (acentos, ou o mesmo nome em dois projetos)
gravavam o mesmo arquivo, e os dois registros apontavam para ele. Arquivo rastreado por mais de um ID nunca recebe base
nem vira local_edit, o push sem --force recusa e o pull sem --path não grava no lugar; a dica separa um arquivo por ID.
A base da 227cd92 comprova remoto intacto quando só runtime/publicação mudou; o create registra a base como o pull; a
troca para remote_tree sem rebaseline sinaliza o arquivo legado; o rebaseline remove pinData/staticData vazios.
"""
from __future__ import annotations

import copy
import json
import re
import shlex
import sys

import pytest

from common.sync_state import load_state, state_path, sync_content_hash
from n8n_agent import cli
from n8n_cloud import create, remote_sync
from test_rebaseline import OPERATIONAL, by_id, legacy, main_export, main_hash, mutations, push_file, rebaseline, tree  # noqa: F401
from test_remote_organization_sync import args
from test_remote_tree_push_state import edit_local, set_parameter
from test_sync_fase3 import FORCE_PUSH, legacy_state, pull_id

SHARED = "n8n-workflows/root.json"


@pytest.fixture
def shared(legacy):
    """227cd92: `cloud pull w2` e depois `cloud pull w7` ('Root' em outro projeto): o 2º sobrescreveu o arquivo do 1º."""
    root, server = legacy
    server.workflows["w2"]["nodes"][0]["parameters"] = {"owner": "w2-only-content"}
    server.workflows["w7"] = {**copy.deepcopy(server.workflows["w2"]), "id": "w7", "shared": [{"role": "workflow:owner", "projectId": "p2"}]}
    server.workflows["w7"]["nodes"][0]["parameters"] = {"owner": "w7-content"}
    state = json.loads(legacy_state(root).read_text())
    for workflow_id in ("w2", "w7"):
        payload = main_export(server.workflows[workflow_id])
        (root / SHARED).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        state["workflows"][workflow_id] = {"id": workflow_id, "name": "Root", "file": SHARED, "remote_updatedAt": None,
                                           "remote_hash": main_hash(payload), "local_hash": main_hash(payload),
                                           "last_seen_at": "2026-11-20T10:00:00+00:00"}
    legacy_state(root).write_text(json.dumps(state, indent=2) + "\n")
    return root, server


def params(server, workflow_id):
    return server.workflows[workflow_id]["nodes"][0]["parameters"]


def file_params(path):
    return json.loads(path.read_text())["nodes"][0]["parameters"]


def run_cli(monkeypatch, capsys, command, root):
    monkeypatch.setattr(sys, "argv", [*shlex.split(command), "--root", str(root), "--format", "json"])
    try:
        cli.main()
        code = 0
    except SystemExit as exited:
        code = exited.code
    return code, capsys.readouterr().out


def switch_to_remote_tree(root):
    config = json.loads((root / "n8n-agent.json").read_text())
    config["sync"]["layout"] = "remote_tree"
    config["profiles"]["default"] = {"remote": {"projectId": "p1"}}
    (root / "n8n-agent.json").write_text(json.dumps(config))


def tree_sync(root, *extra):
    return remote_sync.collect_payload(args(remote_sync, root, *extra, profile="default"))


# [sync #0] arquivo compartilhado por dois registros da 227cd92

def test_main_era_file_shared_by_two_ids_is_never_rebased_pushed_or_pulled_in_place(shared):
    root, server = shared
    path = root / SHARED
    remote_before, files_before = copy.deepcopy(server.workflows), tree(root)
    report = rebaseline(root, "--write")
    entries = by_id(report)
    # Reprodução (8025002): w2 saía rebased com local_edit (o arquivo guarda w7) e o push sem --force gravava w7 em w2.
    assert {wid: entries[wid]["action"] for wid in ("w2", "w7")} == {"w2": "shared_file", "w7": "shared_file"}
    assert (entries["w2"]["shared_with"], entries["w7"]["shared_with"]) == (["w7"], ["w2"])
    assert "local_edit" not in entries["w2"] and report["needs_review"] == 2 and by_id(report)["w1"]["action"] == "rebased"
    records = load_state(root, "default")["workflows"]
    assert "connection_identity" not in records["w2"] and "connection_identity" not in records["w7"]
    step = next(step for step in report["next_steps"] if step.startswith("shared_file"))
    assert "--path n8n-workflows/root--w2.json" in step and "--path n8n-workflows/root--w7.json" in step
    assert not FORCE_PUSH.search(step) and "local diff" in step
    for workflow_id in ("w2", "w7"):
        blocked = push_file(root, path, "--id", workflow_id)
        assert (blocked["pushed"], blocked["reason"]) == (False, "shared_file")
        assert "w2" in blocked["next_step"] and "w7" in blocked["next_step"] and "--path" in blocked["next_step"]
    for extra in (("w2",), ("w7",), ("--scope", "--allow-all-scope")):
        with pytest.raises(ValueError, match="mais de um workflow"):
            pull_id(root, *extra)
    assert tree(root) == files_before and server.workflows == remote_before and not mutations(server)


def test_shared_file_hint_separates_every_id_and_keeps_each_content(shared, monkeypatch, capsys):
    root, server = shared
    step = next(step for step in rebaseline(root)["next_steps"] if step.startswith("shared_file"))
    commands = re.findall(r"`(n8n-agent cloud pull [^`]+)`", step)
    assert len(commands) == 2
    for command in commands:  # executados como sugeridos
        assert run_cli(monkeypatch, capsys, command, root)[0] == 0
    first, second = root / "n8n-workflows" / "root--w2.json", root / "n8n-workflows" / "root--w7.json"
    assert (file_params(first), file_params(second)) == ({"owner": "w2-only-content"}, {"owner": "w7-content"})
    assert file_params(root / SHARED) == {"owner": "w7-content"}  # o compartilhado fica intocado, sem registro
    assert not any(record.get("file") == SHARED for record in load_state(root, "default")["workflows"].values())
    assert not {"w2", "w7"} & set(by_id(rebaseline(root)))  # bases válidas, nada a separar
    edit_local(first, set_parameter(agent_edit=True))
    assert push_file(root, first)["pushed"]
    assert params(server, "w2") == {"owner": "w2-only-content", "agent_edit": True} and params(server, "w7") == {"owner": "w7-content"}


def test_moving_only_one_id_out_of_shared_file_keeps_the_other_blocked(shared):
    root, server = shared
    pull_id(root, "w7", "--path", "n8n-workflows/root-w7.json")
    report = rebaseline(root, "--write")
    # Sem a marca do arquivo deixado, w2 voltava a ser o único registro do arquivo com o conteúdo de w7: local_edit.
    assert (by_id(report)["w2"]["action"], by_id(report)["w2"]["shared_with"]) == ("shared_file", ["w7"])
    step = next(step for step in report["next_steps"] if step.startswith("shared_file"))
    assert "cloud pull w2 --path" in step and "cloud pull w7" not in step
    assert push_file(root, root / SHARED, "--id", "w2")["reason"] == "shared_file"
    pull_id(root, "w2", "--path", SHARED)  # pull explícito do próprio ID refaz o registro e encerra a marca
    edit_local(root / SHARED, set_parameter(agent_edit=True))
    assert push_file(root, root / SHARED)["pushed"]
    assert params(server, "w2") == {"owner": "w2-only-content", "agent_edit": True} and params(server, "w7") == {"owner": "w7-content"}


def test_shared_file_in_remote_tree_is_separated_by_forced_sync_and_leftover_stays_blocked(shared):
    root, server = shared
    switch_to_remote_tree(root)
    step = next(step for step in rebaseline(root)["next_steps"] if step.startswith("shared_file"))
    assert "cloud sync pull --write --force" in step and "cloud pull w2 --path" not in step  # pull --path não vale em remote_tree
    applied = tree_sync(root, "pull", "--write", "--force", "--allow-all-scope")  # w7 é do projeto p2, fora da seleção
    tree_file = root / load_state(root, "default")["workflows"]["w2"]["file"]
    assert applied["written"] == 2 and tree_file != root / SHARED and file_params(tree_file) == {"owner": "w2-only-content"}
    assert file_params(root / SHARED) == {"owner": "w7-content"}  # arquivo antigo intocado
    # w7 continua no arquivo que w2 deixou: marcado, nunca o único dono "editado" dele.
    entry = by_id(rebaseline(root, "--write"))["w7"]
    assert (entry["action"], entry["shared_with"]) == ("shared_file", ["w2"])
    assert "connection_identity" not in load_state(root, "default")["workflows"]["w7"] and not mutations(server)


def test_explicit_path_onto_file_of_another_id_blocks_push_and_in_place_pull(legacy):
    root, server = legacy
    rebaseline(root, "--write")
    pull_id(root, "w1", "--path", SHARED)  # sobrescreve, por engano, o arquivo de w2
    remote_before = copy.deepcopy(server.workflows)
    for workflow_id in ("w1", "w2"):
        blocked = push_file(root, root / SHARED, "--id", workflow_id)
        # Reprodução (8025002, pré-existente): push --id w2 passava pela base de w2 e gravava o conteúdo de w1 em w2.
        assert (blocked["pushed"], blocked["reason"]) == (False, "shared_file")
    with pytest.raises(ValueError, match="mais de um workflow"):
        pull_id(root, "w2")
    assert server.workflows == remote_before and not mutations(server)
    forced = push_file(root, root / SHARED, "--id", "w1", "--force")  # sobrescrever segue possível de forma explícita
    assert forced["pushed"]


# [sync #1] base da 227cd92 com remoto que só mudou em runtime/publicação

def test_main_era_base_proves_remote_intact_when_only_runtime_or_publication_changed(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"
    edit_local(demo, set_parameter(pending=True))
    server.workflows["w1"].update(staticData={"counter": 5}, activeVersionId="v9", triggerCount=1, versionCounter=3, isArchived=False)
    report = rebaseline(root, "--write")
    entry = by_id(report)["w1"]
    # Reprodução (8025002): needs_review/content_differs, embora o conteúdo editável do remoto não tenha mudado.
    assert (entry["action"], entry.get("local_edit"), report["needs_review"]) == ("rebased", True, 0)
    edit_local(demo, lambda data: [data.pop(field) for field in OPERATIONAL])
    assert push_file(root, demo, "--id", "w1")["pushed"]
    assert params(server, "w1") == {"pending": True} and server.workflows["w1"]["staticData"] == {"counter": 5}


def test_main_era_base_still_needs_review_when_editable_remote_changed_with_runtime(legacy):
    root, server = legacy
    edit_local(root / "n8n-workflows" / "demo.json", set_parameter(pending=True))
    server.workflows["w1"].update(staticData={"counter": 5}, activeVersionId="v9")
    server.workflows["w1"]["nodes"][0]["parameters"] = {"changed_in_ui": True}
    entry = by_id(rebaseline(root, "--write"))["w1"]
    assert (entry["action"], entry["reason"]) == ("needs_review", "content_differs")
    assert "connection_identity" not in load_state(root, "default")["workflows"]["w1"]


# [sync #2] base do cloud create com dados operacionais

def poller_file(root):
    path = root / "n8n-workflows" / "poller.json"
    node = {"id": "rss-1", "name": "RSS", "type": "n8n-nodes-base.rssFeedReadTrigger", "typeVersion": 1, "position": [0, 0],
            "parameters": {"url": "https://feeds.invalid/rss"}}
    path.write_text(json.dumps({"name": "Poller", "nodes": [node], "connections": {}, "settings": {"executionOrder": "v1"}}, indent=2))
    return path


def test_created_workflow_push_is_not_blocked_by_poller_runtime(legacy, monkeypatch):
    root, server = legacy
    monkeypatch.setattr(create, "build_client", lambda _args: server)
    path = poller_file(root)
    created = create.collect_payload(args(create, root, str(path), "--no-validate", profile="default"))
    workflow_id = created["id"]
    record = load_state(root, "default")["workflows"][workflow_id]
    # Reprodução (8025002): ignored_operational_fields=[] e remote_hash cobrindo o staticData gravado pelo poller.
    assert record["ignored_operational_fields"] == OPERATIONAL
    server.workflows[workflow_id].update(active=True, activeVersionId="v1", staticData={"node:RSS": {"lastItemDate": "2026-12-06"}})
    edit_local(path, set_parameter(agent_edit=True))
    pushed = push_file(root, path, "--no-validate")
    assert (pushed["pushed"], pushed.get("reason")) == (True, None)
    assert server.workflows[workflow_id]["staticData"] == {"node:RSS": {"lastItemDate": "2026-12-06"}}
    assert params(server, workflow_id) == {"url": "https://feeds.invalid/rss", "agent_edit": True}


def test_previous_create_base_is_redone_by_rebaseline_and_divergence_has_next_step(legacy, monkeypatch):
    root, server = legacy
    monkeypatch.setattr(create, "build_client", lambda _args: server)
    path = poller_file(root)
    workflow_id = create.collect_payload(args(create, root, str(path), "--no-validate", profile="default"))["id"]
    server.workflows[workflow_id].update(pinData={}, staticData=None)  # como a API do n8n devolve após o create
    state = load_state(root, "default")
    state["workflows"][workflow_id].update(ignored_operational_fields=[], remote_hash=sync_content_hash(server.workflows[workflow_id]))
    state_path(root, "default").write_text(json.dumps(state))  # base gravada pelo create de 8025002
    report = rebaseline(root, "--id", workflow_id, "--write")
    # Reprodução (8025002): base_ok, sem reprocessar; o próximo poll bloqueava todo push com remote_diverged.
    assert (by_id(report)[workflow_id]["action"], by_id(report)[workflow_id]["previous"]) == ("rebased", "operational_in_base")
    assert load_state(root, "default")["workflows"][workflow_id]["ignored_operational_fields"] == OPERATIONAL
    assert workflow_id not in by_id(rebaseline(root))  # base refeita não é reapresentada
    server.workflows[workflow_id]["staticData"] = {"node:RSS": {"lastItemDate": "2026-12-06"}}
    edit_local(path, set_parameter(agent_edit=True))
    assert push_file(root, path, "--no-validate")["pushed"]
    server.workflows[workflow_id]["nodes"][0]["parameters"] = {"changed_in_ui": True}
    edit_local(path, set_parameter(second=True))
    blocked = push_file(root, path, "--no-validate")
    assert blocked["reason"] == "remote_diverged" and "--against" in blocked["next_step"] and not FORCE_PUSH.search(blocked["next_step"])


# [sync #3] troca para remote_tree sem rebaseline

def test_switch_to_remote_tree_without_rebaseline_flags_unproven_legacy_files(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"
    edit_local(demo, set_parameter(pending=True))
    switch_to_remote_tree(root)
    state_before, files_before = legacy_state(root).read_bytes(), tree(root)
    plan = tree_sync(root, "plan", "--allow-all-scope")
    entries = {entry["id"]: entry for entry in plan["actions"]}
    # Reprodução (8025002): 'create' sem 'from', conflicts=0; o sync pull --write deixava demo.json (com a edição) fora do estado.
    assert {wid: (entries[wid]["action"], entries[wid]["conflict"], entries[wid]["from"]) for wid in ("w1", "w2")} == {
        "w1": ("conflict", "legacy_unproven", "n8n-workflows/demo.json"), "w2": ("conflict", "legacy_unproven", "n8n-workflows/root.json")}
    assert "cloud sync rebaseline" in entries["w1"]["diagnostic"] and not FORCE_PUSH.search(entries["w1"]["diagnostic"])
    applied = tree_sync(root, "pull", "--write", "--allow-all-scope")
    assert (applied["blocked"], applied["written"]) == (True, 0)
    assert legacy_state(root).read_bytes() == state_before and tree(root) == files_before and not state_path(root, "default").exists()
    rebaseline(root, "--write")  # caminho indicado: a base comprovada permite adotar e mover sem duplicar
    after = tree_sync(root, "pull", "--write", "--allow-all-scope")
    moved = {entry["id"]: entry for entry in after["actions"]}
    assert moved["w2"]["from"] == "n8n-workflows/root.json" and moved["w1"]["conflict"] == "local_modified"
    assert file_params(demo) == {"pending": True} and not mutations(server)


def test_forced_switch_keeps_legacy_file_on_disk(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"
    edit_local(demo, set_parameter(pending=True))
    switch_to_remote_tree(root)
    applied = tree_sync(root, "pull", "--write", "--force", "--allow-all-scope")
    assert applied["written"] == 2 and file_params(demo) == {"pending": True}


# [jornada #2] pinData/staticData da 227cd92 antes do push

def test_rebaseline_removes_empty_main_era_operational_fields_and_push_works(legacy):
    root, server = legacy
    path = root / SHARED
    server.workflows["w2"].update(pinData={}, staticData=None)  # a 227cd92 gravava '"pinData": {}' e '"staticData": null'
    payload = main_export(server.workflows["w2"])
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    state = json.loads(legacy_state(root).read_text())
    state["workflows"]["w2"].update(remote_hash=main_hash(payload), local_hash=main_hash(payload))
    legacy_state(root).write_text(json.dumps(state, indent=2) + "\n")
    files_before = tree(root)
    planned = by_id(rebaseline(root))["w2"]
    # Reprodução (8025002): operational_fields e push bloqueado até editar o JSON à mão.
    assert (planned["action"], planned["strip_operational"]) == ("rebaseline", OPERATIONAL) and "operational_fields" not in planned
    assert tree(root) == files_before  # plano não grava
    applied = rebaseline(root, "--write")
    assert by_id(applied)["w2"]["action"] == "rebased" and by_id(applied)["w1"]["operational_fields"] == OPERATIONAL  # não vazios ficam
    expected = {key: value for key, value in payload.items() if key not in OPERATIONAL}
    assert json.loads(path.read_text()) == expected and path.read_text() == json.dumps(expected, ensure_ascii=False, indent=2) + "\n"
    assert load_state(root, "default")["workflows"]["w2"]["local_hash"] == sync_content_hash(expected)
    server.workflows["w2"]["staticData"] = {"poll": 1}  # runtime depois da base
    edit_local(path, set_parameter(agent_edit=True))
    assert push_file(root, path, "--id", "w2")["pushed"] and server.workflows["w2"]["staticData"] == {"poll": 1}


def test_strip_operational_flag_removes_stale_snapshot_explicitly(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"
    planned = by_id(rebaseline(root, "--strip-operational"))["w1"]
    assert planned["strip_operational"] == OPERATIONAL and "operational_fields" not in planned
    assert not any("Remova esses campos" in step for step in rebaseline(root, "--strip-operational")["next_steps"])
    rebaseline(root, "--strip-operational", "--write")
    assert not set(OPERATIONAL) & set(json.loads(demo.read_text()))
    edit_local(demo, set_parameter(agent_edit=True))
    assert push_file(root, demo, "--id", "w1")["pushed"] and server.workflows["w1"]["staticData"] == {"counter": 1}
    with pytest.raises(ValueError, match="não se aplica"):
        tree_sync(root, "plan", "--strip-operational")
