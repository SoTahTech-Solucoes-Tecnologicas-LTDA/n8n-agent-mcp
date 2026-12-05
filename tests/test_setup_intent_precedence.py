"""Setup: nova intenção explícita de criação x retomada da mesma intenção já confirmada."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

# Reutiliza sandbox/fake API do setup também com --import-mode=importlib.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import api, connected, journal, run, sandbox  # noqa: E402,F401
from n8n_project import setup  # noqa: E402

INTENT = {"new_project": "New team", "new_folder": "New folder", "apply_remote": True}


def posts(api):
    return [endpoint for method, endpoint, _ in api.calls if method == "POST"]


def remote(root):
    return json.loads((root / "n8n-agent.json").read_text())["profiles"]["default"]["remote"]


def stale(root):
    """IDs da seleção anterior que uma retomada poderia ressuscitar pelo journal."""
    choices = journal(root)["choices"]
    return {key: choices[key] for key in ("remote_project_id", "remote_folder_id") if choices.get(key) in {"p1", "f1"}}


def call(interface, root, monkeypatch, **options):
    """Mesmas opções pelo engine, pela CLI (collect_payload) ou pela ferramenta MCP."""
    if interface == "cli":
        argv = ["--root", str(root), "--non-interactive"]
        for key, value in options.items():
            argv += ["--" + key.replace("_", "-"), *([] if value is True else [value])]
        return setup.collect_payload(setup.build_parser().parse_args(argv))
    if interface == "mcp":
        import mcp_server
        monkeypatch.setattr(mcp_server, "PROJECT_ROOT", root)
        monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
        return json.loads(mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], options))
    return run({"root": root, **options})


def distinct_ids(api):
    """Um ID por nome criado, para distinguir intenções diferentes no fake."""
    original = api.request
    def request(method, endpoint, **kw):
        record = original(method, endpoint, **kw)
        record["id"] = ("p-" if endpoint == "/projects" else "f-") + kw["json"]["name"].lower().replace(" ", "-")
        return record
    api.request = request


@pytest.mark.parametrize("interface", ["engine", "cli", "mcp"])
def test_new_project_and_folder_replace_previous_project_selection(sandbox, api, monkeypatch, interface):
    run(connected(sandbox))
    result = call(interface, sandbox, monkeypatch, **INTENT)
    assert result["status"] == "prepared"
    assert posts(api) == ["/projects", "/projects/pnew/folders"]
    assert result["resolved_project_id"] == "pnew"
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("pnew", "fnew")
    assert not stale(sandbox)
    assert "synthetic-rest-secret" not in json.dumps(journal(sandbox)) + json.dumps(result)


@pytest.mark.parametrize("interface", ["engine", "cli", "mcp"])
def test_new_folder_replaces_previous_folder_in_persisted_project(sandbox, api, monkeypatch, interface):
    run(connected(sandbox, remote_folder_id="f1"))
    result = call(interface, sandbox, monkeypatch, new_folder="New folder", apply_remote=True)
    assert result["status"] == "prepared"
    assert posts(api) == ["/projects/p1/folders"]
    assert result["resolved_project_id"] == "p1"
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("p1", "fnew")
    assert journal(sandbox)["choices"].get("remote_folder_id") != "f1"


def test_repeated_or_resumed_new_intent_never_duplicates_nor_restores_old_ids(sandbox, api):
    run(connected(sandbox, remote_folder_id="f1"))
    run({"root": sandbox, **INTENT})
    for options in ({"root": sandbox, **INTENT}, {"root": sandbox, "apply_remote": True}, {"root": sandbox}):
        result = run(options)
        assert result["status"] == "prepared" and result["plan"]["remote"] == []
        assert result["resolved_project_id"] == "pnew"
        assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("pnew", "fnew")
        assert not stale(sandbox)
    assert posts(api) == ["/projects", "/projects/pnew/folders"]


def test_repeated_or_resumed_new_folder_never_duplicates(sandbox, api):
    run(connected(sandbox, remote_folder_id="f1"))
    intent = {"root": sandbox, "new_folder": "New folder", "apply_remote": True}
    for options in (intent, intent, {"root": sandbox, "apply_remote": True}, {"root": sandbox}):
        assert run(options)["status"] == "prepared"
        assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("p1", "fnew")
    assert posts(api) == ["/projects/p1/folders"]


def test_cancel_after_new_project_resumes_folder_in_created_project(sandbox, api, monkeypatch):
    from n8n_cloud import organization
    run(connected(sandbox, remote_folder_id="f1"))
    original = organization.resource_name
    def interrupt(value, *, folder=False):
        if folder:
            raise KeyboardInterrupt
        return original(value)
    monkeypatch.setattr(organization, "resource_name", interrupt)
    assert run({"root": sandbox, **INTENT})["status"] == "cancelled"
    assert posts(api) == ["/projects"] and "create_folder" not in journal(sandbox)["steps"]
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("p1", "f1")
    monkeypatch.setattr(organization, "resource_name", original)
    # Mesma intenção: autorização sobrevive e o projeto confirmado é reutilizado.
    result = run({"root": sandbox})
    assert result["status"] == "prepared" and result["resolved_project_id"] == "pnew"
    assert posts(api) == ["/projects", "/projects/pnew/folders"]
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("pnew", "fnew")


def test_uncertain_folder_in_new_project_is_not_retried_and_keeps_selectors(sandbox, api, monkeypatch):
    from n8n_cloud import organization
    run(connected(sandbox, remote_folder_id="f1"))
    original = organization.folder_mutation
    def cancel(*a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(organization, "folder_mutation", cancel)
    assert run({"root": sandbox, **INTENT})["cancelled"]
    step = journal(sandbox)["steps"]["create_folder"]
    assert step["status"] == "unknown" and step["intent"]["project_id"] == "pnew"
    monkeypatch.setattr(organization, "folder_mutation", original)
    for options in ({"root": sandbox, "apply_remote": True}, {"root": sandbox, **INTENT}):
        with pytest.raises(setup.SetupError, match="POST não será repetido"):
            run(options)
    assert posts(api) == ["/projects"]
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("p1", "f1")


def test_plan_of_new_intent_targets_project_pending_creation(sandbox, api):
    run(connected(sandbox, remote_folder_id="f1"))
    options = {"root": sandbox, "new_project": "New team", "new_folder": "New folder"}
    preview = run({**options, "dry_run": True})
    pending = run(options)
    for plan in (preview["plan"], pending["plan"]):
        assert [item["action"] for item in plan["remote"]] == ["create_project", "create_folder"]
        assert plan["remote"][1]["project_id"] is None and plan["remote"][1]["new_project"] == "New team"
    assert pending["status"] == "awaiting_authorization" and not posts(api)
    assert not stale(sandbox)
    # Seletores p1/f1 ainda persistidos no profile não substituem a criação pendente.
    again = run({"root": sandbox})
    assert again["status"] == "awaiting_authorization" and again["plan"]["remote"] == pending["plan"]["remote"]
    applied = run({"root": sandbox, "apply_remote": True})
    assert posts(api) == ["/projects", "/projects/pnew/folders"]
    assert applied["resolved_project_id"] == "pnew"
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("pnew", "fnew")


@pytest.mark.parametrize("interface", ["engine", "cli"])
@pytest.mark.parametrize("conflict", [{"remote_project_id": "p1", "new_project": "New team"},
                                      {"remote_folder_id": "f1", "new_folder": "New folder"}])
def test_conflicting_explicit_destination_is_refused_before_any_write(sandbox, api, monkeypatch, interface, conflict):
    run(connected(sandbox))
    before = {path: path.read_bytes() for path in sandbox.rglob("*") if path.is_file()}
    with pytest.raises(setup.SetupError, match="não ambos"):
        call(interface, sandbox, monkeypatch, **conflict, apply_remote=True)
    assert not posts(api)
    assert before == {path: path.read_bytes() for path in sandbox.rglob("*") if path.is_file()}


@pytest.mark.parametrize("journal_kept", [True, False])
def test_interactive_new_project_choice_never_uses_previous_project(sandbox, api, journal_kept):
    run(connected(sandbox, remote_folder_id="f1"))
    if not journal_kept:  # seleção anterior somente em profiles.<p>.remote
        next((sandbox / ".n8n-agent/state/setup").glob("*.json")).unlink()
    asked = []
    def answer(label):
        asked.append(label)
        return "novo:New team" if label.startswith("Projeto:") else ""
    result = run({"root": sandbox, "local_only": False, "apply_remote": True}, interactive=True, prompt=answer)
    assert any(label.startswith("Projeto:") and "[p1]" in label for label in asked)
    assert result["status"] == "prepared"
    assert posts(api) == ["/projects"]
    assert result["resolved_project_id"] == "pnew"
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("pnew", None)


def test_new_project_after_confirmed_creation_is_a_new_intent(sandbox, api):
    distinct_ids(api)
    run(connected(sandbox, remote_project_id=None, new_project="Team A", apply_remote=True))
    assert remote(sandbox)["projectId"] == "p-team-a"
    result = run({"root": sandbox, "new_project": "Team B", "apply_remote": True})
    assert result["resolved_project_id"] == "p-team-b" and remote(sandbox)["projectId"] == "p-team-b"
    # Cada intenção confirmada continua idempotente: voltar a A ou repetir B não cria nada.
    for name in ("Team A", "Team B", "Team A"):
        result = run({"root": sandbox, "new_project": name, "apply_remote": True})
        project = "p-" + name.lower().replace(" ", "-")
        assert result["status"] == "prepared" and result["plan"]["remote"] == []
        assert result["resolved_project_id"] == project and remote(sandbox)["projectId"] == project
    assert run({"root": sandbox})["resolved_project_id"] == "p-team-a"
    assert posts(api) == ["/projects", "/projects"]


def test_new_folder_after_confirmed_folder_creation_is_a_new_intent(sandbox, api):
    distinct_ids(api)
    run(connected(sandbox, new_folder="Folder A", apply_remote=True))
    for name in ("Folder B", "Folder A", "Folder B"):
        assert run({"root": sandbox, "new_folder": name, "apply_remote": True})["status"] == "prepared"
        assert remote(sandbox)["folderId"] == "f-" + name.lower().replace(" ", "-")
    assert posts(api) == ["/projects/p1/folders", "/projects/p1/folders"]


def test_uncertain_project_creation_still_blocks_blind_post_for_any_name(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, remote_project_id=None, new_project="Team A", apply_remote=True))
    api.uncertain = False
    for name in ("Team A", "Team B"):
        with pytest.raises(setup.SetupError, match="POST não será repetido"):
            run({"root": sandbox, "new_project": name, "apply_remote": True})
    assert posts(api) == ["/projects"]


def test_personal_alias_resume_reuses_confirmed_folder(sandbox, api):
    api.folders = []
    first = run(connected(sandbox, remote_project_id="personal", new_folder="Chosen", apply_remote=True))
    assert first["resolved_project_id"] == "p1"
    for project in ("p1", "personal"):
        result = run({"root": sandbox, "remote_project_id": project, "new_folder": "Chosen", "apply_remote": True})
        assert result["status"] == "prepared" and remote(sandbox)["folderId"] == "fnew"
    assert posts(api) == ["/projects/personal/folders"]


def test_same_folder_name_with_unprovable_personal_project_is_refused(sandbox, api):
    run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    api.folders = []  # a árvore pessoal não comprova mais o ID real
    with pytest.raises(setup.SetupError):  # recusa acionável; nunca um POST duplicado
        run({"root": sandbox, "remote_project_id": "personal", "new_folder": "Chosen", "apply_remote": True})
    assert posts(api) == ["/projects/p1/folders"]


def test_explicit_project_switch_drops_folder_of_previous_project(sandbox, api):
    api.projects.append({"id": "p2", "name": "Other", "type": "team"})
    run(connected(sandbox, remote_folder_id="f1"))
    for options in ({"root": sandbox, "remote_project_id": "p2"}, {"root": sandbox}):
        result = run(options)
        assert result["status"] == "prepared" and result["resolved_project_id"] == "p2"
        assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("p2", None)
        assert not stale(sandbox)
    assert not posts(api)


def test_explicit_personal_alias_keeps_folder_of_same_resolved_project(sandbox, api):
    run(connected(sandbox, remote_project_id="personal", remote_folder_id="f1"))
    result = run({"root": sandbox, "remote_project_id": "personal"})
    assert result["resolved_project_id"] == "p1"
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("p1", "f1")


@pytest.mark.parametrize(("answer", "created", "folder_id"), [("todas", [], None), ("", ["/projects/p1/folders"], "fnew")])
def test_interactive_folder_choice_replaces_or_resumes_pending_creation(sandbox, api, answer, created, folder_id):
    assert run(connected(sandbox, new_folder="Pending"))["status"] == "awaiting_authorization"
    asked = []
    def prompt(label):
        asked.append(label)
        return answer if label.startswith("Pasta:") else ""
    assert run({"root": sandbox, "apply_remote": True}, interactive=True, prompt=prompt)["status"] == "prepared"
    assert any(label.startswith("Pasta:") and "[nova:Pending]" in label for label in asked)
    assert posts(api) == created and remote(sandbox)["folderId"] == folder_id
    assert run({"root": sandbox})["status"] == "prepared"
    assert posts(api) == created and remote(sandbox)["folderId"] == folder_id
    assert ("new_folder" in journal(sandbox)["choices"]) == bool(created)


def test_new_folder_name_does_not_inherit_parent_of_replaced_intent(sandbox, api):
    distinct_ids(api)
    run(connected(sandbox, new_folder="Child", parent_folder_id="f1", apply_remote=True))
    run({"root": sandbox, "new_folder": "Other", "apply_remote": True})
    run({"root": sandbox, "new_folder": "Child", "parent_folder_id": "f1", "apply_remote": True})
    bodies = [kw["json"] for method, _, kw in api.calls if method == "POST"]
    assert bodies == [{"name": "Child", "parentFolderId": "f1"}, {"name": "Other", "parentFolderId": "0"}]
    assert remote(sandbox)["folderId"] == "f-child"


def test_new_project_cannot_select_folder_of_another_project(sandbox, api):
    run(connected(sandbox))
    before = {path: path.read_bytes() for path in sandbox.rglob("*") if path.is_file()}
    with pytest.raises(setup.SetupError, match="ainda não tem pastas"):
        run({"root": sandbox, "new_project": "New team", "remote_folder_id": "f1", "apply_remote": True})
    assert not posts(api)
    assert before == {path: path.read_bytes() for path in sandbox.rglob("*") if path.is_file()}
    result = run({"root": sandbox, "new_project": "New team", "remote_folder_id": "0", "apply_remote": True})
    assert posts(api) == ["/projects"] and result["resolved_project_id"] == "pnew"
    assert (remote(sandbox)["projectId"], remote(sandbox)["folderId"]) == ("pnew", "0")


def test_interactive_new_project_answer_cannot_keep_folder_of_another_project(sandbox, api):
    run(connected(sandbox))
    with pytest.raises(setup.SetupError, match="ainda não tem pastas"):
        run({"root": sandbox, "remote_folder_id": "f1", "apply_remote": True}, interactive=True,
            prompt=lambda label: "novo:New team" if label.startswith("Projeto:") else "")
    assert not posts(api) and remote(sandbox)["projectId"] == "p1"
    assert "new_project" not in journal(sandbox)["choices"]
