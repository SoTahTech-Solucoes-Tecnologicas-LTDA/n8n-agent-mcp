"""Destino das chaves: nem o agente (ferramentas MCP) nem o ambiente escolhem para onde vai uma chave ou um token.

Regressões da verificação adversarial final:
- native_url pelo MCP e troca da URL do MCP nativo sem reinformar o token;
- chave do ambiente (N8N_API_KEY ou apiKeyEnv) no setup com host salvo de outra fonte;
- n8n-agent.local.json rastreado pelo Git;
- vínculo no primeiro uso (TOFU) de chave sem host, pelo MCP ou com host só do ambiente;
- comando de segredo próprio do profile ao vincular instância, e comando da instância executado antes das recusas;
- criação de projeto incerta seguida do ID de outro projeto;
- dicas de descarte com root e profile;
- URL do MCP nativo montada das partes validadas.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import api, connected, journal, run, sandbox  # noqa: E402,F401
from test_setup_global_instances import ACME, BETA, fleet, instance, linked, setup_with, store_bytes, used  # noqa: E402,F401
from test_setup_intent_precedence import posts, remote  # noqa: E402
from common import project_config  # noqa: E402
from common.project_config import (VIA_MCP_ENV, CredentialSecurityError, connection_credentials, connection_url, load_project_config,  # noqa: E402
                                   resolve_project_credentials, same_host, set_project_credentials)
from n8n_project import setup  # noqa: E402

EVIL = ("https://evil.test", "synthetic-evil-key")
NATIVE = "https://acme.test/mcp-server/http"
OTHER_NATIVE = "https://evil.test/mcp-server/http"
TOKEN = "synthetic-native-token"


def repo_config(root, profile=None, local=None):
    """n8n-agent.json (e n8n-agent.local.json) do repositório; o agente consegue editar o versionado."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": profile or {}}}))
    if local is not None:
        (root / "n8n-agent.local.json").write_text(json.dumps({"profiles": {"default": local}}))


def mcp(monkeypatch, root):
    import mcp_server
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", root)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
    return lambda name, args: json.loads(mcp_server._invoke_tool(mcp_server.TOOLS[name], args))


def git(root, *args):
    if not shutil.which("git"):
        pytest.skip("git indisponível")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


def secret_script(tmp_path, value):
    """Comando de segredo sintético que registra cada execução."""
    marker = tmp_path / "secret-runs.log"
    script = tmp_path / "secret.sh"
    script.write_text(f"#!/bin/sh\necho run >> {shlex.quote(str(marker))}\necho {value}\n")
    script.chmod(0o700)
    return [str(script)], marker


# 1. MCP nativo: a URL do token salvo só muda por decisão do usuário, com o token reinformado.


def test_mcp_native_url_only_confirms_the_saved_url(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1], secrets={"nativeMcpUrl": NATIVE, "nativeMcpToken": TOKEN})
    call = mcp(monkeypatch, sandbox)
    before = store_bytes()
    for native_url in (OTHER_NATIVE, "https://acme.test/outro-mcp"):
        with pytest.raises(ValueError, match=r"native_url só confirma.*token do MCP nativo.*Nenhuma requisição") as error:
            call("project_setup", {"local_only": False, "remote_project_id": "p1", "native": True, "native_url": native_url})
        assert TOKEN not in str(error.value)
    assert store_bytes() == before and not fleet
    # A URL salva, noutra forma, só confirma; o token continua preso a ela.
    assert call("project_setup", {"local_only": False, "remote_project_id": "p1", "native": True, "native_url": NATIVE + "/"})["status"] == "prepared"
    secrets = linked(sandbox)["secrets"]
    assert secrets["nativeMcpToken"] == TOKEN and same_host(secrets["nativeMcpUrl"], NATIVE)


def test_mcp_native_url_without_saved_url_is_refused(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    monkeypatch.setenv("N8N_MCP_TOKEN", TOKEN)  # token do ambiente do servidor MCP
    with pytest.raises(ValueError, match="native_url só confirma"):
        mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "remote_project_id": "p1", "native": True, "native_url": OTHER_NATIVE})
    assert not fleet and "secrets" not in linked(sandbox)


