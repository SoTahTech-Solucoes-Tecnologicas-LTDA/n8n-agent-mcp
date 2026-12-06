from __future__ import annotations

import copy
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common.api import N8nApiError, N8nClient
from common.workflow_model import publication_status
from common.pagination import collect_pages
from common.cloud_scope import filter_workflows_by_scope, load_cloud_scope, scope_status_payload
from common.project_config import ProjectRootError, credentials_cli, ensure_inside_root, require_project_root
from common.project_mode import assert_cloud_allowed
from common.sync_state import workflow_file_by_remote_id
from common.remote_scope import add_remote_args, fetch_selected_workflows
from n8n_local._shared import (
    canonical_hash,
    connection_edges_count,
    local_path_for_remote,
    project_root,
    read_workflow_json,
    tag_names,
    validate_workflow_data,
    workflows_root,
)



def build_client(args: Any) -> N8nClient:
    root = require_project_root(project_root(args), operation=Path(sys.argv[0]).stem or "cloud")
    assert_cloud_allowed(
        root,
        allow_cloud=bool(getattr(args, "allow_cloud", False)),
        operation=Path(sys.argv[0]).stem or "cloud",
    )
    host, api_key = getattr(args, "host", None), getattr(args, "api_key", None)
    if host and api_key:  # par explícito desta execução: substitui todas as fontes, sem vínculo
        try:  # host fora da validação estrita é recusado antes de qualquer rede
            return N8nClient(
                host=host,
                api_key=api_key,
                timeout=getattr(args, "timeout", 30),
                verbose=getattr(args, "verbose", False),
            )
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from None
    if host or api_key:
        # Nunca combina valor da linha de comando com chave/host salvos: a chave salva só vale com o host do próprio registro.
        raise SystemExit("--host e --api-key só valem juntos (par explícito desta execução). Informe os dois, use N8N_HOST e N8N_API_KEY "
                         f"no ambiente, ou troque o host salvo com `{credentials_cli(root)} set --host URL --api-key-stdin`. Nenhuma requisição foi feita.")
    try:
        return N8nClient.from_env(
            root=root,
            profile=getattr(args, "profile", None),
            timeout=getattr(args, "timeout", 30),
            verbose=getattr(args, "verbose", False),
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc


def add_cloud_args(parser: Any) -> None:
    parser.add_argument("--profile", help="Perfil do n8n-agent.json / credentials store.")
    parser.add_argument("--host", help="Com --api-key, conexão explícita que substitui ambiente, config e store; sozinho é recusado.")
    parser.add_argument("--api-key", help="Com --host, conexão explícita desta execução; sozinha é recusada. Prefira o store pessoal.")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument(
        "--allow-cloud",
        action="store_true",
        help="Ignora bloqueio local-only para esta chamada, somente com pedido explícito do usuário.",
    )


def add_scope_arg(parser: Any) -> None:
    add_remote_args(parser)
    parser.add_argument(
        "--scope",
        action="store_true",
        help="Restringe a operação ao cloudScope do projeto (.n8n-agent/cloud-scope.json ou n8n-agent.json).",
    )


def response_items(response: Any) -> list[dict[str, Any]]:
    if isinstance(response, dict) and isinstance(response.get("data"), list):
        return response["data"]
    if isinstance(response, list):
        return response
    return []


def fetch_all_workflows(client: N8nClient, *, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    result = collect_pages(client, "/workflows", params=params)
    if not result["complete"]:
        raise N8nApiError(
            f"Workflow catalogue incomplete after {result['collected']} items: "
            f"{result['pagination']['reason']}. No bulk operation performed."
        )
    return result["data"]


def fetch_workflows_for_args(client: N8nClient, root: Path, args: Any) -> list[dict[str, Any]]:
    return fetch_selected_workflows(client, root, profile=getattr(args, "profile", None), args=args)["data"]


def maybe_filter_by_scope(
    root: Path,
    workflows: list[dict[str, Any]],
    *,
    enabled: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    if not enabled:
        return workflows, scope_status_payload(root, enabled=False, total_remote=len(workflows), matched=len(workflows)), warnings
    loaded = load_cloud_scope(root)
    filtered = filter_workflows_by_scope(workflows, loaded["scope"], warnings=warnings)
    return (
        filtered,
        scope_status_payload(root, enabled=True, total_remote=len(workflows), matched=len(filtered)),
        warnings,
    )


def assert_scope_is_safe_for_bulk_write(root: Path, *, allow_all_scope: bool = False) -> dict[str, Any]:
    loaded = load_cloud_scope(root)
    scope = loaded["scope"]
    if loaded.get("empty"):
        raise ProjectRootError(
            "cloudScope vazio para escrita em massa. "
            "Adicione workflowIds/tags/nameRegex com `n8n-agent project scope add ...` "
            "ou use mode=all de forma explícita."
        )
    if scope.get("mode") == "all" and not allow_all_scope:
        raise ProjectRootError(
            "cloudScope mode=all bloqueado para escrita em massa. "
            "Passe --allow-all-scope se a intenção for operar em todos os workflows remotos."
        )
    return loaded


def resolve_project_output_path(root: Path, value: str | Path, *, allow_external: bool = False) -> Path:
    from common.fs import SECRETS_HINT, ProtectedPathError, confined_path, path_refusal
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    if allow_external:  # fora do projeto só com intenção explícita, e nunca na área de segredos
        if path_refusal(root)(path) == "secret":
            raise ProtectedPathError(f"destino recusado: {value} fica na área de segredos ({SECRETS_HINT}).")
        return path.resolve()
    return confined_path(root, path, label="destino")


def render_scope_lines(scope: dict[str, Any]) -> list[str]:
    if not scope.get("enabled"):
        return [f"scope: all_remote remote_total={scope.get('remote_total')} (use --scope para limitar ao projeto)"]
    selectors = [
        f"ids={len(scope.get('workflowIds') or [])}",
        f"tags={len(scope.get('tags') or [])}",
        f"nameRegex={'yes' if scope.get('nameRegex') else 'no'}",
    ]
    return [
        "scope: "
        f"{scope.get('source')} mode={scope.get('mode')} "
        f"matched={scope.get('matched')} remote_total={scope.get('remote_total')} "
        f"{' '.join(selectors)} includeInactive={scope.get('includeInactive')}"
    ]


def clean_workflow_payload(data: dict[str, Any], *, keep_meta: bool = False, for_create: bool = False) -> dict[str, Any]:
    if keep_meta:
        return copy.deepcopy(data)
    from common.workflow_model import canonical_workflow, create_workflow_dto
    return create_workflow_dto(data) if for_create else canonical_workflow(data)


def workflow_light_record(workflow: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": workflow.get("id"),
        "name": workflow.get("name"),
        "active": workflow.get("active"),
        "publication": publication_status(workflow),
        "tags": tag_names(workflow.get("tags")),
        "updatedAt": workflow.get("updatedAt"),
        "nodes_count": len(workflow.get("nodes") or []),
        "connections_count": connection_edges_count(workflow.get("connections") or {}),
    }


def resolve_local_for_id(root: Path, workflow_id: str, *, against: str | None = None, profile: str | None = None) -> Path:
    if against:
        from common.fs import confined_path
        path = confined_path(root, against, label="--against")  # dentro do projeto e fora da área de segredos
        if path.exists():
            return path
    state_path = workflow_file_by_remote_id(root, workflow_id, profile)
    if state_path:
        return state_path
    for path in workflows_root(root).rglob("*.json"):
        try:
            data = read_workflow_json(path)
        except Exception:
            continue
        if str(data.get("id") or "") == workflow_id:
            return path
    raise SystemExit(f"Arquivo local não encontrado para workflow {workflow_id}.")


def parse_remote_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def validate_before_push(data: dict[str, Any]) -> dict[str, Any]:
    return validate_workflow_data(data)


def local_destination(root: Path, workflow: dict[str, Any]) -> Path:
    return ensure_inside_root(root, local_path_for_remote(root, workflow), label="destino")


def local_workflows_by_id(root: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for path in workflows_root(root).rglob("*.json"):
        try:
            data = read_workflow_json(path)
        except Exception:
            continue
        workflow_id = data.get("id")
        if workflow_id:
            result[str(workflow_id)] = path
    return result


def local_workflows_by_name(root: Path) -> dict[str, list[Path]]:
    result: dict[str, list[Path]] = {}
    for path in workflows_root(root).rglob("*.json"):
        try:
            data = read_workflow_json(path)
        except Exception:
            continue
        name = data.get("name")
        if name:
            result.setdefault(str(name), []).append(path)
    return result


def local_hash(path: Path) -> str:
    return canonical_hash(read_workflow_json(path))


def handle_cloud_error(exc: Exception) -> None:
    if isinstance(exc, N8nApiError):
        raise SystemExit(str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise SystemExit(str(exc)) from exc
    if isinstance(exc, ProjectRootError):
        raise SystemExit(str(exc)) from exc
    raise exc
