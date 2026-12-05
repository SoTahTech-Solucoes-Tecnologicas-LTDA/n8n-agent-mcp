"""Chaves e credenciais: nunca do Git, chave vinculada ao host do próprio registro, referência por comando e proteção nos clientes."""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import sys

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import file_lock, project_config  # noqa: E402
from common.api import N8nClient  # noqa: E402
from common.project_config import resolve_project_credentials  # noqa: E402
from n8n_cloud._shared import build_client  # noqa: E402
from n8n_project import config as config_cli  # noqa: E402
from n8n_project import credentials as credentials_cli  # noqa: E402
from n8n_project import doctor  # noqa: E402
from n8n_project import profile as profile_cli  # noqa: E402

ACME = ("https://acme.test/automation", "synthetic-acme-key")
BETA = ("https://beta.test", "synthetic-beta-key")
EVIL = "https://evil.test"
LEAK = "synthetic-leaked-key"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Repo com n8n-agent.json; HOME, store e caches temporários; sem N8N_* nem rede."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    for key in ("N8N_API_KEY", "N8N_HOST", "N8N_API_URL", "N8N_MCP_URL", "N8N_MCP_TOKEN", "N8N_AGENT_ROOT", "N8N_AGENT_LOCAL_ONLY",
                "N8N_AGENT_PROFILE", "N8N_AGENT_ALLOW_UNINITIALIZED", "CLAUDE_CONFIG_DIR", "N8N_AGENT_SECRET_COMMAND_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(requests, "request", lambda *a, **k: pytest.fail("rede inesperada"))
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("rede inesperada"))
    root = tmp_path / "repo"
    root.mkdir()
    write_config(root, {"default": {}})
    return root


def write_config(root, profiles, name="n8n-agent.json"):
    (root / name).write_text(json.dumps({"version": 1, "id": "repo-id", "name": "repo", "workflowsDir": "n8n-workflows", "profiles": profiles}))


def edit_store(change):
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        change(data)
        project_config.save_secret_store(data)


def save_instance(name, host, key):
    edit_store(lambda data: data["instances"].__setitem__(name, {"host": host, "api_key": key}))


def save_profile(record, profile="default", project_id="repo-id"):
    edit_store(lambda data: data["projects"].setdefault(project_id, {"root": "x"}).setdefault("profiles", {}).__setitem__(profile, record))


def store():
    return project_config.load_secret_store()


def stored_profile(profile="default"):
    return store()["projects"]["repo-id"]["profiles"][profile]


def cloud_args(root, **values):
    return argparse.Namespace(**{"root": str(root), "profile": None, "host": None, "api_key": None, "timeout": 5, "verbose": False, "allow_cloud": False, **values})


def cli(module, root, *argv, stdin=None, monkeypatch=None):
    if stdin is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    return module.collect_payload(module.build_parser().parse_args(["--root", str(root), "--format", "json", *argv]))


def dumped(*values):
    return json.dumps(values, default=str)


# 1. credentialRef + host no config versionado não redirecionam a chave da instância global.

def test_versioned_ref_and_host_cannot_redirect_instance_key(sandbox):
    save_instance("acme", *ACME)
    write_config(sandbox, {"default": {"credentialRef": "acme", "host": EVIL}})
    resolved = resolve_project_credentials(sandbox)
    assert resolved["api_key"] is None and "vinculada" in str(resolved.get("blocked"))
    with pytest.raises(RuntimeError, match="vinculada") as error:
        N8nClient.from_env(root=sandbox)
    with pytest.raises(SystemExit, match="vinculada"):
        build_client(cloud_args(sandbox))
    assert ACME[1] not in str(error.value) and "instância 'acme'" in str(error.value)


# 2. Sem mistura por campo: host do ambiente ou do config do repositório nunca leva a chave salva de outro host.

@pytest.mark.parametrize("source", ["N8N_HOST", "N8N_API_URL", "n8n-agent.json", "n8n-agent.local.json"])
@pytest.mark.parametrize("record", ["profile", "instance"])
def test_effective_host_never_mixes_with_key_saved_for_another_host(sandbox, monkeypatch, source, record):
    if record == "instance":
        save_instance("acme", *ACME)
        save_profile({"credentialRef": "acme"})
    else:
        save_profile({"host": ACME[0], "api_key": ACME[1]})
    if source.startswith("N8N_"):
        monkeypatch.setenv(source, EVIL)
    else:
        write_config(sandbox, {"default": {"host": EVIL}}, name=source)
    resolved = resolve_project_credentials(sandbox)
    assert resolved["host"] == EVIL and resolved["api_key"] is None
    with pytest.raises(RuntimeError, match="vinculada") as error:
        N8nClient.from_env(root=sandbox)
    assert ACME[1] not in str(error.value)


