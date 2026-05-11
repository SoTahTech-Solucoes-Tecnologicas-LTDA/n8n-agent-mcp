"""
# `push.py`

## O que faz
Envia um workflow JSON local via `PUT /api/v1/workflows/{id}`.

## Quando usar
Depois de validar e revisar uma alteração local.

## Comando mínimo
```bash
n8n-agent cloud push n8n-workflows/workflow.json
```

## Flags principais
- `--id`
- `--no-validate`
- `--activate-after`

## Exemplo curto de saída
```text
pushed: true
workflow: id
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
from common.sync_state import upsert_workflow_state
from n8n_cloud._shared import add_cloud_args, build_client, clean_workflow_payload, handle_cloud_error, validate_before_push
from n8n_local._shared import canonical_hash, project_root, read_workflow_json, resolve_workflow_file, structural_diff_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Envia workflow local para n8n.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    parser.add_argument("workflow")
    parser.add_argument("--id", dest="workflow_id")
    parser.add_argument("--no-validate", action="store_true")
    parser.add_argument("--activate-after", action="store_true")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    data = read_workflow_json(path)
    workflow_id = args.workflow_id or data.get("id")
    if not workflow_id:
        raise SystemExit("Informe --id ou mantenha id no arquivo local.")
    validation = {"ok": True, "error": [], "warn": [], "info": []}
    if not args.no_validate:
        validation = validate_before_push(data)
        if not validation["ok"]:
            return {"file": path, "pushed": False, "blocked": True, "validation": validation}
    payload = clean_workflow_payload(data)
    client = build_client(args)
    response = client.put(f"/workflows/{workflow_id}", json=payload)
    if isinstance(response, dict):
        upsert_workflow_state(
            root,
            profile=getattr(args, "profile", None),
            workflow_id=str(workflow_id),
            name=response.get("name") or data.get("name"),
            file=path,
            remote_updated_at=response.get("updatedAt"),
            remote_hash=canonical_hash(clean_workflow_payload(response)),
            local_hash=canonical_hash(payload),
        )
    activated = False
    if args.activate_after:
        client.post(f"/workflows/{workflow_id}/activate")
        activated = True
    return {
        "file": path,
        "workflow": {"id": workflow_id, "name": response.get("name") if isinstance(response, dict) else data.get("name")},
        "pushed": True,
        "activated": activated,
        "validation": validation,
        "diff": structural_diff_data(
            payload,
            response,
            side_a_label="payload_sent_to_n8n",
            side_b_label="api_response_n8n",
        )
        if isinstance(response, dict)
        else {},
    }


def render_text(payload: dict[str, object]) -> str:
    lines = [f"file: {payload['file']}", f"pushed: {payload['pushed']}"]
    if payload.get("blocked"):
        lines.append("blocked: validation_failed")
        return "\n".join(lines)
    lines.append(f"workflow: {payload['workflow']['id']} {payload['workflow'].get('name') or ''}")
    lines.append(f"activated: {payload.get('activated', False)}")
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
