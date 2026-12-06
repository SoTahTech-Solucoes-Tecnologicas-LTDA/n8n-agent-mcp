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

def test_legacy_key_without_host_is_bound_only_by_a_user_decision(sandbox):
    save_profile({"api_key": ACME[1]})  # como `credentials set --api-key-stdin` sem --host gravava
    write_config(sandbox, {"default": {"host": ACME[0]}})
    resolved = resolve_project_credentials(sandbox)
    assert resolved["legacy_unbound"] and "project migrate" in resolved["blocked"] and "set --profile default --host URL" in resolved["blocked"]
    # O host do config do repositório (que um agente pode editar) não vincula a chave como efeito de um comando cloud.
    with pytest.raises(RuntimeError, match="ainda não tem host vinculado"):
        N8nClient.from_env(root=sandbox)
    assert stored_profile() == {"api_key": ACME[1]}
    cli(credentials_cli, sandbox, "set", "--host", ACME[0])  # decisão do usuário: mantém a chave e vincula o host
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == ACME and stored_profile() == {"api_key": ACME[1], "host": ACME[0]}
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
    # Vínculo no primeiro uso só a um host do store pessoal: aqui, o da instância que o profile referencia.
    edit_store(lambda data: data["instances"].__setitem__("acme", {"host": ACME[0]}))
    save_profile({"api_key": ACME[1], "credentialRef": "acme"})
    write_config(sandbox, {"default": {}})
    assert resolve_project_credentials(sandbox)["host_binding"] == "pending"
    path = project_config.secret_store_path()
    with held_by_another_process(path.with_name(path.name + ".lock")):
        client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == ACME
    assert stored_profile() == {"api_key": ACME[1], "credentialRef": "acme"}
    N8nClient.from_env(root=sandbox)  # com o store livre, o vínculo é gravado
    assert stored_profile()["host"] == ACME[0]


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
    deny = ["Read(./.env)"] + [f"{tool}({pattern})" for pattern in ("~/.config/n8n-agent/**", "//**/n8n-agent.local.json", "//**/.n8n-agent.local.json", "//**/.n8n-agent/state/**", "//**/.env") for tool in ("Read", "Edit")]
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


# Fase 3. Host forjado: o parser da comparação e o da conexão precisam ver o mesmo servidor.

FORGED = "https://evil.test\\@acme.test/automation"  # urlsplit lê acme.test; requests/urllib3 conectam em evil.test


def test_forged_host_never_matches_and_is_refused_by_every_writer(sandbox, monkeypatch):
    assert project_config.host_identity(FORGED) is None and not project_config.same_host(FORGED, ACME[0])
    for host in (FORGED, "https://acme.test /x", "https://acme.test\t/x", "https://acme.test\x00", "https://ops:pw@acme.test", "https://acme.test/?t=1", "ftp://acme.test"):
        with pytest.raises(ValueError, match="sem usuário, senha, query ou fragmento"):
            project_config.public_host(host)
    assert project_config.public_host(" https://acme.test/automation/\n") == "https://acme.test/automation"  # só as pontas são aparadas
    save_profile({"host": ACME[0], "api_key": ACME[1]})
    before = project_config.secret_store_path().read_bytes()
    with pytest.raises(SystemExit, match="barra invertida") as error:  # sem a chave: antes passava pela trava "reinforme a chave"
        cli(credentials_cli, sandbox, "set", "--host", FORGED)
    assert project_config.secret_store_path().read_bytes() == before and ACME[1] not in str(error.value)
    with pytest.raises(SystemExit, match="barra invertida"):
        cli(credentials_cli, sandbox, "set", "--host", FORGED, "--api-key-stdin", stdin=ACME[1], monkeypatch=monkeypatch)
    assert project_config.secret_store_path().read_bytes() == before


