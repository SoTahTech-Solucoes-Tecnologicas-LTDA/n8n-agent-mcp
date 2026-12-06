"""Confinamento do registro de clientes e dos demais argumentos de arquivo desta trilha.

project register nunca lê nem grava por link simbólico (ou hardlink) que leve à área de segredos (store pessoal,
*.local.json, .env, .n8n-agent/state) ou para fora do escopo (projeto; no pessoal, HOME e a pasta do cliente), e nada de
lá chega aos arquivos do registro. catalog_file dos nodes fica no projeto; scope show e cloud api --body-file recusam
com mensagem limpa, sem traceback. HOME/XDG temporários, sem rede e sem variáveis N8N_*.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from common.fs import ProtectedPathError
from n8n_project import registration
from n8n_project.registration import CLIENTS, _locations, apply_registration_plan, claude_protection, plan_registration, register_client


SECRET = "SYNTH-REGISTER-KEY-5e2b"  # fictício
MARKER = "SYNTH-OUTSIDE-REG-81f4"  # conteúdo de arquivo fora do projeto
SECRETS_AREA = "área de segredos"
OUTSIDE = "fora do projeto"
STORE = {"version": 1, "projects": {"x": {"profiles": {"default": {"host": "http://127.0.0.1:1", "api_key": SECRET}}}}, "instances": {}}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for key in [key for key in os.environ if key.startswith("N8N_")] + ["CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "COPILOT_HOME"]:
        monkeypatch.delenv(key, raising=False)
    home = tmp_path / "home"
    for var, path in (("HOME", home), ("XDG_CONFIG_HOME", home / ".config"), ("XDG_CACHE_HOME", home / ".cache")):
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(var, str(path))
    store = home / ".config" / "n8n-agent" / "credentials.json"
    store.parent.mkdir(mode=0o700)
    store.write_text(json.dumps(STORE))
    store.chmod(0o600)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "confine-reg"}))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "vault.json").write_text(json.dumps({"mcpServers": {}, "token": MARKER}))
    monkeypatch.chdir(root)
    return SimpleNamespace(root=root.resolve(), home=home, store=store, outside=outside)


@pytest.fixture
def server(sandbox, monkeypatch):
    mcp = importlib.import_module("mcp_server")
    monkeypatch.setattr(mcp, "PROJECT_ROOT", sandbox.root)
    monkeypatch.setattr(mcp, "_SESSION_LOCAL_ONLY", False)
    return mcp


def call(server, tool: str, /, **arguments) -> tuple[bool, str]:
    try:
        return False, server._invoke_tool(server.TOOLS[tool], arguments)
    except (Exception, SystemExit) as exc:
        return True, str(exc)


def cli(capsys, monkeypatch, module, *argv: str) -> tuple[int, str]:
    monkeypatch.setattr(sys, "argv", [module.__name__, *argv])
    code, message = 0, ""
    try:
        module.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0 if exc.code is None else 1
        message = exc.code if isinstance(exc.code, str) else ""
    captured = capsys.readouterr()
    return code, captured.out + captured.err + message


def files(folder: Path) -> dict[str, bytes]:
    """Arquivos comuns sob a pasta (sem seguir links), com conteúdo: detecta cópia e escrita indevidas."""
    found = {}
    for current, _, names in os.walk(folder):
        for name in names:
            path = Path(current) / name
            if not path.is_symlink() and path.is_file():
                found[str(path.relative_to(folder))] = path.read_bytes()
    return found


def leaks(folder: Path, *skip: str) -> list[str]:
    return [name for name, data in files(folder).items() if name not in skip and (SECRET.encode() in data or MARKER.encode() in data)]


@pytest.mark.parametrize("client", CLIENTS)
def test_client_config_linked_to_the_store_is_refused_without_copying(sandbox, client):
    config, _ = _locations(client, "project", sandbox.root, sandbox.home)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.symlink_to(sandbox.store)
    before = files(sandbox.store.parent)
    with pytest.raises(ProtectedPathError, match=SECRETS_AREA) as error:
        register_client(client, "project", sandbox.root, components="mcp", apply=True)
    assert SECRET not in str(error.value) and "nada foi gravado" in str(error.value)
    assert config.is_symlink() and files(sandbox.store.parent) == before
    assert leaks(sandbox.root) == []


@pytest.mark.parametrize("target", ["local", "env", "state", "chain", "hardlink"])
def test_other_secret_targets_and_hardlinks_are_refused(sandbox, target):
    config = sandbox.root / ".mcp.json"
    sources = {"local": sandbox.root / "n8n-agent.local.json", "env": sandbox.root / ".env",
               "state": sandbox.root / ".n8n-agent" / "state" / "default.json", "chain": sandbox.outside / "hop.json"}
    if target == "hardlink":
        os.link(sandbox.store, config)
    elif target == "chain":
        sources["chain"].symlink_to(sandbox.store)
        config.symlink_to(sources["chain"])
    else:
        sources[target].parent.mkdir(parents=True, exist_ok=True)
        sources[target].write_text(json.dumps({"mcpServers": {}, "api_key": SECRET}) if target != "env" else f"N8N_API_KEY={SECRET}\n")
        config.symlink_to(sources[target])
    with pytest.raises(ProtectedPathError, match=SECRETS_AREA) as error:
        register_client("claude", "project", sandbox.root, apply=True)
    assert SECRET not in str(error.value)
    assert not (sandbox.root / ".claude").exists()  # nada foi gravado, nem a skill
    assert config.is_symlink() or os.path.samefile(config, sandbox.store)
    assert sandbox.store.read_text() == json.dumps(STORE)


def test_client_config_or_folder_outside_the_project_is_refused(sandbox):
    vault = sandbox.outside / "vault.json"
    before = vault.read_bytes()
    (sandbox.root / ".mcp.json").symlink_to(vault)
    with pytest.raises(ProtectedPathError, match=OUTSIDE) as error:
        register_client("claude", "project", sandbox.root, components="mcp", apply=True)
    assert MARKER not in str(error.value) and "--scope user" in str(error.value)
    (sandbox.outside / "gemini").mkdir()
    (sandbox.outside / "gemini" / "settings.json").write_bytes(before)
    (sandbox.root / ".gemini").symlink_to(sandbox.outside / "gemini", target_is_directory=True)
    with pytest.raises(ProtectedPathError, match=OUTSIDE):
        register_client("gemini", "project", sandbox.root, apply=True)
    assert vault.read_bytes() == before and (sandbox.outside / "gemini" / "settings.json").read_bytes() == before
    assert not (sandbox.outside / "gemini" / "skills").exists()
    assert leaks(sandbox.root) == []


def test_in_project_links_outside_the_secrets_area_keep_working(sandbox):
    shared = sandbox.root / "config" / "mcp.json"
    shared.parent.mkdir()
    shared.write_text(json.dumps({"mcpServers": {"other": {"command": "keep"}}}))
    (sandbox.root / ".mcp.json").symlink_to(shared)
    result = register_client("claude", "project", sandbox.root, components="mcp", apply=True)
    data = json.loads((sandbox.root / ".mcp.json").read_text())
    assert result["applied"] and data["mcpServers"]["other"] == {"command": "keep"} and "n8n-agent" in data["mcpServers"]
    assert all(set(item) == {"path", "action", "before_sha256"} for item in result["entries"])  # saída sem conteúdo nem caminho real


def test_client_folder_linked_to_the_secrets_area_receives_nothing(sandbox):
    (sandbox.root / ".claude").symlink_to(sandbox.store.parent, target_is_directory=True)
    before = files(sandbox.store.parent)
    for options in ({"components": "skill"}, {"components": "none", "protect_secrets": True}):
        with pytest.raises(ProtectedPathError, match=SECRETS_AREA):
            register_client("claude", "project", sandbox.root, apply=True, **options)
    assert files(sandbox.store.parent) == before


def test_claude_settings_linked_to_the_store_are_refused(sandbox, tmp_path, monkeypatch):
    settings = sandbox.root / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.symlink_to(sandbox.store)
    with pytest.raises(ProtectedPathError, match=SECRETS_AREA):
        register_client("claude", "project", sandbox.root, components="none", protect_secrets=True, apply=True)
    assert settings.is_symlink() and leaks(sandbox.root) == []
    settings.unlink()
    # Store fora do HOME: as regras pessoais vão para .claude/settings.local.json, que só vale como arquivo comum.
    store = tmp_path / "config" / "n8n-agent" / "credentials.json"
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps(STORE))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    local = sandbox.root / ".claude" / "settings.local.json"
    for make in (lambda: local.symlink_to(store), lambda: os.link(store, local)):
        make()
        with pytest.raises(ProtectedPathError, match="link simbólico ou hardlink") as error:
            register_client("claude", "project", sandbox.root, components="none", protect_secrets=True, apply=True)
        assert SECRET not in str(error.value) and os.path.samefile(local, store)  # o link continua sendo o próprio store
        assert not settings.exists() and leaks(sandbox.root, ".claude/settings.local.json") == []
        local.unlink()
    assert register_client("claude", "project", sandbox.root, components="none", protect_secrets=True, apply=True)["applied"]
    assert local.is_file() and not local.is_symlink()


def test_target_swapped_between_plan_and_apply_is_never_written(sandbox):
    plan = plan_registration("claude", "project", sandbox.root, components="skill")
    (sandbox.root / ".claude").symlink_to(sandbox.store.parent, target_is_directory=True)
    before = files(sandbox.store.parent)
    with pytest.raises(ValueError, match="mudou"):
        apply_registration_plan(plan)
    assert files(sandbox.store.parent) == before
    (sandbox.root / ".claude").unlink()
    (sandbox.root / ".mcp.json").write_text("{}")
    plan = plan_registration("claude", "project", sandbox.root, components="mcp")
    (sandbox.root / ".mcp.json").unlink()
    (sandbox.root / ".mcp.json").symlink_to(sandbox.store)
    with pytest.raises(ValueError, match="mudou"):
        apply_registration_plan(plan)
    assert (sandbox.root / ".mcp.json").is_symlink() and leaks(sandbox.root) == []


def test_folder_swapped_between_check_and_open_is_detected(sandbox, monkeypatch):
    folder = sandbox.root / ".gemini"
    folder.mkdir()
    (folder / "settings.json").write_text("{}")
    (sandbox.store.parent / "settings.json").write_text(json.dumps({"mcpServers": {}, "api_key": SECRET}))
    original = registration._guard

    def racing(path, *args, **kwargs):
        real = original(path, *args, **kwargs)
        if path.name == "settings.json" and not folder.is_symlink():  # corrida: a pasta vira link para o store
            folder.rename(sandbox.root / ".gemini-old")
            folder.symlink_to(sandbox.store.parent, target_is_directory=True)
        return real

    monkeypatch.setattr(registration, "_guard", racing)
    # O plano direto (sem o replanejamento sob lock do register_client) é o que leria o arquivo trocado.
    with pytest.raises(ProtectedPathError, match="mudou durante a leitura") as error:
        plan_registration("gemini", "project", sandbox.root, components="mcp")
    assert SECRET not in str(error.value) and leaks(sandbox.root) == []


def test_user_scope_refuses_secret_and_outside_links_but_accepts_home_and_client_dirs(sandbox, monkeypatch):
    config = sandbox.home / ".claude.json"
    for target, reason in ((sandbox.store, SECRETS_AREA), (sandbox.outside / "vault.json", "fora de")):
        config.symlink_to(target)
        with pytest.raises(ProtectedPathError, match=reason) as error:
            register_client("claude", "user", sandbox.root, components="mcp", apply=True)
        assert SECRET not in str(error.value) and MARKER not in str(error.value)
        config.unlink()
    assert sandbox.store.read_text() == json.dumps(STORE) and leaks(sandbox.home, ".config/n8n-agent/credentials.json") == []
    dotfiles = sandbox.home / "dotfiles" / "claude.json"
    dotfiles.parent.mkdir()
    dotfiles.write_text(json.dumps({"theme": "keep"}))
    config.symlink_to(dotfiles)
    assert register_client("claude", "user", sandbox.root, components="mcp", apply=True)["applied"]
    data = json.loads(config.read_text())
    assert data["theme"] == "keep" and "n8n-agent" in data["mcpServers"]
    # Pasta pessoal do cliente fora do HOME vale (escolha explícita); apontada para a área de segredos, não.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(sandbox.outside / "claude"))
    assert register_client("claude", "user", sandbox.root, components="mcp", apply=True)["applied"]
    assert (sandbox.outside / "claude" / ".claude.json").is_file()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(sandbox.store.parent))
    before = files(sandbox.store.parent)
    with pytest.raises(ProtectedPathError, match=SECRETS_AREA):
        register_client("claude", "user", sandbox.root, components="mcp", apply=True)
    assert files(sandbox.store.parent) == before


def test_mcp_project_register_refuses_with_a_clean_message(sandbox, server):
    config = sandbox.root / ".mcp.json"
    config.symlink_to(sandbox.store)
    failed, text = call(server, "project_register", client="claude", components="mcp", apply=True)
    assert failed and SECRETS_AREA in text and SECRET not in text and "Traceback" not in text
    assert config.is_symlink() and leaks(sandbox.root) == []


def test_protection_check_does_not_read_a_linked_store(sandbox):
    sandbox.store.write_text(json.dumps({**STORE, "mcpServers": {"n8n-agent": {"command": "n8n-agent"}}}))
    (sandbox.root / ".mcp.json").symlink_to(sandbox.store)
    assert claude_protection(sandbox.root, home=sandbox.home)["registered"] is False


def test_catalog_file_stays_inside_the_project(sandbox, server):
    from n8n_nodes.catalog import NodeCatalog
    (sandbox.root / "catalog.json").symlink_to(sandbox.store)
    cases = ((str(sandbox.store), SECRETS_AREA), ("catalog.json", SECRETS_AREA), (str(sandbox.outside / "vault.json"), OUTSIDE),
             ("/etc/passwd", OUTSIDE), (str(sandbox.outside / "missing.json"), OUTSIDE))
    for value, reason in cases:
        with pytest.raises(ProtectedPathError, match=reason) as error:
            NodeCatalog(sandbox.root, catalog_file=value)
        assert SECRET not in str(error.value) and MARKER not in str(error.value), value
        failed, text = call(server, "n8n_nodes_list", catalog_file=value, query="set")
        assert failed and reason in text and SECRET not in text and MARKER not in text and "Errno" not in text, value


def test_scope_show_refusals_are_clean_messages(sandbox, server, monkeypatch, capsys):
    from n8n_project import scope
    path = sandbox.root / ".n8n-agent" / "cloud-scope.json"
    path.parent.mkdir()
    path.symlink_to(sandbox.outside / "vault.json")
    code, text = cli(capsys, monkeypatch, scope, "--root", str(sandbox.root), "show")
    assert code == 1 and OUTSIDE in text and "Traceback" not in text and MARKER not in text
    failed, text = call(server, "project_scope_read")
    assert failed and OUTSIDE in text and "Traceback" not in text and MARKER not in text
    path.unlink()
    path.write_text("{quebrado")
    code, text = cli(capsys, monkeypatch, scope, "--root", str(sandbox.root), "show")
    assert code == 1 and "cloud-scope.json" in text and "JSON" in text and "Traceback" not in text


def test_cloud_api_body_file_refusals_are_clean_messages(sandbox, server, monkeypatch, capsys):
    from n8n_cloud import api
    monkeypatch.setattr(api, "build_client", lambda args: pytest.fail("rede inesperada"))
    (sandbox.root / ".env").write_text(f"N8N_API_KEY={SECRET}\n")
    base = ("POST", "/workflows", "--root", str(sandbox.root), "--write", "--allow-cloud", "--body-file")
    for value, reason in ((".env", SECRETS_AREA), (str(sandbox.outside / "vault.json"), OUTSIDE), ("ausente.json", "body-file ilegível")):
        code, text = cli(capsys, monkeypatch, api, *base, value)
        assert code == 1 and reason in text and SECRET not in text and MARKER not in text and "Traceback" not in text, value
    failed, text = call(server, "n8n_cloud_api", method="POST", endpoint="/workflows", body_file=".env", write=True, allow_cloud=True)
    assert failed and SECRETS_AREA in text and SECRET not in text and "Traceback" not in text


def test_doctor_and_migrate_never_copy_a_linked_store_into_the_project(sandbox):
    from n8n_project import migrate
    from n8n_project.doctor import _registration_checks
    sandbox.store.write_text(json.dumps({**STORE, "mcpServers": {"n8n-agent": {"command": "n8n-agent", "args": ["mcp"]}}}))
    store_before = sandbox.store.read_bytes()
    register_client("claude", "project", sandbox.root, components="skill", apply=True)
    (sandbox.root / ".mcp.json").symlink_to(sandbox.store)
    checks = _registration_checks(sandbox.root, home=sandbox.home)
    assert SECRET not in json.dumps(checks, default=str)
    assert any(item["client"] == "claude" and item["scope"] == "project" and item.get("status") == "invalid_configuration" for item in checks)
    for argv in (["--root", str(sandbox.root)], ["--root", str(sandbox.root), "--apply"]):
        try:
            payload = migrate.collect_payload(migrate.build_parser().parse_args([*argv, "--format", "json"]))
        except SystemExit as exc:  # pendências manuais encerram com código; o que importa é o que foi gravado
            payload = str(exc.code)
        assert SECRET not in json.dumps(payload, default=str)
    assert (sandbox.root / ".mcp.json").is_symlink() and sandbox.store.read_bytes() == store_before
    assert leaks(sandbox.root) == []