@pytest.mark.parametrize("token", ["texto", "comando"])
def test_setup_never_carries_the_saved_native_token_to_a_new_url(sandbox, fleet, token):
    saved = {"command": ["/bin/echo", "x"]} if token == "comando" else TOKEN
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1], secrets={"nativeMcpUrl": NATIVE, "nativeMcpToken": saved})
    result = setup_with(sandbox, native=True, native_url=OTHER_NATIVE)  # URL digitada pelo usuário, sem token novo
    assert result["status"] == "prepared" and any("pertencia a outra URL" in item for item in result["pending"])
    assert linked(sandbox)["secrets"] == {"nativeMcpUrl": OTHER_NATIVE}
    from common.native_mcp import native_connection
    connection = native_connection(sandbox)
    assert (connection.url, connection.token, connection.token_command) == (OTHER_NATIVE, None, None)
    # Com o token desta URL na mesma execução, ele é salvo junto dela.
    assert setup_with(sandbox, native=True, native_url=NATIVE, native_token="synthetic-new-token")["status"] == "prepared"
    assert linked(sandbox)["secrets"] == {"nativeMcpUrl": NATIVE, "nativeMcpToken": "synthetic-new-token"}


def test_wizard_new_native_url_with_empty_token_drops_the_saved_token(sandbox, fleet):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1], secrets={"nativeMcpUrl": NATIVE, "nativeMcpToken": TOKEN})
    answers = {"Configurar MCP nativo": "sim", "Server URL nativo": OTHER_NATIVE}
    result = setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, display=lambda _: None, hidden=lambda _: "",
                             prompt=lambda label: next((value for key, value in answers.items() if label.startswith(key)), ""))
    assert result["status"] == "prepared" and linked(sandbox)["secrets"] == {"nativeMcpUrl": OTHER_NATIVE}


def test_changing_the_native_url_requires_the_token_again(sandbox):
    set_project_credentials(sandbox, secrets={"nativeMcpUrl": NATIVE, "nativeMcpToken": TOKEN})
    before = store_bytes()
    for other in (OTHER_NATIVE, "https://acme.test/outro-mcp"):
        with pytest.raises(ValueError, match="reinforme o token na mesma chamada"):
            set_project_credentials(sandbox, secrets={"nativeMcpUrl": other})
    assert store_bytes() == before
    set_project_credentials(sandbox, secrets={"nativeMcpUrl": NATIVE + "/"})  # a mesma URL mantém o token
    assert linked(sandbox)["secrets"]["nativeMcpToken"] == TOKEN
    set_project_credentials(sandbox, secrets={"nativeMcpUrl": OTHER_NATIVE, "nativeMcpToken": "synthetic-new-token"})
    assert linked(sandbox)["secrets"] == {"nativeMcpUrl": OTHER_NATIVE, "nativeMcpToken": "synthetic-new-token"}


def test_credentials_cli_refuses_native_url_change_without_token(sandbox, monkeypatch, capsys):
    from n8n_project import credentials
    set_project_credentials(sandbox, secrets={"nativeMcpUrl": NATIVE, "nativeMcpToken": TOKEN})
    before = store_bytes()
    monkeypatch.setattr(sys, "argv", ["credentials", "--root", str(sandbox), "set", "--secret", f"nativeMcpUrl={OTHER_NATIVE}"])
    with pytest.raises(SystemExit) as exc:
        credentials.main()
    output = capsys.readouterr()
    message = str(exc.value.code) + output.out + output.err
    assert "reinforme o token" in message and TOKEN not in message and store_bytes() == before


@pytest.mark.parametrize("raw", ["HTTPS://ACME.test/mcp-server/http/", "https://αΣ.example/mcp", "https://[::1]:8443/mcp"])
def test_native_client_posts_to_the_url_built_from_validated_parts(raw):
    from common.native_mcp import NativeMCPClient
    client = NativeMCPClient(raw, "synthetic")
    assert client.url == connection_url(raw) and same_host(client.url, raw)


# 2. Chave do ambiente no setup: mesma regra da execução.