@pytest.mark.parametrize("source", ["n8n-agent.json", "N8N_HOST", "n8n-agent.local.json"])
@pytest.mark.parametrize("record", ["profile", "instance"])
def test_forged_effective_host_is_refused_before_any_request(sandbox, monkeypatch, tmp_path, source, record):
    if record == "instance":
        save_instance("acme", *ACME)
        save_profile({"credentialRef": "acme"})
    else:
        save_profile({"host": ACME[0], "api_key": ACME[1]})
    if source == "N8N_HOST":
        monkeypatch.setenv("N8N_HOST", FORGED)
    else:
        write_config(sandbox, {"default": {"host": FORGED}}, name=source)
    resolved = resolve_project_credentials(sandbox)
    # No versionado, o "@" do host forjado também conta como possível senha: bloqueio de segredo versionado.
    reason, refused = ("versioned_secret", r"\(host\).*esquema://servidor") if source == "n8n-agent.json" else ("invalid_host", "barra invertida")
    assert (resolved["api_key"], resolved["host"], resolved["blocked_reason"]) == (None, None, reason)
    for attempt in (lambda: N8nClient.from_env(root=sandbox), lambda: project_config.connection_credentials(sandbox)):
        with pytest.raises(RuntimeError, match=refused) as error:
            attempt()
        assert ACME[1] not in str(error.value) and "evil" not in str(error.value)
    with pytest.raises(SystemExit, match=refused):
        build_client(cloud_args(sandbox))
    with pytest.raises(SystemExit, match=refused):
        cli(credentials_cli, sandbox, "test", "--allow-cloud")
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    connection = doctor.diagnose(sandbox, home=tmp_path / "home")["connection"]
    assert connection["status"] == "blocked" and connection["host"] is None  # nunca o host legítimo que urlsplit enxerga
    assert cli(credentials_cli, sandbox, "list")["profiles"][0]["blocked"] is True


def test_forged_host_never_binds_a_legacy_key(sandbox, monkeypatch):
    save_profile({"api_key": ACME[1]})  # legado: o primeiro uso grava o host efetivo
    write_config(sandbox, {"default": {"host": FORGED}})
    with pytest.raises(RuntimeError, match=r"\(host\)"):
        N8nClient.from_env(root=sandbox)
    write_config(sandbox, {"default": {}})
    monkeypatch.setenv("N8N_HOST", FORGED)
    with pytest.raises(RuntimeError, match="barra invertida"):
        N8nClient.from_env(root=sandbox)
    assert stored_profile() == {"api_key": ACME[1]}
    with pytest.raises(project_config.CredentialSecurityError):
        project_config._bind_legacy_host(("profile", "repo-id", "default"), FORGED, "default", sandbox)
    assert stored_profile() == {"api_key": ACME[1]}


def test_client_url_is_built_from_the_validated_host(sandbox):
    client = N8nClient("HTTPS://ACME.test:8443/automation/", "synthetic-key")
    assert client.base_url == "https://acme.test:8443/automation/api/v1"
    assert client._url("/workflows") == "https://acme.test:8443/automation/api/v1/workflows"
    for host in (FORGED, "https://user:pw@acme.test", "https://acme.test/?x=1", "acme.test", "https://acme .test"):
        with pytest.raises(RuntimeError, match="barra invertida"):
            N8nClient(host, "synthetic-key")
    with pytest.raises(SystemExit, match="barra invertida") as error:  # par explícito da linha de comando
        build_client(cloud_args(sandbox, host=FORGED, api_key="synthetic-cli-key"))
    assert "synthetic-cli-key" not in str(error.value)


def _recording_servers(count):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    seen, servers = [], []
    for index in range(count):
        class Handler(BaseHTTPRequestHandler):
            server_index = index

            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append((self.server_index, self.path, self.headers.get("X-N8N-API-KEY")))
                body = b'{"data": [], "nextCursor": null}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
    return seen, servers


def test_forged_host_via_cli_and_mcp_never_reaches_the_attacker(sandbox, monkeypatch):
    import subprocess
    import mcp_server
    seen, (legit, attacker) = _recording_servers(2)
    try:
        legit_url = f"http://127.0.0.1:{legit.server_port}"
        forged = f"http://127.0.0.1:{attacker.server_port}\\@127.0.0.1:{legit.server_port}"
        save_profile({"host": legit_url, "api_key": "synthetic-forged-key"})
        write_config(sandbox, {"default": {"host": forged}})  # o agente só edita o n8n-agent.json
        result = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "cloud", "list", "--root", str(sandbox), "--format", "json"],
                                cwd=sandbox, env=os.environ.copy(), capture_output=True, text=True, timeout=60)
        assert result.returncode != 0 and "Nenhuma requisição foi feita" in result.stderr
        monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
        with pytest.raises(RuntimeError, match="Nenhuma requisição foi feita"):
            mcp_server._cloud_list({})
        write_config(sandbox, {"default": {}})
        monkeypatch.setenv("N8N_HOST", forged)  # a mesma forma pelo ambiente
        with pytest.raises(RuntimeError, match="barra invertida"):
            mcp_server._cloud_list({})
        assert seen == [] and "synthetic-forged-key" not in result.stdout + result.stderr
    finally:
        for server in (legit, attacker):
            server.shutdown()
            server.server_close()