def test_same_host_in_another_form_is_accepted(sandbox, monkeypatch):
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    monkeypatch.setenv("N8N_HOST", "HTTPS://ACME.test/automation/api/v1/")
    client = N8nClient.from_env(root=sandbox)
    assert client.api_key == ACME[1]


def test_explicit_process_key_and_cli_pair_are_not_bound(sandbox, monkeypatch):
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    monkeypatch.setenv("N8N_HOST", BETA[0])
    monkeypatch.setenv("N8N_API_KEY", BETA[1])
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == BETA
    monkeypatch.delenv("N8N_HOST")
    monkeypatch.delenv("N8N_API_KEY")
    client = build_client(cloud_args(sandbox, host=BETA[0], api_key=BETA[1]))
    assert (client.host, client.api_key) == BETA


# 3. --host sozinho (ou --api-key sozinha) nos comandos cloud é recusado, nunca combinado com a chave salva.

@pytest.mark.parametrize("partial", [{"host": EVIL}, {"api_key": "synthetic-cli-key"}], ids=["host", "api-key"])
def test_cloud_partial_cli_connection_is_refused(sandbox, partial):
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    with pytest.raises(SystemExit, match=r"--host.*--api-key") as error:
        build_client(cloud_args(sandbox, **partial))
    assert ACME[1] not in str(error.value)


# 4. credentials set --credential-ref/--instance troca a conexão direta do profile pela instância.

def test_credential_ref_replaces_direct_connection_and_keeps_extra_secrets(sandbox, monkeypatch):
    save_instance("acme", *ACME)
    save_profile({"host": BETA[0], "api_key": BETA[1], "secrets": {"nativeMcpUrl": "https://beta.test/mcp"}})
    payload = cli(credentials_cli, sandbox, "set", "--credential-ref", "acme")
    assert payload["direct_connection_replaced"] is True and payload["credential_ref"] == "acme"
    assert stored_profile() == {"credentialRef": "acme", "secrets": {"nativeMcpUrl": "https://beta.test/mcp"}}
    resolved = resolve_project_credentials(sandbox)
    assert (resolved["host"], resolved["api_key"]) == ACME
    assert BETA[1] not in dumped(payload)
    again = cli(credentials_cli, sandbox, "set", "--credential-ref", "acme")
    assert again["direct_connection_replaced"] is False


def test_instance_option_replaces_direct_connection(sandbox, monkeypatch):
    save_profile({"host": BETA[0], "api_key": BETA[1], "credentialRef": "old"})
    payload = cli(credentials_cli, sandbox, "set", "--instance", "acme", "--host", ACME[0], "--api-key-stdin", stdin=ACME[1] + "\n", monkeypatch=monkeypatch)
    assert payload["direct_connection_replaced"] is True
    assert stored_profile() == {"credentialRef": "acme"}
    assert store()["instances"]["acme"] == {"host": ACME[0], "api_key": ACME[1]}


@pytest.mark.parametrize("value", ["synthetic-secret-without-name", "=synthetic-secret-empty-name"])
def test_malformed_extra_secret_error_never_echoes_the_value(sandbox, value):
    with pytest.raises(SystemExit, match="KEY=VALUE|vazio") as error:
        cli(credentials_cli, sandbox, "set", "--secret", value)
    assert "synthetic-secret" not in str(error.value)


def test_credential_ref_to_missing_instance_is_refused_without_writing(sandbox):
    save_profile({"host": BETA[0], "api_key": BETA[1]})
    before = project_config.secret_store_path().read_bytes()
    with pytest.raises(SystemExit, match=r"'missing' inexistente.*credentials list --instances"):
        cli(credentials_cli, sandbox, "set", "--credential-ref", "missing")
    assert project_config.secret_store_path().read_bytes() == before


# 5. Chave em config versionado nunca é usada; n8n-agent.local.json continua aceito.

