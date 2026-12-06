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
from common.sync_state import sync_content_hash, upsert_workflow_state
from n8n_cloud.remote_sync import connection_host
from common.api import N8nApiError
from common.capabilities import _identity, request_schema
from common.workflow_model import create_workflow_dto
from n8n_cloud.workflow_write import discover_write_contract, publication, reconcile_save
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error, validate_before_push
from n8n_local._shared import project_root, read_workflow_json, resolve_workflow_file, save_workflow


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cria workflow remoto n8n.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    parser.add_argument("workflow")
    parser.add_argument("--project-id", help="ID remoto de destino, separado do id local do projeto.")
    parser.add_argument("--parent-folder-id", help="ID remoto da pasta de destino.")
    parser.add_argument("--no-validate", action="store_true")
    parser.add_argument("--activate-after", action="store_true", help="Deprecated: explicit publication after verified creation; prefer cloud publish.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    data = read_workflow_json(path)
    if data.get("id"):
        raise SystemExit("Arquivo já tem id. Use push.py para atualizar.")
    from n8n_cloud.organization import resource_id
    if getattr(args, "project_id", None):
        data["projectId"] = resource_id(args.project_id, label="projectId")
        if data["projectId"] == "personal":
            raise ValueError("create exige ID real de projeto; personal é alias apenas para rotas de pastas.")
    if getattr(args, "parent_folder_id", None):
        data["parentFolderId"] = resource_id(args.parent_folder_id, label="parentFolderId")
    validation = {"ok": True, "error": [], "warn": [], "info": []}
    if not args.no_validate:
        validation = validate_before_push(data)
        if not validation["ok"]:
            return {"file": path, "created": False, "blocked": True, "validation": validation}
    client = build_client(args)
    profile = getattr(args, "profile", None)
    contract = discover_write_contract(client, root=root, profile=profile)
    dto = create_workflow_dto(data, request_schema(contract["report"], "POST", "/workflows"))
    try:
        response = client.post("/workflows", json=dto)
    except (N8nApiError, PermissionError, TimeoutError, OSError) as exc:
        return {"file": path, "created": False, "id": None, "state": "unknown", "error": str(exc),
                "diagnostic": "Creation may have persisted. No automatic retry or name-based identity inference.", "validation": validation}

    workflow_id = response.get("id") if isinstance(response, dict) else None
    if workflow_id:
        data["id"] = workflow_id
        save_workflow(path, data)
        observed, state = reconcile_save(client, str(workflow_id), dto)
        if state == "saved":
            # Como no pull: pinData/staticData que o arquivo não traz são runtime do remoto (o poller os grava) e ficam fora da base.
            ignored = [field for field in ("pinData", "staticData") if field not in data]
            upsert_workflow_state(
                root, profile=profile, workflow_id=str(workflow_id), name=observed.get("name"),
                file=path, remote_updated_at=observed.get("updatedAt"), remote_hash=sync_content_hash(observed, ignored),
                ignored_operational_fields=ignored, connection_identity=_identity(client, profile, root),
                local_hash=sync_content_hash(data), host=connection_host(client),
            )
    activated = False
    published = None
    if workflow_id and args.activate_after and state == "saved":
        try:
            published = publication(client, str(workflow_id), publish=True, contract=contract)
            published.pop("observed", None)
        except ValueError as exc:
            published = {"publication_confirmed": False, "state": "not_attempted", "error": str(exc)}
        activated = published["publication_confirmed"]
    return {
        "file": path,
        "created": bool(workflow_id),
        "id": workflow_id,
        "name": response.get("name") if isinstance(response, dict) else data.get("name"),
        "activated": activated,
        "state": state if workflow_id else "unknown",
        "partial": bool(workflow_id and (state != "saved" or args.activate_after and (not activated or published and published.get("error")))),
        "publish_result": published,
        "validation": validation,
        "deprecation": "--activate-after is deprecated; use cloud publish explicitly." if args.activate_after else None,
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
    if not payload.get("created") or payload.get("partial") or payload.get("state") != "saved":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