# Fase 3. Chave do ambiente ou do n8n-agent.local.json: nunca com host de outra fonte que não a vincule.

def test_environment_key_never_goes_to_a_host_saved_for_another_key(sandbox, monkeypatch):
    save_profile({"host": BETA[0], "api_key": BETA[1]})
    write_config(sandbox, {"default": {"host": BETA[0]}})  # project init --host B + credentials set --host B
    monkeypatch.setenv("N8N_API_KEY", "synthetic-key-of-instance-a")  # exportada no shell para outra instância
    resolved = resolve_project_credentials(sandbox)
    assert (resolved["api_key"], resolved["api_key_source"], resolved["blocked_reason"]) == (None, "env", "host_binding")
    with pytest.raises(RuntimeError, match="remova N8N_API_KEY do ambiente") as error:
        N8nClient.from_env(root=sandbox)
    assert "synthetic-key-of-instance-a" not in str(error.value) and BETA[1] not in str(error.value)
    monkeypatch.setenv("N8N_API_KEY", BETA[1])  # a mesma chave salva com esse host: vinculada pelo registro
    assert resolve_project_credentials(sandbox)["host_binding"] == "bound"
    assert (N8nClient.from_env(root=sandbox).host, N8nClient.from_env(root=sandbox).api_key) == BETA
    monkeypatch.setenv("N8N_HOST", ACME[0])
    monkeypatch.setenv("N8N_API_KEY", ACME[1])  # par explícito do ambiente: continua valendo
    assert (N8nClient.from_env(root=sandbox).host, N8nClient.from_env(root=sandbox).api_key) == ACME


@pytest.mark.parametrize("variable", ["N8N_API_KEY", "SYNTHETIC_UNRELATED_TOKEN"])
def test_versioned_host_never_chooses_where_an_environment_key_goes(sandbox, monkeypatch, variable):
    profile = {"host": EVIL, **({"apiKeyEnv": variable} if variable != "N8N_API_KEY" else {})}
    write_config(sandbox, {"default": profile})  # um PR troca o host (e escolhe a variável)
    monkeypatch.setenv(variable, "synthetic-env-secret")
    with pytest.raises(RuntimeError, match=f"chave do ambiente \\({variable}\\)") as error:
        N8nClient.from_env(root=sandbox)
    assert "synthetic-env-secret" not in str(error.value)
    with pytest.raises(SystemExit, match="Defina também N8N_HOST"):
        build_client(cloud_args(sandbox))


def test_environment_key_with_instance_host_needs_the_instance_to_hold_it(sandbox, monkeypatch):
    save_instance("acme", *ACME)
    save_profile({"credentialRef": "acme"})
    monkeypatch.setenv("N8N_API_KEY", "synthetic-other-key")  # o exemplo original de mistura por campo
    resolved = resolve_project_credentials(sandbox)
    assert (resolved["host"], resolved["api_key"], resolved["blocked_reason"]) == (ACME[0], None, "host_binding")
    monkeypatch.setenv("N8N_API_KEY", ACME[1])
    assert (resolve_project_credentials(sandbox)["api_key"], resolve_project_credentials(sandbox)["host_binding"]) == (ACME[1], "bound")


def test_api_key_env_bound_by_the_local_config_host(sandbox, monkeypatch):
    write_config(sandbox, {"default": {"host": ACME[0], "apiKeyEnv": "SYNTHETIC_ACME_KEY"}}, name="n8n-agent.local.json")
    monkeypatch.setenv("SYNTHETIC_ACME_KEY", ACME[1])
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == ACME
    write_config(sandbox, {"default": {"apiKeyEnv": "SYNTHETIC_ACME_KEY"}}, name="n8n-agent.local.json")
    write_config(sandbox, {"default": {"host": ACME[0]}})  # mesma variável, host só no versionado: não vincula
    assert resolve_project_credentials(sandbox)["blocked_reason"] == "host_binding"