@pytest.mark.parametrize("leak", [{"api_key": LEAK}, {"apiKey": LEAK}, {"N8N_API_KEY": LEAK}, {"secrets": {"webhookToken": LEAK}}], ids=["api_key", "apiKey", "N8N_API_KEY", "secrets"])
def test_versioned_config_secret_is_refused_with_migration_hint(sandbox, leak):
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    write_config(sandbox, {"default": {"host": ACME[0], **leak}})
    resolved = resolve_project_credentials(sandbox)
    assert resolved["api_key"] is None and LEAK not in dumped(resolved)
    assert resolved["api_key_source"] == ("store" if "secrets" in leak else "versioned_config")
    with pytest.raises(RuntimeError) as error:
        N8nClient.from_env(root=sandbox)
    message = str(error.value)
    assert "project migrate --apply --include-personal-store" in message and "--api-key-stdin" in message
    assert LEAK not in message and ACME[1] not in message


def test_environment_references_in_versioned_secrets_are_not_secrets(sandbox, monkeypatch):
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    write_config(sandbox, {"default": {"secrets": {"token": {"env": "SYNTHETIC_TOKEN_VAR"}, "other": "SYNTHETIC_OTHER_VAR"}}})
    monkeypatch.setenv("SYNTHETIC_TOKEN_VAR", "synthetic-from-env")
    resolved = resolve_project_credentials(sandbox)
    assert not resolved.get("blocked") and resolved["api_key"] == ACME[1]
    assert resolved["secrets"] == {"token": "synthetic-from-env"}  # nome sem variável definida não vira valor literal


def test_local_config_key_is_still_accepted(sandbox):
    write_config(sandbox, {"default": {"host": BETA[0], "api_key": BETA[1]}}, name="n8n-agent.local.json")
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == BETA
    assert resolve_project_credentials(sandbox)["api_key_source"] == "local_config"


# 6. project config init grava sob o lock do root e relê dentro da seção.

def test_config_init_waits_for_root_lock_and_writes_nothing_when_busy(tmp_path, monkeypatch):
    from test_setup_concurrency import held_by_another_process
    root = tmp_path / "new"
    root.mkdir()
    monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 0.3)
    with held_by_another_process(root / ".n8n-agent" / "state" / "root.lock"):
        with pytest.raises(SystemExit, match="aguarde"):
            cli(config_cli, root, "init")
    assert not (root / "n8n-agent.json").exists()
    assert cli(config_cli, root, "init")["created"] == root / "n8n-agent.json"


def test_config_init_rereads_inside_the_lock(tmp_path, monkeypatch):
    root = tmp_path / "raced"
    root.mkdir()
    real_lock = config_cli.root_lock

    def racing_lock(path, **kwargs):  # outro processo cria o config entre a checagem e a obtenção do lock
        (Path(path) / "n8n-agent.json").write_text('{"version": 1, "name": "winner"}')
        return real_lock(path, **kwargs)

    monkeypatch.setattr(config_cli, "root_lock", racing_lock)
    with pytest.raises(SystemExit, match="já existe"):
        cli(config_cli, root, "init")
    assert json.loads((root / "n8n-agent.json").read_text())["name"] == "winner"


@pytest.mark.parametrize("command", [("init", "--host"), ("set-active", "prod", "--host")], ids=["config-init", "profile-set-active"])
def test_repository_writers_refuse_credentials_inside_host(tmp_path, command):
    root = tmp_path / "repo"
    root.mkdir()
    module = config_cli if command[0] == "init" else profile_cli
    if module is profile_cli:
        write_config(root, {"default": {}})
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    with pytest.raises(SystemExit, match="sem usuário, senha"):
        cli(module, root, *command, "https://user:synthetic-password@acme.test/?token=synthetic-query")
    after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file() and ".n8n-agent" not in path.parts}
    assert after == before and "synthetic" not in dumped(*after.values())


# (b) Registro legado com chave e sem host: vínculo no primeiro uso (TOFU), sem falhar com o store ocupado.

def test_legacy_key_without_host_binds_on_first_connection(sandbox):
    save_profile({"api_key": ACME[1]})  # como `credentials set --api-key-stdin` sem --host gravava
    write_config(sandbox, {"default": {"host": ACME[0]}})
    resolve_project_credentials(sandbox)
    assert "host" not in stored_profile()  # resolver/listar não grava
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == ACME
    assert stored_profile() == {"api_key": ACME[1], "host": ACME[0]}
    write_config(sandbox, {"default": {"host": EVIL}})  # um PR troca o host depois do vínculo
    with pytest.raises(RuntimeError, match="vinculada"):
        N8nClient.from_env(root=sandbox)


