"""
# `scope.py`

Gerencia o escopo cloud versionável do projeto.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, common_output_subparser, emit_result
from common.cloud_scope import CLOUD_SCOPE_RELATIVE, load_cloud_scope, normalize_cloud_scope, write_cloud_scope
from common.file_lock import FileLockError, root_lock
from common.runtime import display_path, resolve_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia .n8n-agent/cloud-scope.json.")
    add_common_output_args(parser, include_max_results=False)
    common = common_output_subparser(include_max_results=False)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", parents=[common], help="Cria cloud-scope.json versionável.")
    init.add_argument("--mode", choices=("manifest", "all"), default="manifest")
    init.add_argument("--tag", action="append", default=[])
    init.add_argument("--name-regex")
    init.add_argument("--workflow-id", action="append", default=[])
    init.add_argument("--active-only", action="store_true")
    init.add_argument("--force", action="store_true")

    subparsers.add_parser("show", parents=[common], help="Mostra escopo cloud resolvido.")

    add = subparsers.add_parser("add", parents=[common], help="Adiciona workflow ID ao manifest.")
    add.add_argument("--workflow-id", action="append", required=True)

    remove = subparsers.add_parser("remove", parents=[common], help="Remove workflow ID do manifest.")
    remove.add_argument("--workflow-id", action="append", required=True)
    return parser


def _scope_from_args(args: argparse.Namespace) -> dict[str, Any]:
    return normalize_cloud_scope(
        {
            "version": 1,
            "mode": args.mode,
            "tags": args.tag,
            "nameRegex": args.name_regex,
            "workflowIds": args.workflow_id,
            "includeInactive": not args.active_only,
        }
    )


def _init_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    with root_lock(root):  # verificação e criação atômicas frente a setup/scope simultâneos
        loaded = load_cloud_scope(root)
        path = loaded["path"]
        if path.exists() and not args.force:
            raise SystemExit(f"Cloud scope já existe: {display_path(path)}. Use --force para substituir.")
        scope = _scope_from_args(args)
        write_cloud_scope(root, scope)
    return {"root": root, "scope_file": path, "created": True, "scope": scope}


def _show_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    loaded = load_cloud_scope(root)
    return {"root": root, **loaded}


def _change_ids(args: argparse.Namespace, *, remove: bool = False) -> dict[str, Any]:
    root = resolve_root(args.root)
    with root_lock(root):  # relê e grava o manifest sob o lock: alterações simultâneas não se perdem
        loaded = load_cloud_scope(root)
        scope = normalize_cloud_scope(loaded["scope"])
        ids = list(scope.get("workflowIds") or [])
        wanted = [str(item).strip() for item in args.workflow_id if str(item).strip()]
        if remove:
            remove_set = set(wanted)
            ids = [item for item in ids if item not in remove_set]
        else:
            seen = set(ids)
            for workflow_id in wanted:
                if workflow_id not in seen:
                    ids.append(workflow_id)
                    seen.add(workflow_id)
        scope["workflowIds"] = ids
        path = write_cloud_scope(root, scope)
    return {"root": root, "scope_file": path, "changed": True, "scope": scope}


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "init":
        return _init_payload(args)
    if args.command == "show":
        return _show_payload(args)
    if args.command == "add":
        return _change_ids(args, remove=False)
    if args.command == "remove":
        return _change_ids(args, remove=True)
    raise SystemExit(f"Comando desconhecido: {args.command}")


def render_text(payload: dict[str, Any]) -> str:
    scope = payload["scope"]
    lines = [
        f"root: {display_path(payload['root'])}",
        f"scope_file: {display_path(payload.get('scope_file') or payload.get('path'))}",
        f"source: {payload.get('source') or '.n8n-agent/cloud-scope.json'}",
        f"mode: {scope.get('mode')}",
        f"includeInactive: {scope.get('includeInactive')}",
        f"workflowIds: {len(scope.get('workflowIds') or [])}",
        f"tags: {', '.join(scope.get('tags') or []) or '-'}",
        f"nameRegex: {scope.get('nameRegex') or '-'}",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except json.JSONDecodeError as exc:  # antes de ValueError: posição do erro, nunca o conteúdo
        raise SystemExit(f"JSON inválido em n8n-agent.json, no config local ou em {CLOUD_SCOPE_RELATIVE.as_posix()} "
                         f"(linha {exc.lineno}, coluna {exc.colno}); corrija o arquivo e repita.") from None
    except (FileLockError, ValueError, OSError) as exc:  # recusa de caminho (ProtectedPathError) e leitura: mensagem, sem traceback
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
