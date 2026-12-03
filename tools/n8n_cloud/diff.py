"""
# `diff.py`

## O que faz
Compara remoto em memória com arquivo local sem tocar no disco.

## Quando usar
Antes de pull/push quando você quer entender divergências.

## Comando mínimo
```bash
n8n-agent cloud diff wFkn10gchPHZxnQ0
```

## Flags principais
- `--against`
- `--node`

## Exemplo curto de saída
```text
nodes_changed: 2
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
from common.workflow_model import publication_status
from n8n_cloud.workflow_write import preserve_omitted_operational
from common.sync_state import workflow_file_by_remote_id
from n8n_cloud._shared import (
    add_cloud_args,
    add_scope_arg,
    build_client,
    clean_workflow_payload,
    fetch_all_workflows,
    handle_cloud_error,
    local_workflows_by_id,
    local_workflows_by_name,
    maybe_filter_by_scope,
    render_scope_lines,
    resolve_local_for_id,
)
from n8n_local._shared import canonical_hash, node_line_index, project_root, read_workflow_json, structural_diff_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Diff remoto vs local.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    add_scope_arg(parser)
    parser.add_argument("workflow_id", nargs="?")
    parser.add_argument("--against")
    parser.add_argument("--node")
    return parser


def _diff_summary(diff: dict[str, object]) -> dict[str, object]:
    return {
        key: len(value) if isinstance(value, list) else value
        for key, value in diff.items()
        if key != "compare"
    }


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    if args.scope and args.workflow_id:
        raise SystemExit("Use workflow_id ou --scope, não ambos.")
    if not args.scope and not args.workflow_id:
        raise SystemExit("Informe workflow_id para diff unitário ou use --scope para diff do escopo do projeto.")
    client = build_client(args)
    if not args.scope:
        remote_full = client.get(f"/workflows/{args.workflow_id}")
        remote = clean_workflow_payload(remote_full)
        local_path = resolve_local_for_id(root, args.workflow_id, against=args.against, profile=getattr(args, "profile", None))
        local = clean_workflow_payload(preserve_omitted_operational(read_workflow_json(local_path), remote))
        return {
            "workflow_id": args.workflow_id,
            "publication": publication_status(remote_full),
            "local": local_path,
            "diff": structural_diff_data(
                local,
                remote,
                node=args.node,
                side_a_label="local_file",
                side_b_label="remote_n8n",
                side_a_lines=node_line_index(local_path),
            ),
        }

    remote_workflows, scope_payload, scope_warnings = maybe_filter_by_scope(
        root,
        fetch_all_workflows(client),
        enabled=True,
    )
    by_id = local_workflows_by_id(root)
    by_name = local_workflows_by_name(root)
    records = []
    for remote_light in remote_workflows:
        workflow_id = str(remote_light.get("id") or "")
        remote = clean_workflow_payload(client.get(f"/workflows/{workflow_id}"))
        local_path = by_id.get(workflow_id) or workflow_file_by_remote_id(root, workflow_id, getattr(args, "profile", None))
        id_mismatch = False
        if not local_path:
            same_name = by_name.get(str(remote_light.get("name") or ""), [])
            if len(same_name) == 1:
                local_path = same_name[0]
                id_mismatch = True
        if not local_path:
            records.append(
                {
                    "id": workflow_id,
                    "name": remote_light.get("name"),
                    "status": "remote-only",
                    "local": None,
                }
            )
            continue
        local = clean_workflow_payload(preserve_omitted_operational(read_workflow_json(local_path), remote))
        diff = structural_diff_data(
            local,
            remote,
            node=args.node,
            side_a_label="local_file",
            side_b_label="remote_n8n",
            side_a_lines=node_line_index(local_path),
        )
        records.append(
            {
                "id": workflow_id,
                "name": remote_light.get("name"),
                "status": "in-sync" if canonical_hash(local) == canonical_hash(remote) else "different",
                "local": local_path,
                "id_mismatch": id_mismatch,
                "diff_summary": _diff_summary(diff),
            }
        )
    payload: dict[str, object] = {
        "scope": scope_payload,
        "workflows": records[: args.max_results],
        "total": len(records),
    }
    if scope_warnings:
        payload["warnings"] = scope_warnings
    return payload


def render_text(payload: dict[str, object]) -> str:
    if "scope" in payload:
        lines = [*render_scope_lines(payload["scope"]), f"workflows: {payload['total']}"]
        for warning in payload.get("warnings", []):
            lines.append(
                f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
            )
        for item in payload["workflows"]:
            lines.append(f"  {item['status']} {item['id']} {item['name']} local={item.get('local') or '-'}")
        return "\n".join(lines)
    diff = payload["diff"]
    lines = [f"workflow_id: {payload['workflow_id']}", f"local: {payload['local']}"]
    for key, value in diff.items():
        lines.append(f"{key}: {len(value) if isinstance(value, list) else value}")
    return "\n".join(lines)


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
