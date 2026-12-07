"""Public project/folder/workflow organization, with explicit intent and readback."""
from __future__ import annotations

import copy
import re
from typing import Any

from common.api import N8nApiError, AuthError, NotFound
from common.capabilities import capability_state, discover_capabilities, request_schema
from common.pagination import TRANSPORT_ERRORS, collect_pages
from common.workflow_model import create_workflow_dto, update_workflow_dto, publication_status
from common.remote_scope import selected_workflow_context, validate_selected_detail
from n8n_cloud.workflow_write import discover_write_contract, reconcile_save


class OrganizationError(ValueError):
    pass


def resource_id(value: Any, *, label: str = "id") -> str:
    text = str(value or "")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}", text):
        raise OrganizationError(f"{label} inválido; informe ID explícito, nunca um caminho ou nome.")
    return text


def resource_name(value: Any, *, folder: bool = False) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 128 or any(ord(c) < 32 for c in text):
        raise OrganizationError("Nome exige 1–128 caracteres sem controles.")
    if folder and (re.search(r'[\[\]\^\\/:*?"<>|]', text) or text.startswith(".")):
        raise OrganizationError("Nome de pasta contém caracteres inválidos ou começa com ponto.")
    return text


def require_operation(report: dict[str, Any], method: str, endpoint: str) -> None:
    state = capability_state(report, method, endpoint)
    if state != "supported":
        raise OrganizationError(f"Operação não comprovada pelo discovery ({state}, discovery={report['status']}); nenhuma mutação enviada. Use o gateway público explicitamente com o contrato da versão se necessário.")


class _FirstPageClient:
    """Serve an already-fetched first page once before delegating subsequent pages."""

    def __init__(self, client: Any, first: Any):
        self.client = client
        self.first = first

    def get(self, endpoint: str, **kwargs: Any) -> Any:
        if self.first is not None:
            response, self.first = self.first, None
            return response
        return self.client.get(endpoint, **kwargs)


def list_projects(client: Any, *, max_pages: int = 1000) -> dict[str, Any]:
    # Fetch the first page directly to preserve 401/403/404 distinctions; collector
    # deliberately hides error bodies and cannot identify the cause of an empty list.
    try:
        first = client.get("/projects", params={"limit": 100})
    except AuthError:
        return {"data": [], "complete": False, "status": "unauthenticated", "fallback": None}
    except PermissionError:
        return {"data": [], "complete": False, "status": "forbidden", "fallback": {"projectId": "personal", "alias_only": True},
                "diagnostic": "403 não identifica licença, scope ou permissão. Pastas aceitam o alias personal; não representa um projeto listado nem autoriza mutações team."}
    except NotFound:
        return {"data": [], "complete": False, "status": "unsupported", "fallback": {"projectId": "personal", "alias_only": True}}
    result = collect_pages(_FirstPageClient(client, first), "/projects", params={"limit": 100}, max_pages=max_pages)
    # Do not return creator IDs or account/user metadata unnecessary to selection.
    result["data"] = [{k: item.get(k) for k in ("id", "name", "type")} for item in result["data"] if isinstance(item, dict)]
    result["status"] = "available" if result["complete"] else "incomplete"
    return result


def _incomplete_folders(max_pages: int, status: str, *, diagnostic: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "data": [],
        "collected": 0,
        "complete": False,
        "status": status,
        "nextSkip": 0,
        "pagination": {"mode": "offset", "pages": 0, "max_pages": max_pages, "reason": status, "starts_at_skip": 0},
    }
    if diagnostic:
        payload["diagnostic"] = diagnostic
    return payload


