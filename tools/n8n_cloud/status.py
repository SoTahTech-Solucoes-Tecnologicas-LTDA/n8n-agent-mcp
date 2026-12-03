"""
# `status.py`

## O que faz
Classifica workflows locais/remotos como in-sync, local-newer, remote-newer, local-only ou remote-only.

## Quando usar
Para decidir pull/push em massa sem usar n8nac.

## Comando mínimo
```bash
n8n-agent cloud status
```

## Flags principais
- `--filter`

## Exemplo curto de saída
```text
status:
  in-sync: 10
```
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import sys
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.workflow_model import publication_status
from n8n_cloud.workflow_write import preserve_omitted_operational
from common.cloud_scope import workflow_matches_scope
from common.sync_state import load_state
from n8n_cloud._shared import (
    add_cloud_args,
    add_scope_arg,
    build_client,
    clean_workflow_payload,
    fetch_workflows_for_args,
    local_hash,
    local_workflows_by_id,
    local_workflows_by_name,
    handle_cloud_error,
    maybe_filter_by_scope,
    parse_remote_datetime,
    render_scope_lines,
)
from n8n_local._shared import canonical_hash, project_root, read_workflow_json, workflows_root


STATUSES = ("in-sync", "local-newer", "remote-newer", "local-only", "remote-only")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mostra status local vs remoto.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    add_scope_arg(parser)
    parser.add_argument("--filter", choices=STATUSES)
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    client = build_client(args)
    from n8n_cloud.remote_sync import tree_layout_enabled, build_sync_plan
    from common.remote_scope import remote_selectors
    if tree_layout_enabled(root):
        result = build_sync_plan(root, client, profile=args.profile,
                                 selectors=remote_selectors(root, profile=args.profile, args=args), scope=bool(args.scope), enforce_scope_guard=False)
        from n8n_cloud.remote_sync import present_sync_plan
        return {**present_sync_plan(result, max_results=args.max_results), "remote_tree": True}
    remote_workflows, scope_payload, scope_warnings = maybe_filter_by_scope(
        root,
        fetch_workflows_for_args(client, root, args),
        enabled=bool(args.scope),
    )
    remote_by_id = {str(item.get("id")): item for item in remote_workflows if item.get("id")}
    local_by_id = local_workflows_by_id(root)
    local_by_name = local_workflows_by_name(root)
    state = load_state(root, getattr(args, "profile", None))
    state_by_id = state.get("workflows") if isinstance(state.get("workflows"), dict) else {}
    matched_local_paths: set[Path] = set()
    records = []
    for workflow_id in sorted(remote_by_id):
        remote = remote_by_id.get(workflow_id)
        assert remote is not None
        local_path = local_by_id.get(workflow_id)
        id_mismatch = False
        if not local_path:
            state_record = state_by_id.get(workflow_id)
            if isinstance(state_record, dict) and state_record.get("file"):
                candidate = (root / str(state_record["file"])).resolve()
                if candidate.exists():
                    local_path = candidate
        if not local_path:
            same_name = local_by_name.get(str(remote.get("name") or ""), [])
            if len(same_name) == 1:
                local_path = same_name[0]
                id_mismatch = True
        if not local_path:
            status = "remote-only"
            record = {"id": workflow_id, "name": remote.get("name"), "status": status, "remote_updatedAt": remote.get("updatedAt")}
        else:
            matched_local_paths.add(local_path.resolve())
            local = read_workflow_json(local_path)
            remote_full = client.get(f"/workflows/{workflow_id}")
            local_clean = clean_workflow_payload(preserve_omitted_operational(local, remote_full))
            remote_clean = clean_workflow_payload(remote_full)
            if canonical_hash(local_clean) == canonical_hash(remote_clean):
                status = "in-sync"
            else:
                remote_dt = parse_remote_datetime(remote.get("updatedAt"))
                local_dt = datetime.fromtimestamp(local_path.stat().st_mtime, tz=timezone.utc)
                status = "remote-newer" if remote_dt and remote_dt > local_dt else "local-newer"
            record = {
                "id": workflow_id,
                "name": remote.get("name") or local.get("name"),
                "status": status,
                "file": local_path.relative_to(root),
                "local_id": local.get("id"),
                "id_mismatch": id_mismatch,
                "publication": publication_status(remote_full),
                "remote_updatedAt": remote.get("updatedAt"),
            }
        if args.filter and record["status"] != args.filter:
            continue
        records.append(record)
    for local_id, local_path in sorted(local_by_id.items()):
        if local_path.resolve() in matched_local_paths:
            continue
        local = read_workflow_json(local_path)
        if args.scope and not workflow_matches_scope(local, scope_payload):
            continue
        record = {
            "id": local_id,
            "name": local.get("name"),
            "status": "local-only",
            "file": local_path.relative_to(root),
        }
        if args.filter and record["status"] != args.filter:
            continue
        records.append(record)
    counts = {status: sum(1 for item in records if item["status"] == status) for status in STATUSES}
    payload: dict[str, object] = {
        "root": workflows_root(root),
        "scope": scope_payload,
        "status": counts,
        "workflows": records[: args.max_results],
        "total": len(records),
    }
    if scope_warnings:
        payload["warnings"] = scope_warnings
    return payload


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    if payload.get("remote_tree"):
        import json
        return json.dumps(payload, ensure_ascii=False, indent=2)
    lines = [f"root: {payload['root']}", *render_scope_lines(payload["scope"]), f"workflows: {payload['total']}", "status:"]
    for warning in payload.get("warnings", []):
        lines.append(
            f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
        )
    lines.extend(f"  {key}: {value}" for key, value in payload["status"].items())
    if summary_only:
        return "\n".join(lines)
    lines.append("results:")
    for item in payload["workflows"]:
        lines.append(f"  {item['status']} {item['id']} {item['name']}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
