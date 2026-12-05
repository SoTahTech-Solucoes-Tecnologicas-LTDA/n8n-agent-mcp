"""Verificação/migração de projetos de versões anteriores: sem rede, sem gravar na verificação e sem expor segredos."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest
import requests

from common.project_config import project_fingerprint, resolve_project_credentials, secret_store_path
from common.sync_state import load_state, state_path
from n8n_project import migrate
from n8n_project.registration import register_client

ROOT = Path(__file__).resolve().parents[1]
LEGACY_MCP = {"mcpServers": {"n8n-agent": {"command": "n8n-agent", "args": ["mcp"], "env": {"N8N_AGENT_ROOT": "."}}}}
REQUIRED_IGNORES = (".n8n-agent/state/", ".n8n-agent/tmp/", ".n8n-agent/mode.json", "n8n-agent.local.json", ".env")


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
    path.parent.mkdir(parents=True, exist_ok=True)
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
    assert status["registro_clientes"] == "manual"
    assert status["carimbo_formato"] == "migrate"
    assert payload["projects"][0]["status"] == "manual"
    found = checks(payload)
    assert f"cloud sync rebaseline --write --root {root} --profile prod" in found["estado_sync_identidade"]["hint"]
    assert f"project register --root {root} --client claude" in found["registro_clientes"]["hint"]
    assert "--replace --apply" in found["registro_clientes"]["hint"]
    assert set(found["gitignore"]["details"]) == {".n8n-agent/state/", ".n8n-agent/tmp/", ".n8n-agent/mode.json", "n8n-agent.local.json"}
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
    assert status["gitignore"] == status["estado_sync_nome_legado"] == status["carimbo_formato"] == "ok"
    assert status["estado_sync_identidade"] == status["registro_clientes"] == "manual"
    assert state_path(root, "prod").read_bytes() == legacy
    assert not (root / ".n8n-agent" / "state" / "prod.json").exists()
    assert set(load_state(root, "prod")["workflows"]) == {"wf1"}
    ignore = (root / ".gitignore").read_text()
    assert ignore.startswith(ignore_before.rstrip()) and all(line in ignore.splitlines() for line in REQUIRED_IGNORES)
    backup = Path(payload["projects"][0]["backup_dir"])
    assert backup.parent == root / ".n8n-agent" / "state" / "backups"
    assert (backup / ".gitignore").read_text() == ignore_before
    assert (backup / ".n8n-agent" / "state" / "prod.json").read_bytes() == legacy
    stamp = json.loads((root / ".n8n-agent" / "state" / "format.json").read_text())
    assert stamp["format"] == migrate.FORMAT and stamp["package_version"] and stamp["migrated_at"].endswith("Z")
    assert json.loads((root / ".mcp.json").read_text()) == LEGACY_MCP  # conflito nunca é substituído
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


@pytest.mark.parametrize("case", ["no_host", "store_other_key", "local_key", "divergent_fields", "store_in_root", "store_other_secret", "local_other_secret"])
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
    assert "git rm --cached -r -- .n8n-agent/state .env" in tracked["hint"]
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
    register_client("codex", "project", root, components="mcp", apply=True)
    skill = root / ".agents" / "skills" / "n8n-agent" / "SKILL.md"
    assert not skill.exists()
    found = checks(run("--root", root))["registro_clientes"]
    assert found["status"] == "manual" and found["applicable"] is True
    assert any(item.startswith("codex:") for item in found["details"]) and any(item.startswith("claude:") for item in found["details"])
    payload = run("--root", root, "--apply")
    assert skill.is_file()
    assert json.loads((root / ".mcp.json").read_text()) == LEGACY_MCP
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
    assert backup.read_bytes() == original and stat.S_IMODE(backup.stat().st_mode) == 0o600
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
    assert global_statuses(run("--root", root))["caches"] == "migrate"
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
