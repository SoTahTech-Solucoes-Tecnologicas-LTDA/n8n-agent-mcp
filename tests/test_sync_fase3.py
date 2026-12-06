"""Fase 3, trilha T5 (sync): defeitos da verificação adversarial da fase 2.

A base do push é a do arquivo enviado: cópia antiga de um workflow rastreado em outro arquivo nunca usa a base
alheia. O rebaseline processa só workflows já rastreados (sem cloudScope), mantém pinData/staticData fora da
base e nunca recomenda push --force; a base antiga comprova qual lado mudou (edição local pendente ou só o
remoto). Pull legado não grava cópias paralelas nome--<hash>.json; status/diff ignoram o estado legado já
superado; o rebind adota a base de um push --force feito depois da troca da chave. Dicas com --id funcionam
como estão.
"""
from __future__ import annotations

import copy
import json
import re
import shlex
import shutil
import sys

import pytest

from common.capabilities import _identity
from common.sync_state import load_state, save_state, state_path, sync_content_hash, tree_namespace_key
from n8n_agent import cli
from n8n_cloud import diff, pull, push, remote_sync, status
from test_rebaseline import OPERATIONAL, by_id, legacy, main_export, main_hash, mutations, push_file, rebaseline, tree  # noqa: F401
from test_remote_organization_sync import args, project  # noqa: F401 - fixture reutilizada
from test_remote_tree_push_state import edit_local, item, root, server, set_parameter, sync  # noqa: F401

ROTATED = "rotated-synthetic-key"
FORCE_PUSH = re.compile(r"cloud push[^`]*--force")


def legacy_state(root):
    return root / ".n8n-agent" / "state" / "default.json"  # caminho da 227cd92, sem digest do profile


def files(root):
    return sorted(tree(root))


def pull_id(root, *extra):
    return pull.collect_payload(args(pull, root, *extra, profile="default"))


def run_hint(monkeypatch, capsys, step, root):
    """Executa pela CLI o primeiro comando entre crases do next_step, como sugerido (só acrescenta --root/--format)."""
    command = re.search(r"`(n8n-agent [^`]+)`", step).group(1)
    monkeypatch.setattr(sys, "argv", [*shlex.split(command), "--root", str(root), "--format", "json"])
    try:
        cli.main()
        code = 0
    except SystemExit as exited:
        code = exited.code
    output = capsys.readouterr().out
    return code, json.loads(output) if output.strip() else None


def test_push_of_stale_copy_is_refused_even_after_rebaseline_of_the_tracked_file(legacy):
    root, server = legacy
    stale = root / "n8n-workflows" / "root.json"
    # 227cd92: renomeado na UI e puxado de novo, o workflow ia para outro arquivo, o único rastreado dali em diante.
    server.workflows["w2"]["name"] = "Root v2"
    server.workflows["w2"]["nodes"][0]["parameters"] = {"changed_in_ui": "important"}
    payload = main_export(server.workflows["w2"])
    (root / "n8n-workflows" / "root-v2.json").write_text(json.dumps(payload, indent=2) + "\n")
    state = json.loads(legacy_state(root).read_text())
    state["workflows"]["w2"].update(name="Root v2", file="n8n-workflows/root-v2.json", remote_hash=main_hash(payload),
                                    local_hash=main_hash(payload))
    legacy_state(root).write_text(json.dumps(state, indent=2) + "\n")
    edit_local(stale, set_parameter(agent_edit=True))
    assert push_file(root, stale, "--id", "w2")["reason"] == "missing_sync_base_for_connection"
    assert by_id(rebaseline(root, "--write"))["w2"]["action"] == "rebased"  # o arquivo rastreado é igual ao remoto
    again = push_file(root, stale, "--id", "w2")
    # Reprodução (4d2f9bd): pushed=True com a base de root-v2.json, revertendo o rename e a edição feitos na UI.
    assert (again["pushed"], again["reason"]) == (False, "missing_sync_base_for_connection")
    assert "n8n-workflows/root-v2.json" in again["next_step"] and "--against" in again["next_step"]
    assert not mutations(server) and server.workflows["w2"]["name"] == "Root v2"
    forced = push_file(root, stale, "--id", "w2", "--force")  # sobrescrever continua possível, só de forma explícita
    assert forced["pushed"] and server.workflows["w2"]["nodes"][0]["parameters"] == {"agent_edit": True}