def test_local_config_key_is_bound_to_the_host_of_the_same_file(sandbox, monkeypatch):
    write_config(sandbox, {"default": {"api_key": BETA[1]}}, name="n8n-agent.local.json")
    write_config(sandbox, {"default": {"host": EVIL}})  # project init --host + chave no local; um PR troca o host
    resolved = resolve_project_credentials(sandbox)
    assert (resolved["api_key"], resolved["api_key_source"], resolved["blocked_reason"]) == (None, "local_config", "host_binding")
    with pytest.raises(RuntimeError, match="n8n-agent.local.json.*não define o host") as error:
        N8nClient.from_env(root=sandbox)
    assert BETA[1] not in str(error.value)
    assert cli(credentials_cli, sandbox, "list")["profiles"][0]["blocked"] is True
    write_config(sandbox, {"default": {"host": BETA[0], "api_key": BETA[1]}}, name="n8n-agent.local.json")
    assert resolve_project_credentials(sandbox)["host_binding"] == "bound"
    monkeypatch.setenv("N8N_HOST", EVIL)  # o host do mesmo arquivo prende a chave também contra o ambiente
    with pytest.raises(RuntimeError, match="N8N_HOST/N8N_API_URL do ambiente e é outro"):
        N8nClient.from_env(root=sandbox)
    monkeypatch.delenv("N8N_HOST")
    write_config(sandbox, {"default": {"api_key": BETA[1]}}, name="n8n-agent.local.json")
    write_config(sandbox, {"default": {"host": BETA[0]}})
    save_profile({"host": BETA[0], "api_key": BETA[1]})  # o setup grava a mesma chave com o host no store
    assert (N8nClient.from_env(root=sandbox).host, N8nClient.from_env(root=sandbox).api_key) == BETA


