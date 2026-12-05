"""Identidade estável do sync em árvore: rotação de chave e pasta movida (fase 2, trilha C).

A identidade da conexão (host, root, profile e chave) continua separando contas e caches. O
namespace grava host normalizado (sem chave) e prefixo de caminho no primeiro sync. Um namespace
órfão (mesmo profile, host e projeto; identidade diferente) bloqueia o sync com rebind_required,
sem gravar, e `cloud sync rebind --write` o transfere explicitamente para a identidade atual,
mantendo caminhos e bases. Hosts e projetos diferentes nunca são atravessados.
"""
from __future__ import annotations

import copy
import json
import shutil
import sys

import pytest

from common.capabilities import _identity
from common.sync_state import load_state, save_state, state_path, sync_content_hash, tree_namespace_key
from n8n_agent import cli
from n8n_cloud import diff, pull, push, remote_sync, status
from test_remote_organization_sync import args, project  # noqa: F401 - fixture reutilizada
from test_remote_tree_push_state import (  # noqa: F401 - fixtures reutilizadas
    edit_local, item, puts, root, server, set_parameter, sync)

ROTATED = "rotated-synthetic-key"
BASE_FIELDS = ("file", "name", "remote_folder_id", "remote_project_id", "remote_hash", "local_hash",
               "ignored_operational_fields", "remote_updatedAt")


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in (root / "workflows").rglob("*.json"))


def snapshot(root, profile="dev"):
    return {path: (root / path).read_bytes() for path in files(root)}, state_path(root, profile).read_bytes()


def rebind(root, *extra, profile="dev"):
    return remote_sync.collect_payload(args(remote_sync, root, "rebind", *extra, profile=profile))


def namespace_of(root, key, profile="dev"):
    return copy.deepcopy(load_state(root, profile)["tree_namespaces"][key])


def test_key_rotation_blocks_parallel_tree_until_explicit_rebind_keeps_paths_and_bases(root, server):
    first = sync(root)
    old_files = files(root)
    original = namespace_of(root, first["namespace"])
    path = root / original["workflows"]["w1"]["file"]
    server.api_key = ROTATED
    before = snapshot(root)
    blocked = sync(root)
    # Reprodução (13f7f08): o sync após a rotação criava uma árvore paralela com arquivo duplicado.
    assert files(root) == old_files and snapshot(root) == before
    assert blocked["blocked"] and not blocked["complete"] and blocked["written"] == 0
    required = blocked["rebind_required"]
    assert [(c["namespace"], c["host_verified"], c["managed"]) for c in required["candidates"]] == [(first["namespace"], True, 1)]
    assert any("n8n-agent cloud sync rebind" in step for step in required["next_steps"])
    for report in (status.collect_payload(args(status, root)), diff.collect_payload(args(diff, root, "w1")),
                   pull.collect_payload(args(pull, root, "w1", "--dry-run"))):
        assert report["remote_tree"] and report["rebind_required"]["candidates"][0]["namespace"] == first["namespace"]
    blocked_push = push.collect_payload(args(push, root, str(path)))
    assert (blocked_push["pushed"], blocked_push["reason"]) == (False, "missing_sync_base_for_connection")
    assert "cloud sync rebind" in blocked_push["next_step"]
    assert snapshot(root) == before and puts(server) == 0

    planned = rebind(root)
    target = tree_namespace_key(_identity(server, "dev", root), "p1")
    assert (planned["from_namespace"], planned["to_namespace"], planned["host_verified"]) == (first["namespace"], target, True)
    assert (planned["dry_run"], planned["written"], planned["missing"], planned["legacy_records"]) == (True, False, [], 1)
    assert snapshot(root) == before

    applied = rebind(root, "--write")
    assert (applied["dry_run"], applied["written"], applied["status"]) == (False, True, "rebound")
    state = load_state(root, "dev")
    assert first["namespace"] not in state["tree_namespaces"]
    rebound = state["tree_namespaces"][target]
    identity = _identity(server, "dev", root)
    assert rebound["connection_identity"] == rebound["workflows"]["w1"]["connection_identity"] == identity
    assert state["workflows"]["w1"] == rebound["workflows"]["w1"]  # registro legado correspondente acompanha
    assert {k: rebound["workflows"]["w1"][k] for k in BASE_FIELDS} == {k: original["workflows"]["w1"][k] for k in BASE_FIELDS}
    assert (rebound["path_prefix"], rebound["host"], rebound["folders"]) == (original["path_prefix"], original["host"], original["folders"])
    assert snapshot(root)[0] == before[0] and puts(server) == 0

    following = sync(root)
    assert (following["conflicts"], following["complete"], item(following)["action"]) == (0, True, "unchanged")
    assert following["namespace"] == target and files(root) == old_files
    edit_local(path, set_parameter(after_rotation=True))
    pushed = push.collect_payload(args(push, root, str(path)))
    assert (pushed["pushed"], pushed["draft_state"]) == (True, "saved")
    assert server.workflows["w1"]["nodes"][0]["parameters"] == {"after_rotation": True}
    assert item(sync(root))["action"] == "unchanged" and files(root) == old_files