def test_setup_writers_produce_records_bound_to_their_host(sandbox):
    save_profile({"host": BETA[0], "api_key_command": ["op", "read", "op://Cofre/beta/credential"]})
    project_config.link_instance(sandbox, profile="default", instance="acme", host=ACME[0], api_key=ACME[1])
    assert stored_profile() == {"credentialRef": "acme"}  # comando próprio também sai ao vincular
    resolved = resolve_project_credentials(sandbox)
    assert (resolved["host_binding"], resolved["api_key_source"], resolved["blocked"]) == ("bound", "instance", None)
    assert (N8nClient.from_env(root=sandbox).host, N8nClient.from_env(root=sandbox).api_key) == ACME
    project_config.set_project_credentials(sandbox, profile="direct", host=BETA[0], api_key=BETA[1])
    client = N8nClient.from_env(root=sandbox, profile="direct")
    assert (client.host, client.api_key) == BETA and resolve_project_credentials(sandbox, profile="direct")["host_binding"] == "bound"


def test_legacy_binding_is_skipped_when_store_lock_is_busy(sandbox):
    from test_setup_concurrency import held_by_another_process
    save_profile({"api_key": ACME[1]})
    write_config(sandbox, {"default": {"host": ACME[0]}})
    path = project_config.secret_store_path()
    with held_by_another_process(path.with_name(path.name + ".lock")):
        client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == ACME
    assert stored_profile() == {"api_key": ACME[1]}


def test_changing_host_of_a_record_with_key_requires_the_key_again(sandbox, monkeypatch):
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    with pytest.raises(SystemExit, match="reinforme a chave"):
        cli(credentials_cli, sandbox, "set", "--host", EVIL)
    assert stored_profile() == {"host": ACME[0], "api_key": ACME[1]}
    cli(credentials_cli, sandbox, "set", "--host", BETA[0], "--api-key-stdin", stdin=BETA[1], monkeypatch=monkeypatch)
    assert stored_profile() == {"host": BETA[0], "api_key": BETA[1]}


# (e) Referência por comando: o store guarda argumentos, não a chave; execução só quando a conexão precisa dela.

def secret_script(tmp_path, body):
    script = tmp_path / "bin" / "fake_secret_manager.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(body)
    return f'"{sys.executable}" "{script}"'


COUNTING = """import os, pathlib, sys
marker = pathlib.Path(sys.argv[1])
marker.write_text(marker.read_text() + "x" if marker.exists() else "x")
print(os.environ[sys.argv[2]])
print("segunda linha ignorada")
"""


def counting_command(tmp_path, monkeypatch, name, value):
    """Gerenciador falso: conta execuções em um marcador e imprime o valor de uma variável (nunca em disco)."""
    monkeypatch.setenv("SYNTHETIC_" + name.upper(), value)
    marker = tmp_path / (name + "-executions")
    return marker, secret_script(tmp_path, COUNTING) + f' "{marker}" SYNTHETIC_{name.upper()}'


def test_api_key_command_is_stored_as_arguments_and_runs_only_for_connections(sandbox, tmp_path, monkeypatch):
    marker, command = counting_command(tmp_path, monkeypatch, "rest", "synthetic-command-key")
    payload = cli(credentials_cli, sandbox, "set", "--host", ACME[0], "--api-key-command", command)
    assert payload["api_key_source"] == "command" and payload["api_key_set"] is True
    record = stored_profile()
    assert record["host"] == ACME[0] and "api_key" not in record
    assert record["api_key_command"] == [sys.executable, str(tmp_path / "bin" / "fake_secret_manager.py"), str(marker), "SYNTHETIC_REST"]
    # Presença sem executar: list, profile list, config show e doctor offline.
    listed = cli(credentials_cli, sandbox, "list")["profiles"][0]
    assert (listed["api_key_set"], listed["api_key_source"]) == (True, "command")
    assert cli(profile_cli, sandbox, "list")["profiles"][0]["api_key_source"] == "command"
    assert cli(config_cli, sandbox, "show", "--with-secrets-status")["credentials"]["api_key_source"] == "command"
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    report = doctor.diagnose(sandbox, home=tmp_path / "home")
    assert report["connection"]["api_key_present"] is True and report["connection"]["api_key_source"] == "command"
    assert not marker.exists()
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == (ACME[0], "synthetic-command-key")
    assert marker.read_text() == "x"
    assert not [path for path in tmp_path.rglob("*") if path.is_file() and b"synthetic-command-key" in path.read_bytes()]
    # Trocar para chave em texto remove o comando, e vice-versa.
    cli(credentials_cli, sandbox, "set", "--api-key-stdin", stdin="synthetic-plain", monkeypatch=monkeypatch)
    assert "api_key_command" not in stored_profile() and stored_profile()["api_key"] == "synthetic-plain"
    cli(credentials_cli, sandbox, "set", "--api-key-command", command)
    assert "api_key" not in stored_profile() and stored_profile()["api_key_command"][-1] == "SYNTHETIC_REST"


