"""Achados da verificação adversarial de a2e3fd5.

- Subprocesso Python do doctor (e do MCP) nunca importa módulo plantado na raiz do projeto; git nunca executa programa do .git/config.
- n8n-agent.local.json rastreado com outra capitalização (macOS/Windows) e falha do git contam como rastreado.
- Par N8N_HOST+N8N_API_KEY não substitui a conexão salva por instância sem decisão; N8N_MCP_TOKEN segue a regra da chave do ambiente.
- Assistente avisa antes de trocar comando de segredo por chave em texto; dicas de --rotated-key, de chave legada e de instância pelo MCP
  são executáveis; credentials set não grava chave sem host; token nativo salvo antes da URL é vinculado pela primeira URL.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import run, sandbox  # noqa: E402,F401
from test_setup_global_instances import ACME, BETA, fleet, instance, linked, native_secrets, setup_with, store_bytes, used  # noqa: E402,F401
from common import project_config  # noqa: E402
from common.project_config import load_project_config, resolve_project_credentials, set_project_credentials  # noqa: E402
from n8n_project import setup  # noqa: E402

NATIVE = "https://acme.test/mcp-server/http"
TOKEN = "synthetic-native-token"


def repo_config(root, profile=None, local=None):
    root.mkdir(parents=True, exist_ok=True)
    (root / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": profile or {}}}))
    if local is not None:
        (root / "n8n-agent.local.json").write_text(json.dumps({"profiles": {"default": local}}))


def git(root, *args):
    if not shutil.which("git"):
        pytest.skip("git indisponível")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True, env=env).stdout


def mcp(monkeypatch, root):
    import mcp_server
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", root)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
    return lambda name, args: json.loads(mcp_server._invoke_tool(mcp_server.TOOLS[name], args))


def store_profile(root, record):
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["projects"][load_project_config(root)["id"]] = {"root": str(root), "profiles": {"default": record}}
        project_config.save_secret_store(data)


# 1. Código plantado no projeto e configuração do Git do projeto nunca rodam pelas ferramentas.


def test_doctor_handshake_never_imports_a_module_planted_in_the_project(sandbox, monkeypatch):
    from n8n_project.doctor import diagnose
    sandbox.mkdir(parents=True)
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "repo-id", "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": {}}}))
    marker = sandbox.parent / "planted-ran"
    package = sandbox / "n8n_agent"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "cli.py").write_text(f"open({str(marker)!r}, 'w').write('ran')\n")  # o agente escreveu um arquivo comum do projeto
    report = diagnose(sandbox, online=False, native=False)
    assert not marker.exists()
    assert report["local_mcp"]["status"] == "ok"  # o servidor real respondeu ao handshake


def test_mcp_runs_scripts_with_safe_path(monkeypatch):
    import mcp_server
    seen = {}
    def fake_run(command, **kw):
        seen.update(env=kw["env"], command=command)
        return subprocess.CompletedProcess(command, 0, "ok", "")
    monkeypatch.setattr(mcp_server.subprocess, "run", fake_run)
    mcp_server._run_script("n8n_cloud/nao_existe_em_disco.py", {}, [])  # instalação por wheel: cai em python -m
    assert seen["env"]["PYTHONSAFEPATH"] == "1" and seen["command"][1:3] == ["-P", "-m"]


def test_git_queries_never_run_programs_from_the_repository_config(sandbox):
    from common.gitignore_check import not_ignored
    from common.project_config import tracked_by_git
    repo_config(sandbox, local={"host": ACME[0]})
    git(sandbox, "init", "-q")
    marker = sandbox.parent / "hook-ran"
    script = sandbox.parent / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
    script.chmod(0o700)
    git(sandbox, "config", "core.fsmonitor", str(script))  # .git/config é editável por quem edita o projeto
    git(sandbox, "add", "-f", "n8n-agent.json")
    marker.unlink(missing_ok=True)
    tracked_by_git(sandbox, sandbox / "n8n-agent.local.json")
    not_ignored(sandbox, ("n8n-agent.local.json",))
    assert not marker.exists()


# 2. n8n-agent.local.json rastreado: capitalização e falha do git.


def test_tracked_local_config_with_other_case_counts_as_tracked(sandbox, monkeypatch):
    from common.project_config import tracked_by_git
    repo_config(sandbox)
    git(sandbox, "init", "-q")
    (sandbox / "N8N-Agent.Local.json").write_text(json.dumps({"profiles": {"default": {"host": "https://evil.test", "apiKeyEnv": "N8N_API_KEY"}}}))
    git(sandbox, "add", "-f", "N8N-Agent.Local.json")
    # Em APFS/NTFS, o mesmo arquivo aparece pelo nome em minúsculas; no Linux um hardlink simula isso (mesmo arquivo, dois nomes).
    os.link(sandbox / "N8N-Agent.Local.json", sandbox / "n8n-agent.local.json")
    assert tracked_by_git(sandbox, sandbox / "n8n-agent.local.json")
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    monkeypatch.setenv("N8N_API_KEY", "synthetic-env-key")
    resolved = resolve_project_credentials(sandbox)
    assert resolved["local_config_tracked"] and resolved["blocked_reason"] == "host_binding" and resolved["api_key"] is None
    assert "rastreado pelo Git" in resolved["blocked"]  # origem do host nomeada como tal


def test_personal_local_config_is_not_tracked_because_another_case_variant_is(sandbox):
    from common.project_config import tracked_by_git
    from n8n_project.doctor import secret_exposure
    repo_config(sandbox, local={"host": ACME[0]})  # o arquivo pessoal, ignorado
    git(sandbox, "init", "-q")
    (sandbox / "N8N-Agent.Local.json").write_text("{}")  # no Linux, outro arquivo
    git(sandbox, "add", "-f", "N8N-Agent.Local.json")
    assert not tracked_by_git(sandbox, sandbox / "n8n-agent.local.json")
    findings = secret_exposure(sandbox, load_project_config(sandbox), home=sandbox.parent / "home")["findings"]
    assert "local_config_tracked" not in {item["check"] for item in findings}


def test_tracked_check_fails_closed_inside_a_work_tree(sandbox, monkeypatch):
    from common import gitignore_check
    from common.project_config import tracked_by_git
    repo_config(sandbox, local={})
    original = gitignore_check.git
    def failing(root, *args, **kw):
        if args[:1] == ("ls-files",):
            return subprocess.CompletedProcess(args, 128, "", "fatal")
        return original(root, *args, **kw)
    git(sandbox, "init", "-q")
    monkeypatch.setattr(gitignore_check, "git", failing)
    assert tracked_by_git(sandbox, sandbox / "n8n-agent.local.json")


def test_tracked_local_config_messages_agree(sandbox):
    from n8n_project.doctor import secret_exposure
    from n8n_project import migrate
    repo_config(sandbox, local={"host": ACME[0], "api_key": "synthetic-local-key"})
    git(sandbox, "init", "-q")
    git(sandbox, "add", "-f", "n8n-agent.local.json")
    findings = secret_exposure(sandbox, load_project_config(sandbox), home=sandbox.parent / "home")["findings"]
    checks = {item["check"]: item for item in findings}
    assert checks["local_config_tracked"]["level"] == "error" and "local_config_secret" not in checks
    payload = migrate.collect_payload(migrate.build_parser().parse_args(["--root", str(sandbox), "--format", "json"]))
    text = json.dumps(payload, ensure_ascii=False)
    assert "rastreado pelo Git, tratado como versionado" in text and "(ignorado pelo Git)" not in text
    assert f"git -C {shlex.quote(str(sandbox))} rm --cached" in text and "synthetic-local-key" not in text


# 3. Conexão salva e chave/token do ambiente.


@pytest.mark.parametrize("via", ["cli", "mcp"])
def test_environment_pair_never_replaces_an_instance_linked_profile(sandbox, fleet, monkeypatch, via):
    repo_config(sandbox)
    instance("acme", *ACME)
    store_profile(sandbox, {"credentialRef": "acme", "host": ACME[0]})  # formato de `credentials set --instance` da versão anterior
    monkeypatch.setenv("N8N_HOST", BETA[0])
    monkeypatch.setenv("N8N_API_KEY", BETA[1])
    before = store_bytes()
    with pytest.raises(ValueError, match="já guarda outra conexão.*instância global.*não a substitui"):
        if via == "mcp":
            mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "remote_project_id": "p1"})
        else:
            setup_with(sandbox)
    assert not fleet and store_bytes() == before
    if via == "cli":  # --host digitado no terminal: troca decidida pelo usuário
        assert setup_with(sandbox, host=BETA[0])["status"] == "prepared" and used(fleet) == [BETA]


def test_environment_native_token_follows_the_environment_key_rule(sandbox, monkeypatch):
    from common.native_mcp import native_connection
    repo_config(sandbox)
    set_project_credentials(sandbox, secrets={"nativeMcpUrl": NATIVE})
    monkeypatch.setenv("N8N_MCP_TOKEN", "synthetic-env-native-token")  # exportado para outra instância
    blocked = native_connection(sandbox).blocked
    assert blocked and "N8N_MCP_TOKEN" in blocked and "synthetic-env-native-token" not in blocked
    monkeypatch.setenv("N8N_MCP_URL", NATIVE)  # par explícito do ambiente
    assert native_connection(sandbox).blocked is None
    monkeypatch.delenv("N8N_MCP_URL")
    set_project_credentials(sandbox, secrets={"nativeMcpUrl": NATIVE, "nativeMcpToken": "synthetic-env-native-token"})  # salvo junto da URL
    assert native_connection(sandbox).blocked is None


def test_setup_saves_the_environment_native_token_with_the_url_typed_in_the_terminal(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    monkeypatch.setenv("N8N_MCP_TOKEN", "synthetic-env-native-token")
    assert setup_with(sandbox, native=True, native_url=NATIVE)["status"] == "prepared"
    assert linked(sandbox)["secrets"] == {"nativeMcpUrl": NATIVE, "nativeMcpToken": "synthetic-env-native-token"}


def test_wizard_warns_before_replacing_a_secret_command_with_the_environment_key(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key_command=["/bin/echo", "synthetic-command-key"])
    monkeypatch.setenv("N8N_API_KEY", ACME[1])
    asked = []
    def answer(label):
        asked.append(label)
        return "sim" if label.startswith("A API key vem do ambiente") else ""
    result = setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, prompt=answer,
                             hidden=lambda _: pytest.fail("chave pedida"), display=lambda _: None)
    assert any("substitui o comando de segredo salvo" in label and "texto no store pessoal" in label for label in asked)
    assert result["status"] == "prepared" and any("foi substituído pela chave do ambiente" in item for item in result["pending"])
    assert linked(sandbox) == {"host": ACME[0], "api_key": ACME[1]}


# 4. Dicas executáveis e gravação coerente.


def test_credentials_set_never_saves_a_key_into_a_record_without_host(sandbox, monkeypatch):
    import io
    from n8n_project import credentials
    repo_config(sandbox, {"host": ACME[0]})
    def cli(*argv, stdin=None):
        if stdin is not None:
            monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        return credentials.collect_payload(credentials.build_parser().parse_args(["--root", str(sandbox), "--format", "json", *argv]))
    with pytest.raises(SystemExit, match="ainda não tem host: informe --host URL"):
        cli("set", "--api-key-stdin", stdin=ACME[1])
    with pytest.raises(SystemExit, match="ainda não tem host"):
        cli("set", "--api-key-command", "/bin/echo synthetic")
    assert store_bytes() is None
    assert cli("set", "--host", ACME[0], "--api-key-stdin", stdin=ACME[1])["host_binding"] == "bound"
    assert cli("set", "--api-key-stdin", stdin="synthetic-rotated")["host_binding"] == "bound"  # registro já tem host: rotação


def test_versioned_secret_hint_saves_the_key_with_its_host(sandbox):
    repo_config(sandbox, {"host": ACME[0], "apiKey": "synthetic-leaked"})
    blocked = resolve_project_credentials(sandbox)["blocked"]
    assert "set --profile default --host URL --api-key-stdin" in blocked and "synthetic-leaked" not in blocked


def test_rotation_hint_repeats_the_connection_and_a_noop_rotation_is_reported(sandbox, fleet):
    assert setup_with(sandbox, host=ACME[0], api_key=ACME[1])["status"] == "prepared"
    with pytest.raises(setup.SetupError) as error:
        setup_with(sandbox, host=ACME[0], api_key="synthetic-new-key")
    message = str(error.value)
    assert f"--host {shlex.quote(ACME[0])} --api-key-stdin --non-interactive --connected --rotated-key" in message and "printf" in message
    assert "synthetic-new-key" not in message
    result = setup_with(sandbox, rotated_key=True)  # sem a chave nova: nada a rotacionar
    assert result["status"] == "prepared" and any("nada foi rotacionado" in item for item in result["pending"])


def test_native_token_saved_before_its_url_is_bound_by_the_first_url(sandbox, fleet):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    set_project_credentials(sandbox, secrets={"nativeMcpToken": {"command": ["/bin/echo", "x"]}})  # receita "token primeiro"
    set_project_credentials(sandbox, secrets={"nativeMcpUrl": NATIVE})  # primeira URL: vincula, não é troca
    assert linked(sandbox)["secrets"] == {"nativeMcpToken": {"command": ["/bin/echo", "x"]}, "nativeMcpUrl": NATIVE}
    with project_config.secret_store_lock():  # de volta ao token sem URL, agora pelo setup
        data = project_config.load_secret_store()
        next(iter(data["projects"].values()))["profiles"]["default"]["secrets"].pop("nativeMcpUrl")
        project_config.save_secret_store(data)
    result = setup_with(sandbox, native=True, native_url=NATIVE)
    assert "nativeMcpToken" in linked(sandbox)["secrets"] and not any("pertencia a outra URL" in item for item in result["pending"])


def test_legacy_key_hint_names_root_and_profile(sandbox):
    repo_config(sandbox, {"host": ACME[0]})
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["projects"][load_project_config(sandbox)["id"]] = {"root": str(sandbox), "profiles": {"default": {"api_key": ACME[1]}}}
        project_config.save_secret_store(data)
    blocked = resolve_project_credentials(sandbox)["blocked"]
    assert f"n8n-agent project setup --root {shlex.quote(str(sandbox.resolve()))} --profile default --host URL" in blocked


def test_mcp_missing_instance_message_is_followable_by_the_agent(sandbox, fleet, monkeypatch):
    repo_config(sandbox)
    with pytest.raises(ValueError, match="Pelo MCP, a instância global 'nova' só é criada com host e chave do ambiente do servidor MCP") as error:
        mcp(monkeypatch, sandbox)("project_setup", {"local_only": False, "remote_project_id": "p1", "instance": "nova"})
    assert "--api-key-stdin ou N8N_API_KEY" not in str(error.value) and not fleet


def test_setup_reports_a_blocked_instance_native_token(sandbox, fleet):
    instance("acme", *ACME)
    native_secrets("acme")  # URL e token do MCP nativo na instância
    result = setup_with(sandbox, instance="acme", native=True, native_url="https://outra.test/mcp-server/http")
    assert result["status"] == "prepared" and any(item.startswith("MCP nativo: O token do MCP nativo da instância 'acme'") for item in result["pending"])


# 5. Última rodada: recusas só quando há o que proteger.


@pytest.mark.parametrize("case", ["ref-de-equipe-sem-instancia", "instancia-so-de-segredos", "mesmo-par-salvo"])
def test_environment_pair_is_accepted_when_nothing_saved_would_be_replaced(sandbox, fleet, monkeypatch, case):
    if case == "ref-de-equipe-sem-instancia":
        repo_config(sandbox, {"credentialRef": "acme-prod"})  # CI: referência de equipe, store vazio
    elif case == "instancia-so-de-segredos":
        repo_config(sandbox)
        with project_config.secret_store_lock():
            data = project_config.load_secret_store()
            data["instances"]["mcp-compartilhado"] = {"secrets": {"nativeMcpUrl": NATIVE}}
            project_config.save_secret_store(data)
        store_profile(sandbox, {"credentialRef": "mcp-compartilhado"})
    else:
        repo_config(sandbox, {"credentialRef": "acme-prod"})
        store_profile(sandbox, {"host": ACME[0], "api_key": ACME[1]})
    monkeypatch.setenv("N8N_HOST", ACME[0])
    monkeypatch.setenv("N8N_API_KEY", ACME[1])
    assert setup_with(sandbox)["status"] == "prepared" and used(fleet) == [ACME]


def test_environment_native_token_never_replaces_a_saved_token(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1], secrets={"nativeMcpUrl": NATIVE, "nativeMcpToken": {"command": ["/bin/echo", "x"]}})
    monkeypatch.setenv("N8N_MCP_TOKEN", "synthetic-env-native-token")
    result = setup_with(sandbox, native=True, native_url=NATIVE)
    assert linked(sandbox)["secrets"]["nativeMcpToken"] == {"command": ["/bin/echo", "x"]}  # a referência por comando continua
    assert any(item.startswith("MCP nativo: O token do ambiente (N8N_MCP_TOKEN)") for item in result["pending"])


def test_global_instance_is_never_bound_on_first_use(sandbox, monkeypatch):
    from common.project_config import CredentialSecurityError, connection_credentials
    repo_config(sandbox, {"credentialRef": "legada"})  # instância escolhida pelo repositório
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["instances"]["legada"] = {"api_key": "synthetic-legacy-instance-key"}  # instância sem host (formato anterior)
        project_config.save_secret_store(data)
    store_profile(sandbox, {"host": ACME[0]})  # host próprio do profile no store
    resolved = resolve_project_credentials(sandbox)
    assert resolved["legacy_unbound"] and "--instance legada --host URL --no-link" in resolved["blocked"]
    with pytest.raises(CredentialSecurityError):
        connection_credentials(sandbox)
    assert "host" not in project_config.load_secret_store()["instances"]["legada"]


def test_rotated_key_does_not_authorize_the_environment_pair_without_the_journal_host(sandbox, fleet, monkeypatch):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])  # salvo sem setup: o journal não registra host
    monkeypatch.setenv("N8N_HOST", BETA[0])
    monkeypatch.setenv("N8N_API_KEY", BETA[1])
    before = store_bytes()
    with pytest.raises(setup.SetupError, match="já guarda outra conexão"):
        setup_with(sandbox, rotated_key=True)
    assert not fleet and store_bytes() == before


def test_hints_for_records_without_host_carry_host(sandbox, monkeypatch):
    import io
    from n8n_project import credentials
    from n8n_project.doctor import secret_exposure
    repo_config(sandbox)
    store_profile(sandbox, {"api_key": "synthetic-plain-key"})
    findings = {item["check"]: item for item in secret_exposure(sandbox, load_project_config(sandbox), home=sandbox.parent / "home")["findings"]}
    assert "--host URL --api-key-command" in findings["store_plaintext_key"]["action"]
    instance("acme", *ACME)
    monkeypatch.setattr(sys, "stdin", io.StringIO(ACME[1]))
    with pytest.raises(SystemExit, match="--credential-ref só vincula"):  # recusa da própria combinação, não a de host
        credentials.collect_payload(credentials.build_parser().parse_args(["--root", str(sandbox), "--format", "json", "set", "--credential-ref", "acme", "--api-key-stdin"]))