def test_moving_repository_folder_is_detected_and_rebind_keeps_the_tree(root, server, tmp_path):
    first = sync(root)
    moved = tmp_path / "moved-consumer"
    shutil.move(str(root), str(moved))
    old_files = files(moved)
    blocked = sync(moved)
    # Reprodução (13f7f08): o root faz parte da identidade e o sync duplicava a árvore no novo caminho.
    assert files(moved) == old_files
    assert blocked["blocked"] and blocked["rebind_required"]["candidates"][0]["namespace"] == first["namespace"]
    applied = rebind(moved, "--write")
    assert applied["from_namespace"] == first["namespace"] and applied["to_namespace"] == tree_namespace_key(_identity(server, "dev", moved), "p1")
    following = sync(moved)
    assert (following["conflicts"], item(following)["action"]) == (0, "unchanged") and files(moved) == old_files


def test_first_sync_saves_normalized_host_without_secrets_and_reuses_saved_prefix(root, server):
    server.host = "HTTPS://operator:synthetic-password@Disposable.invalid/api/v1/"
    first = sync(root)
    raw = state_path(root, "dev").read_text()
    assert "synthetic-password" not in raw and server.api_key not in raw and "operator" not in raw
    namespace = namespace_of(root, first["namespace"])
    assert namespace["host"] == "https://disposable.invalid"
    assert namespace["workflows"]["w1"]["file"].startswith(f"workflows/{namespace['path_prefix']}/")
    # Prefixo salvo é a fonte do caminho: valor inválido bloqueia em vez de inventar outro caminho.
    state = load_state(root, "dev")
    state["tree_namespaces"][first["namespace"]]["path_prefix"] = "../escape"
    save_state(root, state, "dev")
    before = snapshot(root)
    with pytest.raises(ValueError, match="path_prefix"):
        sync(root)
    assert snapshot(root) == before


def test_other_host_stays_separate_and_rebind_never_crosses_hosts_or_projects(root, server):
    first = sync(root)
    server.host = "https://another.invalid"
    first_file = root / namespace_of(root, first["namespace"])["workflows"]["w1"]["file"]
    foreign = push.collect_payload(args(push, root, str(first_file)))
    assert foreign["reason"] == "missing_sync_base_for_connection" and "outro host" in foreign["next_step"]
    assert "rebind" not in foreign["next_step"]  # nunca sugere atravessar hosts
    other = sync(root)  # outra conexão: namespace próprio, sem bloqueio nem adoção
    assert not other.get("rebind_required") and other["namespace"] != first["namespace"] and other["written"] == 1
    assert rebind(root)["status"] == "nothing_to_rebind"
    before = snapshot(root)
    with pytest.raises(ValueError, match="host"):
        rebind(root, "--from-namespace", first["namespace"], "--write")
    server.host = "https://disposable.invalid"
    server.api_key = ROTATED
    with pytest.raises(ValueError, match="projeto"):
        rebind(root, "--from-namespace", first["namespace"], "--remote-project-id", "p2", "--write")
    with pytest.raises(ValueError, match="host"):
        rebind(root, "--from-namespace", other["namespace"], "--write")
    with pytest.raises(ValueError, match="não existe"):
        rebind(root, "--from-namespace", "000000000000", "--write")
    assert snapshot(root) == before and puts(server) == 0


def test_rebind_refuses_when_current_namespace_already_has_records(root, server):
    first = sync(root)
    server.api_key = ROTATED
    identity = _identity(server, "dev", root)
    state = load_state(root, "dev")
    parallel = copy.deepcopy(state["tree_namespaces"][first["namespace"]])
    parallel["connection_identity"] = parallel["workflows"]["w1"]["connection_identity"] = identity
    state["tree_namespaces"][tree_namespace_key(identity, "p1")] = parallel  # árvore paralela de versão anterior
    save_state(root, state, "dev")
    before = snapshot(root)
    with pytest.raises(ValueError, match="ambígu"):
        rebind(root, "--write")
    with pytest.raises(ValueError, match="ambígu"):
        rebind(root, "--from-namespace", first["namespace"])
    assert snapshot(root) == before


