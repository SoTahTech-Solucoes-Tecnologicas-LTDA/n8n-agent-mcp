"""Profile-specific remote selectors; IDs never resolve by display name."""
from __future__ import annotations

from typing import Any
import argparse

from common.api import N8nApiError
from common.capabilities import capability_state, discover_capabilities
from common.pagination import collect_pages
from common.project_config import active_profile, load_project_config


def add_remote_args(parser: Any) -> None:
    parser.add_argument("--remote-project-id", help="Projeto remoto: não é o id local de n8n-agent.json.")
    parser.add_argument("--remote-folder-id", help="Pasta remota, ou 0 para raiz; requer remote project.")
    parser.add_argument("--recursive", action=argparse.BooleanOptionalAction, default=None, help="Inclui subpastas; padrão do profile ou true.")
    parser.add_argument("--archived", choices=("exclude", "include", "only"), help="Política explícita de arquivados (padrão exclude para seletores novos).")


def remote_selectors(root: Any, *, profile: str | None = None, args: Any = None) -> dict[str, Any]:
    config = load_project_config(root)
    profile = active_profile(config, profile)
    data = (config.get("profiles", {}).get(profile) or {}).get("remote") or {}
    if not isinstance(data, dict):
        raise ValueError("profiles.<profile>.remote deve ser objeto.")
    selected = {"projectId": data.get("projectId"), "folderId": data.get("folderId"),
                "recursive": data.get("recursive", True), "archived": data.get("archived", "exclude")}
    for flag, key in (("remote_project_id", "projectId"), ("remote_folder_id", "folderId"), ("recursive", "recursive"), ("archived", "archived")):
        value = getattr(args, flag, None)
        if value is not None:
            selected[key] = value
    if selected["archived"] not in {"exclude", "include", "only"} or not isinstance(selected["recursive"], bool):
        raise ValueError("Seletores remotos inválidos: recursive boolean e archived exclude/include/only.")
    if selected["folderId"] is not None and not selected["projectId"]:
        raise ValueError("folderId remoto exige projectId remoto.")
    return selected


def fetch_selected_workflows(client: Any, root: Any, *, profile: str | None = None, args: Any = None,
                             selectors: dict[str, Any] | None = None, require_folders: bool = False) -> dict[str, Any]:
    from n8n_cloud.organization import resource_id, list_folders, folder_tree, resolve_personal_project_id
    selectors = dict(selectors or remote_selectors(root, profile=profile, args=args))
    project = selectors.get("projectId")
    folder = selectors.get("folderId")
    folders = []
    if project:
        project = resource_id(project, label="remote projectId")
    if folder is not None:
        folder = resource_id(folder, label="remote folderId")
    if project and (require_folders or folder is not None or project == "personal"):
        catalog = list_folders(client, project)
        if not catalog["complete"]:
            raise N8nApiError("Catálogo de pastas incompleto; escopo remoto não pode ser comprovado.")
        folders = catalog["data"]
        folder_tree(folders)
        if project == "personal":
            resolved = resolve_personal_project_id(folders)
            if not resolved:
                raise ValueError("O alias personal é suportado pelas pastas, mas não pelo filtro público de workflows. Não foi possível obter um ID pessoal único da árvore; informe --remote-project-id real. Nenhum catálogo de outras contas foi percorrido.")
            project = resolved
    params = {"includeParentFolder": "true", "excludePinnedData": "true"} if project or require_folders or folder is not None else {}
    if project:
        # Filter remotely before collecting pages, never fetch other projects to resolve a name.
        params["projectId"] = project
    result = collect_pages(client, "/workflows", params=params)
    if not result["complete"]:
        raise N8nApiError(f"Catálogo de workflows incompleto: {result['pagination']['reason']}; nenhuma escrita executada.")
    if selectors["archived"] in {"include", "only"} and any(not isinstance(w, dict) or "isArchived" not in w for w in result["data"]):
        raise ValueError("Servidor não comprova a política explícita de arquivados (campo isArchived ausente).")
    selected = []
    allowed_folders = None
    if folder is not None:
        by_id = {str(f["id"]): f for f in folders}
        if folder != "0" and folder not in by_id:
            raise ValueError("folderId não pertence ao projeto selecionado; operação bloqueada.")
        allowed_folders = {folder}
        if selectors.get("recursive"):
            changed = True
            while changed:
                changed = False
                for identity, record in by_id.items():
                    parent = str(record.get("parentFolderId") or (record.get("parentFolder") or {}).get("id") or "0")
                    if parent in allowed_folders and identity not in allowed_folders:
                        allowed_folders.add(identity)
                        changed = True
    for workflow in result["data"]:
        if not isinstance(workflow, dict):
            raise N8nApiError("Registro inválido no catálogo público de workflows.")
        if folder is not None:
            if "parentFolder" not in workflow:
                raise ValueError("Servidor não retornou parentFolder apesar de includeParentFolder; escopo não comprovado.")
            actual_folder = str((workflow.get("parentFolder") or {}).get("id") or "0")
            if actual_folder not in allowed_folders:
                continue
        archived = workflow.get("isArchived")
        # Older servers without this field preserve legacy behavior for exclude/include.
        if selectors["archived"] == "exclude" and archived is True or selectors["archived"] == "only" and archived is not True:
            continue
        selected.append(workflow)
    return {"data": selected, "folders": folders, "selectors": {**selectors, "projectId": project}, "pagination": result["pagination"]}


