"""
# `tags.py`

## O que faz
Lista, cria e aplica tags usando a API pública do n8n.

## Quando usar
Para organização lógica dos workflows quando pastas não estão disponíveis na API pública.

## Comando mínimo
```bash
n8n-agent cloud tags --list
```

## Flags principais
- `--list`
- `--create`
- `--apply`

## Exemplo curto de saída
```text
tags: 3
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
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error, response_items


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia tags n8n.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--create")
    mode.add_argument("--apply", nargs="+", metavar=("workflow-id", "tag"))
    return parser


def _list_tags(client) -> list[dict[str, object]]:
    return response_items(client.get("/tags"))


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    client = build_client(args)
    if args.list:
        tags = _list_tags(client)
        payload = {"tags": tags[: args.max_results], "total": len(tags)}
        if not tags:
            payload["message"] = "nenhuma tag encontrada"
        return payload
    if args.create:
        response = client.post("/tags", json={"name": args.create})
        return {"created": response}
    workflow_id, *tag_names = args.apply
    if not tag_names:
        raise SystemExit("--apply requer workflow-id e pelo menos uma tag.")
    existing = _list_tags(client)
    by_name = {str(tag.get("name")): tag for tag in existing}
    selected = []
    created = []
    for name in tag_names:
        tag = by_name.get(name)
        if not tag:
            tag = client.post("/tags", json={"name": name})
            created.append(tag)
        selected.append(tag)
    response = client.put(f"/workflows/{workflow_id}/tags", json=selected)
    return {"workflow": workflow_id, "applied": selected, "created": created, "response": response}


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    if "tags" in payload:
        lines = [f"tags: {payload['total']}"]
        if not summary_only:
            if not payload["tags"]:
                lines.append("message: nenhuma tag encontrada")
                return "\n".join(lines)
            lines.extend(f"  {tag.get('id')} {tag.get('name')}" for tag in payload["tags"])
        return "\n".join(lines)
    if "created" in payload:
        tag = payload["created"]
        return f"created: {tag.get('id')} {tag.get('name')}"
    return f"workflow: {payload['workflow']}\napplied: {len(payload['applied'])}\ncreated: {len(payload['created'])}"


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
