"""Setup: problemas pré-existentes da verificação adversarial.

Criação incerta resolvida pelo ID informado, nome/workflowsDir sem dado velho, chave salva só para o host do
próprio registro, valores do config do repositório que prevalecem em tempo de execução e pasta de projeto novo
no assistente.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sys

import pytest

# Reutiliza sandbox/fakes do setup também com --import-mode=importlib.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import api, connected, journal, run, sandbox  # noqa: E402,F401
from test_setup_global_instances import ACME, BETA, fleet, instance, linked, setup_with, store_bytes, used  # noqa: E402,F401
from test_setup_intent_precedence import distinct_ids, posts, remote  # noqa: E402
from common.project_config import resolve_project_credentials, set_project_credentials  # noqa: E402
from n8n_project import setup  # noqa: E402


def config(root):
    return json.loads((root / "n8n-agent.json").read_text())


def step(root, name):
    return journal(root)["steps"][name]


def folders_by_project(api, tree):
    """Fake com pastas por projeto (o padrão devolve as mesmas pastas para qualquer projeto)."""
    original = api.get
    def get(endpoint, **kw):
        if endpoint.startswith("/projects/") and endpoint.endswith("/folders"):
            api.calls.append(("GET", endpoint, kw))
            data = tree[endpoint.split("/")[2]]
            return {"data": data, "count": len(data)}
        return original(endpoint, **kw)
    api.get = get


# 1. Criação incerta: o ID informado pelo usuário resolve a etapa, sem repetir o POST, e libera novas criações.


def created_by_uncertain_post(api, folder_id, name, project="p1"):
    """A pasta que o POST incerto criou de fato, conferida pelo usuário no n8n."""
    api.folders.append({"id": folder_id, "name": name, "homeProject": {"id": project, "type": "personal"}, "parentFolderId": "0"})


def test_folder_id_resolves_uncertain_creation_and_allows_new_creations(sandbox, api):
    distinct_ids(api)
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    api.uncertain = False
    created_by_uncertain_post(api, "f-chosen", "Chosen")  # só a pasta de mesmo nome resolve a incerteza
    assert run({"root": sandbox, "remote_folder_id": "f-chosen"})["status"] == "prepared"
    resolved = step(sandbox, "create_folder")
    assert resolved["status"] == "resolved_by_user" and resolved["result"] == {"folder_id": "f-chosen"}
    assert resolved["intent"] == {"project_id": "p1", "name": "Chosen", "parent_id": "0"}  # auditoria
    assert run({"root": sandbox, "new_folder": "Other", "apply_remote": True})["status"] == "prepared"
    assert remote(sandbox)["folderId"] == "f-other"
    # A intenção incerta nunca repete o POST: segue para o ID informado.
    result = run({"root": sandbox, "new_folder": "Chosen", "apply_remote": True})
    assert result["status"] == "prepared" and result["plan"]["remote"] == [] and remote(sandbox)["folderId"] == "f-chosen"
    assert posts(api) == ["/projects/p1/folders"] * 2


def test_uncertain_folder_is_resolved_only_by_a_folder_with_the_same_name(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, new_folder="Reports", apply_remote=True))
    api.uncertain = False
    selected = run({"root": sandbox, "remote_folder_id": "f1"})  # 'Existing': outra pasta, vale só como seleção
    assert selected["status"] == "prepared" and step(sandbox, "create_folder")["status"] == "unknown"
    assert any("create_folder" in item and "'Reports'" in item and "--discard-uncertain create_folder" in item for item in selected["pending"])
    with pytest.raises(setup.SetupError, match="POST não será repetido"):
        run({"root": sandbox, "new_folder": "Reports", "apply_remote": True})
    created_by_uncertain_post(api, "f-reports", "Reports")
    resolved = run({"root": sandbox, "remote_folder_id": "f-reports"})
    assert step(sandbox, "create_folder")["status"] == "resolved_by_user"
    assert any("create_folder" in item and "resolvida" in item for item in resolved["pending"])
    assert posts(api) == ["/projects/p1/folders"]


def test_uncertain_project_is_resolved_only_by_a_project_with_the_same_name(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id=None, new_project="Team A", apply_remote=True))
    api.uncertain = False
    selected = run({"root": sandbox, "remote_project_id": "p1"})  # 'Team': outro projeto, vale só como seleção
    assert selected["status"] == "prepared" and step(sandbox, "create_project")["status"] == "unknown"
    assert any("create_project" in item and "'Team A'" in item for item in selected["pending"])
    with pytest.raises(setup.SetupError, match="POST não será repetido"):
        run({"root": sandbox, "new_project": "Team A", "remote_folder_id": "0", "apply_remote": True})
    assert posts(api) == ["/projects"]


def test_project_resolved_by_user_does_not_inherit_authorization_of_the_original_plan(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id=None, new_project="Team A", new_folder="Reports", apply_remote=True))
    api.uncertain = False
    api.projects.append({"id": "preal", "name": "Team A", "type": "team"})  # conferido no n8n
    run({"root": sandbox, "remote_project_id": "preal"})
    assert step(sandbox, "create_project")["status"] == "resolved_by_user"
    # A autorização do plano original valia para a criação feita pelo setup, não para o ID informado depois.
    result = run({"root": sandbox, "new_project": "Team A", "new_folder": "Reports"})
    assert result["status"] == "awaiting_authorization" and posts(api) == ["/projects"]
    assert [(item["action"], item["project_id"]) for item in result["plan"]["remote"]] == [("create_folder", "preal")]


def test_uncertain_personal_folder_is_resolved_with_the_real_personal_project_id(sandbox, api):
    api.folders = []  # árvore pessoal vazia: a criação incerta fica com o alias personal
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id="personal", new_folder="Chosen", apply_remote=True))
    api.uncertain = False
    created_by_uncertain_post(api, "fx", "Chosen", project="pp")
    assert run({"root": sandbox, "remote_project_id": "pp", "remote_folder_id": "fx"})["status"] == "prepared"
    assert step(sandbox, "create_folder")["status"] == "resolved_by_user"
    assert step(sandbox, "create_folder")["result"] == {"folder_id": "fx", "resolved_project_id": "pp"}
    assert posts(api) == ["/projects/personal/folders"]


@pytest.mark.parametrize("interface", ["engine", "cli"])
def test_discarding_uncertain_creation_that_did_not_happen_allows_a_new_post(sandbox, api, interface):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, new_folder="Reports", apply_remote=True))
    api.uncertain = False
    with pytest.raises(setup.SetupError, match="--discard-uncertain create_folder"):
        run({"root": sandbox, "apply_remote": True})
    if interface == "cli":
        argv = ["--root", str(sandbox), "--non-interactive", "--discard-uncertain", "create_folder", "--apply-remote"]
        result = setup.collect_payload(setup.build_parser().parse_args(argv))
    else:
        result = run({"root": sandbox, "discard_uncertain": ["create_folder"], "apply_remote": True})
    assert result["status"] == "prepared" and posts(api) == ["/projects/p1/folders"] * 2
    assert any("create_folder" in item and "descartada" in item for item in result["pending"])
    state = journal(sandbox)
    assert state["steps"]["create_folder"]["status"] == "done" and remote(sandbox)["folderId"] == "fnew"
    assert state["discarded"]["create_folder"][0]["intent"]["name"] == "Reports"  # auditoria
    again = run({"root": sandbox, "discard_uncertain": ["create_folder"]})  # nada incerto: nada muda
    assert again["status"] == "prepared" and any("nenhuma criação incerta" in item for item in again["pending"])
    assert posts(api) == ["/projects/p1/folders"] * 2 and len(journal(sandbox)["discarded"]["create_folder"]) == 1


def test_project_id_resolves_uncertain_creation_and_allows_new_creations(sandbox, api):
    distinct_ids(api)
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id=None, new_project="Team A", apply_remote=True))
    api.uncertain = False
    api.projects.append({"id": "preal", "name": "Team A", "type": "team"})  # conferido no n8n
    assert run({"root": sandbox, "remote_project_id": "preal"})["status"] == "prepared"
    resolved = step(sandbox, "create_project")
    assert (resolved["status"], resolved["intent"], resolved["result"]) == ("resolved_by_user", {"name": "Team A"}, {"project_id": "preal"})
    result = run({"root": sandbox, "new_project": "Team B", "apply_remote": True})
    assert result["status"] == "prepared" and result["resolved_project_id"] == "p-team-b"
    result = run({"root": sandbox, "new_project": "Team A", "apply_remote": True})
    assert result["status"] == "prepared" and result["plan"]["remote"] == [] and result["resolved_project_id"] == "preal"
    assert posts(api) == ["/projects", "/projects"]


def test_project_id_not_visible_in_listing_keeps_creation_uncertain(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id=None, new_project="Team A", apply_remote=True))
    api.uncertain = False
    api.project_forbidden = True  # 403 na listagem: o ID informado não é visível
    assert run({"root": sandbox, "remote_project_id": "p1"})["status"] == "prepared"
    assert step(sandbox, "create_project")["status"] == "unknown"
    api.project_forbidden = False
    with pytest.raises(setup.SetupError, match="POST não será repetido"):
        run({"root": sandbox, "new_project": "Team B", "apply_remote": True})
    assert posts(api) == ["/projects"]


def test_root_or_folder_of_another_project_keeps_folder_creation_uncertain(sandbox, api):
    tree = {"p1": list(api.folders), "p2": [{"id": "f2", "name": "Chosen", "homeProject": {"id": "p2"}, "parentFolderId": "0"}]}
    folders_by_project(api, tree)
    api.projects.append({"id": "p2", "name": "Other", "type": "team"})
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    api.uncertain = False
    # Nem a raiz nem a pasta de mesmo nome em outro projeto resolvem a criação incerta em p1.
    for options in ({"remote_folder_id": "0"}, {"remote_project_id": "p2", "remote_folder_id": "f2"}):
        assert run({"root": sandbox, **options})["status"] == "prepared"
        assert step(sandbox, "create_folder")["status"] == "unknown"
    with pytest.raises(setup.SetupError, match="POST não será repetido"):
        run({"root": sandbox, "remote_project_id": "p1", "new_folder": "Other", "apply_remote": True})
    tree["p1"].append({"id": "fc", "name": "Chosen", "homeProject": {"id": "p1"}, "parentFolderId": "0"})  # criada pelo POST incerto
    assert run({"root": sandbox, "remote_project_id": "p1", "remote_folder_id": "fc"})["status"] == "prepared"
    assert step(sandbox, "create_folder")["status"] == "resolved_by_user"
    assert posts(api) == ["/projects/p1/folders"]


def test_resolved_folder_no_longer_blocks_new_project_with_folder(sandbox, api):
    run(connected(sandbox))
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run({"root": sandbox, "new_folder": "Old", "apply_remote": True})
    api.uncertain = False
    created_by_uncertain_post(api, "f-old", "Old")
    run({"root": sandbox, "remote_folder_id": "f-old"})
    result = run({"root": sandbox, "new_project": "New team", "new_folder": "New folder", "apply_remote": True})
    assert result["status"] == "prepared" and result["resolved_project_id"] == "pnew"
    assert posts(api) == ["/projects/p1/folders", "/projects", "/projects/pnew/folders"]


def test_folder_resolution_through_personal_alias_records_real_project(sandbox, api):
    api.folders = []  # árvore pessoal vazia: a criação incerta fica com o alias personal
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id="personal", new_folder="Chosen", apply_remote=True))
    api.uncertain = False
    api.folders = [{"id": "fx", "name": "Chosen", "homeProject": {"id": "pp", "type": "personal"}, "parentFolderId": "0"}]
    assert run({"root": sandbox, "remote_project_id": "personal", "remote_folder_id": "fx"})["status"] == "prepared"
    assert step(sandbox, "create_folder")["result"] == {"folder_id": "fx", "resolved_project_id": "pp"}
    for project in ("pp", "personal"):  # mesma intenção pelo ID real ou pelo alias: a pasta informada, sem POST
        assert run({"root": sandbox, "remote_project_id": project, "new_folder": "Chosen", "apply_remote": True})["status"] == "prepared"
        assert remote(sandbox)["folderId"] == "fx"
    assert posts(api) == ["/projects/personal/folders"]


def test_assistant_project_answer_resolves_uncertain_creation(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id=None, new_project="Team A", apply_remote=True))
    api.uncertain = False
    api.projects.append({"id": "preal", "name": "Team A", "type": "team"})
    result = run({"root": sandbox}, interactive=True, prompt=lambda label: "preal" if label.startswith("Projeto:") else "")
    assert result["status"] == "prepared" and step(sandbox, "create_project")["status"] == "resolved_by_user"
    assert posts(api) == ["/projects"]


def test_assistant_folder_answer_resolves_uncertain_creation(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    api.uncertain = False
    created_by_uncertain_post(api, "fc", "Chosen")
    result = run({"root": sandbox}, interactive=True, prompt=lambda label: "fc" if label.startswith("Pasta:") else "")
    assert result["status"] == "prepared" and step(sandbox, "create_folder")["status"] == "resolved_by_user"
    assert posts(api) == ["/projects/p1/folders"]


# 2. Nome e workflowsDir: só mudam quando informados nesta execução; padrões do config relido sob o lock do root.


def test_resume_of_another_profile_never_reverts_newer_project_name(sandbox):
    run({"root": sandbox, "profile": "a", "local_only": True, "name": "Old"})
    run({"root": sandbox, "profile": "b", "local_only": True, "name": "New"})
    assert run({"root": sandbox, "profile": "a"})["status"] == "prepared"
    assert config(sandbox)["name"] == "New"


def test_workflows_dir_changed_in_config_does_not_lock_the_profile(sandbox):
    run({"root": sandbox, "local_only": True})
    data = config(sandbox)
    data["workflowsDir"] = "flows"  # alteração explícita do config, depois do primeiro setup
    (sandbox / "n8n-agent.json").write_text(json.dumps(data))
    result = run({"root": sandbox})
    assert result["status"] == "prepared" and (sandbox / "flows").is_dir() and config(sandbox)["workflowsDir"] == "flows"
    with pytest.raises(setup.SetupError, match="outro workflowsDir"):
        run({"root": sandbox, "workflows_dir": "other"})
    assert config(sandbox)["workflowsDir"] == "flows"


def test_name_and_workflows_dir_defaults_are_reread_under_root_lock(sandbox, monkeypatch):
    run({"root": sandbox, "local_only": True})
    real_lock, changed = setup.root_lock, []

    @contextmanager
    def lock(root, **kwargs):
        if not changed:  # outra execução grava nome e workflowsDir entre a leitura inicial e o lock
            data = config(sandbox)
            data.update(name="Renamed", workflowsDir="flows")
            (sandbox / "n8n-agent.json").write_text(json.dumps(data))
            changed.append(True)
        with real_lock(root, **kwargs):
            yield

    monkeypatch.setattr(setup, "root_lock", lock)
    assert run({"root": sandbox, "profile": "b", "local_only": True})["status"] == "prepared"
    assert (config(sandbox)["name"], config(sandbox)["workflowsDir"]) == ("Renamed", "flows") and (sandbox / "flows").is_dir()


def test_assistant_shows_current_name_and_renames_only_on_a_different_answer(sandbox):
    run({"root": sandbox, "profile": "a", "local_only": True, "name": "First"})
    run({"root": sandbox, "profile": "b", "local_only": True, "name": "Second"})
    asked = []

    def answering(name):
        def prompt(label):
            asked.append(label)
            return name if label.startswith("Nome do projeto") else ""
        return prompt

    run({"root": sandbox, "profile": "a"}, interactive=True, prompt=answering(""))
    assert any(label.startswith("Nome do projeto [Second]") for label in asked) and config(sandbox)["name"] == "Second"
    run({"root": sandbox, "profile": "a"}, interactive=True, prompt=answering("Third"))
    assert config(sandbox)["name"] == "Third"


def test_interrupted_initialization_resumes_with_explicit_choices(sandbox, monkeypatch):
    original = setup.project_init.collect_payload
    def interrupted(args):
        raise KeyboardInterrupt  # antes de criar o config
    monkeypatch.setattr(setup.project_init, "collect_payload", interrupted)
    assert run({"root": sandbox, "local_only": True, "name": "Chosen", "workflows_dir": "flows"})["status"] == "cancelled"
    monkeypatch.setattr(setup.project_init, "collect_payload", original)
    assert run({"root": sandbox})["status"] == "prepared"
    assert (config(sandbox)["name"], config(sandbox)["workflowsDir"]) == ("Chosen", "flows")


# 3. Conexão direta: a chave salva só segue para o host salvo no mesmo registro.


def assistant(answers, hidden):
    def prompt(label):
        return next((value for key, value in answers.items() if label.startswith(key)), "")
    return {"interactive": True, "prompt": prompt, "hidden": hidden, "display": lambda _: None}


@pytest.mark.parametrize("source", ["instance", "profile"], ids=["instancia-global", "profile-no-store"])
@pytest.mark.parametrize(("typed", "expected", "asked"), [(BETA[0], BETA, 1), (ACME[0] + "/settings/api", ACME, 0)], ids=["outro-host", "mesmo-host"])
def test_assistant_direct_asks_key_again_for_another_host(sandbox, fleet, source, typed, expected, asked):
    if source == "instance":
        instance("acme", *ACME)
        set_project_credentials(sandbox, credential_ref="acme")
    else:
        set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    labels = []
    def hidden(label):
        labels.append(label)
        return BETA[1]
    result = setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"},
                             **assistant({"Conexão": "direta", "Host REST": typed}, hidden))
    assert result["status"] == "prepared" and used(fleet) == [expected] and len(labels) == asked
    assert (linked(sandbox)["host"], linked(sandbox)["api_key"]) == expected


@pytest.mark.parametrize("given", ["option", "environment"])
def test_non_interactive_refuses_saved_key_for_another_host(sandbox, fleet, monkeypatch, given):
    set_project_credentials(sandbox, host=ACME[0], api_key=ACME[1])
    if given == "environment":
        monkeypatch.setenv("N8N_HOST", BETA[0])
    before = store_bytes()
    with pytest.raises(setup.SetupError, match="chave salva.*--api-key-stdin") as error:
        setup_with(sandbox, **({"host": BETA[0]} if given == "option" else {}))
    assert ACME[1] not in str(error.value) and not fleet and store_bytes() == before
    # Com a chave deste host informada nesta execução, segue normalmente.
    monkeypatch.setenv("N8N_API_KEY", BETA[1])
    assert setup_with(sandbox, host=BETA[0])["status"] == "prepared" and used(fleet) == [BETA]


def test_manual_flow_key_only_record_keeps_working_with_saved_host(sandbox, fleet):
    # project init --host + project credentials set --api-key-stdin: host no config, chave sozinha no store.
    sandbox.mkdir(parents=True)
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": {"host": ACME[0]}}}))
    set_project_credentials(sandbox, api_key=ACME[1])
    for options in ({"host": ACME[0]}, {}):  # o mesmo host salvo, explícito ou não
        assert setup_with(sandbox, **options)["status"] == "prepared"
    assert used(fleet) == [ACME, ACME] and linked(sandbox) == {"host": ACME[0], "api_key": ACME[1]}


@pytest.mark.parametrize("option", [{}, {"host": ACME[0] + "/settings/api"}], ids=["so-ambiente", "opcao-igual"])
def test_legacy_key_without_host_is_bound_by_setup_only_with_the_host_of_this_execution(sandbox, fleet, monkeypatch, option):
    # Projeto antigo: chave sem host no store. Só o N8N_HOST do ambiente (que pode ser de outra instância) não a vincula.
    set_project_credentials(sandbox, api_key=ACME[1])
    monkeypatch.setenv("N8N_HOST", ACME[0])
    resolved = resolve_project_credentials(sandbox)
    assert resolved["host_binding"] is None and resolved["legacy_unbound"] and resolved["blocked_reason"] == "host_binding"
    assert "project migrate" in resolved["blocked"] and "set --profile default --host URL" in resolved["blocked"]
    # Sem host no config do repositório, o host do ambiente (ou --host igual) é a decisão desta execução no terminal: o setup vincula.
    assert setup_with(sandbox, **option)["status"] == "prepared" and used(fleet) == [ACME]
    monkeypatch.delenv("N8N_HOST")
    assert linked(sandbox) == {"host": ACME[0], "api_key": ACME[1]} and resolve_project_credentials(sandbox)["host_binding"] == "bound"


def test_legacy_key_without_host_is_bound_by_setup_to_the_repository_host_only_when_confirmed(sandbox, fleet, monkeypatch):
    # Host só no config do repositório: o setup sem host explícito recusa; com N8N_HOST igual, ou no assistente com "sim", vincula.
    sandbox.mkdir(parents=True)
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": {"host": ACME[0]}}}))
    set_project_credentials(sandbox, api_key=ACME[1])
    before = store_bytes()
    with pytest.raises(setup.SetupError, match="ainda não tem host vinculado.*project migrate"):
        setup_with(sandbox)
    assert not fleet and store_bytes() == before
    answers = {"Conexão": "direta", "A chave salva deste profile não tem host vinculado": "sim"}
    result = setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, display=lambda _: None,
                             prompt=lambda label: next((value for key, value in answers.items() if label.startswith(key)), ""))
    assert result["status"] == "prepared" and used(fleet) == [ACME]
    assert linked(sandbox) == {"api_key": ACME[1], "host": ACME[0]} and resolve_project_credentials(sandbox)["host_binding"] == "bound"


def test_key_without_any_saved_host_is_bound_only_by_a_host_typed_in_the_terminal(sandbox, fleet, monkeypatch):
    import mcp_server
    set_project_credentials(sandbox, api_key=ACME[1])  # chave sem host em nenhum registro, config ou ambiente
    before = store_bytes()
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
    with pytest.raises(ValueError, match=r"sem host vinculado.*n8n-agent project credentials --root .+ set --profile default --host URL") as error:
        mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "remote_project_id": "p1"})  # pelo MCP: nada vincula
    assert ACME[1] not in str(error.value) and not fleet and store_bytes() == before
    # --host digitado no terminal: mesmo efeito de `credentials set --host`, e a chave salva segue para ele.
    assert setup_with(sandbox, host=ACME[0])["status"] == "prepared" and used(fleet) == [ACME]
    assert linked(sandbox) == {"api_key": ACME[1], "host": ACME[0]}


# 4. Valores que prevalecem em tempo de execução precisam ser os validados pelo setup direto.


@pytest.mark.parametrize(("filename", "field", "value"), [
    ("n8n-agent.json", "host", BETA[0]),
    ("n8n-agent.local.json", "host", BETA[0]),
    ("n8n-agent.local.json", "host", ACME[0] + "/settings/api"),
    ("n8n-agent.local.json", "api_key", BETA[1]),
], ids=["versionado-host", "local-host", "local-host-url-da-tela", "local-chave"])
def test_direct_setup_refuses_repository_value_that_prevails_at_runtime(sandbox, fleet, filename, field, value):
    sandbox.mkdir(parents=True)
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": {}}}))
    data = json.loads((sandbox / filename).read_text()) if (sandbox / filename).exists() else {}
    data.setdefault("profiles", {}).setdefault("default", {})[field] = value
    (sandbox / filename).write_text(json.dumps(data))
    with pytest.raises(setup.SetupError, match=r"config do repositório \(n8n-agent.json/n8n-agent.local.json\).*Nenhuma credencial foi gravada") as error:
        setup_with(sandbox, host=ACME[0], api_key=ACME[1])
    assert "synthetic" not in str(error.value) and store_bytes() is None and not fleet


def test_direct_setup_accepts_repository_values_equal_to_the_validated_ones(sandbox, fleet):
    sandbox.mkdir(parents=True)
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": {"host": ACME[0]}}}))
    (sandbox / "n8n-agent.local.json").write_text(json.dumps({"profiles": {"default": {"api_key": ACME[1]}}}))
    assert setup_with(sandbox, host=ACME[0] + "/settings/api", api_key=ACME[1])["status"] == "prepared"
    resolved = resolve_project_credentials(sandbox)
    assert used(fleet) == [ACME] and (resolved["host"], resolved["api_key"]) == ACME


@pytest.mark.parametrize("env", [("N8N_HOST", BETA[0]), ("N8N_API_KEY", BETA[1])])
def test_direct_setup_refuses_environment_that_would_prevail(sandbox, fleet, monkeypatch, env):
    monkeypatch.setenv(*env)
    with pytest.raises(setup.SetupError, match="divergem entre opção e ambiente"):
        setup_with(sandbox, host=ACME[0], api_key=ACME[1])
    assert store_bytes() is None and not fleet


# 5. Assistente com projeto ainda a criar pergunta a pasta, sem deslocar as respostas seguintes.


@pytest.mark.parametrize(("folder", "created", "folder_id"), [
    ("nova:Reports", ["/projects", "/projects/pnew/folders"], "fnew"),
    ("0", ["/projects"], "0"),
])
def test_assistant_asks_folder_of_project_to_create_in_order(sandbox, api, folder, created, folder_id):
    run(connected(sandbox))
    script = [("Profile", ""), ("Nome do projeto", ""), ("Diretório de workflows", ""), ("Conexão", ""), ("Host REST", ""),
              ("Projeto:", "novo:New team"), ("Pasta no projeto novo: nova:NOME ou 0 (raiz)", folder),
              ("Conteúdo inicial", "empty"), ("Clientes", ""), ("Configurar MCP nativo", "")]
    asked = []
    def prompt(label):
        asked.append(label)
        return script[len(asked) - 1][1] if len(asked) <= len(script) else ""
    result = run({"root": sandbox, "apply_remote": True}, interactive=True, prompt=prompt)
    assert len(asked) == len(script) and all(label.startswith(expected) for label, (expected, _) in zip(asked, script)), asked
    assert result["status"] == "prepared" and posts(api) == created
    assert [kw["json"]["name"] for method, _, kw in api.calls if method == "POST"][1:] == (["Reports"] if folder_id == "fnew" else [])
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("pnew", folder_id)


def test_assistant_folder_of_project_to_create_rejects_existing_folder(sandbox, api):
    run(connected(sandbox))
    answers = {"Projeto:": "novo:New team", "Pasta no projeto novo": "f1"}
    with pytest.raises(setup.SetupError, match="ainda não tem pastas"):
        run({"root": sandbox, "apply_remote": True}, interactive=True,
            prompt=lambda label: next((value for key, value in answers.items() if label.startswith(key)), ""))
    assert not posts(api)
