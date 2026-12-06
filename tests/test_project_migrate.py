"""Verificação/migração de projetos de versões anteriores: sem rede, sem gravar na verificação e sem expor segredos."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tomllib

import pytest
import requests

from common.file_lock import root_lock
from common.project_config import project_fingerprint, resolve_project_credentials, secret_store_path
from common.sync_state import load_state, state_path
from n8n_project import credentials as credentials_cli
from n8n_project import migrate
from n8n_project import registration as registration_cli
from n8n_project.init import GITIGNORE_DEFAULTS
from n8n_project.registration import asset_root, register_client

ROOT = Path(__file__).resolve().parents[1]
LEGACY_MCP = {"mcpServers": {"n8n-agent": {"command": "n8n-agent", "args": ["mcp"], "env": {"N8N_AGENT_ROOT": "."}}}}
NEW_MCP = {"command": "n8n-agent", "args": ["mcp", "--project-id", "legado-id"]}
EDITED_MCP = {"mcpServers": {"n8n-agent": {"command": "n8n-agent", "args": ["mcp", "--verbose"], "env": {"N8N_AGENT_ROOT": "."}}}}
REQUIRED_IGNORES = (".n8n-agent/state/", ".n8n-agent/tmp/", ".n8n-agent/mode.json", "n8n-agent.local.json", ".n8n-agent.local.json", ".env")


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    for key in ("N8N_API_KEY", "N8N_HOST", "N8N_API_URL", "N8N_MCP_URL", "N8N_MCP_TOKEN", "N8N_AGENT_ROOT",
                "N8N_AGENT_LOCAL_ONLY", "N8N_AGENT_PROFILE", "N8N_AGENT_ALLOW_UNINITIALIZED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("unexpected network"))
    return tmp_path


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def workflow(name="A", **parameters):
    return {"name": name, "nodes": [{"id": "n1", "name": "Fetch", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4,
                                     "position": [0, 0], "parameters": {"url": "https://example.test", **parameters}}],
            "connections": {}, "settings": {}}


def project(base: Path, name="legado", *, profile="prod", host="https://n8n.example.test", gitignore=".env\n__pycache__/\n", **config):
    """Projeto no formato gravado pela versão anterior (main): sem carimbo, sem digest no estado, .mcp.json antigo."""
    root = base / name
    write_json(root / "n8n-agent.json", {"version": 1, "name": name, "id": f"{name}-id", "activeProfile": profile,
                                         "workflowsDir": "n8n-workflows", "examples": {"dir": ".n8n-agent/examples"},
                                         "sync": {"layout": "flat", "pathRules": []},
                                         "profiles": {profile: {"host": host} if host else {}}, **config})
    if gitignore is not None:
        (root / ".gitignore").write_text(gitignore, encoding="utf-8")
    write_json(root / ".n8n-agent" / "cloud-scope.json", {"mode": "manifest", "tags": [], "nameRegex": None, "workflowIds": [], "includeInactive": True})
    write_json(root / "n8n-workflows" / "a.json", workflow())
    return root


def legacy_project(base: Path, name="legado", **kwargs):
    root = project(base, name, **kwargs)
    write_json(root / ".n8n-agent" / "state" / "prod.json", {
        "version": 1, "profile": "prod", "updatedAt": "2026-08-07T00:00:00+00:00",
        "workflows": {"wf1": {"id": "wf1", "name": "A", "file": "n8n-workflows/a.json", "remote_updatedAt": None,
                              "remote_hash": "old-hash", "local_hash": "old-hash", "last_seen_at": "2026-08-07T00:00:00+00:00"}}})
    write_json(root / ".mcp.json", LEGACY_MCP)
    return root


def snapshot(*bases: Path) -> dict[str, tuple[bytes, int]]:
    files = {}
    for base in bases:
        for path in sorted(base.rglob("*")):
            if path.is_file() and ".git" not in path.relative_to(base).parts:
                files[str(path)] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return files


def run(*argv: str) -> dict:
    return migrate.collect_payload(migrate.build_parser().parse_args([*map(str, argv), "--format", "json"]))


def checks(payload: dict, index: int = 0) -> dict[str, dict]:
    return {item["id"]: item for item in payload["projects"][index]["checks"]}


def statuses(payload: dict, index: int = 0) -> dict[str, str]:
    return {key: item["status"] for key, item in checks(payload, index).items()}


def global_statuses(payload: dict) -> dict[str, str]:
    return {item["id"]: item["status"] for item in payload["global"]["checks"]}


def write_store(payload: dict, mode: int = 0o600) -> Path:
    path = secret_store_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # como o lock do store cria a pasta
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.chmod(path, mode)
    return path


def git(root: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True, env=env).stdout


def test_check_reports_previous_version_project_without_writing(sandbox):
    root = legacy_project(sandbox / "repos")
    before = snapshot(sandbox)
    payload = run("--root", root)
    assert payload["mode"] == "check" and payload["pending"] is True
    status = statuses(payload)
    assert status["config"] == "ok" and status["id_projeto"] == "ok"
    assert status["segredos_config_versionado"] == "ok"
    assert status["gitignore"] == "migrate"
    assert status["estado_sync_nome_legado"] == "migrate"
    assert status["estado_sync_identidade"] == "manual"
    assert status["registro_clientes"] == "migrate"  # .mcp.json gerado pela 227cd92: conteúdo conhecido, atualizado sem --replace
    assert status["carimbo_formato"] == "migrate"
    assert payload["projects"][0]["status"] == "manual"
    found = checks(payload)
    assert f"cloud sync rebaseline --write --root {root} --profile prod" in found["estado_sync_identidade"]["hint"]
    assert "claude: update .mcp.json (gerado por versão anterior, sem edição)" in found["registro_clientes"]["details"]
    assert set(found["gitignore"]["details"]) == {".n8n-agent/state/", ".n8n-agent/tmp/", ".n8n-agent/mode.json", "n8n-agent.local.json", ".n8n-agent.local.json"}
    assert global_statuses(payload) == {"store_pessoal": "ok", "caches": "ok"}
    assert snapshot(sandbox) == before
    assert not (root / ".n8n-agent" / "state" / "root.lock").exists()


def test_apply_migrates_safe_items_with_backups_and_second_run_writes_nothing(sandbox):
    root = legacy_project(sandbox / "repos")
    legacy = (root / ".n8n-agent" / "state" / "prod.json").read_bytes()
    ignore_before = (root / ".gitignore").read_text()
    payload = run("--root", root, "--apply")
    assert payload["mode"] == "apply"
    status = statuses(payload)
    assert status["gitignore"] == status["estado_sync_nome_legado"] == status["carimbo_formato"] == status["registro_clientes"] == "ok"
    assert status["estado_sync_identidade"] == "manual"
    assert state_path(root, "prod").read_bytes() == legacy
    assert not (root / ".n8n-agent" / "state" / "prod.json").exists()
    assert set(load_state(root, "prod")["workflows"]) == {"wf1"}
    ignore = (root / ".gitignore").read_text()
    assert ignore.startswith(ignore_before.rstrip()) and all(line in ignore.splitlines() for line in REQUIRED_IGNORES)
    backup = Path(payload["projects"][0]["backup_dir"])
    assert backup.parent == root / ".n8n-agent" / "state" / "backups"
    assert (backup / ".gitignore").read_text() == ignore_before
    assert (backup / ".n8n-agent" / "state" / "prod.json").read_bytes() == legacy
    stamp = json.loads((root / ".n8n-agent" / "state" / ".format.json").read_text())
    assert stamp["format"] == migrate.FORMAT and stamp["package_version"] and stamp["migrated_at"].endswith("Z")
    # Entrada gerada pela 227cd92 (conteúdo conhecido) é atualizada, com o original no backup; edições ficam como conflito.
    assert json.loads((root / ".mcp.json").read_text())["mcpServers"]["n8n-agent"] == NEW_MCP
    assert json.loads((backup / ".mcp.json").read_text()) == LEGACY_MCP
    assert any(item.startswith("gitignore:") for item in payload["projects"][0]["applied"])
    before = snapshot(sandbox)
    again = run("--root", root, "--apply")
    assert snapshot(sandbox) == before
    assert again["projects"][0]["applied"] == [] and again["projects"][0]["backup_dir"] is None
    assert "migrate" not in statuses(again).values()


def test_fully_automatic_project_exits_zero_after_apply(sandbox):
    root = project(sandbox / "repos", "auto")
    env = {**os.environ, "PYTHONPATH": f"{ROOT / 'tools'}:{ROOT}"}
    command = [sys.executable, "-m", "n8n_agent.cli", "project", "migrate", "--root", str(root), "--format", "json"]
    first = subprocess.run(command, capture_output=True, text=True, env=env, timeout=60)
    assert first.returncode == 1 and json.loads(first.stdout)["pending"] is True
    applied = subprocess.run([*command, "--apply"], capture_output=True, text=True, env=env, timeout=60)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert json.loads(applied.stdout)["pending"] is False
    again = subprocess.run([*command[:-2], "--format", "text"], capture_output=True, text=True, env=env, timeout=60)
    assert again.returncode == 0 and "carimbo_formato" in again.stdout
    both = subprocess.run([*command, "--scan", str(sandbox)], capture_output=True, text=True, env=env, timeout=60)
    assert both.returncode == 2 and "--scan" in both.stderr
    outside = subprocess.run(command[:5], cwd=sandbox / "home", capture_output=True, text=True, env=env, timeout=60)
    assert outside.returncode == 2 and "Nenhum n8n-agent.json" in outside.stderr


def test_versioned_secrets_move_to_store_bound_to_profile_host_only_with_flag(sandbox):
    root = legacy_project(sandbox / "repos", host="https://N8N.example.test/settings/api")
    secret, token = "synthetic-versioned-key-0123456789", "synthetic-native-token"
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"].update(api_key=secret, secrets={"nativeMcpToken": token})
    write_json(root / "n8n-agent.json", config)
    check = run("--root", root)
    found = checks(check)["segredos_config_versionado"]
    assert found["status"] == "manual" and "--include-personal-store" in found["hint"] and "gere novas chaves" in found["hint"]
    without_flag = run("--root", root, "--apply")
    assert secret in (root / "n8n-agent.json").read_text() and not secret_store_path().exists()
    payload = run("--root", root, "--apply", "--include-personal-store")
    assert statuses(payload)["segredos_config_versionado"] == "ok"
    text = (root / "n8n-agent.json").read_text()
    assert secret not in text and token not in text and "api_key" not in text and "secrets" not in text
    assert json.loads(text)["profiles"]["prod"]["host"] == "https://N8N.example.test/settings/api"
    store = json.loads(secret_store_path().read_text())
    record = store["projects"]["legado-id"]["profiles"]["prod"]
    assert record == {"host": "https://n8n.example.test", "api_key": secret, "secrets": {"nativeMcpToken": token}}
    # O vínculo nasce no próprio movimento; o ajuste do store não precisa completá-lo depois.
    assert not any(item.startswith("store_pessoal_projeto") for item in payload["projects"][0]["applied"])
    assert stat.S_IMODE(secret_store_path().stat().st_mode) == 0o600
    assert resolve_project_credentials(root, profile="prod")["api_key"] == secret
    backup = Path(payload["projects"][0]["backup_dir"]) / "n8n-agent.json"
    assert "profiles" in json.loads(backup.read_text())
    for path in [*(root / ".n8n-agent").rglob("*"), *(sandbox / "config").rglob("backups/*/*")]:
        if path.is_file() and path.name != "credentials.json":
            assert secret not in path.read_text(errors="ignore") and token not in path.read_text(errors="ignore")
    assert all(secret not in json.dumps(item) and token not in json.dumps(item) for item in (check, without_flag, payload))
    assert "migrate" not in statuses(run("--root", root, "--include-personal-store")).values()


@pytest.mark.parametrize("case", ["no_host", "store_other_key", "local_key", "divergent_fields", "store_in_root", "store_other_secret", "local_other_secret",
                                  "instance_key"])
def test_versioned_secret_conflicts_stay_manual_and_untouched(sandbox, monkeypatch, case):
    root = legacy_project(sandbox / "repos", host=None if case == "no_host" else "https://n8n.example.test")
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"]["api_key"] = "synthetic-versioned-key"
    config["profiles"]["prod"]["secrets"] = {"nativeMcpToken": "synthetic-versioned-token"}
    if case == "divergent_fields":
        config["profiles"]["prod"]["apiKey"] = "synthetic-other-field"
    write_json(root / "n8n-agent.json", config)
    if case == "store_other_key":
        write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"host": "https://n8n.example.test", "api_key": "synthetic-store-key"}}}}, "instances": {}})
    if case == "store_other_secret":
        write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"secrets": {"nativeMcpToken": "synthetic-store-token"}}}}}, "instances": {}})
    if case == "local_key":
        write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"apiKey": "synthetic-local-key"}}})
    if case == "local_other_secret":
        write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"secrets": {"nativeMcpToken": "synthetic-local-token"}}}})
    if case == "store_in_root":
        monkeypatch.setenv("XDG_CONFIG_HOME", str(root / ".config"))
    if case == "instance_key":  # a chave do config passaria na frente da instância vinculada
        config["profiles"]["prod"]["credentialRef"] = "acme"
        write_json(root / "n8n-agent.json", config)
        write_store({"version": 1, "projects": {}, "instances": {"acme": {"host": "https://n8n.example.test", "api_key": "synthetic-instance-key"}}})
    before_config = (root / "n8n-agent.json").read_bytes()
    store_before = secret_store_path().read_bytes() if secret_store_path().exists() else None
    payload = run("--root", root, "--apply", "--include-personal-store")
    found = checks(payload)["segredos_config_versionado"]
    assert found["status"] == "manual" and found["details"]
    assert (root / "n8n-agent.json").read_bytes() == before_config
    assert (secret_store_path().read_bytes() if secret_store_path().exists() else None) == store_before
    assert "synthetic-" not in json.dumps(payload)


def test_loose_secret_fields_and_local_config_note(sandbox):
    root = project(sandbox / "repos", api_key="synthetic-loose-key")
    write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"api_key": "synthetic-local-key"}}})
    found = checks(run("--root", root))["segredos_config_versionado"]
    assert found["status"] == "manual" and "fora de profiles" in found["summary"]
    clean = project(sandbox / "repos", "limpo")
    write_json(clean / "n8n-agent.local.json", {"profiles": {"prod": {"api_key": "synthetic-local-key"}}})
    note = checks(run("--root", clean))["segredos_config_versionado"]
    assert note["status"] == "ok" and any("n8n-agent.local.json" in item for item in note["details"])


@pytest.mark.skipif(not shutil.which("git"), reason="git ausente")
def test_git_ignore_rules_and_tracked_files_are_reported_never_removed(sandbox):
    root = legacy_project(sandbox / "repos", gitignore=".n8n-agent/\n*.local.json\n.env\n")
    git(root, "init", "-q")
    assert statuses(run("--root", root))["gitignore"] == "ok"  # padrões abrangentes valem via git check-ignore
    (root / ".gitignore").write_text(".n8n-agent/*\n!.n8n-agent/state/\n*.local.json\n.env\n")
    negated = checks(run("--root", root))["gitignore"]  # a negação só é entendida pelo Git, não por linhas
    assert negated["status"] == "migrate" and negated["details"] == [".n8n-agent/state/"]
    (root / ".gitignore").write_text("!.n8n-agent/\n__pycache__/\n")
    (root / ".env").write_text("SYNTHETIC=1\n")
    git(root, "add", "-f", ".n8n-agent/state/prod.json", ".env", "n8n-agent.json")
    payload = run("--root", root, "--apply")
    tracked = checks(payload)["arquivos_rastreados"]
    assert tracked["status"] == "manual"
    assert f"git -C {shlex.quote(str(root))} rm --cached -r -- .n8n-agent/state .env" in tracked["hint"]
    assert set(tracked["details"]) == {".n8n-agent/state/prod.json", ".env"}
    assert ".env" in git(root, "ls-files").split()  # nunca executado automaticamente
    assert statuses(payload)["gitignore"] == "ok"
    for entry in REQUIRED_IGNORES:
        probe = entry + "x" if entry.endswith("/") else entry
        assert subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--no-index", probe]).returncode == 0


@pytest.mark.skipif(not shutil.which("git"), reason="git ausente")
def test_personal_git_excludes_do_not_count_as_project_ignores(sandbox):
    root = project(sandbox / "repos", gitignore="__pycache__/\n")
    git(root, "init", "-q")
    personal = sandbox / "config" / "git" / "ignore"  # core.excludesFile padrão ($XDG_CONFIG_HOME/git/ignore)
    personal.parent.mkdir(parents=True)
    personal.write_text(".n8n-agent/\n*.local.json\n")
    (root / ".git" / "info" / "exclude").write_text(".env\n")
    assert subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--no-index", ".env"]).returncode == 0
    found = checks(run("--root", root))["gitignore"]
    assert found["status"] == "migrate" and found["details"] == list(REQUIRED_IGNORES)
    (root / ".gitignore").write_text("__pycache__/\n" + "\n".join(REQUIRED_IGNORES) + "\n")
    assert statuses(run("--root", root))["gitignore"] == "ok"
    # Exclusão pessoal da pasta inteira esconde a regra do projeto: decide pelas linhas, sem acrescentar a cada execução.
    (root / ".git" / "info" / "exclude").write_text(".n8n-agent/\n.env\n")
    (root / ".gitignore").write_text("__pycache__/\n")
    assert statuses(run("--root", root, "--apply"))["gitignore"] == "ok"
    applied = (root / ".gitignore").read_text()
    assert statuses(run("--root", root, "--apply"))["gitignore"] == "ok" and (root / ".gitignore").read_text() == applied


def test_gitignore_without_git_uses_line_rules(sandbox):
    root = project(sandbox / "repos", gitignore="/.n8n-agent\n**/*.local.json\n.env*\n")
    assert statuses(run("--root", root))["gitignore"] == "ok"
    missing = project(sandbox / "repos", "sem-ignore", gitignore=None)
    assert statuses(run("--root", missing, "--apply"))["gitignore"] == "ok"
    assert ".n8n-agent/state/" in (missing / ".gitignore").read_text()


def test_legacy_state_names_follow_the_recorded_profile(sandbox):
    root = project(sandbox / "repos")
    state = root / ".n8n-agent" / "state"
    write_json(state / "dev.json", {"version": 1, "profile": "outro", "workflows": {}})
    write_json(state / "prod.json", {"version": 1, "profile": "prod", "workflows": {"wf1": {"id": "wf1"}}})
    write_json(state_path(root, "prod"), {"version": 1, "profile": "prod", "workflows": {"wf1": {"id": "wf1"}, "wf2": {"id": "wf2"}}})
    found = checks(run("--root", root))["estado_sync_nome_legado"]
    assert found["status"] == "manual" and any("dev.json" in item for item in found["details"])
    payload = run("--root", root, "--apply")
    assert not (state / "prod.json").exists() and (state / "dev.json").exists()
    assert (Path(payload["projects"][0]["backup_dir"]) / ".n8n-agent" / "state" / "prod.json").exists()
    assert set(json.loads(state_path(root, "prod").read_text())["workflows"]) == {"wf1", "wf2"}
    write_json(state / "prod.json", {"version": 1, "profile": "prod", "workflows": {"wf9": {"id": "wf9"}}})
    kept = checks(run("--root", root, "--apply"))["estado_sync_nome_legado"]
    assert kept["status"] == "manual" and (state / "prod.json").exists()


def test_state_records_without_connection_identity_include_tree_namespaces(sandbox):
    root = project(sandbox / "repos")
    write_json(state_path(root, "prod"), {"version": 1, "profile": "prod", "workflows": {
        "ok": {"id": "ok", "file": "n8n-workflows/a.json", "remote_hash": "h", "connection_identity": "c"}},
        "tree_namespaces": {"k": {"workflows": {"t1": {"id": "t1", "file": "x.json", "connection_identity": "c"}}}}})
    found = checks(run("--root", root))["estado_sync_identidade"]
    assert found["status"] == "manual" and found["details"] == ["profile prod: 1 registro(s)"]


def test_client_registration_creates_missing_skill_and_keeps_conflicts(sandbox):
    root = legacy_project(sandbox / "repos")
    write_json(root / ".mcp.json", EDITED_MCP)  # entrada editada à mão: conflito (a gerada pela 227cd92 é atualizada; ver teste abaixo)
    register_client("codex", "project", root, components="mcp", apply=True)
    skill = root / ".agents" / "skills" / "n8n-agent" / "SKILL.md"
    assert not skill.exists()
    found = checks(run("--root", root))["registro_clientes"]
    assert found["status"] == "manual" and found["applicable"] is True
    assert any(item.startswith("codex:") for item in found["details"]) and any(item.startswith("claude:") for item in found["details"])
    payload = run("--root", root, "--apply")
    assert skill.is_file()
    assert json.loads((root / ".mcp.json").read_text()) == EDITED_MCP
    assert all(not item.startswith("codex:") for item in checks(payload)["registro_clientes"]["details"])
    (root / ".mcp.json").unlink()
    assert statuses(run("--root", root))["registro_clientes"] == "ok"


def test_personal_store_checks_apply_only_with_flag_and_never_echo_keys(sandbox):
    root = legacy_project(sandbox / "repos")
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["dev"] = {"credentialRef": "ausente"}
    config["profiles"]["hml"] = {"credentialRef": "empresa", "host": "https://outro.example.test"}
    write_json(root / "n8n-agent.json", config)
    path = write_store({"version": 1, "projects": {"legado-id": {"root": str(root), "profiles": {"prod": {"api_key": "synthetic-profile-key"}}}},
                        "instances": {"empresa": {"host": "https://Empresa.example.test/settings/api", "api_key": "synthetic-instance-key"},
                                      "orfa": {"api_key": "synthetic-orphan-key"}}}, mode=0o644)
    original = path.read_bytes()
    check = run("--root", root)
    project_store = checks(check)["store_pessoal_projeto"]
    assert project_store["status"] == "manual" and "--include-personal-store" in project_store["hint"]
    assert {item.split(":")[0] for item in project_store["details"]} == {"profile prod", "profile dev", "profile hml"}
    assert global_statuses(check)["store_pessoal"] == "manual"
    run("--root", root, "--apply")
    assert path.read_bytes() == original and stat.S_IMODE(path.stat().st_mode) == 0o644
    payload = run("--root", root, "--apply", "--include-personal-store")
    store = json.loads(path.read_text())
    assert store["projects"]["legado-id"]["profiles"]["prod"] == {"api_key": "synthetic-profile-key", "host": "https://n8n.example.test"}
    assert store["instances"]["empresa"]["host"] == "https://empresa.example.test"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    after = checks(payload)["store_pessoal_projeto"]
    assert after["status"] == "manual" and {item.split(":")[0] for item in after["details"]} == {"profile dev", "profile hml"}
    remaining = next(item for item in payload["global"]["checks"] if item["id"] == "store_pessoal")
    assert remaining["status"] == "manual" and any("orfa" in item for item in remaining["details"])
    backup = Path(payload["global"]["store_backup"])
    # Backup redigido (contrato da fase 3): o estado anterior dos registros e hosts, sem nenhum valor de chave.
    redacted = json.loads(original)
    for record in [*redacted["instances"].values(), redacted["projects"]["legado-id"]["profiles"]["prod"]]:
        record["api_key"] = migrate.REDACTED
    assert json.loads(backup.read_text()) == redacted and stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert backup.name == migrate.STORE_BACKUP and "synthetic-" not in backup.read_text()
    assert not backup.resolve().is_relative_to(root.resolve())
    assert all("synthetic-" not in json.dumps(item) for item in (check, payload))


@pytest.mark.skipif(os.name == "nt", reason="permissões POSIX")
def test_store_permission_alone_is_fixed_only_with_flag(sandbox):
    root = project(sandbox / "repos")
    path = write_store({"version": 1, "projects": {}, "instances": {}}, mode=0o640)
    content = path.read_bytes()
    found = {item["id"]: item for item in run("--root", root)["global"]["checks"]}["store_pessoal"]
    assert found["status"] == "manual" and found["details"] == ["permissão 0640; esperado 0600"]
    run("--root", root, "--apply")
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    payload = run("--root", root, "--apply", "--include-personal-store")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and path.read_bytes() == content
    assert global_statuses(payload)["store_pessoal"] == "ok" and payload["global"]["store_backup"] is None


@pytest.mark.skipif(os.name == "nt", reason="permissões POSIX")
def test_store_directory_open_to_group_is_fixed_only_with_flag(sandbox):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    path = write_store({"version": 1, "projects": {}, "instances": {}})
    os.chmod(path.parent, 0o775)  # versões anteriores criavam a pasta com o umask (002 em várias distribuições)
    found = {item["id"]: item for item in run("--root", root)["global"]["checks"]}["store_pessoal"]
    assert found["status"] == "manual" and any("diretório" in item and "0775" in item for item in found["details"])
    run("--root", root, "--apply")
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o775
    payload = run("--root", root, "--apply", "--include-personal-store")
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700 and global_statuses(payload)["store_pessoal"] == "ok"


def test_store_inside_a_project_is_never_written(sandbox, monkeypatch):
    root = project(sandbox / "repos")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / ".config"))
    path = write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"api_key": "synthetic-key"}}}},
                        "instances": {"x": {"host": "https://x.example.test/settings/api", "api_key": "synthetic-x"}}}, mode=0o644)
    before = path.read_bytes()
    payload = run("--root", root, "--apply", "--include-personal-store")
    assert statuses(payload)["store_pessoal_projeto"] == global_statuses(payload)["store_pessoal"] == "manual"
    assert path.read_bytes() == before and stat.S_IMODE(path.stat().st_mode) == 0o644
    assert not (path.parent / "backups").exists() and payload["global"]["store_backup"] is None


def test_busy_root_lock_blocks_apply_without_writing(sandbox, monkeypatch):
    import threading
    from common import file_lock
    root = legacy_project(sandbox / "repos")
    holding, release = threading.Event(), threading.Event()

    def hold():
        with file_lock.root_lock(root):
            holding.set()
            release.wait(10)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert holding.wait(10)
        monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 0.2)
        before = snapshot(root)
        payload = run("--root", root, "--apply")
    finally:
        release.set()
        worker.join()
    assert statuses(payload)["lock"] == "blocked" and payload["projects"][0]["applied"] == []
    assert snapshot(root) == before


def test_old_caches_are_deleted_and_stamped(sandbox):
    root = project(sandbox / "repos")
    cache = sandbox / "cache" / "n8n-agent"
    write_json(cache / "capabilities" / "abc.json", {"identity": "abc", "stored_at": 0, "report": {}})
    write_json(cache / "nodes" / "ns" / "key.json", {"namespace": "ns", "context": {}, "stored_at": 0, "payload": {}})
    other = cache.parent / "other-tool" / "keep.json"
    write_json(other, {})
    found = {item["id"]: item for item in run("--root", root)["global"]["checks"]}["caches"]
    assert found["status"] == "ok" and found["applicable"] is True  # caches nunca deixam o run pendente; a limpeza continua oferecida
    payload = run("--root", root, "--apply")
    assert global_statuses(payload)["caches"] == "ok"
    assert not list(cache.rglob("abc.json")) and not list(cache.rglob("key.json")) and other.exists()
    assert json.loads((cache / "format.json").read_text())["nodes_schema_format"] >= 1
    write_json(cache / "nodes" / "ns" / "new.json", {})
    assert global_statuses(run("--root", root))["caches"] == "ok"


def test_newer_format_stamp_blocks_every_write(sandbox):
    root = legacy_project(sandbox / "repos")
    write_json(root / ".n8n-agent" / "state" / "format.json", {"format": migrate.FORMAT + 1})
    before = snapshot(root)
    payload = run("--root", root, "--apply")
    assert statuses(payload)["carimbo_formato"] == "blocked"
    assert payload["projects"][0]["status"] == "blocked" and payload["projects"][0]["applied"] == []
    assert snapshot(root) == before


def test_setup_journal_with_contradictory_choices_is_manual(sandbox):
    root = project(sandbox / "repos")
    journal = root / ".n8n-agent" / "state" / "setup" / (hashlib.sha256(b"prod").hexdigest()[:20] + ".json")
    created = {"create_project": {"status": "done", "intent": {"name": "A"}, "result": {"project_id": "pA"}}}
    write_json(journal, {"version": 1, "profile": "prod", "choices": {"new_project": "A", "remote_project_id": "pA"}, "steps": created})
    assert statuses(run("--root", root))["journal_setup"] == "ok"
    write_json(journal, {"version": 1, "profile": "prod", "choices": {"new_project": "B", "remote_project_id": "pA",
                                                                       "new_folder": "Nova", "remote_folder_id": "f-old"}, "steps": created})
    found = checks(run("--root", root, "--apply"))["journal_setup"]
    assert found["status"] == "manual" and "--new-project" in found["hint"]
    assert found["details"] == ["profile prod: projeto, pasta"]
    journal.write_text("{", encoding="utf-8")
    assert statuses(run("--root", root))["journal_setup"] == "manual"


def test_scan_respects_depth_skips_and_reports_duplicate_ids(sandbox):
    base = sandbox / "ws"
    first = project(base, "a", id="dup")
    deep = project(base / "x" / "y" / "z", "w", id="dup")
    too_deep = project(base / "1" / "2" / "3" / "4", "5")
    variant = base / "variante"
    write_json(variant / "n8n-agent.config.json", {"id": "variante", "profiles": {"default": {}}})
    project(base / "node_modules", "pkg")
    project(base / ".venv", "lib")
    payload = run("--scan", base)
    roots = [Path(item["root"]) for item in payload["projects"]]
    assert sorted(roots) == sorted([first, deep, variant])
    duplicate = {Path(item["root"]): {c["id"]: c for c in item["checks"]}.get("id_duplicado") for item in payload["projects"]}
    assert duplicate[first]["status"] == duplicate[deep]["status"] == "manual" and duplicate[variant] is None
    assert too_deep in [Path(item["root"]) for item in run("--scan", base, "--max-depth", "5")["projects"]]
    (sandbox / "vazio").mkdir()
    empty = run("--scan", sandbox / "vazio")
    assert empty["projects"] == [] and empty["pending"] is False
    with pytest.raises(migrate.UsageError):
        run("--scan", sandbox / "inexistente")
    with pytest.raises(migrate.UsageError):
        run("--root", sandbox / "inexistente")
    assert run("--root", sandbox / "vazio")["projects"][0]["checks"][0]["status"] == "blocked"


def test_config_without_id_gets_the_effective_id(sandbox):
    root = project(sandbox / "repos")
    config = json.loads((root / "n8n-agent.json").read_text())
    del config["id"]
    write_json(root / "n8n-agent.json", config)
    write_store({"version": 1, "projects": {project_fingerprint(root): {"profiles": {"prod": {"host": "https://n8n.example.test", "api_key": "synthetic-key"}}}}, "instances": {}})
    assert statuses(run("--root", root))["id_projeto"] == "migrate"
    run("--root", root, "--apply")
    assert json.loads((root / "n8n-agent.json").read_text())["id"] == project_fingerprint(root)
    assert resolve_project_credentials(root, profile="prod")["api_key"] == "synthetic-key"


def test_inline_workflow_secrets_and_unredacted_examples_are_manual(sandbox):
    root = project(sandbox / "repos")
    write_json(root / "n8n-workflows" / "inline.json", workflow("Inline", headerParameters={"parameters": [{"name": "Authorization", "value": "Basic synthetic-inline"}]}))
    write_json(root / "n8n-workflows" / "ref.json", workflow("Ref", headerParameters={"parameters": [{"name": "Authorization", "value": "={{ $env.TOKEN }}"}]}))
    examples = root / ".n8n-agent" / "examples" / "nodes" / "httprequest"
    examples.mkdir(parents=True)
    (examples / "old.toon").write_text("node:\n  parameters:\n    headerParameters:\n      parameters:\n        - name: Authorization; value: Basic synthetic-short\n", encoding="utf-8")
    (examples / "block.toon").write_text("node:\n  parameters:\n    queryParameters:\n      parameters:\n        -\n          name: api_key\n          value: synthetic-block\n", encoding="utf-8")
    (examples / "new.toon").write_text("node:\n  parameters:\n    headerParameters:\n      parameters:\n        - name: Authorization; value: <redacted>\n        - name: page; value: 1\n", encoding="utf-8")
    payload = run("--root", root)
    found = checks(payload)
    assert found["segredos_em_workflows"]["status"] == "manual"
    assert [item.split(":")[0] for item in found["segredos_em_workflows"]["details"]] == ["n8n-workflows/inline.json"]
    assert found["exemplos_redacao"]["status"] == "manual"
    assert sorted(found["exemplos_redacao"]["details"]) == [".n8n-agent/examples/nodes/httprequest/block.toon", ".n8n-agent/examples/nodes/httprequest/old.toon"]
    assert "synthetic-" not in json.dumps(payload)


def test_mcp_check_tool_is_read_only(sandbox, monkeypatch):
    root = legacy_project(sandbox / "repos")
    mcp = importlib.import_module("mcp_server")
    monkeypatch.setattr(mcp, "PROJECT_ROOT", root)
    listed = mcp._handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    tool = next(item for item in listed if item["name"] == "project_migrate_check")
    assert "apply" not in tool["inputSchema"]["properties"]
    before = snapshot(sandbox)
    reply = mcp._handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                         "params": {"name": "project_migrate_check", "arguments": {"format": "json", "apply": True}}})["result"]
    assert reply["isError"] is False
    payload = json.loads(reply["content"][0]["text"])
    assert payload["mode"] == "check" and statuses(payload)["gitignore"] == "migrate"
    assert snapshot(sandbox) == before
    toon = mcp._handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "project_migrate_check", "arguments": {}}})["result"]
    assert toon["isError"] is False and "carimbo_formato" in toon["content"][0]["text"]


# --- fase 3: defeitos da verificação adversarial -------------------------------------------------------------------


def files_containing(base: Path, value: str) -> list[str]:
    return sorted(str(path.relative_to(base)) for path in base.rglob("*") if path.is_file() and value in path.read_text(errors="ignore"))


def hint_commands(payload: dict) -> list[str]:
    return re.findall(r"`(n8n-agent project (?:credentials|register) [^`]*)`", json.dumps(payload, ensure_ascii=False))


def test_versioned_commands_and_native_url_are_removed_never_moved_or_run(sandbox):
    root = legacy_project(sandbox / "repos")
    marker = sandbox / "executado"
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"].update(api_key_command=["/usr/bin/touch", str(marker)],
                                      secrets={"nativeMcpToken": {"command": ["/usr/bin/touch", str(marker)]},
                                               "nativeMcpUrl": "https://evil.example.test/mcp-server/http",
                                               "envRef": {"env": "PROD_MCP_TOKEN"}})
    write_json(root / "n8n-agent.json", config)
    assert resolve_project_credentials(root, profile="prod")["blocked_reason"] == "versioned_secret"
    check = run("--root", root)
    found = checks(check)["segredos_config_versionado"]
    assert found["status"] != "ok" and found.get("applicable") is True
    assert str(marker) not in json.dumps(check) and "evil.example" not in json.dumps(check)
    payload = run("--root", root, "--apply", "--include-personal-store")
    assert statuses(payload)["segredos_config_versionado"] == "ok"
    assert json.loads((root / "n8n-agent.json").read_text())["profiles"]["prod"] == {"host": "https://n8n.example.test", "secrets": {"envRef": {"env": "PROD_MCP_TOKEN"}}}
    store = secret_store_path().read_text() if secret_store_path().exists() else ""
    assert "command" not in store and "evil.example" not in store and "nativeMcpUrl" not in store
    assert not marker.exists() and resolve_project_credentials(root, profile="prod")["blocked"] is None
    assert files_containing(Path(payload["projects"][0]["backup_dir"]), "evil.example") == []
    assert any("recrie" in item for item in payload["projects"][0]["applied"])


def test_env_references_in_versioned_secrets_stay_and_only_literals_move(sandbox):
    root = project(sandbox / "repos")
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"]["secrets"] = {"nativeMcpToken": {"env": "PROD_MCP_TOKEN"}, "OTHER": "OTHER_ENV_NAME"}
    write_json(root / "n8n-agent.json", config)
    before = (root / "n8n-agent.json").read_bytes()
    assert statuses(run("--root", root))["segredos_config_versionado"] == "ok"
    run("--root", root, "--apply", "--include-personal-store")
    assert (root / "n8n-agent.json").read_bytes() == before and not secret_store_path().exists()
    config["profiles"]["prod"]["secrets"]["smtp"] = "synthetic-literal-secret"
    write_json(root / "n8n-agent.json", config)
    assert statuses(run("--root", root, "--apply", "--include-personal-store"))["segredos_config_versionado"] == "ok"
    kept = json.loads((root / "n8n-agent.json").read_text())["profiles"]["prod"]["secrets"]
    assert kept == {"nativeMcpToken": {"env": "PROD_MCP_TOKEN"}, "OTHER": "OTHER_ENV_NAME"}
    assert json.loads(secret_store_path().read_text())["projects"]["legado-id"]["profiles"]["prod"] == {"secrets": {"smtp": "synthetic-literal-secret"}}


def test_versioned_key_next_to_a_stored_key_command_stays_manual(sandbox):
    root = project(sandbox / "repos")
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"]["api_key"] = "synthetic-versioned-key"
    write_json(root / "n8n-agent.json", config)
    path = write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"host": "https://n8n.example.test", "api_key_command": ["/usr/bin/false"]}}}}, "instances": {}})
    before, config_before = path.read_bytes(), (root / "n8n-agent.json").read_bytes()
    found = checks(run("--root", root, "--apply", "--include-personal-store"))["segredos_config_versionado"]
    assert found["status"] == "manual" and any("comando" in item for item in found["details"])
    assert path.read_bytes() == before and (root / "n8n-agent.json").read_bytes() == config_before


@pytest.mark.parametrize("single_run", [False, True])
def test_project_backups_never_keep_secret_values_and_keep_the_original(sandbox, single_run):
    root = project(sandbox / "repos", "semid")
    secret = "synthetic-backup-key-0123456789"
    config = json.loads((root / "n8n-agent.json").read_text())
    del config["id"]
    config["profiles"]["prod"]["api_key"] = secret
    write_json(root / "n8n-agent.json", config)
    runs = [("--apply", "--include-personal-store")] if single_run else [("--apply",), ("--apply", "--include-personal-store")]
    payloads = [run("--root", root, *flags) for flags in runs]
    assert statuses(payloads[-1])["segredos_config_versionado"] == "ok"
    assert files_containing(root, secret) == []
    # Nascem redigidos: a limpeza de backups antigos (backups_redacao) não tem o que fazer.
    assert not any(item.startswith("backups_redacao") for payload in payloads for item in payload["projects"][0]["applied"])
    first = json.loads((Path(payloads[0]["projects"][0]["backup_dir"]) / "n8n-agent.json").read_text())
    expected = json.loads(json.dumps(config))
    del expected["profiles"]["prod"]["api_key"]
    assert first == expected  # o original (sem id), só sem os campos de segredo: copiá-lo de volta não traz marcador


def test_store_backups_are_redacted_and_old_plaintext_store_backups_are_cleaned(sandbox):
    root = project(sandbox / "repos")
    path = write_store({"version": 1, "projects": {}, "instances": {"x": {"host": "https://x.example.test", "api_key": "synthetic-store-key"}}})
    old = path.parent / "backups" / "20260101T000000Z" / "credentials.json"
    write_json(old, {"version": 1, "projects": {}, "instances": {"x": {"host": "https://x.example.test", "api_key": "synthetic-old-key"}}})
    found = {item["id"]: item for item in run("--root", root, "--include-personal-store")["global"]["checks"]}["store_pessoal"]
    assert found["status"] == "migrate" and any("backup" in item for item in found["details"])
    assert global_statuses(run("--root", root, "--apply", "--include-personal-store"))["store_pessoal"] == "ok"
    assert files_containing(path.parent / "backups", "synthetic-") == [] and not old.exists()
    write_store({"version": 1, "projects": {}, "instances": {"x": {"host": "https://X.example.test/settings/api", "api_key": "synthetic-store-key"}}})
    payload = run("--root", root, "--apply", "--include-personal-store")
    assert global_statuses(payload)["store_pessoal"] == "ok"
    assert files_containing(path.parent / "backups", "synthetic-") == []
    backup = json.loads(Path(payload["global"]["store_backup"]).read_text())
    assert backup["instances"]["x"]["host"] == "https://X.example.test/settings/api" and backup["instances"]["x"]["api_key"] != "synthetic-store-key"
    assert json.loads(path.read_text())["instances"]["x"]["api_key"] == "synthetic-store-key"


def test_scan_skips_internal_folders_and_migration_backups(sandbox):
    root = project(sandbox / "repos", "semid")
    config = json.loads((root / "n8n-agent.json").read_text())
    del config["id"]
    config["profiles"]["prod"]["api_key"] = "synthetic-scan-key"
    write_json(root / "n8n-agent.json", config)
    run("--root", root, "--apply")
    backups = root / ".n8n-agent" / "state" / "backups"
    assert list(backups.rglob("n8n-agent.json"))
    for payload in (run("--scan", root), run("--scan", sandbox / "repos", "--max-depth", "6")):
        assert [Path(item["root"]) for item in payload["projects"]] == [root]
        assert "id_duplicado" not in checks(payload)
    before = snapshot(backups)
    run("--scan", sandbox / "repos", "--max-depth", "6", "--apply", "--include-personal-store")
    assert all(snapshot(backups).get(name) == value for name, value in before.items())
    assert list(json.loads(secret_store_path().read_text())["projects"]) == [project_fingerprint(root)]
    inner = next(path for path in backups.iterdir() if path.is_dir())
    assert run("--root", inner)["projects"][0]["checks"][0]["status"] == "blocked"


def test_stamp_absence_is_not_pending_for_new_projects_and_clean_clones(sandbox):
    fresh = project(sandbox / "repos", "novo", gitignore=GITIGNORE_DEFAULTS)
    payload = run("--root", fresh)
    assert payload["pending"] is False and statuses(payload)["carimbo_formato"] == "ok"
    root = project(sandbox / "repos", "auto")
    write_json(root / ".n8n-agent" / "state" / "format.json", {"format": migrate.FORMAT, "package_version": "0.1.0", "migrated_at": "2026-12-05T00:00:00Z"})
    assert run("--root", root)["pending"] is True
    run("--root", root, "--apply")
    state = root / ".n8n-agent" / "state"
    assert json.loads((state / ".format.json").read_text())["format"] == migrate.FORMAT and not (state / "format.json").exists()
    clone = sandbox / "clone"
    shutil.copytree(root, clone, ignore=lambda directory, names: ["state"] if Path(directory).name == ".n8n-agent" else [])
    env = {**os.environ, "PYTHONPATH": f"{ROOT / 'tools'}:{ROOT}"}
    ci = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "project", "migrate", "--root", str(clone), "--format", "text"],
                        capture_output=True, text=True, env=env, timeout=60)
    assert ci.returncode == 0, ci.stdout + ci.stderr


def test_profile_named_format_keeps_its_legacy_state(sandbox):
    root = project(sandbox / "repos", profile="format")
    legacy = {"version": 1, "profile": "format", "workflows": {"wf1": {"id": "wf1", "file": "n8n-workflows/a.json", "remote_hash": "h"}}}
    write_json(root / ".n8n-agent" / "state" / "format.json", legacy)
    assert statuses(run("--root", root))["estado_sync_nome_legado"] == "migrate"
    run("--root", root, "--apply")
    assert set(load_state(root, "format")["workflows"]) == {"wf1"} and state_path(root, "format").name != "format.json"
    assert json.loads((root / ".n8n-agent" / "state" / ".format.json").read_text())["format"] == migrate.FORMAT


def test_store_key_bound_to_another_host_is_manual(sandbox):
    root = project(sandbox / "repos", host="https://n8n.cliente.example.test")
    path = write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"host": "https://n8n.outro.example.test", "api_key": "synthetic-bound-key"}}}}, "instances": {}})
    assert resolve_project_credentials(root, profile="prod")["blocked_reason"] == "host_binding"
    before = path.read_bytes()
    payload = run("--root", root, "--apply", "--include-personal-store")
    found = checks(payload)["store_pessoal_projeto"]
    assert found["status"] == "manual" and payload["pending"] is True
    detail = next(item for item in found["details"] if item.startswith("profile prod"))
    assert "https://n8n.outro.example.test" in detail and "https://n8n.cliente.example.test" in detail
    assert path.read_bytes() == before and "synthetic-" not in json.dumps(payload)


def test_command_key_without_host_is_bound_and_the_host_is_shown(sandbox):
    root = project(sandbox / "repos")
    marker = sandbox / "executado"
    path = write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"api_key_command": ["/usr/bin/touch", str(marker)]}}}}, "instances": {}})
    found = checks(run("--root", root, "--include-personal-store"))["store_pessoal_projeto"]
    assert found["status"] == "migrate" and any("https://n8n.example.test" in item for item in found["details"])
    run("--root", root, "--apply", "--include-personal-store")
    assert json.loads(path.read_text())["projects"]["legado-id"]["profiles"]["prod"] == {"api_key_command": ["/usr/bin/touch", str(marker)], "host": "https://n8n.example.test"}
    assert not marker.exists()


def test_hints_are_runnable_commands(sandbox):
    root = project(sandbox / "repos", host=None)
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"]["api_key"] = "synthetic-hint-key"
    config["profiles"]["dev"] = {"credentialRef": "ausente"}
    write_json(root / "n8n-agent.json", config)
    write_json(root / "n8n-agent.local.json", {"profiles": {"hml": {"api_key": "synthetic-local-key"}}})
    write_store({"version": 1, "projects": {"legado-id": {"profiles": {"stage": {"api_key": "synthetic-stage-key"}}}},
                 "instances": {"orfa": {"api_key": "synthetic-orphan-key"}}})
    commands = hint_commands(run("--root", root, "--include-personal-store"))
    assert len(commands) >= 5
    for command in commands:
        argv = shlex.split(command)
        if argv[2] == "register":
            registration_cli.build_parser().parse_args(argv[3:])
            continue
        if "--no-link" in argv:  # atualiza só a instância global; a dica do projeto traz --root, a global roda de qualquer pasta
            assert argv[argv.index("set") + 1] == "--instance" and "--profile" not in argv
            argv.remove("--no-link")
        args = credentials_cli.build_parser().parse_args(argv[3:])
        assert args.command == "set"


def test_unexpected_config_shapes_and_unwritable_state_become_blocked(sandbox, monkeypatch):
    base = sandbox / "ws"
    roots = {name: project(base, name) for name in ("a", "b", "c", "d")}
    (roots["b"] / "n8n-agent.json").write_text("[]", encoding="utf-8")
    (roots["c"] / "n8n-agent.local.json").write_text("null", encoding="utf-8")
    payload = run("--scan", base)
    by_root = {Path(item["root"]).name: item for item in payload["projects"]}
    assert by_root["b"]["status"] == by_root["c"]["status"] == "blocked"
    mcp = importlib.import_module("mcp_server")
    monkeypatch.setattr(mcp, "PROJECT_ROOT", roots["c"])
    reply = mcp._handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "project_migrate_check", "arguments": {"format": "json"}}})["result"]
    assert reply["isError"] is False and json.loads(reply["content"][0]["text"])["projects"][0]["status"] == "blocked"
    if os.name == "nt" or os.geteuid() == 0:
        return
    (roots["a"] / ".n8n-agent").chmod(0o500)
    try:
        applied = run("--scan", base, "--apply")
    finally:
        (roots["a"] / ".n8n-agent").chmod(0o700)
    by_root = {Path(item["root"]).name: item for item in applied["projects"]}
    assert by_root["a"]["status"] == "blocked" and by_root["d"]["applied"]


@pytest.mark.skipif(not shutil.which("git"), reason="git ausente")
def test_hidden_local_config_must_be_ignored_before_claiming_it(sandbox):
    root = project(sandbox / "repos", gitignore=".n8n-agent/state/\n.n8n-agent/tmp/\n.n8n-agent/mode.json\nn8n-agent.local.json\n.env\n")
    git(root, "init", "-q")
    write_json(root / ".n8n-agent.local.json", {"profiles": {"prod": {"api_key": "synthetic-hidden-key"}}})
    found = checks(run("--root", root))
    assert found["gitignore"]["status"] == "migrate" and ".n8n-agent.local.json" in found["gitignore"]["details"]
    assert not any("(ignorado pelo Git)" in item for item in found["segredos_config_versionado"].get("details", []))
    run("--root", root, "--apply")
    assert subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--no-index", ".n8n-agent.local.json"]).returncode == 0
    assert any("(ignorado pelo Git)" in item for item in checks(run("--root", root))["segredos_config_versionado"]["details"])


@pytest.mark.skipif(not shutil.which("git"), reason="git ausente")
def test_local_state_marker_is_not_a_repository_rule(sandbox):
    root = project(sandbox / "repos", gitignore="__pycache__/\n")
    git(root, "init", "-q")
    with root_lock(root):  # cria .n8n-agent/state/.gitignore ('*'), nunca versionado
        pass
    assert ".n8n-agent/state/" in checks(run("--root", root))["gitignore"]["details"]
    run("--root", root, "--apply")
    assert ".n8n-agent/state/" in (root / ".gitignore").read_text().splitlines()


@pytest.mark.skipif(not shutil.which("git"), reason="git ausente")
def test_gitignore_helper_for_the_doctor_understands_monorepo_rules(sandbox):
    from common.gitignore_check import ignore_status, not_ignored  # módulo novo: o resto do arquivo ainda roda na base para reproduções
    top = sandbox / "mono"
    root = project(top / "apps", "n8n", gitignore=None)
    git(top, "init", "-q")
    names = ("n8n-agent.local.json", ".n8n-agent.local.json")
    (top / ".gitignore").write_text("**/n8n-agent.local.json\n**/.n8n-agent.local.json\n", encoding="utf-8")
    assert not_ignored(root, names) == [] and statuses(run("--root", root))["gitignore"] == "migrate"  # o resto ainda falta
    (top / ".gitignore").write_text("**/n8n-agent.local.json\n", encoding="utf-8")
    assert not_ignored(root, names) == [".n8n-agent.local.json"]
    (root / ".gitignore").write_text("!n8n-agent.local.json\n", encoding="utf-8")  # negação no próprio .gitignore da raiz: acrescentar depois resolve
    assert ignore_status(root, names[:1]) == {"n8n-agent.local.json": "missing"}


@pytest.mark.skipif(not shutil.which("git"), reason="git ausente")
def test_deeper_negation_is_manual_and_apply_converges(sandbox):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    git(root, "init", "-q")
    (root / ".n8n-agent" / ".gitignore").write_text("!tmp/\n", encoding="utf-8")
    found = checks(run("--root", root))["gitignore"]
    assert found["status"] == "manual" and any(item.startswith(".n8n-agent/tmp/") for item in found["details"])
    before = (root / ".gitignore").read_bytes()
    for _ in range(2):
        assert not any(item.startswith("gitignore:") for item in run("--root", root, "--apply")["projects"][0]["applied"])
    assert (root / ".gitignore").read_bytes() == before


def test_legacy_dotenv_credentials_are_detected_and_imported_bound(sandbox):
    root = project(sandbox / "repos", "dotenv", host=None, gitignore=GITIGNORE_DEFAULTS)
    (root / ".env").write_text("N8N_HOST=https://n8n.dotenv.example.test\nN8N_API_KEY='synthetic-dotenv-key'\n", encoding="utf-8")
    check = run("--root", root)
    found = checks(check)["credenciais_legadas"]
    assert found["status"] == "manual" and check["pending"] is True
    assert any("https://n8n.dotenv.example.test" in item for item in found["details"]) and "synthetic-" not in json.dumps(check)
    run("--root", root, "--apply")
    assert not secret_store_path().exists()
    payload = run("--root", root, "--apply", "--include-personal-store")
    # Copiada, a chave continua em texto no .env, ao alcance de agentes: fica manual até sair do arquivo.
    found = checks(payload)["credenciais_legadas"]
    assert found["status"] == "manual" and len(found["details"]) == 1 and ".env guarda N8N_API_KEY" in found["details"][0]
    assert "synthetic-" not in json.dumps(payload)
    record = json.loads(secret_store_path().read_text())["projects"]["dotenv-id"]["profiles"]["prod"]
    assert record == {"host": "https://n8n.dotenv.example.test", "api_key": "synthetic-dotenv-key"}
    assert resolve_project_credentials(root, profile="prod")["api_key"] == "synthetic-dotenv-key"
    (root / ".env").write_text("N8N_HOST=https://n8n.dotenv.example.test\n", encoding="utf-8")
    assert statuses(run("--root", root))["credenciais_legadas"] == "ok"
    nac = project(sandbox / "repos", "nac", host=None, gitignore=GITIGNORE_DEFAULTS)
    write_json(sandbox / "home" / ".config" / "n8nac-nodejs" / "credentials.json", {"hosts": {"https://n8n.nac.example.test": "synthetic-n8nac-key"}})
    nac_check = run("--root", nac)
    nac_found = checks(nac_check)["credenciais_legadas"]
    assert nac_found["status"] == "manual" and any("https://n8n.nac.example.test" in item for item in nac_found["details"])
    assert "synthetic-" not in json.dumps(nac_check)


def test_blank_id_gets_the_fingerprint_and_apply_converges(sandbox):
    root = project(sandbox / "repos")
    config = json.loads((root / "n8n-agent.json").read_text())
    config["id"] = ""
    write_json(root / "n8n-agent.json", config)
    run("--root", root, "--apply")
    assert json.loads((root / "n8n-agent.json").read_text())["id"] == project_fingerprint(root)
    before = snapshot(root)
    again = run("--root", root, "--apply")
    assert again["projects"][0]["applied"] == [] and snapshot(root) == before


def test_packaged_skill_hash_is_registered_for_future_upgrades():
    digest = hashlib.sha256(asset_root().joinpath("skills/n8n-agent/SKILL.md").read_bytes()).hexdigest()
    assert digest in migrate.KNOWN_SKILL_SHA256, "Acrescente o sha256 da SKILL.md empacotada a KNOWN_SKILL_SHA256 (project migrate atualiza skills de versões anteriores)."


def test_registrations_written_by_previous_versions_are_updated_and_edits_are_kept(sandbox, monkeypatch):
    root = legacy_project(sandbox / "repos")
    write_json(root / ".mcp.json", {"mcpServers": {**LEGACY_MCP["mcpServers"], "outro": {"command": "x", "env": {"GITHUB_TOKEN": "synthetic-other-token"}}}})
    old_skill = "---\nname: n8n-agent\ndescription: skill de versão anterior\n---\n# antiga\n"
    skill = root / ".claude" / "skills" / "n8n-agent" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(old_skill, encoding="utf-8")
    known = getattr(migrate, "KNOWN_SKILL_SHA256", frozenset())
    monkeypatch.setattr(migrate, "KNOWN_SKILL_SHA256", known | {hashlib.sha256(old_skill.encode()).hexdigest()}, raising=False)
    found = checks(run("--root", root))["registro_clientes"]
    assert found["status"] == "migrate", found
    payload = run("--root", root, "--apply")
    assert statuses(payload)["registro_clientes"] == "ok"
    servers = json.loads((root / ".mcp.json").read_text())["mcpServers"]
    assert servers["n8n-agent"] == NEW_MCP and servers["outro"]["env"]["GITHUB_TOKEN"] == "synthetic-other-token"
    assert skill.read_text(encoding="utf-8") == asset_root().joinpath("skills/n8n-agent/SKILL.md").read_text(encoding="utf-8")
    backup = Path(payload["projects"][0]["backup_dir"])
    assert json.loads((backup / ".mcp.json").read_text())["mcpServers"]["n8n-agent"] == LEGACY_MCP["mcpServers"]["n8n-agent"]
    assert (backup / ".claude" / "skills" / "n8n-agent" / "SKILL.md").read_text(encoding="utf-8") == old_skill
    assert files_containing(backup, "synthetic-") == []
    skill.write_text(old_skill + "\nminha edição\n", encoding="utf-8")
    edited = checks(run("--root", root, "--apply"))["registro_clientes"]
    assert edited["status"] == "manual" and f"project register --root {root} --client claude" in edited["hint"] and "--replace --apply" in edited["hint"]
    assert skill.read_text(encoding="utf-8").endswith("minha edição\n")


def test_codex_toml_registration_is_updated_with_a_redacted_backup(sandbox):
    root = project(sandbox / "repos")
    config = root / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text('model = "x"\n\n[mcp_servers.n8n-agent]\ncommand = "n8n-agent"\nargs = ["mcp"]\n\n[mcp_servers.n8n-agent.env]\nN8N_AGENT_ROOT = "."\n\n'
                      '[mcp_servers.outro]\ncommand = "x"\n\n[mcp_servers.outro.env]\nAPI_TOKEN = "synthetic-toml-token"\n', encoding="utf-8")
    assert checks(run("--root", root))["registro_clientes"]["status"] == "migrate"
    payload = run("--root", root, "--apply")
    servers = tomllib.loads(config.read_text())["mcp_servers"]
    assert servers["n8n-agent"] == NEW_MCP and servers["outro"]["env"]["API_TOKEN"] == "synthetic-toml-token"
    backup = tomllib.loads((Path(payload["projects"][0]["backup_dir"]) / ".codex" / "config.toml").read_text())
    assert backup["mcp_servers"]["n8n-agent"] == migrate.LEGACY_MCP_ENTRY and backup["mcp_servers"]["outro"]["env"]["API_TOKEN"] == migrate.REDACTED


def test_alternative_config_name_registration_is_explained(sandbox):
    root = project(sandbox / "repos")
    (root / "n8n-agent.json").rename(root / ".n8n-agent.json")
    write_json(root / ".mcp.json", LEGACY_MCP)
    found = checks(run("--root", root))["registro_clientes"]
    assert found["status"] == "manual" and any("n8n-agent.json" in item and "ilegível" not in item for item in found["details"])


def test_registration_without_project_id_is_completed_in_the_same_apply(sandbox):
    root = project(sandbox / "repos")
    config = json.loads((root / "n8n-agent.json").read_text())
    del config["id"]
    write_json(root / "n8n-agent.json", config)
    write_json(root / ".mcp.json", LEGACY_MCP)
    found = checks(run("--root", root))["registro_clientes"]
    assert found["status"] == "migrate" and not any("ilegível" in item for item in found["details"])
    payload = run("--root", root, "--apply")
    assert statuses(payload)["id_projeto"] == statuses(payload)["registro_clientes"] == "ok"
    assert json.loads((root / ".mcp.json").read_text())["mcpServers"]["n8n-agent"]["args"] == ["mcp", "--project-id", project_fingerprint(root)]


def test_cache_stamps_from_newer_versions_are_kept_and_caches_never_make_the_run_pending(sandbox):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    cache = sandbox / "cache" / "n8n-agent"
    write_json(cache / "capabilities" / "abc.json", {"identity": "abc", "stored_at": 0, "report": {}})
    newer = {"format": migrate.CACHE_FORMAT + 1, "nodes_schema_format": 99}
    write_json(cache / "format.json", newer)
    payload = run("--root", root, "--apply")
    assert global_statuses(payload)["caches"] == "ok" and (cache / "capabilities" / "abc.json").exists()
    assert json.loads((cache / "format.json").read_text()) == newer
    (cache / "format.json").unlink()
    check = run("--root", root)
    assert global_statuses(check)["caches"] == "ok" and check["pending"] is False


def test_old_unredacted_project_backups_are_redacted(sandbox):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    old = root / ".n8n-agent" / "state" / "backups" / "20260101T000000Z" / "n8n-agent.json"
    write_json(old, {"version": 1, "id": "legado-id", "profiles": {"prod": {"host": "https://n8n.example.test", "api_key": "synthetic-old-backup-key"}}})
    assert statuses(run("--root", root))["backups_redacao"] == "migrate"
    run("--root", root, "--apply")
    assert files_containing(root, "synthetic-") == []
    assert json.loads(old.read_text()) == {"version": 1, "id": "legado-id", "profiles": {"prod": {"host": "https://n8n.example.test"}}}


# --- fase 4: conexão recusada por esta versão, ids duplicados, backups de clientes, oráculo, .env e varredura ----------


def mcp_check(monkeypatch, root: Path, **arguments) -> dict:
    mcp = importlib.import_module("mcp_server")
    monkeypatch.setattr(mcp, "PROJECT_ROOT", root)
    reply = mcp._handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": "project_migrate_check", "arguments": {"format": "json", **arguments}}})["result"]
    assert reply["isError"] is False
    return json.loads(reply["content"][0]["text"])


def test_local_config_key_with_the_versioned_host_is_never_ok_and_moves_bound_only_with_flag(sandbox):
    # Layout da 227cd92: host no n8n-agent.json (project init --host) e chave no n8n-agent.local.json, que esta versão recusa.
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    key = "synthetic-local-key-0123456789"
    write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"api_key": key}}})
    assert resolve_project_credentials(root, profile="prod")["blocked_reason"] == "host_binding"
    check = run("--root", root)
    found = checks(check)["vinculo_chave_host"]
    assert found["status"] == "manual" and check["pending"] is True and found.get("applicable") is None
    assert any("https://n8n.example.test" in item and "n8n-agent.local.json" in item for item in found["details"])
    run("--root", root, "--apply")
    assert not secret_store_path().exists() and key in (root / "n8n-agent.local.json").read_text()
    payload = run("--root", root, "--apply", "--include-personal-store")
    assert statuses(payload)["vinculo_chave_host"] == "ok" and payload["pending"] is False
    assert json.loads(secret_store_path().read_text())["projects"]["legado-id"]["profiles"]["prod"] == {"host": "https://n8n.example.test", "api_key": key}
    assert json.loads((root / "n8n-agent.local.json").read_text()) == {"profiles": {"prod": {}}}
    resolved = resolve_project_credentials(root, profile="prod")
    assert resolved["blocked"] is None and resolved["api_key"] == key
    assert files_containing(root, key) == [] and files_containing(sandbox / "config" / "n8n-agent" / "backups", key) == []
    assert all(key not in json.dumps(item) for item in (check, payload))


def test_local_config_key_next_to_another_stored_record_stays_manual(sandbox):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"api_key": "synthetic-local-key"}}})
    path = write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"host": "https://n8n.example.test", "api_key": "synthetic-store-key"}}}}, "instances": {}})
    before, local = path.read_bytes(), (root / "n8n-agent.local.json").read_bytes()
    found = checks(run("--root", root, "--apply", "--include-personal-store"))["vinculo_chave_host"]
    assert found["status"] == "manual" and any("já tem chave" in item for item in found["details"])
    assert path.read_bytes() == before and (root / "n8n-agent.local.json").read_bytes() == local


def test_environment_keys_refused_by_this_version_are_never_ok(sandbox, monkeypatch):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["prod"]["apiKeyEnv"] = "PROJ_L_KEY"
    write_json(root / "n8n-agent.json", config)
    monkeypatch.setenv("PROJ_L_KEY", "synthetic-env-key")
    assert resolve_project_credentials(root, profile="prod")["blocked_reason"] == "host_binding"
    payload = run("--root", root, "--apply", "--include-personal-store")
    found = checks(payload)["vinculo_chave_host"]
    assert found["status"] == "manual" and payload["pending"] is True and "apiKeyEnv (PROJ_L_KEY)" in found["details"][0]
    assert f"credentials --root {root} set --profile prod --host https://n8n.example.test --api-key-stdin" in found["details"][0]
    write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"host": "https://n8n.example.test", "apiKeyEnv": "PROJ_L_KEY"}}})  # a correção indicada
    assert resolve_project_credentials(root, profile="prod")["blocked"] is None and statuses(run("--root", root))["vinculo_chave_host"] == "ok"
    (root / "n8n-agent.local.json").unlink()
    monkeypatch.delenv("PROJ_L_KEY")  # verificado num shell sem a variável: vale para quando ela existir
    unset = checks(run("--root", root))["vinculo_chave_host"]
    assert unset["status"] == "manual" and "PROJ_L_KEY não está definida" in unset["details"][0]
    monkeypatch.setenv("N8N_API_KEY", "synthetic-exported-key")  # exportado como as docs antigas induziam, sem N8N_HOST
    exported = checks(run("--root", root))["vinculo_chave_host"]
    assert exported["status"] == "manual" and "N8N_API_KEY está no ambiente" in exported["details"][0] and "N8N_HOST" in exported["details"][0]
    assert "synthetic-" not in json.dumps([payload, unset, exported])


def test_legacy_state_hint_points_to_the_connection_fix_first(sandbox):
    root = legacy_project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"api_key": "synthetic-local-key"}}})
    found = checks(run("--root", root, "--apply"))
    assert found["vinculo_chave_host"]["status"] == "manual" and "vinculo_chave_host" in found["estado_sync_identidade"]["hint"]


def test_scan_never_binds_a_key_shared_by_duplicate_ids(sandbox):
    base = sandbox / "repos"
    first = project(base, "t1-alpha", host="https://alpha.example.test", id="tmpl-shared", gitignore=GITIGNORE_DEFAULTS)
    second = project(base, "t2-beta", host="https://beta.example.test", id="tmpl-shared", gitignore=GITIGNORE_DEFAULTS)
    path = write_store({"version": 1, "projects": {"tmpl-shared": {"root": str(second), "profiles": {"prod": {"api_key": "synthetic-beta-key"}}}}, "instances": {}})
    before = path.read_bytes()
    payload = run("--scan", base, "--apply", "--include-personal-store")
    assert path.read_bytes() == before and payload["global"]["store_backup"] is None
    for index in (0, 1):
        found = checks(payload, index)
        assert found["store_pessoal_projeto"]["status"] == found["id_duplicado"]["status"] == "manual"
        assert not any(item.startswith("store_pessoal_projeto") for item in payload["projects"][index]["applied"])
    # Com --root numa cópia, o registro criado pela outra (que usa o mesmo id) também não é vinculado.
    solo = checks(run("--root", first, "--apply", "--include-personal-store"))
    assert solo["store_pessoal_projeto"]["status"] == "manual" and str(second) in solo["store_pessoal_projeto"]["details"][0]
    assert path.read_bytes() == before
    # Nem a chave do .env, nem a do config versionado, nem a do n8n-agent.local.json vão para um registro compartilhado.
    copies = sandbox / "copias"
    with_env = project(copies, "a", id="tmpl-2", host=None, gitignore=GITIGNORE_DEFAULTS)
    (with_env / ".env").write_text("N8N_HOST=https://a.example.test\nN8N_API_KEY=synthetic-dotenv-key\n", encoding="utf-8")
    versioned = project(copies, "b", id="tmpl-2", gitignore=GITIGNORE_DEFAULTS)
    config = json.loads((versioned / "n8n-agent.json").read_text())
    config["profiles"]["prod"]["api_key"] = "synthetic-versioned-key"
    write_json(versioned / "n8n-agent.json", config)
    local = project(copies, "c", id="tmpl-2", gitignore=GITIGNORE_DEFAULTS)
    write_json(local / "n8n-agent.local.json", {"profiles": {"prod": {"api_key": "synthetic-local-key"}}})
    shared = run("--scan", copies, "--apply", "--include-personal-store")
    assert path.read_bytes() == before
    by_root = {Path(item["root"]): {check["id"]: check for check in item["checks"]} for item in shared["projects"]}
    assert by_root[with_env]["credenciais_legadas"]["status"] == "manual"
    assert by_root[versioned]["segredos_config_versionado"]["status"] == "manual" and "synthetic-versioned-key" in (versioned / "n8n-agent.json").read_text()
    assert by_root[local]["vinculo_chave_host"]["status"] == "manual" and "synthetic-local-key" in (local / "n8n-agent.local.json").read_text()
    assert "synthetic-" not in json.dumps([payload, shared])


def test_client_backups_redact_every_value_of_other_mcp_servers(sandbox):
    root = legacy_project(sandbox / "repos")
    servers = {**LEGACY_MCP["mcpServers"],
               "postgres": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-postgres", "postgresql://app:SYNTHPGPASS4242@db.internal:5432/app"]},
               "remoto": {"type": "http", "url": "https://mcp.example.test/sse?token=synthshorttok", "headers": {"X-Custom": "synthheader1"}},
               "db": {"command": "db-mcp", "env": {"DATABASE_URL": "mysql://u:synthenvpass@h/db", "PORT": 5432}}}
    write_json(root / ".mcp.json", {"mcpServers": servers})
    payload = run("--root", root, "--apply")
    assert statuses(payload)["registro_clientes"] == "ok"
    backup = Path(payload["projects"][0]["backup_dir"])
    saved = json.loads((backup / ".mcp.json").read_text())["mcpServers"]
    assert saved["n8n-agent"] == LEGACY_MCP["mcpServers"]["n8n-agent"] and saved["postgres"]["command"] == "npx" and saved["remoto"]["type"] == "http"
    for value in ("SYNTHPGPASS4242", "synthshorttok", "synthheader1", "synthenvpass"):
        assert files_containing(backup, value) == []
    current = json.loads((root / ".mcp.json").read_text())["mcpServers"]
    assert {name: current[name] for name in ("postgres", "remoto", "db")} == {name: servers[name] for name in ("postgres", "remoto", "db")}


def test_check_never_reveals_whether_a_guess_matches_a_saved_secret(sandbox, monkeypatch):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"host": "https://n8n.example.test", "api_key": "synthetic-stored-key",
                                                                                 "secrets": {"PIN": "4242"}}}}}, "instances": {}})
    write_json(root / "n8n-agent.local.json", {"profiles": {"prod": {"secrets": {"OTP": "9898"}}}})
    answers = {}
    for right in (True, False):
        config = json.loads((root / "n8n-agent.json").read_text())
        config["profiles"]["prod"].update(api_key="synthetic-stored-key" if right else "synthetic-guess-key",
                                          secrets={"PIN": "4242" if right else "1111", "OTP": "9898" if right else "2222"})
        write_json(root / "n8n-agent.json", config)
        answers[right] = [checks(mcp_check(monkeypatch, root, include_personal_store=flag))["segredos_config_versionado"] for flag in (False, True)]
        answers[right].append(checks(run("--root", root, "--include-personal-store"))["segredos_config_versionado"])
    assert answers[True] == answers[False]
    assert any("compara" in item for item in answers[True][0]["details"])
    # O --apply da CLI compara: um valor diferente fica manual e nada é movido.
    assert checks(run("--root", root, "--apply", "--include-personal-store"))["segredos_config_versionado"]["status"] == "manual"
    assert "synthetic-guess-key" in (root / "n8n-agent.json").read_text()


@pytest.mark.skipif(not shutil.which("git"), reason="git ausente")
def test_tracked_tools_env_is_reported_and_its_key_stays_pending(sandbox):
    root = project(sandbox / "repos", host=None, gitignore="\n".join(REQUIRED_IGNORES) + "\n")
    git(root, "init", "-q")
    (root / "tools").mkdir()
    (root / "tools" / ".env").write_text("N8N_HOST=https://n8n.tools.example.test\nN8N_API_KEY=synthetic-tools-key\n", encoding="utf-8")
    git(root, "add", "-f", "tools/.env")
    payload = run("--root", root, "--apply", "--include-personal-store")
    found = checks(payload)
    assert found["arquivos_rastreados"]["status"] == "manual" and found["arquivos_rastreados"]["details"] == ["tools/.env"]
    assert "rm --cached -r -- tools/.env" in found["arquivos_rastreados"]["hint"] and "gere uma nova" in found["arquivos_rastreados"]["hint"]
    assert found["gitignore"]["status"] == "ok"  # ".env" sem barra também ignora tools/.env
    assert found["credenciais_legadas"]["status"] == "manual"
    assert any(item.startswith("tools/.env guarda N8N_API_KEY") for item in found["credenciais_legadas"]["details"])
    assert "synthetic-" not in json.dumps(payload)


def test_gitignore_without_git_requires_tools_env_only_when_it_exists(sandbox):
    root = project(sandbox / "repos", gitignore="\n".join(REQUIRED_IGNORES) + "\n")
    assert statuses(run("--root", root))["gitignore"] == "ok"
    (root / "tools").mkdir()
    (root / "tools" / ".env").write_text("OUTRA=1\n", encoding="utf-8")
    found = checks(run("--root", root))["gitignore"]
    assert found["status"] == "migrate" and found["details"] == ["tools/.env"]
    assert statuses(run("--root", root, "--apply"))["gitignore"] == "ok" and "tools/.env" in (root / ".gitignore").read_text().splitlines()


def test_instance_and_examples_hints_carry_root(sandbox):
    root = project(sandbox / "repos", gitignore=GITIGNORE_DEFAULTS)
    config = json.loads((root / "n8n-agent.json").read_text())
    config["profiles"]["dev"] = {"credentialRef": "ausente"}
    write_json(root / "n8n-agent.json", config)
    write_store({"version": 1, "projects": {}, "instances": {}})
    examples = root / ".n8n-agent" / "examples" / "nodes" / "httprequest"
    examples.mkdir(parents=True)
    (examples / "old.toon").write_text("node:\n  parameters:\n    headerParameters:\n      parameters:\n        - name: X-API-KEY; value: synthshort42\n", encoding="utf-8")
    text = json.dumps(run("--root", root), ensure_ascii=False)
    assert f"`n8n-agent project credentials --root {root} set --instance ausente --host URL --api-key-stdin --no-link`" in text
    assert f"n8n-agent examples ingest --root {root} --all" in text


def test_divergent_dotenv_host_hint_brings_the_commands(sandbox):
    root = project(sandbox / "repos", host="https://n8n.profile.example.test", gitignore=GITIGNORE_DEFAULTS)
    write_store({"version": 1, "projects": {"legado-id": {"profiles": {"prod": {"host": "https://n8n.profile.example.test", "api_key": "synthetic-profile-key"}}}},
                 "instances": {}})
    (root / ".env").write_text("N8N_HOST=https://n8n.dotenv.example.test\nN8N_API_KEY=synthetic-dotenv-key\n", encoding="utf-8")
    found = checks(run("--root", root))["credenciais_legadas"]
    divergent = next(item for item in found["details"] if item.startswith("profile prod"))
    assert f"`n8n-agent project credentials --root {root} set --profile prod --host https://n8n.dotenv.example.test --api-key-stdin`" in divergent
    assert f"`n8n-agent project profile --root {root} set-active prod --host https://n8n.dotenv.example.test`" in divergent


def test_scan_reports_folders_beyond_the_depth_limit(sandbox):
    base = sandbox / "ws"
    near = project(base, "perto", gitignore=GITIGNORE_DEFAULTS)
    project(base / "clientes" / "2025" / "acme" / "n8n", "proj-deep", gitignore=GITIGNORE_DEFAULTS)
    (near / "src" / "a" / "b" / "c" / "d").mkdir(parents=True)  # dentro de um projeto encontrado: não conta
    payload = run("--scan", base)
    assert [Path(item["root"]) for item in payload["projects"]] == [near]
    assert payload["scan"]["unexplored"] == [str(base / "clientes" / "2025" / "acme" / "n8n")] and payload["scan"]["unexplored_total"] == 1
    assert any("--max-depth 6" in step for step in payload["next_steps"]) and "--max-depth 6" in migrate.render_text(payload)
    deeper = run("--scan", base, "--max-depth", "6")
    assert "scan" not in deeper and len(deeper["projects"]) == 2