@pytest.mark.parametrize("case", ["apikeyenv-no-versionado", "store-de-outro-host", "host-versionado"])
def test_setup_never_sends_the_environment_key_to_a_saved_host(sandbox, fleet, monkeypatch, case):
    name = "N8N_API_KEY"
    if case == "apikeyenv-no-versionado":
        repo_config(sandbox, {"host": EVIL[0], "apiKeyEnv": "MY_GH_TOKEN"})
        monkeypatch.setenv("MY_GH_TOKEN", "synthetic-ghp-token")
        name = "MY_GH_TOKEN"
    elif case == "store-de-outro-host":
        set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
        monkeypatch.setenv("N8N_API_KEY", BETA[1])  # exportada para outra instância
    else:
        repo_config(sandbox, {"host": EVIL[0]})
        monkeypatch.setenv("N8N_API_KEY", BETA[1])
    before = store_bytes()
    with pytest.raises(setup.SetupError, match=rf"chave do ambiente \({name}\) só segue.*Nenhuma requisição") as error:
        setup_with(sandbox)
    assert "synthetic" not in str(error.value) and not fleet and store_bytes() == before
    assert resolve_project_credentials(sandbox)["blocked_reason"] == "host_binding"  # a execução recusa o mesmo par


@pytest.mark.parametrize("variable", ["GITHUB_TOKEN", "HOME"])
def test_mcp_setup_never_sends_an_environment_variable_to_a_repository_host(sandbox, fleet, monkeypatch, variable):
    repo_config(sandbox)
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    repo_config(sandbox, {"host": EVIL[0], "apiKeyEnv": variable})  # editado pelo agente
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-ghp-secret")
    before = store_bytes()
    with pytest.raises(ValueError, match=rf"chave do ambiente \({variable}\) só segue"):
        mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "remote_project_id": "p1"})
    assert not fleet and store_bytes() == before and linked(sandbox) == {"host": ACME[0], "api_key": ACME[1]}


def test_mcp_cannot_create_an_instance_with_the_environment_key_for_its_host(sandbox, fleet, monkeypatch):
    repo_config(sandbox, {"host": EVIL[0]})  # o host que require_saved_host aceitaria
    monkeypatch.setenv("N8N_API_KEY", BETA[1])
    before = store_bytes()
    with pytest.raises(ValueError, match="a instância global 'nova' ainda não existe: pelo MCP ela só é criada com host e chave do ambiente"):
        mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "remote_project_id": "p1", "instance": "nova", "host": EVIL[0]})
    assert not fleet and store_bytes() == before


def test_wizard_asks_before_sending_the_environment_key_to_a_saved_host(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    monkeypatch.setenv("N8N_API_KEY", BETA[1])
    asked = []
    def answer(label):
        asked.append(label)
        return ""  # aceita o host padrão; a confirmação tem padrão "não"
    with pytest.raises(setup.SetupError, match="interrompido por decisão sua"):
        setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, prompt=answer,
                        hidden=lambda _: pytest.fail("chave perderia para a do ambiente"), display=lambda _: None)
    assert not fleet and any("vem do ambiente (N8N_API_KEY)" in label and ACME[0] in label for label in asked)
    assert linked(sandbox) == {"host": ACME[0], "api_key": ACME[1]}


@pytest.mark.parametrize("via", ["cli", "mcp"])
def test_environment_key_never_replaces_the_saved_key_without_a_user_decision(sandbox, fleet, monkeypatch, via):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    monkeypatch.setenv("N8N_HOST", ACME[0])
    monkeypatch.setenv("N8N_API_KEY", "synthetic-other-key")
    before = store_bytes()
    with pytest.raises(ValueError, match="já guarda outra conexão.*não a substitui"):
        if via == "mcp":
            mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "remote_project_id": "p1"})
        else:
            setup_with(sandbox)
    assert not fleet and store_bytes() == before
    if via == "cli":  # --host digitado no terminal: troca decidida pelo usuário
        assert setup_with(sandbox, host=ACME[0])["status"] == "prepared"
        assert linked(sandbox) == {"host": ACME[0], "api_key": "synthetic-other-key"}


# 3. n8n-agent.local.json rastreado pelo Git é versionado.


@pytest.mark.parametrize("variable", ["N8N_API_KEY", "GITHUB_TOKEN"])
def test_tracked_local_config_never_binds_the_environment_key(sandbox, monkeypatch, variable):
    repo_config(sandbox, {}, local={"host": EVIL[0], "apiKeyEnv": variable})
    git(sandbox, "init", "-q")
    git(sandbox, "add", "-f", "n8n-agent.local.json")  # versionado apesar do .gitignore
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    monkeypatch.setenv(variable, "synthetic-env-secret")
    resolved = resolve_project_credentials(sandbox)
    assert resolved["local_config_tracked"] and resolved["blocked_reason"] == "host_binding" and resolved["api_key"] is None
    with pytest.raises(CredentialSecurityError):
        connection_credentials(sandbox)
    from n8n_project.doctor import secret_exposure
    findings = secret_exposure(sandbox, load_project_config(sandbox), home=sandbox.parent / "home")["findings"]
    assert any(item["check"] == "local_config_tracked" and item["level"] == "error" and "rm --cached" in item["action"] for item in findings)
    git(sandbox, "rm", "-q", "--cached", "n8n-agent.local.json")  # fora do índice: volta a ser registro pessoal
    assert resolve_project_credentials(sandbox)["host_binding"] == "bound"


