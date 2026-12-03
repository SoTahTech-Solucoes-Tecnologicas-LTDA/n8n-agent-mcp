"""
# `pull.py`

## O que faz
Baixa um workflow remoto por ID e escreve no disco.

## Quando usar
Antes de editar um workflow que pode ter sido alterado na UI do n8n.

## Comando mínimo
```bash
n8n-agent cloud pull wFkn10gchPHZxnQ0
```

## Flags principais
- `--path`
- `--keep-meta`
- `--dry-run`

## Exemplo curto de saída
```text
workflow: id
path: n8n-workflows/name.json
written: true
```
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.fs import write_json_canonical
from common.sync_state import upsert_workflow_state
from common.capabilities import _identity
from common.workflow_model import workflow_hash
from n8n_cloud._shared import (
    add_cloud_args,
    add_scope_arg,
    build_client,
    clean_workflow_payload,
    assert_scope_is_safe_for_bulk_write,
    fetch_all_workflows,
    handle_cloud_error,
    local_destination,
    maybe_filter_by_scope,
    render_scope_lines,
    resolve_project_output_path,
)
from n8n_local._shared import canonical_hash, node_line_index, project_root, read_workflow_json, structural_diff_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Puxa workflow remoto para JSON local.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    add_scope_arg(parser)
    parser.add_argument("workflow_id", nargs="?")
    parser.add_argument("--path")
    parser.add_argument("--keep-meta", action="store_true")
    parser.add_argument("--include-operational-data", action="store_true", help="Explicitly include pinned/static execution data; review before versioning.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-external-path", action="store_true", help="Permite --path fora do root do projeto.")
    parser.add_argument("--allow-all-scope", action="store_true", help="Permite pull por escopo quando cloudScope.mode=all.")
    return parser


def _pull_one(
    args: argparse.Namespace,
    *,
    root: Path,
    client: object,
    remote: dict[str, object],
) -> dict[str, object]:
    workflow_id = str(remote.get("id") or args.workflow_id or "")
    remote_full = client.get(f"/workflows/{workflow_id}") if workflow_id else remote
    remote = remote_full if isinstance(remote_full, dict) else remote
    payload = remote if args.keep_meta else clean_workflow_payload(remote)
    excluded = []
    if not getattr(args, "include_operational_data", False):
        payload = dict(payload)
        for field in ("pinData", "staticData"):
            if field in payload:
                payload.pop(field)
                excluded.append(field)
    if args.path:
        target = resolve_project_output_path(root, args.path, allow_external=bool(args.allow_external_path))
    else:
        target = local_destination(root, remote)
    before = read_workflow_json(target) if target.exists() else {}
    if not args.dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        write_json_canonical(target, payload)
        upsert_workflow_state(
            root,
            profile=getattr(args, "profile", None),
            workflow_id=str(remote.get("id") or args.workflow_id),
            name=remote.get("name"),
            file=target,
            remote_updated_at=remote.get("updatedAt"),
            remote_hash=workflow_hash(remote),
            connection_identity=_identity(client, getattr(args, "profile", None), root),
            local_hash=canonical_hash(payload),
        )
    return {
        "workflow": {"id": remote.get("id"), "name": remote.get("name")},
        "path": target,
        "written": not args.dry_run,
        "excluded_operational_fields": excluded,
        "diff": structural_diff_data(
            before,
            payload,
            side_a_label="local_file",
            side_b_label="remote_n8n",
            side_a_lines=node_line_index(target) if before else None,
        )
        if before
        else {"created": True, "compare": {"side_a": "local_file", "side_b": "remote_n8n"}},
    }


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    if args.scope and args.workflow_id:
        raise SystemExit("Use workflow_id ou --scope, não ambos.")
    if not args.scope and not args.workflow_id:
        raise SystemExit("Informe workflow_id para pull unitário ou use --scope para pull do escopo do projeto.")
    if args.scope and args.path:
        raise SystemExit("--path só é permitido no pull unitário; pull por escopo usa sync.pathRules/workflowsDir.")

    client = build_client(args)
    if not args.scope:
        remote = client.get(f"/workflows/{args.workflow_id}")
        return _pull_one(args, root=root, client=client, remote=remote)

    assert_scope_is_safe_for_bulk_write(root, allow_all_scope=bool(args.allow_all_scope))
    remote_workflows, scope_payload, scope_warnings = maybe_filter_by_scope(
        root,
        fetch_all_workflows(client),
        enabled=True,
    )
    records = []
    for remote in remote_workflows:
        records.append(_pull_one(args, root=root, client=client, remote=remote))
    written = sum(1 for item in records if item.get("written"))
    payload: dict[str, object] = {
        "scope": scope_payload,
        "workflows": records[: args.max_results],
        "total": len(records),
        "written": written,
        "dry_run": bool(args.dry_run),
    }
    if scope_warnings:
        payload["warnings"] = scope_warnings
    return payload


def render_text(payload: dict[str, object]) -> str:
    if "scope" in payload:
        lines = [*render_scope_lines(payload["scope"]), f"workflows: {payload['total']}", f"written: {payload['written']}"]
        for warning in payload.get("warnings", []):
            lines.append(
                f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
            )
        for item in payload["workflows"]:
            workflow = item["workflow"]
            lines.append(f"  {workflow['id']} {workflow['name']} -> {item['path']} written={item['written']}")
        return "\n".join(lines)
    return "\n".join(
        [
            f"workflow: {payload['workflow']['id']} {payload['workflow']['name']}",
            f"path: {payload['path']}",
            f"written: {payload['written']}",
        ]
    )


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