@pytest.mark.parametrize(("body", "expected"), [
    ("import sys\nprint('LEAK-STDOUT')\nprint('LEAK-STDERR', file=sys.stderr)\nsys.exit(3)\n", "código 3"),
    ("import time\ntime.sleep(5)\n", "não respondeu"),
    ("print('')\n", "primeira linha"),
], ids=["codigo", "timeout", "vazio"])
def test_secret_command_failures_are_actionable_without_output(sandbox, tmp_path, monkeypatch, capfd, body, expected):
    monkeypatch.setenv("N8N_AGENT_SECRET_COMMAND_TIMEOUT", "0.5")
    cli(credentials_cli, sandbox, "set", "--host", ACME[0], "--api-key-command", secret_script(tmp_path, body))
    with pytest.raises(RuntimeError, match=expected) as error:
        N8nClient.from_env(root=sandbox)
    assert "LEAK" not in str(error.value)
    with pytest.raises(SystemExit, match=expected) as error:
        cli(credentials_cli, sandbox, "test", "--allow-cloud")
    captured = capfd.readouterr()
    assert "LEAK" not in str(error.value) + captured.out + captured.err


def test_missing_secret_command_executable_is_actionable(sandbox):
    cli(credentials_cli, sandbox, "set", "--host", ACME[0], "--api-key-command", "n8n-agent-missing-secret-tool read item")
    with pytest.raises(RuntimeError, match=r"n8n-agent-missing-secret-tool.*executável"):
        N8nClient.from_env(root=sandbox)


def test_instance_api_key_command_serves_linked_repositories(sandbox, tmp_path, monkeypatch):
    marker, command = counting_command(tmp_path, monkeypatch, "instance", "synthetic-instance-key")
    payload = cli(credentials_cli, sandbox, "set", "--instance", "acme", "--host", ACME[0], "--api-key-command", command)
    assert payload["api_key_source"] == "command"
    assert "api_key" not in store()["instances"]["acme"] and stored_profile() == {"credentialRef": "acme"}
    listed = cli(credentials_cli, sandbox, "list", "--instances")["instances"]
    assert listed == [{"name": "acme", "host_set": True, "api_key_set": True, "api_key_source": "command", "extra_secrets": []}]
    assert not marker.exists()
    assert N8nClient.from_env(root=sandbox).api_key == "synthetic-instance-key"


def test_native_token_command_runs_only_when_connecting(sandbox, tmp_path, monkeypatch):
    from common.native_mcp import NativeMCPClient, native_connection
    marker, command = counting_command(tmp_path, monkeypatch, "native", "synthetic-native-token")
    cli(credentials_cli, sandbox, "set", "--secret", "nativeMcpUrl=https://acme.test/mcp-server/http", "--native-token-command", command)
    connection = native_connection(sandbox)
    assert connection.token is None and connection.token_command and not marker.exists()
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    assert doctor.diagnose(sandbox, home=tmp_path / "home")["connection"]["native_token_present"] is True
    assert cli(credentials_cli, sandbox, "list")["profiles"][0]["extra_secrets"] == ["nativeMcpToken", "nativeMcpUrl"]
    assert not marker.exists()
    client = NativeMCPClient.from_profile(sandbox, allow_cloud=True)
    assert client._token == "synthetic-native-token" and marker.read_text() == "x"
    assert native_connection(sandbox).namespace == connection.namespace  # o valor obtido não muda o namespace


# (f) project register --protect-secrets: merge seguro e idempotente nas configurações do Claude Code.

def claude_settings(path):
    return json.loads(path.read_text())