def selected_workflow_context(client: Any, root: Any, workflow_id: str, *, profile: str | None = None, args: Any = None) -> dict[str, Any] | None:
    """Guard an explicit ID when profile/CLI selects a remote universe."""
    selectors = remote_selectors(root, profile=profile, args=args)
    config = load_project_config(root)
    selected_profile = active_profile(config, profile)
    profile_remote = (config.get("profiles", {}).get(selected_profile) or {}).get("remote") or {}
    configured = bool(selectors.get("projectId") or selectors.get("folderId") is not None or
                      "archived" in profile_remote or getattr(args, "archived", None))
    if not configured:
        return None  # preserve legacy explicit-ID behavior without new remote selectors
    catalog = fetch_selected_workflows(client, root, profile=profile, args=args, selectors=selectors)
    listed = next((w for w in catalog["data"] if str(w.get("id")) == str(workflow_id)), None)
    if listed is None:
        raise ValueError("ID não pertence ao projeto/pasta/política selecionados no profile; nenhuma exportação ou mutação executada.")
    return {"selectors": catalog["selectors"], "listed": listed}


def validate_selected_detail(remote: dict[str, Any], context: dict[str, Any] | None) -> None:
    if context is None:
        return
    selectors, listed = context["selectors"], context["listed"]
    project = selectors.get("projectId")
    if project:
        evidence = []
        if remote.get("projectId") is not None: evidence.append(str(remote["projectId"]))
        if isinstance(remote.get("homeProject"), dict) and remote["homeProject"].get("id"):
            evidence.append(str(remote["homeProject"]["id"]))
        if evidence and any(value != project for value in evidence):
            raise ValueError("Projeto mudou entre listagem e GET; replaneje antes de exportar.")
        if remote.get("shared") and not any(str(s.get("projectId")) == project for s in remote["shared"] if isinstance(s, dict)):
            raise ValueError("GET não confirmou vínculo com projeto selecionado; replaneje.")
    if "parentFolder" in listed:
        if "parentFolder" not in remote or (listed.get("parentFolder") or {}).get("id") != (remote.get("parentFolder") or {}).get("id"):
            raise ValueError("Pasta mudou ou não foi comprovada entre catálogo e GET; replaneje.")
    if selectors["archived"] == "exclude" and remote.get("isArchived") is True or selectors["archived"] == "only" and remote.get("isArchived") is not True:
        raise ValueError("Arquivamento mudou entre catálogo e GET; replaneje.")
