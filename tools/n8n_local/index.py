"""
# `index.py`

## O que faz
Gera um workflow-map compacto de um workflow JSON local.

## Quando usar
Sempre antes de ler ou editar um workflow grande.

## Comando mínimo
```bash
n8n-agent local index n8n-workflows/cs-dispatcher.json
```

## Flags principais
- `--no-routing`
- `--no-sticky`
- `--only-ai`
- `--by id|name|order`

## Exemplo curto de saída
```text
workflow:
  name: ...
nodes:
  - name: Webhook
    lines: 10-30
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
from n8n_local._shared import project_root, resolve_workflow_file, workflow_map_payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gera mapa compacto de workflow n8n.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow", help="Arquivo, ID, nome ou trecho do workflow.")
    parser.add_argument("--no-routing", action="store_true")
    parser.add_argument("--no-sticky", action="store_true")
    parser.add_argument("--only-ai", action="store_true")
    parser.add_argument("--by", choices=("id", "name", "order"), default="order")
    return parser


def render_text(payload: dict[str, object]) -> str:
    lines = [
        f"workflow: {payload['workflow']['name']}",
        f"id: {payload['workflow'].get('id') or '-'}",
        f"file: {payload['file']}",
        "nodes:",
    ]
    for node in payload["nodes"]:
        lines.append(f"  {node['name']} [{node['type']}] lines={node['lines']} flags={','.join(node['flags']) or '-'}")
    if payload.get("routing"):
        lines.append("routing:")
        lines.extend(f"  {route}" for route in payload["routing"])
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    try:
        payload = workflow_map_payload(
            path,
            no_routing=args.no_routing,
            no_sticky=args.no_sticky,
            only_ai=args.only_ai,
            by=args.by,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