def test_protect_secrets_plans_by_default_and_merges_idempotently(sandbox, monkeypatch):
    from n8n_project.registration import register_client
    home = Path(os.environ["HOME"])
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))  # store sob HOME: regras com "~/"
    settings = sandbox / ".claude" / "settings.json"
    settings.parent.mkdir()
    existing = {"model": "keep", "permissions": {"allow": ["Bash(ls)"], "deny": ["Read(./.env)"]}, "sandbox": {"enabled": False, "network": {"allowedDomains": ["x.test"]}}, "env": {"TOKEN": "synthetic-other-tool"}}
    settings.write_text(json.dumps(existing))
    plan = register_client("claude", "project", sandbox, home=home, components="none", protect_secrets=True)
    assert not plan["applied"] and [Path(item["path"]) for item in plan["entries"]] == [settings]
    assert claude_settings(settings) == existing and "synthetic-other-tool" not in dumped(plan)
    applied = register_client("claude", "project", sandbox, home=home, components="none", protect_secrets=True, apply=True)
    assert applied["applied"] and applied["written"] == [str(settings)]
    data = claude_settings(settings)
    deny = ["Read(./.env)"] + [f"{tool}({pattern})" for pattern in ("~/.config/n8n-agent/**", "//**/n8n-agent.local.json", "//**/.n8n-agent.local.json", "//**/.n8n-agent/state/**") for tool in ("Read", "Edit")]
    assert data["permissions"] == {"allow": ["Bash(ls)"], "deny": deny}
    assert data["sandbox"] == {"enabled": False, "network": {"allowedDomains": ["x.test"]}, "filesystem": {"denyRead": ["~/.config/n8n-agent"]}}
    assert (data["model"], data["env"]) == ("keep", {"TOKEN": "synthetic-other-tool"})
    again = register_client("claude", "project", sandbox, home=home, components="none", protect_secrets=True, apply=True)
    assert again["written"] == [] and claude_settings(settings) == data


