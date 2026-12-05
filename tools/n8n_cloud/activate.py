"""
# `activate.py`

## O que faz
Ativa/desativa workflows remotos ou lista os ativos.

## Quando usar
Depois de publicar um workflow ou para conferir produção.

## Comando mínimo
```bash
n8n-agent cloud activate --workflow id --on
```

## Flags principais
- `--workflow`
- `--on`
- `--off`
- `--list-active`

## Exemplo curto de saída
```text
workflow: id
active: true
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
from common.remote_scope import add_remote_args, fetch_selected_workflows
from n8n_cloud.workflow_write import publication
from n8n_local._shared import project_root
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error, workflow_light_record


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ativa/desativa workflows remotos.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    add_remote_args(parser)
    parser.add_argument("--workflow")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--on", action="store_true")
    mode.add_argument("--off", action="store_true")
    mode.add_argument("--list-active", action="store_true")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    client = build_client(args)
    if args.list_active:
        catalog = fetch_selected_workflows(client, project_root(args), profile=args.profile, args=args)
        records = [workflow_light_record(item) for item in catalog["data"] if item.get("active")]
        payload = {"mode": "list_active", "active": records[: args.max_results], "total": len(records),
                   "selectors": catalog["selectors"], "pagination": catalog["pagination"]}
        if not records:
            payload["message"] = "nenhum workflow ativo encontrado"
        return payload
    if not args.workflow:
        raise SystemExit("Informe --workflow para --on/--off.")
    result = publication(client, args.workflow, publish=args.on, root=project_root(args), profile=args.profile, source_args=args)
    result.pop("observed", None)
    return {"workflow": args.workflow, "active": result.get("publication", {}).get("published"), **result}


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    if "active" in payload and isinstance(payload["active"], list):
        lines = [f"mode: {payload.get('mode', 'list_active')}", f"active: {payload['total']}"]
        if not summary_only:
            if not payload["active"]:
                lines.append("message: nenhum workflow ativo encontrado")
                return "\n".join(lines)
            lines.extend(f"  {item['id']} {item['name']}" for item in payload["active"])
        return "\n".join(lines)
    return f"workflow: {payload['workflow']}\nactive: {payload['active']}"


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))
    if "publication_confirmed" in payload and (not payload["publication_confirmed"] or payload.get("error")):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
