"""Setup com chave por comando (gerenciador de segredos) e com segredo no config versionado."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

# Reutiliza sandbox/fake API do setup também com --import-mode=importlib.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import run, sandbox  # noqa: E402,F401
from test_setup_global_instances import ACME, fleet, linked, setup_with, store, used  # noqa: E402,F401
from common import project_config  # noqa: E402
from n8n_project import setup  # noqa: E402

SECRET = "synthetic-command-key"


def secret_tool(tmp_path, *, fail=False):
    """Gerenciador de segredos sintético: conta as chamadas e imprime a chave (ou falha com saída que nunca aparece)."""
    counter, script = tmp_path / "calls", tmp_path / "secret_tool.py"
    script.write_text("import pathlib, sys\n"
                      f"p = pathlib.Path({str(counter)!r})\n"
                      "p.write_text(str(int(p.read_text()) + 1) if p.exists() else '1')\n"
                      + ("print('saida-do-gerenciador'); sys.exit(3)\n" if fail else f"print({SECRET!r})\n"))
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