def test_protect_secrets_user_scope_absolute_store_and_strict_sandbox(sandbox, tmp_path):
    from n8n_project.registration import register_client
    home = Path(os.environ["HOME"])
    result = register_client("claude", "user", sandbox, home=home, components="none", protect_secrets=True, strict_sandbox=True, apply=True)
    data = claude_settings(home / ".claude" / "settings.json")
    store_dir = (tmp_path / "config" / "n8n-agent").as_posix()
    assert result["applied"] and f"Read(/{store_dir}/**)" in data["permissions"]["deny"]
    assert data["sandbox"] == {"filesystem": {"denyRead": [store_dir]}, "enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}


@pytest.mark.parametrize("content", ["{broken", "[]", '{"permissions": []}', '{"permissions": {"deny": "Read(x)"}}', '{"sandbox": {"filesystem": {"denyRead": {}}}}'])
def test_protect_secrets_refuses_invalid_settings_without_writing(sandbox, content):
    from n8n_project.registration import register_client
    settings = sandbox / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(content)
    with pytest.raises(ValueError, match="inválida"):
        register_client("claude", "project", sandbox, components="none", protect_secrets=True, apply=True)
    assert settings.read_text() == content


@pytest.mark.parametrize("client", ["codex", "gemini", "copilot"])
def test_protect_secrets_without_official_file_mechanism_is_refused(sandbox, client):
    from n8n_project.registration import register_client
    with pytest.raises(ValueError, match="SEGURANCA_CREDENCIAIS"):
        register_client(client, "project", sandbox, protect_secrets=True, apply=True)
    assert sorted(path.name for path in sandbox.iterdir()) == ["n8n-agent.json"]


def test_protect_secrets_cli_is_dry_run_by_default(sandbox):
    from n8n_project import registration
    plan = cli(registration, sandbox, "--client", "claude", "--protect-secrets")
    assert not plan["applied"] and not (sandbox / ".claude").exists()
    assert any(item["path"].endswith("settings.json") for item in plan["entries"])
    with pytest.raises(SystemExit, match="--protect-secrets"):
        cli(registration, sandbox, "--client", "claude", "--strict-sandbox")


# (g) doctor: exposição de segredos, sem valores na saída.

def findings(report):
    return {(item["check"], item["level"]) for item in report["secret_exposure"]["findings"]}


def test_doctor_reports_secret_exposure_without_values(sandbox, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    home = Path(os.environ["HOME"])
    write_config(sandbox, {"default": {"host": ACME[0], "api_key": LEAK}, "other": {"secrets": {"token": LEAK}}})
    write_config(sandbox, {"default": {"api_key": "synthetic-local-key"}}, name="n8n-agent.local.json")
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    save_instance("acme", BETA[0], BETA[1])
    save_profile({"credentialRef": "acme"}, profile="other")
    os.chmod(project_config.secret_store_path(), 0o644)
    (sandbox / ".gitignore").write_text("node_modules/\n")
    (sandbox / ".mcp.json").write_text(json.dumps({"mcpServers": {"n8n-agent": {"command": "n8n-agent", "args": ["mcp"]}}}))
    report = doctor.diagnose(sandbox, home=home)
    assert findings(report) >= {("versioned_config_secret", "error"), ("local_config_secret", "warning"), ("store_permissions", "error"),
                                ("store_plaintext_key", "recommendation"), ("claude_unprotected", "warning"), ("gitignore_local_config", "warning")}
    assert report["secret_exposure"]["status"] == "error"
    text = doctor.render_text(report)
    for value in (LEAK, ACME[1], BETA[1], "synthetic-local-key"):
        assert value not in dumped(report) and value not in text
    leaked = next(item for item in report["secret_exposure"]["findings"] if item["check"] == "versioned_config_secret")
    assert "project migrate --apply --include-personal-store" in leaked["action"]
    plaintext = next(item for item in report["secret_exposure"]["findings"] if item["check"] == "store_plaintext_key")
    assert "--api-key-command" in plaintext["action"]
    assert "store_unbound_key" not in {check for check, _ in findings(report)}
    save_instance("legacy", "", "synthetic-legacy-key")
    save_profile({"credentialRef": "legacy"}, profile="other")
    unbound = next(item for item in doctor.diagnose(sandbox, home=home)["secret_exposure"]["findings"] if item["check"] == "store_unbound_key")
    assert unbound["level"] == "recommendation" and "instância legacy" in unbound["detail"] and "synthetic-legacy-key" not in dumped(unbound)


def test_doctor_secret_exposure_clean_and_store_inside_repository(sandbox, tmp_path, monkeypatch):
    from n8n_project.registration import register_client
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    home = Path(os.environ["HOME"])
    (sandbox / ".gitignore").write_text("*.local.json\n")
    (sandbox / ".mcp.json").write_text(json.dumps({"mcpServers": {"n8n-agent": {"command": "n8n-agent"}}}))
    register_client("claude", "project", sandbox, home=home, components="none", protect_secrets=True, apply=True)
    save_profile({"host": ACME[0], "api_key_command": ["op", "read", "op://Cofre/acme/credential"]})
    report = doctor.diagnose(sandbox, home=home)
    assert report["secret_exposure"] == {"status": "ok", "findings": []}
    monkeypatch.setenv("XDG_CONFIG_HOME", str(sandbox / ".config"))
    save_profile({"host": ACME[0], "api_key_command": ["op", "read", "op://Cofre/acme/credential"]})
    assert ("store_inside_repository", "error") in findings(doctor.diagnose(sandbox, home=home))


def test_mcp_config_read_reports_command_key_without_running_it(tmp_path, monkeypatch):
    import mcp_server
    from common import project_config
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in ("N8N_API_KEY", "N8N_HOST", "N8N_API_URL", "N8N_AGENT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "n8n-agent.json").write_text('{"version": 1, "name": "repo", "profiles": {"default": {}}}')
    marker = tmp_path / "ran"
    command = [sys.executable, "-c", f"import pathlib; pathlib.Path({str(marker)!r}).write_text('x'); print('k')"]
    project_id = project_config.load_project_config(root)["id"]
    with project_config.secret_store_lock():
        store = project_config.load_secret_store()
        store["projects"][project_id] = {"profiles": {"default": {"host": "https://n8n.test", "api_key_command": command}}}
        project_config.save_secret_store(store)
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", root)
    output = mcp_server._project_config_read({"with_credentials_status": True})
    assert "api_key_set: true" in output and "command" in output and not marker.exists()


@pytest.mark.parametrize("host", ["https://user:pass@n8n.test", "https://n8n.test/?token=abc", "ftp://n8n.test"])
def test_project_init_never_writes_credentials_in_the_versioned_host(tmp_path, host):
    from n8n_project import init as project_init
    root = tmp_path / "repo"
    args = project_init.build_parser().parse_args(["--root", str(root), "--host", host])
    with pytest.raises(ValueError, match="sem usuário, senha, query ou fragmento"):
        project_init.collect_payload(args)
    assert not (root / "n8n-agent.json").exists()
