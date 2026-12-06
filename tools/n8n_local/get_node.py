"""
# `get_node.py`

## O que faz
Extrai um node por ID ou nome, incluindo parâmetros e conexões.

## Quando usar
Depois do `index.py`, quando você quer ler só um node.

## Comando mínimo
```bash
n8n-agent local get-node workflow.json --name "HTTP"
```

## Flags principais
- `--id`
- `--name`
- `--params-only`
- `--connections-only`
- `--raw-json`

## Exemplo curto de saída
```text
node:
  name: HTTP
  lines: 80-112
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
from common.n8n_index import find_node, node_incoming, node_outgoing, parse_workflow
from n8n_local._shared import line_range_text, local_root, read_workflow_json, resolve_workflow_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extrai um node de workflow n8n.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--id")
    group.add_argument("--name")
    parser.add_argument("--params-only", action="store_true")
    parser.add_argument("--connections-only", action="store_true")
    parser.add_argument("--raw-json", action="store_true")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = local_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    workflow_map = parse_workflow(path)
    node_info = find_node(workflow_map, args.id or args.name)
    if args.raw_json:
        return {
            "file": path,
            "node": node_info.name,
            "lines": f"{node_info.lines[0]}-{node_info.lines[1]}",
            "raw_json": line_range_text(path, *node_info.lines, root=root),
        }

    data = read_workflow_json(path)
    node = next(item for item in data.get("nodes") or [] if item.get("name") == node_info.name)
    incoming = [
        {"from": edge.from_node, "from_index": edge.from_index, "kind": edge.kind, "to_index": edge.to_index}
        for edge in node_incoming(workflow_map, node_info.name)
    ]
    outgoing = [
        {"to": edge.to_node, "from_index": edge.from_index, "kind": edge.kind, "to_index": edge.to_index}
        for edge in node_outgoing(workflow_map, node_info.name)
    ]
    payload = {
        "file": path,
        "name": node_info.name,
        "id": node_info.id,
        "type": node_info.short_type,
        "full_type": node_info.type,
        "typeVersion": node_info.type_version,
        "position": node_info.position,
        "lines": f"{node_info.lines[0]}-{node_info.lines[1]}",
        "disabled": node_info.disabled,
        "parameters": node.get("parameters") or {},
        "credentials": node.get("credentials") or {},
        "connections": {"in": incoming, "out": outgoing},
    }
    if args.params_only:
        return {"file": path, "node": node_info.name, "parameters": payload["parameters"]}
    if args.connections_only:
        return {"file": path, "node": node_info.name, "connections": payload["connections"]}
    return payload


def render_text(payload: dict[str, object]) -> str:
    lines = [f"file: {payload.get('file')}", f"node: {payload.get('name') or payload.get('node')}"]
    if "lines" in payload:
        lines.append(f"lines: {payload['lines']}")
    if "raw_json" in payload:
        lines.append(str(payload["raw_json"]))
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