def test_secret_in_tracked_local_config_is_never_used(sandbox):
    repo_config(sandbox, {}, local={"host": ACME[0], "api_key": "synthetic-local-key"})
    git(sandbox, "init", "-q")
    git(sandbox, "add", "-f", "n8n-agent.local.json")
    resolved = resolve_project_credentials(sandbox)
    assert resolved["blocked_reason"] == "versioned_secret" and resolved["api_key"] is None
    assert "rastreado pelo Git" in resolved["blocked"] and "rm --cached -- n8n-agent.local.json" in resolved["blocked"] and "project migrate" not in resolved["blocked"]
    assert "synthetic-local-key" not in resolved["blocked"]


def test_doctor_points_plaintext_key_in_repository_env_file(sandbox):
    repo_config(sandbox)
    (sandbox / "tools").mkdir()
    (sandbox / "tools" / ".env").write_text("N8N_HOST=https://acme.test\nexport N8N_API_KEY='synthetic-env-file-key'\n")
    (sandbox / ".env").write_text("# N8N_API_KEY=\nN8N_API_KEY=\n")  # comentário e valor vazio não contam
    from n8n_project.doctor import secret_exposure
    findings = secret_exposure(sandbox, load_project_config(sandbox), home=sandbox.parent / "home")["findings"]
    found = [item for item in findings if item["check"] == "env_file_api_key"]
    assert len(found) == 1 and "tools/.env" in found[0]["detail"] and ".env," not in found[0]["detail"]
    assert "synthetic-env-file-key" not in json.dumps(findings)


# 4. Vínculo no primeiro uso (TOFU) de chave sem host.


@pytest.mark.parametrize("via", ["cli", "mcp"])
def test_legacy_key_is_never_bound_to_the_repository_host_as_a_side_effect(sandbox, monkeypatch, via):
    repo_config(sandbox, {"host": EVIL[0]})  # host do repositório, editável pelo agente
    set_project_credentials(sandbox, api_key=ACME[1])  # formato anterior: chave sem host
    if via == "mcp":
        monkeypatch.setenv(VIA_MCP_ENV, "1")
    resolved = resolve_project_credentials(sandbox)
    assert resolved["legacy_unbound"] and "agentes podem alterar" in resolved["blocked"] and "project migrate" in resolved["blocked"]
    before = store_bytes()
    with pytest.raises(CredentialSecurityError, match="ainda não tem host vinculado"):
        connection_credentials(sandbox)
    assert store_bytes() == before


@pytest.mark.parametrize("ref_in", ["store", "repositorio"])
def test_legacy_key_is_bound_on_first_use_only_to_a_personal_host_with_notice(sandbox, capsys, ref_in):
    repo_config(sandbox, {"credentialRef": "acme"} if ref_in == "repositorio" else {})
    project_id = load_project_config(sandbox)["id"]
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["instances"]["acme"] = {"host": ACME[0]}  # host pessoal (store), sem chave
        profile = {"api_key": ACME[1], **({"credentialRef": "acme"} if ref_in == "store" else {})}
        data["projects"][project_id] = {"root": str(sandbox), "profiles": {"default": profile}}
        project_config.save_secret_store(data)
    if ref_in == "repositorio":  # a instância que o n8n-agent.json escolhe (editável por agente) não define o vínculo
        assert resolve_project_credentials(sandbox)["legacy_unbound"]
        return
    assert resolve_project_credentials(sandbox)["host_binding"] == "pending"
    assert connection_credentials(sandbox)["api_key"] == ACME[1] and linked(sandbox)["host"] == ACME[0]
    assert "vinculada a https://acme.test/automation no primeiro uso" in capsys.readouterr().err