def list_folders(client: Any, project_id: str, *, max_pages: int = 1000) -> dict[str, Any]:
    if max_pages < 1:
        raise ValueError("max_pages must be positive")
    project_id = resource_id(project_id, label="remote projectId")
    endpoint = f"/projects/{project_id}/folders"
    # Fetch the first page directly to preserve 401/403/404 causes; collect_pages hides HTTP status codes.
    first = None
    try:
        first = client.get(endpoint, params={"take": 100, "skip": 0})
    except AuthError:
        return _incomplete_folders(max_pages, "unauthenticated")
    except PermissionError:
        return _incomplete_folders(
            max_pages,
            "forbidden",
            diagnostic="403 ao listar pastas não identifica scope (folder:list), permissão no projeto ou licença.",
        )
    except NotFound:
        diagnostic = (
            "404 ao listar pastas com o alias 'personal': esta versão do n8n não aceita 'personal' em GET /projects/{projectId}/folders (informe o ID real do projeto)."
            if project_id == "personal"
            else "404 ao listar pastas deste projectId: projeto não encontrado ou endpoint /folders indisponível nesta versão do n8n."
        )
        return _incomplete_folders(max_pages, "not_found", diagnostic=diagnostic)
    except TRANSPORT_ERRORS:
        first = None

    source = _FirstPageClient(client, first) if first is not None else client
    result = collect_pages(source, endpoint, mode="offset", params={"take": 100}, max_pages=max_pages)
    # No select: ['id','name','parentFolder'] is known to fail on 2.50.6.
    safe = []
    for folder in result["data"]:
        if not isinstance(folder, dict) or not folder.get("id"):
            result["complete"] = False
            result["pagination"]["reason"] = "invalid_folder_record"
            continue
        item = {key: folder[key] for key in ("id", "name", "parentFolderId", "workflowCount", "subFolderCount", "path") if key in folder}
        if isinstance(folder.get("homeProject"), dict):
            item["homeProject"] = {key: folder["homeProject"].get(key) for key in ("id", "name", "type")}
        if "parentFolder" in folder:
            item["parentFolder"] = {"id": folder["parentFolder"].get("id")} if isinstance(folder["parentFolder"], dict) else None
        if isinstance(folder.get("tags"), list):
            item["tags"] = [{key: tag.get(key) for key in ("id", "name")} for tag in folder["tags"] if isinstance(tag, dict)]
        safe.append(item)
    result["data"] = safe
    result["status"] = "available" if result["complete"] else "incomplete"
    return result


def resolve_personal_project_id(*evidence: Any) -> str | None:
    """Extract a unique public homeProject ID from provided read/create evidence.

    Pure extraction: never creates a resource or traverses other accounts.
    """
    found = set()
    for source in evidence:
        if isinstance(source, list):
            candidates = source
        elif isinstance(source, dict) and isinstance(source.get("data"), list):
            if source.get("complete") is False:
                continue
            candidates = source["data"]
        else:
            candidates = [source]
        for item in candidates:
            if not isinstance(item, dict): continue
            project = item.get("homeProject")
            if isinstance(project, dict) and project.get("id"):
                found.add(resource_id(project["id"], label="homeProject.id"))
    return found.pop() if len(found) == 1 else None


