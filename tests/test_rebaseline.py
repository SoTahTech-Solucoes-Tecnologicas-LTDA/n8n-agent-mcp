"""Bases de projetos de versões anteriores: `cloud sync rebaseline` (fase 2, trilha C).

Registros gravados pela main (227cd92) não têm connection_identity e usam hashes de outra
canonicalização: depois do upgrade todo push ficava bloqueado (missing_sync_base_for_connection)
até um pull, que sobrescreve edições locais. Rebaseline é plano por padrão e só lê o remoto; com
--write grava a base apenas quando o arquivo local é igual ao export que o código atual gravaria.
Diferença vira needs_review sem mudar nada. Arquivos de workflow nunca são gravados.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sys

import pytest
import requests

from common.capabilities import _identity
from common.sync_state import load_state, save_state, state_path, sync_content_hash
from n8n_agent import cli
from n8n_cloud import pull, push, remote_sync
from test_remote_organization_sync import PublicServer, args, project  # noqa: F401 - fixture reutilizada
from test_remote_tree_push_state import edit_local, root, server, set_parameter, sync  # noqa: F401

OPERATIONAL = ["pinData", "staticData"]
MAIN_READ_ONLY = ("id", "versionId", "meta", "active", "tags", "createdAt", "updatedAt")  # 227cd92: READ_ONLY_TOP_LEVEL


def main_export(remote):
    """Arquivo gravado por `cloud pull <id>` na main (227cd92): clean_workflow_payload sem --keep-meta."""
    payload = copy.deepcopy(remote)
    for key in MAIN_READ_ONLY:
        payload.pop(key, None)
    settings = payload.get("settings")
    if isinstance(settings, dict):
        settings.pop("binaryMode", None)
        if not settings:
            payload.pop("settings")
    return payload


def main_hash(payload):
    """canonical_hash da main: só ordenação de chaves (incomparável com o hash atual)."""
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    """Projeto criado pela main: layout flat, profile default e estado sem connection_identity."""
    for key in ("N8N_API_KEY", "N8N_HOST", "N8N_API_URL", "N8N_MCP_URL", "N8N_MCP_TOKEN",
                "N8N_AGENT_ROOT", "N8N_AGENT_LOCAL_ONLY", "N8N_AGENT_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    for key, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(key, str(tmp_path / folder))
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("rede inesperada"))
    server = PublicServer()
    for field in OPERATIONAL:
        server.workflows["w2"].pop(field)  # w2 sem dados operacionais; w1 com pinData/staticData
    root = tmp_path / "legacy-consumer"
    (root / "n8n-workflows").mkdir(parents=True)
    config = {"version": 1, "activeProfile": "default", "workflowsDir": "n8n-workflows", "sync": {"layout": "flat", "pathRules": []},
              "cloudScope": {"mode": "manifest", "tags": [], "nameRegex": None, "workflowIds": ["w1", "w2"], "includeInactive": True},
              "profiles": {"default": {}}}
    (root / "n8n-agent.json").write_text(json.dumps(config, indent=2))
    records = {}
    for workflow_id, name in (("w1", "demo"), ("w2", "root")):
        payload = main_export(server.workflows[workflow_id])
        (root / "n8n-workflows" / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        records[workflow_id] = {"id": workflow_id, "name": server.workflows[workflow_id]["name"], "file": f"n8n-workflows/{name}.json",
                                "remote_updatedAt": None, "remote_hash": main_hash(payload), "local_hash": main_hash(payload),
                                "last_seen_at": "2026-11-20T10:00:00+00:00"}
    old_state = root / ".n8n-agent" / "state" / "default.json"  # caminho da main, sem digest do profile
    old_state.parent.mkdir(parents=True)
    old_state.write_text(json.dumps({"version": 1, "profile": "default", "workflows": records,
                                     "updatedAt": "2026-11-20T10:00:00+00:00"}, indent=2) + "\n")
    for module in (pull, push, remote_sync):
        monkeypatch.setattr(module, "build_client", lambda _args: server)
    return root, server


def rebaseline(root, *extra, profile="default"):
    return remote_sync.collect_payload(args(remote_sync, root, "rebaseline", *extra, profile=profile))


def by_id(report):
    return {entry["id"]: entry for entry in report["actions"]}


def tree(root):
    """Arquivos de workflow (bytes) sob workflowsDir."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted((root / "n8n-workflows").rglob("*.json"))}


