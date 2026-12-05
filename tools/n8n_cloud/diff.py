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
from common.export_safety import assert_versionable_export
from common.workflow_model import publication_status
from common.sync_resolution import resolve_managed_local
from common.capabilities import _identity
from n8n_cloud._shared import (
    add_cloud_args,
    add_scope_arg,
    build_client,
    clean_workflow_payload,
    fetch_workflows_for_args,
    handle_cloud_error,
    local_workflows_by_id,
    local_workflows_by_name,
    maybe_filter_by_scope,
    render_scope_lines,
)
from n8n_local._shared import canonical_hash, node_line_index, project_root, read_workflow_json, structural_diff_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Diff remoto vs local.")
    add_common_output_args(parser)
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
    from n8n_cloud.remote_sync import tree_layout_enabled, build_sync_plan
    from common.remote_scope import remote_selectors
    if tree_layout_enabled(root):
        if args.against or args.node:
            raise ValueError("remote_tree diff mostra plano estrutural por ID; use local diff para comparação de node/arquivo.")
        result = build_sync_plan(root, client, profile=args.profile,
                                 selectors=remote_selectors(root, profile=args.profile, args=args),
                                 only_id=args.workflow_id, scope=bool(args.scope), enforce_scope_guard=False)
        from n8n_cloud.remote_sync import present_sync_plan
        return {**present_sync_plan(result, max_results=args.max_results), "remote_tree": True}
    identity = _identity(client, getattr(args, "profile", None), root)
    if not args.scope:
        from common.remote_scope import selected_workflow_context, validate_selected_detail
        context = selected_workflow_context(client, root, args.workflow_id, profile=args.profile, args=args)
        remote_full = client.get(f"/workflows/{args.workflow_id}")
        validate_selected_detail(remote_full, context)
        remote = clean_workflow_payload(remote_full)
        resolution = resolve_managed_local(root, args.workflow_id, profile=getattr(args, "profile", None),
                                           connection_identity=identity, remote_name=remote_full.get("name"),
                                           by_id=local_workflows_by_id(root), by_name=local_workflows_by_name(root),
                                           against=args.against)
        local_path = resolution["path"]
        if local_path is None:
            return {"workflow_id": args.workflow_id, "local": None, "status": resolution["status"],
                    "mapping_status": resolution["status"], "diff": {}}

        local = clean_workflow_payload(read_workflow_json(local_path))
        # Operational snapshots omitted by the local export do not enter a public diff.
        for field in ("pinData", "staticData"):
            if field not in local:
                remote.pop(field, None)
        assert_versionable_export(local)
        assert_versionable_export(remote)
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
        fetch_workflows_for_args(client, root, args),
        enabled=True,
    )
    by_id = local_workflows_by_id(root)
    by_name = local_workflows_by_name(root)
    records = []
    for remote_light in remote_workflows:
        workflow_id = str(remote_light.get("id") or "")
        remote = clean_workflow_payload(client.get(f"/workflows/{workflow_id}"))
        resolution = resolve_managed_local(root, workflow_id, profile=getattr(args, "profile", None),
                                           connection_identity=identity, remote_name=remote_light.get("name"),
                                           by_id=by_id, by_name=by_name)
        local_path, id_mismatch = resolution["path"], resolution["id_mismatch"]
        if not local_path:
            records.append(
                {
                    "id": workflow_id,
                    "name": remote_light.get("name"),
                    "status": "identity_mismatch" if resolution["status"] == "identity_mismatch" else "remote-only",
                    "mapping_status": resolution["status"],
                    "local": None,
                }
            )
            continue
        local = clean_workflow_payload(read_workflow_json(local_path))
        # Operational snapshots omitted by the local export do not enter a public diff.
        for field in ("pinData", "staticData"):
            if field not in local:
                remote.pop(field, None)
        assert_versionable_export(local)
        assert_versionable_export(remote)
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
    if payload.get("remote_tree"):
        import json
        return json.dumps(payload, ensure_ascii=False, indent=2)
    if "scope" in payload:
        lines = [*render_scope_lines(payload["scope"]), f"workflows: {payload['total']}"]
        for warning in payload.get("warnings", []):
            lines.append(
                f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
            )
        for item in payload["workflows"]:
            lines.append(f"  {item['status']} {item['id']} {item['name']} local={item.get('local') or '-'}")
        return "\n".join(lines)
    if payload.get("mapping_status"):
        return f"workflow_id: {payload['workflow_id']}\nstatus: {payload['mapping_status']}\nlocal: -"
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