def folder_tree(folders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {str(f["id"]): f for f in folders}
    if len(by_id) != len(folders):
        raise OrganizationError("Catálogo de pastas contém IDs duplicados.")
    def parent(item):
        return str(item.get("parentFolderId") or (item.get("parentFolder") or {}).get("id") or "0")
    for identity in by_id:
        seen, current = set(), identity
        while current != "0":
            if current in seen:
                raise OrganizationError("Ciclo detectado na árvore de pastas.")
            seen.add(current)
            if current not in by_id:
                raise OrganizationError("Árvore de pastas incompleta: ancestral ausente.")
            current = parent(by_id[current])
    def children(identity):
        return [{"id": str(f["id"]), "name": f.get("name"), "parentFolderId": parent(f), "children": children(str(f["id"]))}
                for f in sorted(folders, key=lambda x: (str(x.get("name", "")).casefold(), str(x["id"]))) if parent(f) == identity]
    return children("0")


def _safe_mutation(client: Any, method: str, endpoint: str, *, readback: Any, matches: Any, body: Any = None,
                   params: dict[str, Any] | None = None) -> dict[str, Any]:
    result = {"attempted": True, "confirmed": False, "state": "unknown", "partial": False}
    error = None
    response = None
    try:
        kwargs = {"params": params} if params else {}
        if body is not None:
            kwargs["json"] = body
        response = client.request(method, endpoint, **kwargs)
    except (*TRANSPORT_ERRORS, KeyboardInterrupt):
        error = "Mutação sem confirmação de resposta; não repetida automaticamente."
    try:
        observed = readback(response)
        result["confirmed"] = bool(matches(observed))
        result["state"] = "verified" if result["confirmed"] else "different"
    except TRANSPORT_ERRORS:
        result["diagnostic"] = "Leitura de reconciliação indisponível; confirme estado antes de repetir."
    result["partial"] = error is not None or not result["confirmed"]
    if error:
        result["error"] = error
    return result


def project_mutation(client: Any, report: dict[str, Any], action: str, *, project_id: str | None = None,
                     name: str, write: bool = False) -> dict[str, Any]:
    name = resource_name(name)
    if action == "create":
        method, endpoint = "POST", "/projects"
    else:
        project_id = resource_id(project_id, label="projectId")
        if project_id == "personal":
            raise OrganizationError("O alias personal só é aceito pelas rotas públicas de pastas; renomear projeto exige ID real.")
        method, endpoint = "PUT", f"/projects/{project_id}"
    require_operation(report, method, endpoint)
    plan = {"action": action, "project_id": project_id, "body": {"name": name}, "written": False}
    if not write:
        return {**plan, "dry_run": True, "dry_run_kind": "remote_read_only"}
    def readback(response):
        nonlocal project_id
        if action == "create":
            project_id = response.get("id") if isinstance(response, dict) else None
        if not project_id:
            raise N8nApiError("Created project ID unknown")
        projects = list_projects(client)
        if not projects["complete"]:
            raise N8nApiError("Project list incomplete")
        return next((p for p in projects["data"] if p.get("id") == project_id), None)
    result = _safe_mutation(client, method, endpoint, body={"name": name}, readback=readback,
                            matches=lambda p: isinstance(p, dict) and p.get("name") == name)
    return {**plan, **result, "project_id": project_id, "written": result["confirmed"]}


def folder_mutation(client: Any, report: dict[str, Any], action: str, *, project_id: str, folder_id: str | None = None,
                    name: str | None = None, parent_id: str | None = None, delete_policy: str | None = None,
                    transfer_to: str | None = None, write: bool = False) -> dict[str, Any]:
    project_id = resource_id(project_id, label="projectId")
    base = f"/projects/{project_id}/folders"
    method = "POST" if action == "create" else "DELETE" if action == "delete" else "PATCH"
    if action != "create":
        folder_id = resource_id(folder_id, label="folderId")
        if folder_id == "0":
            raise OrganizationError("A raiz do projeto não é uma pasta mutável.")
    endpoint = base if action == "create" else f"{base}/{folder_id}"
    require_operation(report, method, endpoint)
    body, params = {}, {}
    if action in {"create", "rename"}:
        body["name"] = resource_name(name, folder=True)
    if action in {"create", "move"}:
        body["parentFolderId"] = resource_id(parent_id or "0", label="parentFolderId")
        if body["parentFolderId"] == folder_id:
            raise OrganizationError("Pasta não pode ser seu próprio ancestral.")
    before = None
    deletion_snapshot = None
    project_evidence = []
    if action != "create":
        before = client.get(endpoint)
    if action == "move" or action == "delete" and delete_policy == "transfer":
        destination = body.get("parentFolderId") if action == "move" else resource_id(transfer_to, label="transferToFolderId")
        if destination != "0":
            client.get(f"{base}/{destination}")  # scoped path verifies destination belongs to this project
        catalog = list_folders(client, project_id)
        if not catalog["complete"]:
            raise OrganizationError("Árvore incompleta; movimento/exclusão bloqueado.")
        folder_tree(catalog["data"])
        parents = {str(f["id"]): str(f.get("parentFolderId") or (f.get("parentFolder") or {}).get("id") or "0") for f in catalog["data"]}
        current = destination
        while current != "0":
            if current == folder_id:
                raise OrganizationError("Destino é a própria pasta ou descendente; operação bloqueada.")
            current = parents.get(current, "0")
        if action == "delete":
            params["transferToFolderId"] = destination
    if action == "delete":
        if delete_policy not in {"transfer", "archive"}:
            raise OrganizationError("DELETE exige --delete-policy transfer com destino ou archive explícito: sem destino arquiva workflows na raiz e remove subpastas.")
        if delete_policy == "archive" and transfer_to:
            raise OrganizationError("archive não aceita destino de transferência.")
    if action == "delete":
        catalog = list_folders(client, project_id)
        if not catalog["complete"]:
            raise OrganizationError("Árvore incompleta; exclusão bloqueada.")
        folder_tree(catalog["data"])
        parents = {str(f["id"]): str(f.get("parentFolderId") or (f.get("parentFolder") or {}).get("id") or "0") for f in catalog["data"]}
        descendants = {str(folder_id)}
        while True:
            expanded = descendants | {identity for identity, parent in parents.items() if parent in descendants}
            if expanded == descendants: break
            descendants = expanded
        actual_project = project_id
        if project_id == "personal":
            projects = {str(f["homeProject"]["id"]) for f in catalog["data"] if isinstance(f.get("homeProject"), dict) and f["homeProject"].get("id")}
            if len(projects) != 1:
                raise OrganizationError("Exclusão verificável exige ID real do projeto pessoal; não foi possível resolver pela árvore.")
            actual_project = projects.pop()
        workflows = collect_pages(client, "/workflows", params={"projectId": actual_project, "includeParentFolder": "true", "excludePinnedData": "true"})
        if not workflows["complete"] or any("parentFolder" not in w for w in workflows["data"]):
            raise OrganizationError("Workflows da pasta não puderam ser inventariados; exclusão bloqueada.")
        affected = {str(w["id"]): str((w.get("parentFolder") or {}).get("id") or "0") for w in workflows["data"]
                    if str((w.get("parentFolder") or {}).get("id") or "0") in descendants}
        deletion_snapshot = {"parents": parents, "descendants": descendants, "workflows": affected}
    plan = {"action": action, "project_id": project_id, "folder_id": folder_id, "body": body, "params": params,
            "delete_policy": delete_policy, "written": False,
            "effects": "Transfere workflows e subpastas ao destino." if action == "delete" and delete_policy == "transfer" else "Arquiva workflows na raiz e remove subpastas." if action == "delete" else None}
    if not write:
        return {**plan, "dry_run": True, "dry_run_kind": "remote_read_only"}
    def readback(response):
        nonlocal folder_id
        if isinstance(response, dict):
            project_evidence.append(response)
        if action == "create":
            folder_id = response.get("id") if isinstance(response, dict) else None
        if not folder_id:
            raise N8nApiError("Created folder ID unknown")
        try:
            observed = client.get(f"{base}/{folder_id}")
            project_evidence.append(observed)
            return observed
        except NotFound:
            if action == "delete":
                return {"deleted": True}
            raise
    def matches(observed):
        if not isinstance(observed, dict):
            return False
        if action == "delete":
            return observed.get("deleted") is True
        return all((str(observed.get(k) or "0") == str(v) if k == "parentFolderId" else observed.get(k) == v) for k, v in body.items())
    result = _safe_mutation(client, method, endpoint, body=body if body else None, params=params,
                            readback=readback, matches=matches)
    child_effects = None
    if action == "delete":
        child_effects = "unknown"
        try:
            remaining = list_folders(client, project_id)
            if not remaining["complete"]:
                raise N8nApiError("incomplete child readback")
            after = {str(f["id"]): str(f.get("parentFolderId") or (f.get("parentFolder") or {}).get("id") or "0") for f in remaining["data"]}
            if delete_policy == "archive":
                verified = not (deletion_snapshot["descendants"] & set(after))
            else:
                destination = params["transferToFolderId"]
                verified = str(folder_id) not in after and all(after.get(fid) == (destination if parent == folder_id else parent)
                    for fid, parent in deletion_snapshot["parents"].items() if fid in deletion_snapshot["descendants"] and fid != folder_id)
            for wid, parent in deletion_snapshot["workflows"].items():
                observed = client.get(f"/workflows/{wid}")
                expected = "0" if delete_policy == "archive" else params["transferToFolderId"] if parent == folder_id else parent
                verified = verified and "parentFolder" in observed and str((observed.get("parentFolder") or {}).get("id") or "0") == expected
                if delete_policy == "archive":
                    verified = verified and observed.get("isArchived") is True
            child_effects = "verified" if verified else "different"
        except TRANSPORT_ERRORS:
            pass
        if child_effects != "verified":
            result["partial"] = True
    resolved_project_id = project_id if project_id != "personal" else resolve_personal_project_id(*project_evidence)
    if project_id == "personal" and not resolved_project_id and action == "create" and result["confirmed"]:
        # The official create/details DTO omits homeProject; a read-only catalogue
        # after an explicitly requested creation may provide it for setup.
        try:
            resolved_project_id = resolve_personal_project_id(list_folders(client, "personal"))
        except TRANSPORT_ERRORS:
            pass
    return {**plan, **result, "folder_id": folder_id, "written": result["confirmed"], "child_effects": child_effects,
            "resolved_project_id": resolved_project_id}


def workflow_organization(client: Any, *, action: str, workflow_id: str, root: Any = None, profile: str | None = None,
                          name: str | None = None, folder_id: str | None = None, to_root: bool = False,
                          project_id: str | None = None, write: bool = False, source_args: Any = None) -> dict[str, Any]:
    workflow_id = resource_id(workflow_id, label="workflowId")
    endpoint = f"/workflows/{workflow_id}"
    # The profile restricts the source. Explicit move/copy/transfer destinations
    # may intentionally leave that universe and are checked by their contracts.
    selection = selected_workflow_context(client, root, workflow_id, profile=profile, args=source_args) if root is not None else None
    contract = discover_write_contract(client, root=root, profile=profile)
    report = contract["report"]
    remote = client.get(endpoint)
    if not isinstance(remote, dict) or str(remote.get("id")) != workflow_id:
        raise OrganizationError("Leitura do workflow não confirmou identidade; operação bloqueada.")
    validate_selected_detail(remote, selection)
    if action in {"move", "duplicate"} and folder_id is not None and (to_root or str(folder_id) == "0"):
        raise OrganizationError("Use --folder-id com ID real ou --to-root, exclusivamente; raiz de workflow usa null, não 0.")
    if project_id == "personal":
        raise OrganizationError("Destino de workflow exige ID real de projeto; personal é alias somente das rotas de pastas.")
    if action in {"rename", "move"}:
        require_operation(report, "PUT", endpoint)
        if publication_status(remote)["published"] and not contract["draft_parameter"]:
            raise OrganizationError("Salvamento de rascunho não comprovado; organização não pode republicar workflow ativo.")
        intended = copy.deepcopy(remote)
        if action == "rename":
            intended["name"] = resource_name(name)
        else:
            if bool(folder_id) == bool(to_root):
                raise OrganizationError("Move exige folderId ou --to-root, exclusivamente.")
            intended["parentFolderId"] = None if to_root else resource_id(folder_id, label="folderId")
        dto = update_workflow_dto(intended, request_schema(report, "PUT", endpoint))
        plan = {"action": action, "workflow_id": workflow_id, "changes": {"name": dto["name"]} if action == "rename" else {"parentFolderId": dto["parentFolderId"]}}
        if not write:
            return {**plan, "dry_run": True, "dry_run_kind": "remote_read_only", "written": False}
        error = None
        try:
            client.put(endpoint, json=dto, **({"params": {"publishIfActive": "false"}} if contract["draft_parameter"] else {}))
        except (*TRANSPORT_ERRORS, KeyboardInterrupt):
            error = "Resposta da mutação não confirmada; não repetida automaticamente."
        observed, saved = reconcile_save(client, workflow_id, dto)
        before_version = remote.get("activeVersionId")
        publication_preserved = isinstance(observed, dict) and observed.get("activeVersionId") == before_version if "activeVersionId" in remote else None
        confirmed = saved == "saved" and publication_preserved is not False
        return {**plan, "written": confirmed, "confirmed": confirmed, "state": saved, "publication_preserved": publication_preserved,
                "partial": bool(error or not confirmed), "error": error}
    if action == "duplicate":
        require_operation(report, "POST", "/workflows")
        intended = copy.deepcopy(remote)
        intended["name"] = resource_name(name)
        intended.pop("pinData", None)
        intended.pop("staticData", None)
        intended.pop("parentFolderId", None)
        if project_id:
            intended["projectId"] = resource_id(project_id, label="projectId")
        elif isinstance(remote.get("shared"), list):
            owners = [s.get("projectId") for s in remote["shared"] if isinstance(s, dict) and s.get("role") == "workflow:owner"]
            if len(owners) == 1:
                intended["projectId"] = owners[0]
        if folder_id:
            intended["parentFolderId"] = resource_id(folder_id, label="folderId")
        elif not to_root and not project_id and isinstance(remote.get("parentFolder"), dict):
            intended["parentFolderId"] = remote["parentFolder"].get("id")
        dto = create_workflow_dto(intended, request_schema(report, "POST", "/workflows"))
        plan = {"action": action, "source_workflow_id": workflow_id, "name": dto["name"], "project_id": dto.get("projectId"), "folder_id": dto.get("parentFolderId")}
        if not write:
            return {**plan, "dry_run": True, "dry_run_kind": "remote_read_only", "written": False}
        created_id = None
        try:
            response = client.post("/workflows", json=dto)
            created_id = response.get("id") if isinstance(response, dict) else None
        except (*TRANSPORT_ERRORS, KeyboardInterrupt):
            return {**plan, "written": False, "state": "unknown", "partial": True, "diagnostic": "ID da cópia desconhecido; não repetir por nome."}
        observed, saved = reconcile_save(client, resource_id(created_id), dto) if created_id else (None, "unknown")
        draft = isinstance(observed, dict) and not publication_status(observed)["published"]
        return {**plan, "workflow_id": created_id, "written": saved == "saved" and draft, "state": saved,
                "partial": saved != "saved" or not draft, "published": not draft if observed else None}
    method = "PUT" if action == "transfer" else "POST"
    route = f"{endpoint}/{action}"
    require_operation(report, method, route)
    body = {"destinationProjectId": resource_id(project_id, label="destinationProjectId")} if action == "transfer" else None
    plan = {"action": action, "workflow_id": workflow_id, "destination_project_id": project_id, "written": False,
            "effects": "Arquivar também despublica o workflow." if action == "archive" else None}
    if not write:
        return {**plan, "dry_run": True, "dry_run_kind": "remote_read_only"}
    def matches(observed):
        if not isinstance(observed, dict): return False
        if action in {"archive", "unarchive"}:
            return observed.get("isArchived") is (action == "archive")
        return any(s.get("projectId") == project_id and s.get("role") == "workflow:owner" for s in observed.get("shared", []) if isinstance(s, dict))
    result = _safe_mutation(client, method, route, body=body, readback=lambda _: client.get(endpoint), matches=matches)
    return {**plan, **result, "written": result["confirmed"]}