def mutations(server):
    return [call for call in server.calls if call[0] != "GET"]


def push_file(root, path, *extra, profile="default"):
    return push.collect_payload(args(push, root, str(path), *extra, profile=profile))


def test_main_era_bases_are_rebaselined_without_pull_and_push_keeps_local_edit(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"
    files_before = tree(root)
    blocked = push_file(root, demo, "--id", "w1")
    # Situação de partida (13f7f08): base sem conexão bloqueia todo push até um pull.
    assert (blocked["pushed"], blocked["reason"]) == (False, "missing_sync_base_for_connection")
    assert "cloud sync rebaseline" in blocked["next_step"]
    state_before = load_state(root, "default")

    planned = rebaseline(root)
    assert planned["dry_run"] and planned["written"] == 0 and planned["complete"] and planned["needs_review"] == 0
    assert {wid: entry["action"] for wid, entry in by_id(planned).items()} == {"w1": "rebaseline", "w2": "rebaseline"}
    assert {entry["previous"] for entry in planned["actions"]} == {"missing_identity"}
    assert load_state(root, "default") == state_before and tree(root) == files_before

    applied = rebaseline(root, "--write")
    assert (applied["dry_run"], applied["written"], applied["needs_review"]) == (False, 2, 0)
    assert {wid: entry["action"] for wid, entry in by_id(applied).items()} == {"w1": "rebased", "w2": "rebased"}
    identity = _identity(server, "default", root)
    records = load_state(root, "default")["workflows"]
    # Fase 3: pinData/staticData do arquivo da main ficam fora da base (antes: ignored=[] e remote_hash cobrindo o runtime).
    for workflow_id, name, ignored in (("w1", "demo", OPERATIONAL), ("w2", "root", [])):
        local = json.loads((root / "n8n-workflows" / f"{name}.json").read_text())
        record = records[workflow_id]
        assert (record["connection_identity"], record["ignored_operational_fields"]) == (identity, ignored)
        assert record["remote_hash"] == sync_content_hash(server.workflows[workflow_id], ignored)
        assert record["local_hash"] == sync_content_hash(local)
        assert record["file"] == f"n8n-workflows/{name}.json" and record["remote_updatedAt"] == server.workflows[workflow_id].get("updatedAt")
    assert tree(root) == files_before and not mutations(server)
    assert rebaseline(root)["actions"] == []  # bases já válidas não são reapresentadas

    edit_local(demo, set_parameter(kept_local_edit=True))
    assert push_file(root, demo, "--id", "w1")["reason"] == "operational_field_requires_explicit_sync_base"  # snapshot antigo
    edit_local(demo, lambda data: [data.pop(field) for field in OPERATIONAL])  # como indica o next_step
    pushed = push_file(root, demo, "--id", "w1")
    assert (pushed["pushed"], pushed["draft_state"]) == (True, "saved")
    assert server.workflows["w1"]["nodes"][0]["parameters"] == {"kept_local_edit": True}
    assert json.loads(demo.read_text())["nodes"][0]["parameters"] == {"kept_local_edit": True}
    assert server.workflows["w1"]["staticData"] == {"counter": 1}  # runtime remoto preservado


def test_locally_edited_main_era_file_needs_review_and_nothing_changes(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"
    edit_local(demo, set_parameter(pending_edit=True))
    server.workflows["w1"]["name"] = "Demo (UI)"  # fase 3: só o lado local mudado tem base comprovada; aqui os dois mudaram
    files_before, original = tree(root), load_state(root, "default")["workflows"]["w1"]
    report = rebaseline(root, "--write")
    entries = by_id(report)
    assert (entries["w1"]["action"], entries["w1"]["reason"]) == ("needs_review", "content_differs")
    assert entries["w2"]["action"] == "rebased" and report["needs_review"] == 1 and report["written"] == 1
    assert any("--against" in step for step in report["next_steps"])
    assert not any(re.search(r"cloud push[^`]*--force", step) for step in report["next_steps"])  # fase 3: nunca recomenda --force
    assert load_state(root, "default")["workflows"]["w1"] == original and tree(root) == files_before
    blocked = push_file(root, demo, "--id", "w1")
    assert (blocked["pushed"], blocked["reason"]) == (False, "missing_sync_base_for_connection")
    assert not mutations(server)


def test_stale_operational_snapshot_is_flagged_and_removing_it_allows_rebaseline(legacy):
    root, server = legacy
    demo = root / "n8n-workflows" / "demo.json"
    server.workflows["w1"]["staticData"]["counter"] = 2  # runtime avançou depois do pull antigo
    report = rebaseline(root)
    # Fase 3: o snapshot fica fora da base (antes: needs_review/operational_data_differs); o arquivo é sinalizado.
    assert (by_id(report)["w1"]["action"], by_id(report)["w1"]["operational_fields"]) == ("rebaseline", OPERATIONAL)
    assert any("pinData" in step for step in report["next_steps"])
    edit_local(demo, lambda data: [data.pop(field) for field in OPERATIONAL])  # o pull atual não exporta esses campos
    applied = rebaseline(root, "--write")
    assert by_id(applied)["w1"]["action"] == "rebased"
    assert load_state(root, "default")["workflows"]["w1"]["ignored_operational_fields"] == OPERATIONAL
    edit_local(demo, set_parameter(changed=True))
    assert push_file(root, demo, "--id", "w1")["pushed"]
    assert server.workflows["w1"]["staticData"] == {"counter": 2}  # snapshot remoto preservado


def test_rebaseline_ignores_cloud_scope_but_respects_remote_selection_guards(legacy):
    root, server = legacy
    config_path = root / "n8n-agent.json"
    config = json.loads(config_path.read_text())

    def configure(**changes):
        config.update(changes)
        config_path.write_text(json.dumps(config))

    # Fase 3: só registros já rastreados, sem exportar nem gravar no remoto; cloudScope vazio, mode=all ou parcial não
    # bloqueia nem filtra o lote (antes: 'cloudScope vazio', exigência de --allow-all-scope e out_of_scope).
    for scope in ({"mode": "manifest"}, {"mode": "all"}, {"mode": "manifest", "workflowIds": ["w2"]}):
        configure(cloudScope=scope)
        assert {wid: entry["action"] for wid, entry in by_id(rebaseline(root)).items()} == {"w1": "rebaseline", "w2": "rebaseline"}
    assert {e["action"] for e in rebaseline(root, "--allow-all-scope")["actions"]} == {"rebaseline"}  # aceita, sem efeito
    # Seleção remota do profile (projeto p2 não contém w1): nem lote nem --id leem fora dela.
    configure(cloudScope={"mode": "manifest", "workflowIds": ["w1"]}, profiles={"default": {"remote": {"projectId": "p2"}}})
    server.calls.clear()
    assert by_id(rebaseline(root))["w1"]["action"] == "out_of_selection"
    with pytest.raises(ValueError, match="ID não pertence"):
        rebaseline(root, "--id", "w1")
    assert not any(endpoint == "/workflows/w1" for _, endpoint, _ in server.calls)  # detalhe fora da seleção nunca lido
    configure(profiles={"default": {}})
    unitary = rebaseline(root, "--id", "w1", "--write")  # unitário: guarda do pull por ID, sem cloudScope
    assert {wid: entry["action"] for wid, entry in by_id(unitary).items()} == {"w1": "rebased"}
    assert "connection_identity" not in load_state(root, "default")["workflows"]["w2"]  # só o ID pedido
    with pytest.raises(ValueError, match="não rastreado"):
        rebaseline(root, "--id", "w3")
    assert not mutations(server)


def test_flat_layout_key_rotation_requires_explicit_adoption(legacy):
    root, server = legacy
    path = pull.collect_payload(args(pull, root, "w1", "--path", "n8n-workflows/demo.json", profile="default"))["path"]
    files_before = tree(root)
    server.api_key = "rotated-synthetic-key"
    assert push_file(root, path)["reason"] == "missing_sync_base_for_connection"
    report = rebaseline(root, "--write")
    assert (by_id(report)["w1"]["action"], report["written"]) == ("other_identity", 1)  # w2 (main) é rebaselined
    assert any("--adopt-other-identity" in step for step in report["next_steps"])
    adopted = rebaseline(root, "--adopt-other-identity", "--write")
    assert (by_id(adopted)["w1"]["action"], by_id(adopted)["w1"]["previous"]) == ("rebased", "other_identity")
    assert load_state(root, "default")["workflows"]["w1"]["connection_identity"] == _identity(server, "default", root)
    edit_local(path, set_parameter(after_rotation=True))
    assert push_file(root, path)["pushed"]
    assert set(tree(root)) == set(files_before)  # sem cópia paralela com sufixo


def test_rebaselined_main_era_files_are_adopted_by_remote_tree_without_duplicates(legacy):
    root, server = legacy
    assert rebaseline(root, "--write")["written"] == 2
    config = json.loads((root / "n8n-agent.json").read_text())
    config["sync"]["layout"] = "remote_tree"
    config["profiles"]["default"] = {"remote": {"projectId": "p1"}}
    (root / "n8n-agent.json").write_text(json.dumps(config))
    result = remote_sync.collect_payload(args(remote_sync, root, "pull", "--write", profile="default"))
    assert (result["conflicts"], result["complete"], result["written"]) == (0, True, 2)
    assert {a["id"]: a["from"] for a in result["actions"]} == {"w1": "n8n-workflows/demo.json", "w2": "n8n-workflows/root.json"}
    files = sorted(tree(root))
    assert len(files) == 2 and not (root / "n8n-workflows" / "demo.json").exists()
    assert not mutations(server)


def test_tree_records_without_base_are_rebaselined_and_orphans_need_rebind(root, server):
    first = sync(root)
    state = load_state(root, "dev")
    for record in (state["workflows"]["w1"], state["tree_namespaces"][first["namespace"]]["workflows"]["w1"]):
        for field in ("remote_hash", "local_hash"):
            record.pop(field)
    save_state(root, state, "dev")
    path = root / state["workflows"]["w1"]["file"]
    assert push_file(root, path, profile="dev")["reason"] == "missing_sync_base_for_connection"
    applied = rebaseline(root, "--allow-all-scope", "--write", profile="dev")
    entry = by_id(applied)["w1"]
    assert (entry["action"], entry["layout"], entry["previous"]) == ("rebased", "remote_tree", "missing_hash")
    state = load_state(root, "dev")
    tracked = state["tree_namespaces"][first["namespace"]]["workflows"]["w1"]
    assert state["workflows"]["w1"] == tracked and tracked["local_hash"] == sync_content_hash(json.loads(path.read_text()))
    assert tracked["remote_hash"] == sync_content_hash(server.workflows["w1"], OPERATIONAL)
    edit_local(path, set_parameter(changed=True))
    assert push_file(root, path, profile="dev")["pushed"]
    server.api_key = "rotated-synthetic-key"
    before = state_path(root, "dev").read_bytes()
    report = rebaseline(root, "--allow-all-scope", "--write", profile="dev")
    assert by_id(report)["w1"]["action"] == "rebind_required" and report["written"] == 0
    assert any("cloud sync rebind" in step for step in report["next_steps"])
    assert state_path(root, "dev").read_bytes() == before


def test_cli_routes_rebaseline_and_signals_review_without_echoing_secrets(legacy, monkeypatch, capsys):
    root, server = legacy
    edit_local(root / "n8n-workflows" / "demo.json", set_parameter(pending_edit=True))
    server.workflows["w1"]["name"] = "Demo (UI)"  # fase 3: edição só local com remoto inalterado não é mais needs_review
    monkeypatch.setattr(sys, "argv", ["n8n-agent", "cloud", "sync", "rebaseline", "--root", str(root),
                                      "--profile", "default", "--format", "json"])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    output = capsys.readouterr().out
    assert exited.value.code == 1  # needs_review exige atenção
    report = json.loads(output)
    assert (report["action"], report["dry_run"], report["needs_review"], report["counts"]) == (
        "rebaseline", True, 1, {"needs_review": 1, "rebaseline": 1})
    assert server.api_key not in output and _identity(server, "default", root) not in output
    with pytest.raises(SystemExit, match="não se aplica"):
        monkeypatch.setattr(sys, "argv", ["n8n-agent", "cloud", "sync", "rebaseline", "--root", str(root), "--force"])
        cli.main()