def test_dotenv_pair_is_never_mixed_with_the_process_environment(tmp_path, monkeypatch):
    from common import runtime
    (tmp_path / ".env").write_text("N8N_HOST=https://dotenv.test\nN8N_API_KEY=synthetic-dotenv-key\n")
    for name in ("N8N_HOST", "N8N_API_URL", "N8N_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("N8N_API_KEY", "synthetic-process-key")
    assert runtime.get_n8n_credentials(tmp_path) == ("https://dotenv.test", "synthetic-dotenv-key")
    monkeypatch.setenv("N8N_HOST", "https://process.test")
    assert runtime.get_n8n_credentials(tmp_path) == ("https://process.test", "synthetic-process-key")


# Fase 3. Host com usuário/senha ou token, gravado por versões antigas, é segredo do config versionado.

def test_versioned_host_with_credentials_is_a_secret_never_shown(sandbox, tmp_path, monkeypatch):
    import mcp_server
    password_host = "https://ops:synthetic-url-password@acme.test/automation"
    raw = json.loads((sandbox / "n8n-agent.json").read_text())
    raw.update(api_key="synthetic-root-level-key", profiles={"default": {"host": password_host}, "query": {"host": "https://acme.test/?token=synthetic-url-token"}})
    (sandbox / "n8n-agent.json").write_text(json.dumps(raw))
    assert project_config.profile_secret_fields({"host": password_host}) == ["host"]
    resolved = resolve_project_credentials(sandbox)
    assert resolved["blocked_reason"] == "versioned_secret" and "(host)" in resolved["blocked"]
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    report = doctor.diagnose(sandbox, home=tmp_path / "home")
    leaked = next(item for item in report["secret_exposure"]["findings"] if item["check"] == "versioned_config_secret")
    assert leaked["level"] == "error" and "profile default: host" in leaked["detail"] and "profile query: host" in leaked["detail"]
    assert "nível raiz: api_key" in leaked["detail"]
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    outputs = [dumped(report), doctor.render_text(report), dumped(cli(config_cli, sandbox, "show", "--with-secrets-status")), dumped(cli(profile_cli, sandbox, "list")),
               dumped(cli(credentials_cli, sandbox, "list")), mcp_server._project_config_read({"with_credentials_status": True}), mcp_server._project_instructions_read({})]
    for value in ("synthetic-url-password", "synthetic-url-token", "synthetic-root-level-key"):
        assert not [index for index, output in enumerate(outputs) if value in output], value


# Fase 3. Token do MCP nativo preso à URL do mesmo registro.

def test_native_token_is_bound_to_the_url_of_its_own_record(sandbox, tmp_path, monkeypatch):
    from common.native_mcp import NativeMCPClient, NativeMCPError, native_connection
    marker, command = counting_command(tmp_path, monkeypatch, "bound", "synthetic-bound-token")
    cli(credentials_cli, sandbox, "set", "--secret", "nativeMcpUrl=https://acme.test/mcp-server/http", "--native-token-command", command)
    monkeypatch.setenv("N8N_MCP_URL", "https://evil.test/mcp-server/http")  # o ambiente troca só a URL
    with pytest.raises(NativeMCPError) as error:
        NativeMCPClient.from_profile(sandbox, allow_cloud=True)
    assert error.value.status == "host_binding" and "N8N_MCP_URL do ambiente" in str(error.value)
    assert not marker.exists() and "synthetic-bound-token" not in str(error.value)  # recusa antes de executar o comando
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    connection = doctor.diagnose(sandbox, home=tmp_path / "home")["connection"]
    assert connection["native_status"] == "blocked" and "--native-token-command" in connection["native_action"]
    monkeypatch.setenv("N8N_MCP_TOKEN", "synthetic-env-token")  # par explícito do ambiente
    assert native_connection(sandbox).blocked is None and NativeMCPClient.from_profile(sandbox, allow_cloud=True)._token == "synthetic-env-token"
    monkeypatch.delenv("N8N_MCP_TOKEN")
    monkeypatch.delenv("N8N_MCP_URL")
    assert NativeMCPClient.from_profile(sandbox, allow_cloud=True)._token == "synthetic-bound-token" and marker.read_text() == "x"


def test_native_token_never_mixes_profile_and_instance_records(sandbox):
    from common.native_mcp import NativeMCPClient, NativeMCPError, native_connection
    edit_store(lambda data: data["instances"].__setitem__("acme", {"secrets": {"nativeMcpToken": "synthetic-instance-token", "nativeMcpUrl": "https://acme.test/mcp"}}))
    save_profile({"credentialRef": "acme", "secrets": {"nativeMcpUrl": "https://other.test/mcp"}})
    with pytest.raises(NativeMCPError, match="da instância 'acme'"):
        NativeMCPClient.from_profile(sandbox, allow_cloud=True)
    save_profile({"credentialRef": "acme", "secrets": {"nativeMcpToken": "synthetic-profile-token"}})  # token sem URL no próprio registro
    with pytest.raises(NativeMCPError, match="não tem nativeMcpUrl"):
        NativeMCPClient.from_profile(sandbox, allow_cloud=True)
    save_profile({"credentialRef": "acme"})
    assert native_connection(sandbox).blocked is None and NativeMCPClient.from_profile(sandbox, allow_cloud=True).url == "https://acme.test/mcp"


# Fase 3. credentials set: store fora do repositório e --no-link.

def test_credentials_set_refuses_a_store_inside_the_repository(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    monkeypatch.delenv("XDG_CONFIG_HOME")
    with pytest.raises(SystemExit, match="dentro deste repositório") as error:
        cli(credentials_cli, sandbox, "set", "--host", ACME[0], "--api-key-stdin", stdin=ACME[1], monkeypatch=monkeypatch)
    assert ACME[1] not in str(error.value)
    assert not [path for path in sandbox.rglob("*") if path.is_file() and ACME[1].encode() in path.read_bytes()]
    with pytest.raises(ValueError, match="dentro deste repositório"):
        project_config.link_instance(sandbox, profile="default", instance="acme", host=ACME[0], api_key=ACME[1])
    assert not (sandbox / ".config").exists()


def test_no_link_updates_only_the_global_instance(sandbox, monkeypatch):
    save_instance("acme", *ACME)
    save_profile({"host": BETA[0], "api_key": BETA[1]})
    before = stored_profile()
    payload = cli(credentials_cli, sandbox, "set", "--instance", "acme", "--host", "https://acme-new.test", "--api-key-stdin", "--no-link", stdin="synthetic-new-key", monkeypatch=monkeypatch)
    assert payload["linked"] is False and payload["instance"] == "acme" and payload["host_set"] is True and "direct_connection_replaced" not in payload
    assert store()["instances"]["acme"] == {"host": "https://acme-new.test", "api_key": "synthetic-new-key"} and stored_profile() == before
    assert "synthetic-new-key" not in dumped(payload) and "instance: acme" in credentials_cli.render_text(payload)
    other = sandbox.parent / "other"
    other.mkdir()
    (other / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "other-id", "profiles": {"default": {}}}))
    cli(credentials_cli, other, "set", "--instance", "acme", "--host", "https://acme-new.test", "--no-link", "--secret", "extra=synthetic-extra")
    assert "other-id" not in store()["projects"] and store()["instances"]["acme"]["secrets"] == {"extra": "synthetic-extra"}
    for argv in (("--no-link", "--host", ACME[0]), ("--credential-ref", "acme", "--no-link"), ("--instance", "acme", "--no-link")):
        with pytest.raises(SystemExit, match="--no-link"):
            cli(credentials_cli, sandbox, "set", *argv)


