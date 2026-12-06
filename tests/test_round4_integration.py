"""Integração da última rodada: migrate coerente com o vínculo explícito de chave antiga, arquivo de sync compartilhado
apontado pelo migrate, registro de cliente recusado no setup com motivo claro e .env protegido no Claude Code."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_migrate import checks, project, run, sandbox, write_json, write_store  # noqa: E402,F401
from common.project_config import CredentialSecurityError, connection_credentials, resolve_project_credentials, secret_store_path  # noqa: E402
from common.sync_state import state_path  # noqa: E402


def test_legacy_key_is_reported_once_and_bound_by_migrate(sandbox):
    root = project(sandbox / "repos")  # host https://n8n.example.test só no n8n-agent.json, como a 227cd92 gravava
    write_store({"version": 1, "projects": {"legado-id": {"root": str(root), "profiles": {"prod": {"api_key": "synthetic-legacy-key"}}}}, "instances": {}})
    assert resolve_project_credentials(root)["legacy_unbound"]
    with pytest.raises(CredentialSecurityError, match="ainda não tem host vinculado"):
        connection_credentials(root)
    found = checks(run("--root", root, "--include-personal-store"))
    assert found["store_pessoal_projeto"]["status"] == "migrate" and "será vinculada a https://n8n.example.test" in found["store_pessoal_projeto"]["details"][0]
    assert found["vinculo_chave_host"]["status"] == "ok"  # a mesma recusa não aparece duas vezes, nem como decisão manual
    run("--root", root, "--apply", "--include-personal-store")
    resolved = resolve_project_credentials(root)
    assert resolved["host_binding"] == "bound" and resolved["blocked"] is None
    assert "synthetic-legacy-key" not in json.dumps(found)


def test_legacy_instance_key_stays_manual_with_the_instance_command(sandbox):
    root = project(sandbox / "repos", host=None)
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"] = {"credentialRef": "acme", "host": "https://n8n.example.test"}
    write_json(root / "n8n-agent.json", config)
    write_store({"version": 1, "projects": {}, "instances": {"acme": {"api_key": "synthetic-instance-key"}}})
    found = checks(run("--root", root, "--include-personal-store"))["vinculo_chave_host"]
    assert found["status"] == "manual" and any("--instance acme --host URL --no-link" in item for item in found["details"])
    assert "synthetic-instance-key" not in json.dumps(found)


def test_migrate_points_sync_files_shared_by_two_workflows(sandbox):
    root = project(sandbox / "repos")
    write_json(state_path(root, "prod"), {"version": 1, "profile": "prod", "workflows": {
        "w2": {"id": "w2", "file": "n8n-workflows/a.json", "remote_hash": "h", "connection_identity": "c"},
        "w7": {"id": "w7", "file": "n8n-workflows/a.json", "remote_hash": "h", "connection_identity": "c"}}})
    found = checks(run("--root", root))["estado_sync_identidade"]
    assert found["status"] == "manual" and "compartilhado" in found["summary"]
    assert found["details"] == ["profile prod: n8n-workflows/a.json é o arquivo de 2 workflows (w2, w7); o conteúdo é de um só deles"]
    assert "cloud pull ID --path" in found["hint"] and "rebaseline --write" in found["hint"]


def test_setup_reports_refused_client_registration_with_its_reason(tmp_path, monkeypatch):
    from test_project_setup import run as run_setup
    from n8n_project import setup
    home = tmp_path / "home"
    home.mkdir()
    for name, value in (("HOME", home), ("XDG_CONFIG_HOME", tmp_path / "config"), ("XDG_CACHE_HOME", tmp_path / "cache")):
        monkeypatch.setenv(name, str(value))
    for key in ("N8N_API_KEY", "N8N_HOST", "N8N_API_URL", "N8N_AGENT_ROOT", "N8N_AGENT_LOCAL_ONLY"):
        monkeypatch.delenv(key, raising=False)
    store = secret_store_path()
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps({"projects": {}, "instances": {"x": {"host": "https://h.test", "api_key": "synthetic-store-secret"}}}))
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".mcp.json").symlink_to(store)  # config do cliente ligada ao store pessoal
    with pytest.raises(setup.SetupError, match=r"Registro do cliente claude recusado: .*área de segredos") as error:
        run_setup({"root": str(root), "local_only": True, "clients": ["claude"]})
    assert "synthetic-store-secret" not in str(error.value)
    assert (root / ".mcp.json").is_symlink() and "synthetic-store-secret" in store.read_text()


def test_protect_secrets_denies_env_files(tmp_path, monkeypatch):
    from n8n_project.registration import protection_rules
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    rules = protection_rules(tmp_path / "home")
    assert {"Read(//**/.env)", "Edit(//**/.env)"} <= set(rules["deny"])