def test_push_of_stale_copy_left_by_current_pulls_is_refused(legacy):
    root, server = legacy
    old = pull_id(root, "w2", "--path", "n8n-workflows/root.json")["path"]
    server.workflows["w2"]["name"] = "Root v2"
    pull_id(root, "w2", "--path", "n8n-workflows/root-v2.json")
    edit_local(old, set_parameter(agent_edit=True))
    blocked = push_file(root, old, "--id", "w2")
    # Reprodução (4d2f9bd, pré-existente): o registro de root-v2.json servia de base e o push revertia o rename.
    assert (blocked["pushed"], blocked["reason"]) == (False, "missing_sync_base_for_connection")
    assert "root-v2.json" in blocked["next_step"]
    assert not mutations(server) and server.workflows["w2"]["name"] == "Root v2"


def test_rebaseline_hints_work_as_given_with_empty_cloud_scope(legacy, monkeypatch, capsys):
    root, server = legacy
    config_path = root / "n8n-agent.json"
    config = json.loads(config_path.read_text())
    config["cloudScope"] = {"mode": "manifest", "tags": [], "nameRegex": None, "workflowIds": [], "includeInactive": True}
    config_path.write_text(json.dumps(config))  # `project init` da 227cd92 + `cloud pull <id>`
    blocked = push_file(root, root / "n8n-workflows" / "root.json", "--id", "w2")
    assert "--id w2" in blocked["next_step"]
    code, report = run_hint(monkeypatch, capsys, blocked["next_step"], root)
    # Reprodução (4d2f9bd): 'cloudScope vazio para escrita em massa', sem citar --id.
    assert code == 0 and report["counts"] == {"rebaseline": 1}
    assert {entry["id"] for entry in rebaseline(root)["actions"]} == {"w1", "w2"}  # lote: só os rastreados
    config["cloudScope"] = {"mode": "all"}
    config_path.write_text(json.dumps(config))
    assert {entry["id"] for entry in rebaseline(root)["actions"]} == {"w1", "w2"}  # sem --allow-all-scope
    step = next(step for step in rebaseline(root, "--id", "w2")["next_steps"] if step.startswith("Plano apenas"))
    # Reprodução (4d2f9bd): o plano com --id sugeria o comando em lote, sem o --id revisado.
    assert "--id w2" in step and "--write" in step
    code, report = run_hint(monkeypatch, capsys, step, root)
    assert code == 0 and report["written"] == 1 and set(by_id(report)) == {"w2"}
    assert not mutations(server)