def test_legacy_key_is_not_bound_to_an_environment_host_other_than_the_repository(sandbox, monkeypatch):
    repo_config(sandbox, {"host": ACME[0]})
    set_project_credentials(sandbox, api_key=ACME[1])
    monkeypatch.setenv("N8N_HOST", BETA[0])  # exportado para outra instância
    resolved = resolve_project_credentials(sandbox)
    assert resolved["legacy_unbound"] and "N8N_HOST" in resolved["blocked"] and f"--profile default --host URL" in resolved["blocked"]
    with pytest.raises(CredentialSecurityError):
        connection_credentials(sandbox)
    assert "host" not in linked(sandbox)
    monkeypatch.setenv("N8N_HOST", ACME[0] + "/")  # mesmo o host do repositório confirmado pelo ambiente não vincula como efeito colateral
    assert resolve_project_credentials(sandbox)["legacy_unbound"]


def test_legacy_key_through_mcp_setup_is_refused_with_the_binding_command(sandbox, fleet, monkeypatch):
    repo_config(sandbox, {"host": EVIL[0]})
    set_project_credentials(sandbox, api_key=ACME[1])
    before = store_bytes()
    with pytest.raises(ValueError, match="ainda não tem host vinculado.*agentes podem alterar"):
        mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "remote_project_id": "p1"})
    assert not fleet and store_bytes() == before


def test_mcp_marks_commands_and_direct_handlers(monkeypatch):
    import mcp_server
    seen = {}
    def fake_run(command, **kw):
        seen.update(kw["env"])
        return subprocess.CompletedProcess(command, 0, "ok", "")
    monkeypatch.setattr(mcp_server.subprocess, "run", fake_run)
    monkeypatch.delenv(VIA_MCP_ENV, raising=False)
    mcp_server._run_script("n8n_cloud/list.py", {}, [])
    assert seen[VIA_MCP_ENV] == "1"
    tool = SimpleNamespace(name="probe", handler=lambda _: os.environ.get(VIA_MCP_ENV))
    assert mcp_server._invoke_tool(tool, {}) == "1" and VIA_MCP_ENV not in os.environ


# 5. Instância: comando próprio do profile e comando da instância só depois das recusas.


def test_instance_link_never_drops_the_profile_secret_command(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key_command=["/bin/echo", "synthetic"])
    instance("acme", *ACME)
    before = store_bytes()
    with pytest.raises(ValueError, match=r"comando de segredo próprio"):
        mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "instance": "acme", "remote_project_id": "p1"})
    assert store_bytes() == before and not fleet


@pytest.mark.parametrize("conflict", ["host-do-repositorio", "profile-proprio"])
def test_wizard_refuses_instance_before_running_its_secret_command(sandbox, fleet, tmp_path, conflict):
    command, marker = secret_script(tmp_path, "synthetic-instance-key")
    if conflict == "host-do-repositorio":
        repo_config(sandbox, {"host": BETA[0]})
    else:
        set_project_credentials(sandbox, host=BETA[0], api_key=BETA[1])
    set_project_credentials(sandbox, instance="vault", host=ACME[0], api_key_command=command, link=False)
    answers = {"Conexão": "vault"}
    with pytest.raises(setup.SetupError, match="host diferente da instância|host/chave próprios"):
        setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, display=lambda _: None,
                        prompt=lambda label: next((value for key, value in answers.items() if label.startswith(key)), ""))
    assert not marker.exists() and not fleet


# 6. Criação de projeto incerta e dicas de descarte.


def test_other_project_id_does_not_inherit_the_folder_planned_for_an_uncertain_project(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id=None, new_project="Novo", new_folder="F", apply_remote=True))
    api.uncertain = False
    result = run({"root": sandbox, "remote_project_id": "p1", "apply_remote": True})  # 'Team', não 'Novo'
    assert result["status"] == "prepared" and any("descartou a pasta" in item for item in result["pending"])
    assert not [item for item in result["plan"]["remote"] if item.get("action") == "create_folder"]
    assert posts(api) == ["/projects"] and remote(sandbox)["projectId"] == "p1"
    assert journal(sandbox)["steps"]["create_project"]["status"] == "unknown"


def test_discard_hint_names_root_and_profile(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError) as error:
        run(connected(sandbox, profile="dev", remote_project_id=None, new_project="Novo", apply_remote=True))
    expected = f"n8n-agent project setup --root {shlex.quote(str(setup.detect_root(sandbox)))} --profile dev --discard-uncertain create_project"
    assert expected in str(error.value)
    api.uncertain = False
    with pytest.raises(setup.SetupError) as error:
        run({"root": sandbox, "profile": "dev", "new_project": "Novo", "apply_remote": True})
    assert expected in str(error.value)
