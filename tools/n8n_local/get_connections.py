"""
# `get_connections.py`

## O que faz
Mostra o grafo de conexões de um workflow n8n.

## Quando usar
Quando você precisa entender roteamento, branches ou conexões AI.

## Comando mínimo
```bash
n8n-agent local get-connections workflow.json
```

## Flags principais
- `--from`
- `--to`
- `--kind`
- `--as-tree`

## Exemplo curto de saída
```text
connections:
  A[0] -> B[0] kind=main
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
from common.n8n_index import parse_workflow, routing_tree
from n8n_local._shared import project_root, resolve_workflow_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lista conexões de workflow n8n.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow")
    parser.add_argument("--from", dest="from_node")
    parser.add_argument("--to", dest="to_node")
    parser.add_argument("--kind")
    parser.add_argument("--as-tree", action="store_true")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    workflow_map = parse_workflow(path)
    if args.as_tree:
        return {
            "file": path,
            "tree": routing_tree(workflow_map),
        }
    edges = []
    for edge in workflow_map.edges:
        if args.from_node and args.from_node.lower() not in edge.from_node.lower():
            continue
        if args.to_node and args.to_node.lower() not in edge.to_node.lower():
            continue
        if args.kind and args.kind != edge.kind:
            continue
        edges.append(
            {
                "from": edge.from_node,
                "from_index": edge.from_index,
                "to": edge.to_node,
                "to_index": edge.to_index,
                "kind": edge.kind,
            }
        )
    return {
        "file": path,
        "connections": edges,
    }


def render_text(payload: dict[str, object]) -> str:
    lines = [f"file: {payload['file']}"]
    if payload.get("tree"):
        lines.append("tree:")
        lines.extend(f"  {item}" for item in payload["tree"])
        return "\n".join(lines)
    lines.append("connections:")
    for edge in payload["connections"]:
        lines.append(f"  {edge['from']}[{edge['from_index']}] -> {edge['to']}[{edge['to_index']}] kind={edge['kind']}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
