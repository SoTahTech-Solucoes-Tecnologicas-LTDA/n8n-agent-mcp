"""List, create and replace workflow tag associations through the public API."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import quote

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.api import Conflict, N8nApiError
from common.cli import add_common_output_args, emit_result
from common.pagination import collect_pages
from common.remote_scope import add_remote_args, selected_workflow_context, validate_selected_detail
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error, response_items
from n8n_local._shared import project_root


# Conservative contract verified on n8n 2.50.6. Do not infer this from API info.version.
TAG_NAME_MAX_LENGTH = 24
REMOTE_FAILURES = (N8nApiError, PermissionError, TimeoutError, OSError)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia tags n8n. Apply substitui todas as associações.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    add_remote_args(parser)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--create")
    mode.add_argument("--apply", nargs="+", metavar=("workflow-id", "tag"))
    parser.add_argument("--tag-name", action="append", default=[], help="Nome adicional de apply; use --tag-name=-nome para nomes iniciados por hífen.")
    mode.add_argument("--clear", metavar="workflow-id", help="Remove todas as associações de tags do workflow.")
    return parser


def _validate_name(name: str) -> None:
    if not name.strip():
        raise SystemExit("Nome de tag não pode ser vazio.")
    if len(name) > TAG_NAME_MAX_LENGTH:
        raise SystemExit(f"Nome de tag excede o limite conservador de {TAG_NAME_MAX_LENGTH} caracteres (contrato n8n 2.50.6).")


def _tag_metadata(tag: dict[str, object]) -> dict[str, object]:
    # Tag read models contain only public metadata, never arbitrary server fields.
    return {key: value for key, value in tag.items() if key in {"id", "name", "createdAt", "updatedAt"} and isinstance(value, (str, int, float)) and not isinstance(value, bool)}


def _list_tags(client) -> dict[str, object]:
    listing = collect_pages(client, "/tags")
    valid = [tag for tag in listing["data"] if isinstance(tag, dict) and tag.get("id") and isinstance(tag.get("name"), str)]
    if len(valid) != len(listing["data"]):
        listing["pagination"]["invalid_items"] = len(listing["data"]) - len(valid)
        listing["pagination"]["reason"] = "invalid_tag"
        listing.update(data=valid, collected=len(valid), complete=False)
    listing["data"] = [_tag_metadata(tag) for tag in valid]
    return listing


def _tag_response(response: object) -> dict[str, object]:
    if isinstance(response, dict) and isinstance(response.get("data"), dict):
        response = response["data"]
    if not isinstance(response, dict) or not response.get("id"):
        raise ValueError("Resposta de criação de tag sem ID; estado remoto desconhecido.")
    return _tag_metadata(response)


def _error(exc: Exception, *, operation: str) -> dict[str, object]:
    result: dict[str, object] = {
        "operation": operation,
        "type": type(exc).__name__,
        "message": "Falha remota; confira o estado antes de repetir a mutação.",
    }
    if isinstance(exc, Conflict):
        result["message"] = "Conflito remoto (409); não comprova nome duplicado. Verifique nome, limite e permissões."
    if getattr(exc, "status_code", None) is not None:
        result["status_code"] = exc.status_code
    # Never include arbitrary server bodies, headers or transport exception text.
    return result


def _reconcile_associations(client, endpoint: str, selected: list[dict[str, object]]) -> dict[str, object]:
    try:
        response = client.get(endpoint)
        if not isinstance(response, list) and not (isinstance(response, dict) and isinstance(response.get("data"), list)):
            return {"state": "unknown"}
        observed = response_items(response)
        if any(not isinstance(tag, dict) or not tag.get("id") for tag in observed):
            return {"state": "unknown"}
        matches = {str(tag["id"]) for tag in observed} == {str(tag["id"]) for tag in selected}
        return {"state": "matches_requested" if matches else "differs_from_requested", "observed": [_tag_metadata(tag) for tag in observed]}
    except REMOTE_FAILURES:
        return {"state": "unknown"}


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    # Validate the entire request before any discovery or network traffic.
    if args.max_results < 0:
        raise SystemExit("--max-results deve ser maior ou igual a zero.")
    create_name = args.create
    if args.tag_name and not args.apply:
        raise SystemExit("--tag-name só pode ser usado com --apply.")
    tag_names = list(dict.fromkeys([*args.apply[1:], *args.tag_name])) if args.apply else []
    if create_name is not None:
        _validate_name(create_name)
    if args.apply and not tag_names:
        raise SystemExit("--apply requer workflow-id e pelo menos uma tag; use --clear para limpar.")
    for name in tag_names:
        _validate_name(name)
    workflow_id = args.clear if args.clear is not None else (args.apply[0] if args.apply else None)
    if workflow_id is not None and not workflow_id.strip():
        raise SystemExit("ID do workflow não pode ser vazio.")
    client = build_client(args)
    if args.list:
        listing = _list_tags(client)
        tags = listing["data"]
        shown = tags[: args.max_results]
        return {
            "operation": "list", "ok": bool(listing["complete"]), "tags": shown,
            "total": listing["collected"], "collected": listing["collected"],
            "complete": listing["complete"], "pagination": listing["pagination"],
            "nextCursor": listing.get("nextCursor"), "shown": len(shown), "truncated": len(shown) < len(tags),
        }
    if create_name is not None:
        try:
            tag = _tag_response(client.post("/tags", json={"name": create_name}))
            return {"operation": "create", "ok": True, "created": tag, "state": "confirmed"}
        except (*REMOTE_FAILURES, ValueError) as exc:
            return {"operation": "create", "ok": False, "created": None, "state": "unknown", "error": _error(exc, operation="create")}
    # Check the workflow before creating missing tags as well as before the
    # association write: a rejected source must leave no accessory mutations.
    selection = selected_workflow_context(client, project_root(args), workflow_id, profile=args.profile, args=args)
    if selection is not None:
        current = client.get(f"/workflows/{quote(workflow_id, safe='')}")
        if not isinstance(current, dict) or str(current.get("id")) != str(workflow_id):
            raise ValueError("Workflow read did not confirm tag association source; no mutation attempted.")
        validate_selected_detail(current, selection)
    endpoint = f"/workflows/{quote(workflow_id, safe='')}/tags"
    payload: dict[str, object] = {
        "operation": "clear" if args.clear is not None else "apply", "workflow": workflow_id,
        "ok": False, "applied": [], "created": [], "association_state": "not_attempted",
    }
    selected: list[dict[str, object]] = []
    created: list[dict[str, object]] = []
    if tag_names:
        listing = _list_tags(client)
        if not listing["complete"]:
            payload.update(error={"operation": "resolve", "message": "Paginação incompleta; nenhuma mutação foi iniciada."}, pagination=listing["pagination"])
            return payload
        by_name = {str(tag.get("name")): tag for tag in listing["data"]}
        selected_ids: set[str] = set()
        for name in tag_names:
            tag = by_name.get(name)
            if tag is None:
                try:
                    tag = _tag_response(client.post("/tags", json={"name": name}))
                except (*REMOTE_FAILURES, ValueError) as exc:
                    payload.update(created=created, error=_error(exc, operation="create"), failed_name=name, creation_state="unknown")
                    return payload
                by_name[name] = tag
                created.append(tag)
            if not tag.get("id"):
                payload.update(created=created, error={"operation": "resolve", "message": "Tag sem ID; associação não iniciada."})
                return payload
            if str(tag["id"]) not in selected_ids:
                selected.append(tag)
                selected_ids.add(str(tag["id"]))
    payload.update(created=created, requested=selected)
    # Read models retain names/timestamps; the association DTO contains IDs only.
    association_dto = [{"id": tag["id"]} for tag in selected]
    try:
        response = client.put(endpoint, json=association_dto)
    except REMOTE_FAILURES as exc:
        payload.update(association_state="unknown", error=_error(exc, operation="associate"), reconciliation=_reconcile_associations(client, endpoint, selected))
        return payload
    payload.update(ok=True, applied=selected, response=[_tag_metadata(tag) for tag in response_items(response) if isinstance(tag, dict)], association_state="confirmed")
    return payload


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    operation = payload["operation"]
    if operation == "list":
        lines = [f"tags: {payload['total']}", f"complete: {str(payload['complete']).lower()}", f"shown: {payload['shown']} truncated={str(payload['truncated']).lower()}"]
        if not summary_only:
            lines.extend(f"  {tag.get('id')} {tag.get('name')}" for tag in payload["tags"])
            if not payload["tags"]:
                lines.append("message: nenhuma tag exibida")
    elif operation == "create":
        tag = payload.get("created") or {}
        lines = [f"created: {tag.get('id')} {tag.get('name')}", f"state: {payload['state']}"]
    else:
        lines = [f"workflow: {payload['workflow']}", f"applied: {len(payload['applied'])}", f"created: {len(payload['created'])}", f"association_state: {payload['association_state']}"]
        if payload.get("reconciliation"):
            lines.append(f"reconciliation: {payload['reconciliation']['state']}")
    if payload.get("error"):
        lines.append(f"error: {payload['error']['message']}")
    return "\n".join(lines)


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))
    if payload.get("ok") is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