def test_namespace_without_saved_host_requires_explicit_from_namespace(root, server):
    first = sync(root)
    state = load_state(root, "dev")
    for key in ("host", "path_prefix"):  # namespace gravado antes desta correção
        state["tree_namespaces"][first["namespace"]].pop(key, None)
    save_state(root, state, "dev")
    old_files = files(root)
    server.api_key = ROTATED
    blocked = sync(root)
    assert files(root) == old_files and blocked["blocked"]
    candidate = blocked["rebind_required"]["candidates"][0]
    assert (candidate["namespace"], candidate["host_verified"], candidate["visible"]) == (first["namespace"], False, 1)
    assert any(f"--from-namespace {first['namespace']}" in step for step in blocked["rebind_required"]["next_steps"])
    before = snapshot(root)
    with pytest.raises(ValueError, match="--from-namespace"):
        rebind(root, "--write")
    assert snapshot(root) == before
    applied = rebind(root, "--from-namespace", first["namespace"], "--write")
    assert (applied["host_verified"], applied["written"]) == (False, True)
    rebound = load_state(root, "dev")["tree_namespaces"][applied["to_namespace"]]
    assert rebound["host"] == "https://disposable.invalid" and rebound["path_prefix"]
    following = sync(root)
    assert (following["conflicts"], item(following)["action"]) == (0, "unchanged") and files(root) == old_files


def test_hostless_namespace_of_unrelated_workflows_neither_blocks_nor_rebinds(root, server):
    first = sync(root)
    state = load_state(root, "dev")
    state["tree_namespaces"][first["namespace"]].pop("host")
    save_state(root, state, "dev")
    server.workflows["w9"] = copy.deepcopy(server.workflows.pop("w1")) | {"id": "w9", "name": "Novo", "parentFolder": None}
    server.api_key = ROTATED
    # Sem host salvo e sem nenhum workflow gerenciado visível, nada comprova o mesmo projeto.
    before = snapshot(root)
    with pytest.raises(ValueError, match="nenhum workflow gerenciado"):
        rebind(root, "--from-namespace", first["namespace"], "--write")
    assert snapshot(root) == before
    report = sync(root)  # e nada seria duplicado: o sync segue com namespace próprio
    assert not report.get("rebind_required") and report["written"] == 1
    assert [a["id"] for a in report["actions"]] == ["w9"]


def test_rebind_reports_missing_workflows_and_keeps_their_records(root, server):
    server.workflows["w4"] = copy.deepcopy(server.workflows["w1"]) | {"id": "w4", "name": "Extra"}
    first = sync(root)
    assert first["written"] == 2
    del server.workflows["w4"]
    server.api_key = ROTATED
    planned = rebind(root)
    assert (planned["managed"], planned["visible"], planned["missing"]) == (2, 1, ["w4"])
    applied = rebind(root, "--write")
    rebound = load_state(root, "dev")["tree_namespaces"][applied["to_namespace"]]
    assert set(rebound["workflows"]) == {"w1", "w4"}
    following = sync(root)
    assert {a["id"]: a["action"] for a in following["actions"]} == {"w1": "unchanged", "w4": "out_of_scope"}
    assert following["conflicts"] == 0 and sync_content_hash(json.loads((root / rebound["workflows"]["w1"]["file"]).read_text())) == rebound["workflows"]["w1"]["local_hash"]


def test_cli_plan_after_rotation_exits_nonzero_with_rebind_commands(root, server, monkeypatch, capsys):
    sync(root)
    server.api_key = ROTATED
    before = snapshot(root)
    monkeypatch.setattr(sys, "argv", ["n8n-agent", "cloud", "sync", "pull", "--write", "--root", str(root), "--profile", "dev",
                                      "--allow-all-scope", "--format", "json"])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    output = capsys.readouterr().out
    report = json.loads(output)
    assert exited.value.code == 1 and report["blocked"] and snapshot(root) == before
    assert report["rebind_required"]["next_steps"][1].startswith("n8n-agent cloud sync rebind --profile dev --remote-project-id p1 --write")
    assert ROTATED not in output and server.host not in output


def test_mcp_sync_routes_rebind_and_rebaseline_without_option_injection(monkeypatch):
    import mcp_server
    captured = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda path, args, cmd: captured.append((path, cmd)) or "ok")
    mcp_server._cloud_sync({"action": "rebind", "from_namespace": "--write", "profile": "dev"})
    assert captured[-1] == ("n8n_cloud/remote_sync.py", ["rebind", "--profile=dev", "--from-namespace=--write"])
    mcp_server._cloud_sync({"action": "rebaseline", "workflow_ids": ["w1", "--force"], "adopt_other_identity": True, "write": True})
    path, cmd = captured[-1]
    assert cmd[0] == "rebaseline" and {"--id=w1", "--id=--force", "--adopt-other-identity", "--write"} <= set(cmd)
    schema = mcp_server.TOOLS["n8n_cloud_sync"].input_schema["properties"]["action"]["enum"]
    assert set(schema) == {"plan", "pull", "rebind", "rebaseline"}
