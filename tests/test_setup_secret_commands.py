"""Setup com chave por comando (gerenciador de segredos) e com segredo no config versionado."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

# Reutiliza sandbox/fake API do setup também com --import-mode=importlib.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import api, connected, journal, run, sandbox  # noqa: E402,F401
from test_setup_global_instances import ACME, BETA, fleet, linked, setup_with, store, store_bytes, used  # noqa: E402,F401
from common import project_config  # noqa: E402
from n8n_project import setup  # noqa: E402

SECRET = "synthetic-command-key"


def secret_tool(tmp_path, *, fail=False, value=SECRET):
    """Gerenciador de segredos sintético: conta as chamadas e imprime a chave (ou falha com saída que nunca aparece)."""
    counter, script = tmp_path / "calls", tmp_path / "secret_tool.py"
    script.write_text("import pathlib, sys\n"
                      f"p = pathlib.Path({str(counter)!r})\n"
                      "p.write_text(str(int(p.read_text()) + 1) if p.exists() else '1')\n"
                      + ("print('saida-do-gerenciador'); sys.exit(3)\n" if fail else f"print({value!r})\n"))
    return [sys.executable, str(script)], counter


def calls(counter):
    return int(counter.read_text()) if counter.exists() else 0


def save(record_path, data):
    with project_config.secret_store_lock():
        payload = project_config.load_secret_store()
        target = payload
        for key in record_path[:-1]:
            target = target.setdefault(key, {})
        target[record_path[-1]] = data
        project_config.save_secret_store(payload)


def test_direct_profile_key_by_command_is_used_once_and_never_stored(sandbox, fleet, tmp_path):
    command, counter = secret_tool(tmp_path)
    project_id = project_config.load_project_config(sandbox)["id"]
    save(["projects", project_id, "profiles", "default"], {"host": ACME[0], "api_key_command": command})
    result = setup_with(sandbox)
    assert result["status"] == "prepared" and used(fleet) == [(ACME[0], SECRET)]
    assert calls(counter) == 1
    assert linked(sandbox) == {"host": ACME[0], "api_key_command": command}  # nenhuma chave em texto
    assert SECRET not in json.dumps(store()) and SECRET not in json.dumps(result)


def test_global_instance_key_by_command_links_without_storing_the_key(sandbox, fleet, tmp_path):
    command, counter = secret_tool(tmp_path)
    save(["instances", "vault"], {"host": ACME[0], "api_key_command": command})
    result = setup_with(sandbox, instance="vault")
    assert result["status"] == "prepared" and result["instance"] == {"name": "vault", "created": False}
    assert used(fleet) == [(ACME[0], SECRET)] and calls(counter) == 1  # validação e revalidação não executam o comando
    assert linked(sandbox) == {"credentialRef": "vault"}
    assert store()["instances"]["vault"] == {"host": ACME[0], "api_key_command": command}
    assert SECRET not in json.dumps(store())


def test_command_instance_refuses_an_explicit_key(sandbox, fleet, tmp_path):
    command, counter = secret_tool(tmp_path)
    save(["instances", "vault"], {"host": ACME[0], "api_key_command": command})
    with pytest.raises(setup.SetupError, match="obtém a chave por comando"):
        setup_with(sandbox, instance="vault", api_key=ACME[1])
    assert calls(counter) == 0 and not fleet


def test_failing_secret_command_is_actionable_without_its_output(sandbox, fleet, tmp_path):
    command, counter = secret_tool(tmp_path, fail=True)
    save(["instances", "vault"], {"host": ACME[0], "api_key_command": command})
    with pytest.raises(setup.SetupError) as exc:
        setup_with(sandbox, instance="vault")
    assert "código 3" in str(exc.value) and "saida-do-gerenciador" not in str(exc.value)
    assert calls(counter) == 1 and not fleet and "credentialRef" not in json.dumps(store().get("projects", {}))


def test_connected_setup_refuses_secret_in_versioned_config_before_writing(sandbox, fleet):
    sandbox.mkdir(parents=True)
    config = {"version": 1, "name": "repo", "profiles": {"default": {"host": ACME[0], "api_key": "synthetic-leaked-key"}}}
    (sandbox / "n8n-agent.json").write_text(json.dumps(config))
    before = sorted(path.relative_to(sandbox) for path in sandbox.rglob("*"))
    with pytest.raises(setup.SetupError, match="project migrate --apply --include-personal-store") as exc:
        setup_with(sandbox, host=ACME[0], api_key=ACME[1])
    assert "synthetic-leaked-key" not in str(exc.value) and not fleet
    assert sorted(path.relative_to(sandbox) for path in sandbox.rglob("*")) == before  # nada gravado no root
    assert run({"root": sandbox, "local_only": True})["status"] == "prepared"  # local-only não conecta: segue


def test_linked_command_instance_is_selected_again_without_option(sandbox, fleet, tmp_path):
    command, counter = secret_tool(tmp_path)
    save(["instances", "vault"], {"host": ACME[0], "api_key_command": command})
    setup_with(sandbox, instance="vault")
    again = setup_with(sandbox)  # sem --instance: o credentialRef do profile aponta para instância completa por comando
    assert again["status"] == "prepared" and again["instance"] == {"name": "vault", "created": False}
    assert used(fleet) == [(ACME[0], SECRET)] * 2 and calls(counter) == 2
    assert linked(sandbox) == {"credentialRef": "vault"}


# Regressões da verificação adversarial (fase 3): a chave por comando só vale para o host que a execução usa com
# ela; para outro host o comando nunca roda. Registro por comando sem host não recebe o host desta execução.


def profile_command(root, command, host=ACME[0]):
    """Profile do repositório no store pessoal com chave por comando, como `credentials set --api-key-command`."""
    save(["projects", project_config.load_project_config(root)["id"], "profiles", "default"], {**({"host": host} if host else {}), "api_key_command": command})


def assistant(answers, hidden):
    return {"interactive": True, "prompt": lambda label: next((value for key, value in answers.items() if label.startswith(key)), ""),
            "hidden": hidden, "display": lambda _: None}


@pytest.mark.parametrize("given", ["engine", "cli", "config-json"])
def test_command_key_is_never_sent_to_another_host(sandbox, fleet, tmp_path, given):
    command, counter = secret_tool(tmp_path)
    profile_command(sandbox, command)
    before = store_bytes()
    with pytest.raises(setup.SetupError, match=r"chave salva.*outro host.*--api-key-stdin.*comando de segredo não foi executado") as error:
        if given == "engine":
            setup_with(sandbox, host=BETA[0])
        else:
            argv = ["--root", str(sandbox), "--non-interactive", "--connected", "--remote-project-id", "p1"]
            if given == "cli":
                argv += ["--host", BETA[0]]
            else:  # host vindo do JSON de opções (--config), sem segredos
                options = tmp_path / "options.json"
                options.write_text(json.dumps({"host": BETA[0]}))
                argv += ["--config", str(options)]
            setup.collect_payload(setup.build_parser().parse_args(argv))
    assert calls(counter) == 0 and not fleet and store_bytes() == before
    assert SECRET not in str(error.value) and "remote_identity" not in journal(sandbox)


@pytest.mark.parametrize("record", ["profile", "instance"])
@pytest.mark.parametrize("how", ["default-from-option", "typed"])
def test_assistant_asks_hidden_key_instead_of_running_command_for_another_host(sandbox, fleet, tmp_path, record, how):
    command, counter = secret_tool(tmp_path)
    if record == "profile":
        profile_command(sandbox, command)
    else:
        save(["instances", "vault"], {"host": ACME[0], "api_key_command": command})
        project_config.set_project_credentials(sandbox, credential_ref="vault")
    asked = []
    def hidden(label):
        asked.append(label)
        return BETA[1]
    options = {"root": sandbox, "local_only": False, "remote_project_id": "p1", **({"host": BETA[0]} if how == "default-from-option" else {})}
    result = setup.run_setup(options, **assistant({"Conexão": "direta", "Host REST": "" if how == "default-from-option" else BETA[0]}, hidden))
    assert result["status"] == "prepared" and used(fleet) == [BETA] and len(asked) == 1 and calls(counter) == 0
    assert "comando de segredo salvo é de outro host" in asked[0] and "em texto no store pessoal" in asked[0]  # decisão informada
    assert SECRET not in json.dumps(store())


@pytest.mark.parametrize("interactive", [False, True], ids=["sem-perguntas", "assistente"])
def test_command_record_without_host_is_bound_only_by_a_user_decision(sandbox, fleet, tmp_path, interactive):
    command, counter = secret_tool(tmp_path)
    profile_command(sandbox, command, host=None)  # comando salvo sem host (versão anterior)
    before = store_bytes()
    # Sem decisão (assistente com "não" na pergunta de vínculo; sem --host): recusa com a dica, sem executar o comando.
    with pytest.raises(setup.SetupError, match=r"comando de segredo salvo sem host.*n8n-agent project credentials --root .+ set --profile default --host URL --api-key-command") as error:
        if interactive:
            setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"},
                            **assistant({"Conexão": "direta", "Host REST": ACME[0]}, lambda label: pytest.fail("chave pedida: o comando seria trocado por texto")))
        else:
            setup_with(sandbox)
    assert calls(counter) == 0 and not fleet and store_bytes() == before and SECRET not in str(error.value)
    # Com o host decidido (--host no terminal ou "sim" no assistente), o comando fica vinculado a ele e roda uma vez.
    if interactive:
        result = setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"},
                                 **assistant({"Conexão": "direta", "Host REST": ACME[0], "A chave salva deste profile não tem host vinculado": "sim"},
                                             lambda label: pytest.fail("chave pedida: o comando seria trocado por texto")))
    else:
        result = setup_with(sandbox, host=ACME[0])
    assert result["status"] == "prepared" and calls(counter) == 1 and used(fleet) == [(ACME[0], SECRET)]
    assert linked(sandbox)["host"] == ACME[0] and "api_key" not in linked(sandbox)


def test_command_record_without_host_binds_saved_config_host_on_first_use(sandbox, fleet, tmp_path):
    command, counter = secret_tool(tmp_path)
    sandbox.mkdir(parents=True)
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": {"host": ACME[0]}}}))
    profile_command(sandbox, command, host=None)
    for options in ({"host": "https://ACME.test/automation/settings/api"}, {}):  # o host salvo, em outra forma ou omitido
        assert setup_with(sandbox, **options)["status"] == "prepared"
    assert used(fleet) == [(ACME[0], SECRET)] * 2 and calls(counter) == 2
    assert linked(sandbox) == {"host": ACME[0], "api_key_command": command}  # vínculo no primeiro uso; nenhuma chave em texto


def test_mcp_host_argument_cannot_redirect_command_key(sandbox, fleet, tmp_path, monkeypatch):
    import mcp_server
    command, counter = secret_tool(tmp_path)
    profile_command(sandbox, command)
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
    before = store_bytes()
    with pytest.raises(ValueError, match=r"host já salvo.*n8n-agent project setup") as error:
        mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "host": "https://agent-chosen.test", "remote_project_id": "p1"})
    assert calls(counter) == 0 and not fleet and store_bytes() == before and not sandbox.exists()
    assert SECRET not in str(error.value)
    # O host já salvo (em qualquer forma) só confirma: segue com a chave do comando, sem gravá-la.
    result = json.loads(mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "host": ACME[0] + "/settings/api", "remote_project_id": "p1"}))
    assert result["status"] == "prepared" and used(fleet) == [(ACME[0], SECRET)] and linked(sandbox) == {"host": ACME[0], "api_key_command": command}


def test_profile_blocked_by_runtime_for_another_reason_stops_direct_setup(sandbox, fleet, tmp_path, monkeypatch):
    # Bloqueio da execução que não é de vínculo de host (p. ex. host inválido no config): mensagem dela, sem rede.
    command, counter = secret_tool(tmp_path)
    profile_command(sandbox, command)
    real = setup.resolve_project_credentials
    def blocked(root, **kw):
        return {**real(root, **kw), "api_key": None, "blocked": "Host efetivo inválido (sintético); corrija o config. Nenhuma requisição foi feita.", "blocked_reason": "invalid_host"}
    monkeypatch.setattr(setup, "resolve_project_credentials", blocked)
    monkeypatch.setattr(setup, "_refuse_versioned_secret", lambda root, profile: None)
    with pytest.raises(setup.SetupError, match="Host efetivo inválido"):
        setup_with(sandbox, host=ACME[0])
    assert not fleet and calls(counter) == 0


def test_command_key_obtained_after_store_change_is_not_sent(sandbox, fleet, tmp_path, monkeypatch):
    command, counter = secret_tool(tmp_path)
    profile_command(sandbox, command)
    real = setup.connection_credentials
    def changed(root, **kw):  # outra execução troca o host do registro entre a conferência e a execução do comando
        profile_command(sandbox, command, host=BETA[0])
        return real(root, **kw)
    monkeypatch.setattr(setup, "connection_credentials", changed)
    with pytest.raises(setup.SetupError, match="mudou durante o setup"):
        setup_with(sandbox)
    assert not fleet and calls(counter) == 1 and "remote_identity" not in journal(sandbox)


def test_rotated_command_key_resumes_profile_only_with_explicit_option(sandbox, fleet, tmp_path):
    command, counter = secret_tool(tmp_path)
    profile_command(sandbox, command)
    assert setup_with(sandbox)["status"] == "prepared"
    secret_tool(tmp_path, value="synthetic-rotated-command-key")  # o gerenciador passa a devolver a chave rotacionada
    with pytest.raises(setup.SetupError, match=r"conexão REST difere do journal.*--rotated-key"):
        setup_with(sandbox)
    result = setup_with(sandbox, rotated_key=True)
    assert result["status"] == "prepared" and any("--rotated-key" in item for item in result["pending"])
    assert setup_with(sandbox)["status"] == "prepared"  # a identidade nova fica registrada
    assert [key for _, key in used(fleet)] == [SECRET] + ["synthetic-rotated-command-key"] * 3
    assert "synthetic-rotated-command-key" not in json.dumps(journal(sandbox)) + json.dumps(store())


def test_final_doctor_reuses_the_validated_client_so_the_command_runs_once(sandbox, fleet, tmp_path, monkeypatch):
    command, counter = secret_tool(tmp_path)
    save(["instances", "vault"], {"host": ACME[0], "api_key_command": command})
    seen = {}
    def doctor(root, **kw):
        seen.update(kw)
        return {"project": {"status": "ok"}, "local_mcp": {"status": "ok"}, "rest": {"status": "supported"}, "identity": {"status": "unverified"}}
    monkeypatch.setattr(setup, "diagnose", doctor)
    assert setup_with(sandbox, instance="vault")["status"] == "prepared"
    assert seen.get("online") is True and seen.get("client") is fleet[-1] and calls(counter) == 1


def test_mcp_setup_forwards_only_schema_arguments(sandbox, monkeypatch):
    import mcp_server
    seen = {}
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    monkeypatch.setattr("n8n_project.setup.run_setup", lambda options, **kw: seen.update(options) or {"status": "planned"})
    mcp_server._project_setup({"local_only": True, "_key_by_command": True, "api_key_inline": False, "root": "/tmp/other"})
    assert "_key_by_command" not in seen and "api_key_inline" not in seen and seen["root"] == str(sandbox)
