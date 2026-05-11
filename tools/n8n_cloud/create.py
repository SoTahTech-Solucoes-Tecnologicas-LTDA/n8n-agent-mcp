"""
# `create.py`

## O que faz
Cria um workflow remoto com `POST /api/v1/workflows` e grava o ID local.

## Quando usar
Para publicar um JSON local que ainda não tem ID remoto.

## Comando mínimo
```bash
n8n-agent cloud create n8n-workflows/novo.json
```

## Flags principais
- `--no-validate`
- `--activate-after`

## Exemplo curto de saída
```text
created: true
id: abc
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
from n8n_local._shared import canonical_hash, project_root, read_workflow_json, resolve_workflow_file, save_workflow


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cria workflow remoto n8n.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    parser.add_argument("workflow")
    parser.add_argument("--no-validate", action="store_true")
    parser.add_argument("--activate-after", action="store_true")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    data = read_workflow_json(path)
    if data.get("id"):
        raise SystemExit("Arquivo já tem id. Use push.py para atualizar.")
    validation = {"ok": True, "error": [], "warn": [], "info": []}
    if not args.no_validate:
        validation = validate_before_push(data)
        if not validation["ok"]:
            return {"file": path, "created": False, "blocked": True, "validation": validation}
    client = build_client(args)
    response = client.post("/workflows", json=clean_workflow_payload(data, for_create=True))
    workflow_id = response.get("id") if isinstance(response, dict) else None
    if workflow_id:
        data["id"] = workflow_id
        save_workflow(path, data)
        upsert_workflow_state(
            root,
            profile=getattr(args, "profile", None),
            workflow_id=str(workflow_id),
            name=response.get("name") if isinstance(response, dict) else data.get("name"),
            file=path,
            remote_updated_at=response.get("updatedAt") if isinstance(response, dict) else None,
            remote_hash=canonical_hash(clean_workflow_payload(response)) if isinstance(response, dict) else None,
            local_hash=canonical_hash(clean_workflow_payload(data)),
        )
    activated = False
    if workflow_id and args.activate_after:
        client.post(f"/workflows/{workflow_id}/activate")
        activated = True
    return {
        "file": path,
        "created": bool(workflow_id),
        "id": workflow_id,
        "name": response.get("name") if isinstance(response, dict) else data.get("name"),
        "activated": activated,
        "validation": validation,
    }


def render_text(payload: dict[str, object]) -> str:
    return "\n".join(
        [
            f"file: {payload['file']}",
            f"created: {payload['created']}",
            f"id: {payload.get('id') or '-'}",
            f"activated: {payload.get('activated', False)}",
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