def test_rebaseline_keeps_operational_snapshot_out_of_base_and_push_asks_to_remove_it(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"  # w1: arquivo da 227cd92 com pinData/staticData iguais aos do remoto
    report = rebaseline(root, "--write")
    record = load_state(root, "default")["workflows"]["w1"]
    # Reprodução (4d2f9bd): base com ignored_operational_fields=[] e remote_hash cobrindo o staticData.
    assert record["ignored_operational_fields"] == OPERATIONAL
    assert record["remote_hash"] == sync_content_hash(server.workflows["w1"], OPERATIONAL)
    assert (by_id(report)["w1"]["action"], by_id(report)["w1"]["operational_fields"]) == ("rebased", OPERATIONAL)
    assert any("pinData" in step and "staticData" in step for step in report["next_steps"])
    assert not any(FORCE_PUSH.search(step) for step in report["next_steps"])
    server.workflows["w1"]["staticData"] = {"counter": 7}  # o poller rodou: só o runtime mudou no remoto
    edit_local(demo, set_parameter(local_edit=True))
    blocked = push_file(root, demo, "--id", "w1")
    assert (blocked["pushed"], blocked["reason"]) == (False, "operational_field_requires_explicit_sync_base")
    assert "staticData" in blocked["next_step"] and not mutations(server)
    edit_local(demo, lambda data: [data.pop(field) for field in OPERATIONAL])
    assert push_file(root, demo, "--id", "w1")["pushed"]  # sem remote_diverged pela execução do poller
    assert server.workflows["w1"]["staticData"] == {"counter": 7}  # runtime remoto preservado
    assert server.workflows["w1"]["nodes"][0]["parameters"] == {"local_edit": True}


def test_rebaseline_never_recommends_push_force_over_stale_operational_snapshot(legacy):
    root, server = legacy
    server.workflows["w1"]["staticData"] = {"counter": 9}  # runtime avançou depois do pull antigo
    # Fase 4: só runtime mudado no remoto já comprova local_edit (test_sync_final); aqui o conteúdo editável também mudou.
    server.workflows["w1"]["name"] = "Demo (UI)"
    edit_local(root / "n8n-workflows" / "demo.json", set_parameter(pending_edit=True))
    report = rebaseline(root, "--write")
    # Reprodução (4d2f9bd): o único next_step mandava `cloud push ... --force`, que reenviaria o staticData antigo.
    assert not any(FORCE_PUSH.search(step) for step in report["next_steps"])
    entry = by_id(report)["w1"]
    assert (entry["action"], entry["reason"], entry["operational_fields"]) == ("needs_review", "content_differs", OPERATIONAL)
    assert any("staticData" in step for step in report["next_steps"]) and any("--against" in step for step in report["next_steps"])
    assert "connection_identity" not in load_state(root, "default")["workflows"]["w1"]


def test_main_era_local_edit_with_unchanged_remote_keeps_protected_base(legacy):
    root, server = legacy
    path = root / "n8n-workflows" / "root.json"
    edit_local(path, set_parameter(pending=True))
    report = rebaseline(root, "--write")
    # Reprodução (4d2f9bd): needs_review/content_differs; só restava push --force ou pull, que descarta a edição.
    assert (by_id(report)["w2"]["action"], by_id(report)["w2"].get("local_edit")) == ("rebased", True)
    record = load_state(root, "default")["workflows"]["w2"]
    assert record["remote_hash"] == sync_content_hash(server.workflows["w2"])
    assert record["local_hash"] != sync_content_hash(json.loads(path.read_text()))  # a edição segue pendente
    server.workflows["w2"]["name"] = "Renomeado na UI"
    assert push_file(root, path, "--id", "w2")["reason"] == "remote_diverged"  # proteção contra mudança remota
    server.workflows["w2"]["name"] = "Root"
    assert push_file(root, path, "--id", "w2")["pushed"]
    assert server.workflows["w2"]["nodes"][0]["parameters"] == {"pending": True}


def test_adopting_other_identity_keeps_protected_base_with_pending_local_edit(legacy):
    root, server = legacy
    path = pull_id(root, "w2", "--path", "n8n-workflows/root.json")["path"]
    edit_local(path, set_parameter(pending=True))
    server.api_key = ROTATED
    blocked = push_file(root, path)
    assert "--adopt-other-identity" in blocked["next_step"] and "--id w2" in blocked["next_step"]
    adopted = rebaseline(root, "--id", "w2", "--adopt-other-identity", "--write")
    entry = by_id(adopted)["w2"]
    # Reprodução (4d2f9bd): needs_review/content_differs com edição pendente; só restava push --force.
    assert (entry["action"], entry["previous"], entry.get("local_edit")) == ("rebased", "other_identity", True)
    assert not any(FORCE_PUSH.search(step) for step in adopted["next_steps"])
    server.workflows["w2"]["name"] = "Renomeado na UI"
    assert push_file(root, path)["reason"] == "remote_diverged"  # a base adotada continua protegendo
    server.workflows["w2"]["name"] = "Root"
    assert push_file(root, path)["pushed"] and server.workflows["w2"]["nodes"][0]["parameters"] == {"pending": True}


def test_both_sides_changed_since_old_base_still_needs_review_without_force_hint(legacy):
    root, server = legacy
    path = pull_id(root, "w2", "--path", "n8n-workflows/root.json")["path"]
    edit_local(path, set_parameter(pending=True))
    server.api_key = ROTATED
    server.workflows["w2"]["name"] = "Renomeado na UI"
    before = state_path(root, "default").read_bytes()
    report = rebaseline(root, "--id", "w2", "--adopt-other-identity", "--write")
    assert (by_id(report)["w2"]["action"], by_id(report)["w2"]["reason"]) == ("needs_review", "content_differs")
    assert not any(FORCE_PUSH.search(step) for step in report["next_steps"])
    assert state_path(root, "default").read_bytes() == before and not mutations(server)


def test_legacy_pull_refuses_parallel_copy_and_updates_in_place_after_rebaseline(legacy):
    root, server = legacy
    files_before, state_before = files(root), legacy_state(root).read_bytes()
    with pytest.raises(ValueError, match="rebaseline") as blocked:
        pull_id(root, "w2")
    assert "--id w2" in str(blocked.value) and "--path" in str(blocked.value)
    with pytest.raises(ValueError, match="rebaseline") as batch:
        pull_id(root, "--scope")
    assert "w1 → n8n-workflows/demo.json" in str(batch.value) and "w2 → n8n-workflows/root.json" in str(batch.value)
    # Reprodução (4d2f9bd): root--<hash>.json gravado e o estado passava a apontar para a cópia.
    assert files(root) == files_before and legacy_state(root).read_bytes() == state_before
    assert not state_path(root, "default").exists()
    server.workflows["w2"]["nodes"][0]["parameters"] = {"changed_in_ui": True}  # editado na UI; arquivo intocado
    report = rebaseline(root, "--write")
    assert (by_id(report)["w2"]["action"], by_id(report)["w2"].get("remote_changed")) == ("rebased", True)
    path = root / "n8n-workflows" / "root.json"
    assert push_file(root, path, "--id", "w2")["reason"] == "remote_diverged"  # a base antiga protege o remoto
    pulled = pull_id(root, "w2")
    assert pulled["path"].resolve() == path.resolve() and files(root) == files_before
    assert json.loads(path.read_text())["nodes"][0]["parameters"] == {"changed_in_ui": True}
    assert not mutations(server)


@pytest.mark.parametrize("change", ["rotated_key", "moved_folder"])
def test_legacy_pull_after_identity_change_requires_explicit_adoption(legacy, tmp_path, change):
    root, server = legacy
    pull_id(root, "w2", "--path", "n8n-workflows/root.json")
    if change == "rotated_key":
        server.api_key = ROTATED
    else:
        shutil.move(str(root), str(tmp_path / "moved"))
        root = tmp_path / "moved"
    files_before, state_before = files(root), state_path(root, "default").read_bytes()
    with pytest.raises(ValueError, match="--adopt-other-identity"):
        pull_id(root, "w2")
    # Reprodução (4d2f9bd): root--<hash>.json a cada pull depois da rotação ou da mudança de pasta.
    assert files(root) == files_before and state_path(root, "default").read_bytes() == state_before
    assert by_id(rebaseline(root, "--id", "w2", "--adopt-other-identity", "--write"))["w2"]["action"] == "rebased"
    server.workflows["w2"]["nodes"][0]["parameters"] = {"changed_in_ui": True}
    assert pull_id(root, "w2")["path"].resolve() == (root / "n8n-workflows" / "root.json").resolve()
    assert files(root) == files_before


def test_status_and_diff_ignore_superseded_legacy_state_after_rebaseline(legacy, monkeypatch):
    root, server = legacy
    for module in (status, diff):
        monkeypatch.setattr(module, "build_client", lambda _args: server)
    rebaseline(root, "--write")
    assert legacy_state(root).exists() and state_path(root, "default").exists()
    report = status.collect_payload(args(status, root, profile="default"))
    statuses = {entry["id"]: entry["status"] for entry in report["workflows"]}
    # Reprodução (4d2f9bd): identity_mismatch para todos, por causa do default.json que sobrou.
    assert (statuses["w1"], statuses["w2"]) == ("in-sync", "in-sync")
    single = diff.collect_payload(args(diff, root, "w2", profile="default"))
    assert single["local"].resolve() == (root / "n8n-workflows" / "root.json").resolve()


def test_rebind_after_forced_push_adopts_newer_base_without_false_conflict(root, server):
    sync(root)
    path = root / load_state(root, "dev")["workflows"]["w1"]["file"]
    server.api_key = ROTATED
    edit_local(path, set_parameter(forced=True))
    assert push.collect_payload(args(push, root, str(path), "--force"))["pushed"]
    applied = remote_sync.collect_payload(args(remote_sync, root, "rebind", "--write"))
    assert applied["status"] == "rebound"
    following = sync(root)
    # Reprodução (4d2f9bd): conflict local_modified com os hashes de antes do push, bloqueando o conjunto.
    assert (following["conflicts"], item(following)["action"]) == (0, "unchanged")
    state = load_state(root, "dev")
    assert state["workflows"]["w1"] == state["tree_namespaces"][applied["to_namespace"]]["workflows"]["w1"]


def test_parallel_tree_from_previous_version_points_to_manual_cleanup_not_rebind(root, server):
    first = sync(root)
    state = load_state(root, "dev")
    orphan = state["tree_namespaces"][first["namespace"]]
    orphan.pop("host")  # namespace gravado antes do host salvo
    server.api_key = ROTATED
    identity = _identity(server, "dev", root)
    parallel = copy.deepcopy(orphan)  # versão anterior: o sync com a chave nova duplicou a árvore sob outro prefixo
    parallel.update(connection_identity=identity, path_prefix="dev--parallel/p1--parallel")
    old_file = orphan["workflows"]["w1"]["file"]
    copy_file = old_file.replace(orphan["path_prefix"], parallel["path_prefix"])
    parallel["workflows"]["w1"].update(connection_identity=identity, file=copy_file)
    (root / copy_file).parent.mkdir(parents=True)
    shutil.copy(root / old_file, root / copy_file)
    state["tree_namespaces"][tree_namespace_key(identity, "p1")] = parallel
    save_state(root, state, "dev")
    before = state_path(root, "dev").read_bytes()
    with pytest.raises(ValueError, match="ambígu") as refused:
        remote_sync.collect_payload(args(remote_sync, root, "rebind"))
    # Reprodução (4d2f9bd): pedia --from-namespace, que em seguida era recusado ('rebind ambíguo'): beco sem saída.
    assert "--from-namespace" not in str(refused.value) and old_file in str(refused.value) and copy_file in str(refused.value)
    report = rebaseline(root, "--allow-all-scope", profile="dev")
    assert by_id(report)["w1"]["action"] == "parallel_tree"
    assert not any("cloud sync rebind" in step for step in report["next_steps"])
    assert any("parallel_tree" in step and "manualmente" in step for step in report["next_steps"])
    assert state_path(root, "dev").read_bytes() == before


def test_push_of_file_moved_from_tracked_path_asks_to_move_it_back(legacy):
    root, server = legacy
    path = pull_id(root, "w2", "--path", "n8n-workflows/root.json")["path"]
    moved = path.with_name("renamed.json")
    path.rename(moved)
    edit_local(moved, set_parameter(pending=True))
    blocked = push_file(root, moved, "--id", "w2")
    # Reprodução (4d2f9bd): --id bastava para o arquivo de outro caminho herdar a base de root.json.
    assert (blocked["pushed"], blocked["reason"]) == (False, "missing_sync_base_for_connection")
    assert "volte-o para n8n-workflows/root.json" in blocked["next_step"] and not mutations(server)
    moved.rename(path)
    assert push_file(root, path)["pushed"]


def test_base_of_another_saved_host_is_never_adopted(legacy):
    root, server = legacy
    path = pull_id(root, "w2", "--path", "n8n-workflows/root.json")["path"]
    edit_local(path, set_parameter(pending=True))
    server.host = "https://another.invalid"  # outra instância no mesmo profile: não é chave girada
    blocked = push_file(root, path)
    # Reprodução (4d2f9bd): sem host no registro, o next_step mandava adotar a base com --adopt-other-identity.
    assert "outro host" in blocked["next_step"] and "--adopt-other-identity" not in blocked["next_step"]
    before = state_path(root, "default").read_bytes()
    report = rebaseline(root, "--id", "w2", "--adopt-other-identity", "--write")
    assert (by_id(report)["w2"]["action"], report["written"]) == ("other_host", 0)
    assert any("other_host" in step for step in report["next_steps"])
    assert state_path(root, "default").read_bytes() == before and not mutations(server)
