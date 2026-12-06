"""Shared command adapter; MCP invokes the same modules and guards."""
from __future__ import annotations

import argparse
import json
from typing import Any

from common.capabilities import discover_capabilities
from common.cli import add_common_output_args, emit_result
from common.remote_scope import add_remote_args
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error
from n8n_cloud.organization import list_projects, list_folders, folder_tree, project_mutation, folder_mutation, workflow_organization
from n8n_local._shared import project_root


def build_parser(family: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=f"Organização pública n8n: {family}. IDs explícitos; mutações exigem --write e leitura de confirmação.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    if family == "workflow":
        add_remote_args(parser)
    actions = {"projects": ("list", "capabilities", "create", "rename"),
               "folders": ("list", "tree", "create", "rename", "move", "delete"),
               "workflow": ("rename", "move", "archive", "unarchive", "duplicate", "transfer")}
    parser.add_argument("action", choices=actions[family])
    parser.add_argument("resource_id", nargs="?", help="ID remoto explícito; não resolve por nome.")
    parser.add_argument("--name")
    parser.add_argument("--project-id", default="personal" if family == "folders" else None, help="Projeto remoto; não é id local de n8n-agent.json. Alias personal somente para pastas.")
    parser.add_argument("--parent-folder-id", help="Pastas: ID do pai, 0 para raiz.")
    parser.add_argument("--folder-id", help="Workflow: pasta de destino.")
    parser.add_argument("--to-root", action="store_true", help="Workflow: mover para raiz via parentFolderId=null.")
    parser.add_argument("--delete-policy", choices=("transfer", "archive"), help="Exclusão: transfer exige destino; archive remove subpastas e arquiva workflows na raiz.")
    parser.add_argument("--transfer-to", help="Destino explícito para exclusão transfer.")
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--refresh-discovery", action="store_true")
    intent = parser.add_mutually_exclusive_group()
    intent.add_argument("--write", action="store_true", help="Aplica mutação explicitamente.")
    intent.add_argument("--dry-run", action="store_true", help="Somente plano/leitura remota (também é o padrão).")
    return parser


def collect_payload(args: argparse.Namespace, family: str) -> dict[str, Any]:
    if args.max_results < 0 or args.max_pages < 1:
        raise ValueError("Limites inválidos: max-results >=0 e max-pages >=1.")
    client = build_client(args)
    root = project_root(args)
    if family == "projects" and args.action == "list":
        result = list_projects(client, max_pages=args.max_pages)
    elif family == "folders" and args.action in {"list", "tree"}:
        result = list_folders(client, args.project_id, max_pages=args.max_pages)
        if args.action == "tree":
            if not result["complete"]:
                return {**result, "tree": None, "diagnostic": "Árvore incompleta; não apresentada como catálogo completo."}
            return {**result, "data": [], "tree": folder_tree(result["data"])}
    else:
        report = discover_capabilities(client, profile=args.profile, root=root, refresh=args.refresh_discovery)
        if args.action == "capabilities":
            return report
        if family == "projects":
            return project_mutation(client, report, args.action, project_id=args.resource_id, name=args.name, write=args.write)
        if family == "folders":
            return folder_mutation(client, report, args.action, project_id=args.project_id, folder_id=args.resource_id,
                                   name=args.name, parent_id=args.parent_folder_id, delete_policy=args.delete_policy,
                                   transfer_to=args.transfer_to, write=args.write)
        return workflow_organization(client, action=args.action, workflow_id=args.resource_id, root=root, profile=args.profile,
                                     name=args.name, folder_id=args.folder_id, to_root=args.to_root,
                                     project_id=args.project_id, write=args.write, source_args=args)
    data = result.get("data", [])
    return {**result, "data": data[:args.max_results], "returned": min(len(data), args.max_results), "truncated": len(data) > args.max_results}


def run(family: str) -> None:
    args = build_parser(family).parse_args()
    try:
        payload = collect_payload(args, family)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: json.dumps(data, ensure_ascii=False, indent=2))
    if payload.get("partial") or payload.get("complete") is False and args.action in {"list", "tree"}:
        raise SystemExit(1)