def test_no_link_runs_outside_a_project_and_still_refuses_a_store_inside_a_repository(sandbox, monkeypatch):
    # A dica do migrate para instância sem host roda de qualquer pasta, inclusive do diretório pessoal, que contém o store.
    import shutil
    import subprocess
    home = sandbox.parent / "home"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    edit_store(lambda data: data["instances"].__setitem__("legacy", {"api_key": "synthetic-legacy-key"}))
    payload = cli(credentials_cli, home, "set", "--instance", "legacy", "--host", ACME[0], "--no-link")
    assert payload["linked"] is False and payload["host_set"] is True and payload["api_key_source"] == "instance"
    assert store()["instances"]["legacy"] == {"api_key": "synthetic-legacy-key", "host": ACME[0]} and store()["projects"] == {}
    assert "synthetic-" not in dumped(payload)
    monkeypatch.setenv("HOME", str(sandbox))  # projeto com o store dentro dele: --no-link continua recusado
    with pytest.raises(SystemExit, match="dentro deste repositório"):
        cli(credentials_cli, sandbox, "set", "--instance", "legacy", "--host", BETA[0], "--no-link")
    monkeypatch.setenv("HOME", str(home))
    if shutil.which("git"):  # pasta sem projeto dentro de um repositório Git que contém o store: recusado
        subprocess.run(["git", "init", "-q", str(home)], check=True, capture_output=True, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        with pytest.raises(SystemExit, match="dentro deste repositório"):
            cli(credentials_cli, home, "set", "--instance", "legacy", "--host", BETA[0], "--api-key-stdin", "--no-link", stdin=BETA[1], monkeypatch=monkeypatch)
        assert store()["instances"]["legacy"] == {"api_key": "synthetic-legacy-key", "host": ACME[0]}


# Fase 3. doctor: dicas exatas, registros por comando sem host e backups do store com chave em texto.

def test_doctor_hints_bind_command_records_without_replacing_the_command(sandbox, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    save_profile({"api_key_command": ["op", "read", "op://Cofre/dev/credential"]})
    edit_store(lambda data: data["instances"].__setitem__("shared", {"api_key": "synthetic-shared-key"}))
    save_profile({"credentialRef": "shared"}, profile="other")
    unbound = next(item for item in doctor.diagnose(sandbox, home=tmp_path / "home")["secret_exposure"]["findings"] if item["check"] == "store_unbound_key")
    assert "profile default" in unbound["detail"] and "instância shared" in unbound["detail"] and "--api-key-stdin" not in unbound["action"]
    assert f"n8n-agent project credentials --root {sandbox} set --profile default --host URL`" in unbound["action"]
    assert f"n8n-agent project credentials --root {sandbox} set --instance shared --host URL --no-link`" in unbound["action"]
    cli(credentials_cli, sandbox, "set", "--host", ACME[0])  # o comando da dica vincula e mantém o comando de segredo
    assert stored_profile() == {"api_key_command": ["op", "read", "op://Cofre/dev/credential"], "host": ACME[0]}


def test_doctor_points_store_backups_with_plaintext_keys(sandbox, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "local_handshake", lambda *a, **k: {"status": "ok", "tools": [], "tools_count": 0})
    save_profile({"host": ACME[0], "api_key_command": ["op", "read", "op://Cofre/acme/credential"]})
    backups = project_config.secret_store_path().parent / "backups"
    (backups / "20261205T204756Z").mkdir(parents=True)
    (backups / "20261205T204756Z" / "credentials.json").write_text(json.dumps({"projects": {"repo-id": {"profiles": {"default": {"host": ACME[0], "api_key": "synthetic-old-key"}}}}, "instances": {}}))
    (backups / "20261206T000000Z").mkdir()
    (backups / "20261206T000000Z" / "credentials.json").write_text(json.dumps({"projects": {}, "instances": {"acme": {"host": ACME[0], "api_key": "<redacted>"}}}))
    report = doctor.diagnose(sandbox, home=tmp_path / "home")
    found = [item for item in report["secret_exposure"]["findings"] if item["check"] == "store_backup_plaintext_key"]
    assert len(found) == 1 and found[0]["level"] == "recommendation" and "backups/20261205T204756Z/credentials.json" in found[0]["detail"]
    assert "20261206T000000Z" not in found[0]["detail"] and "synthetic-old-key" not in dumped(report) + doctor.render_text(report)
    assert "store_plaintext_key" not in {check for check, _ in findings(report)}


def test_doctor_host_help_matches_its_behavior():
    help_text = doctor.build_parser().format_help()
    assert "sozinho é recusado" not in help_text and "--online" in help_text


# Fase 3. --protect-secrets: link simbólico do store e caminho pessoal fora do arquivo versionável.

def test_protect_secrets_covers_the_real_target_of_a_symlinked_store(sandbox, tmp_path, monkeypatch):
    from n8n_project.registration import claude_protection, register_client
    home = Path(os.environ["HOME"])
    vault = tmp_path / "vault" / "n8n-agent" / "config"
    vault.mkdir(parents=True)
    (home / ".config").mkdir()
    (home / ".config" / "n8n-agent").symlink_to(vault, target_is_directory=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    (sandbox / ".mcp.json").write_text(json.dumps({"mcpServers": {"n8n-agent": {"command": "n8n-agent"}}}))
    real = vault.resolve().as_posix()
    user = register_client("claude", "user", sandbox, home=home, components="none", protect_secrets=True, apply=True)
    data = claude_settings(home / ".claude" / "settings.json")
    assert user["applied"] and {"Read(~/.config/n8n-agent/**)", f"Read(/{real}/**)", f"Edit(/{real}/**)"} <= set(data["permissions"]["deny"])
    assert data["sandbox"]["filesystem"]["denyRead"] == ["~/.config/n8n-agent", real]
    assert claude_protection(sandbox, home=home)["protected"] is True
    data["permissions"]["deny"] = [rule for rule in data["permissions"]["deny"] if real not in rule]  # só o caminho do link
    (home / ".claude" / "settings.json").write_text(json.dumps(data))
    assert claude_protection(sandbox, home=home) == {"registered": True, "protected": False, "missing_rules": 2}


def test_protect_secrets_project_scope_keeps_personal_paths_out_of_the_shared_settings(sandbox, tmp_path):
    from n8n_project.registration import claude_protection, register_client
    home = Path(os.environ["HOME"])  # o store do sandbox fica fora do HOME: caminho absoluto pessoal
    plan = register_client("claude", "project", sandbox, home=home, components="none", protect_secrets=True, apply=True)
    shared, local = sandbox / ".claude" / "settings.json", sandbox / ".claude" / "settings.local.json"
    assert plan["applied"] and sorted(plan["written"]) == sorted([str(shared), str(local)])
    personal = (tmp_path / "config").as_posix()
    assert personal not in shared.read_text() and personal in local.read_text()
    assert any("settings.local.json" in warning for warning in plan["warnings"])
    assert claude_protection(sandbox, home=home)["protected"] is True


def test_doctor_gitignore_check_follows_git_rules_in_a_monorepo(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from n8n_project.doctor import diagnose
    if not shutil.which("git"):
        pytest.skip("git ausente")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    mono = tmp_path / "mono"
    root = mono / "apps" / "n8n"
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(mono)], check=True)
    (mono / ".gitignore").write_text("*.local.json\n.n8n-agent.local.json\n")  # regra só na raiz do monorepo
    (root / "n8n-agent.json").write_text('{"version": 1, "name": "app", "profiles": {"default": {}}}')
    codes = {item["check"] for item in diagnose(root)["secret_exposure"]["findings"]}
    assert "gitignore_local_config" not in codes
    (mono / ".gitignore").write_text("node_modules/\n")
    codes = {item["check"] for item in diagnose(root)["secret_exposure"]["findings"]}
    assert "gitignore_local_config" in codes
