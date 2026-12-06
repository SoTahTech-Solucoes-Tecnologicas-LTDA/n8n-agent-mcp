"""
# `add_node.py`

## O que faz
Cria um node novo em um workflow JSON local, gerando UUID v4.

## Quando usar
Quando você precisa adicionar um node antes de conectar o grafo.

## Comando mínimo
```bash
n8n-agent local add-node workflow.json --name "Send Email" --type n8n-nodes-base.emailSend --typeVersion 2 --apply
```

## Flags principais
- `--name`
- `--type`
- `--typeVersion`
- `--position`
- `--params-file`
- `--apply`

## Exemplo curto de saída
```text
node_added: Send Email
applied: false
```
"""

from __future__ import annotations

import argparse
import copy
import sys
import uuid
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from n8n_local._shared import local_root, node_line_index, read_local_json, read_workflow_json, resolve_workflow_file, save_workflow, structural_diff_data, validate_workflow_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Adiciona node a workflow n8n.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow")
    parser.add_argument("--name", required=True)
    parser.add_argument("--type", required=True, dest="node_type")
    parser.add_argument("--typeVersion", type=float, required=True)
    parser.add_argument("--position", default="0,0")
    parser.add_argument("--params-file")
    parser.add_argument("--apply", action="store_true")
    return parser


def _parse_position(value: str) -> list[int | float]:
    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 2:
        raise SystemExit("--position deve usar formato x,y")
    parsed: list[int | float] = []
    for part in parts:
        number = float(part)
        parsed.append(int(number) if number.is_integer() else number)
    return parsed


def add_node_data(args: argparse.Namespace, node: dict[str, Any]) -> dict[str, object]:
    """Shared insertion engine for explicit add-node and catalogue scaffolding."""
    root = local_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    before = read_workflow_json(path)
    after = copy.deepcopy(before)
    if any(item.get("name") == node["name"] for item in after.get("nodes") or [] if isinstance(item, dict)):
        raise SystemExit(f"Já existe node com nome {node['name']!r}.")
    after.setdefault("nodes", []).append(node)
    validation = validate_workflow_data(after)
    if args.apply and validation["ok"]:
        save_workflow(path, after)
    side_b_label = "applied_file" if args.apply else "dry_run_proposed"
    return {
        "file": path,
        "applied": bool(args.apply and validation["ok"]),
        "node_added": node,
        "validation": validation,
        "diff": structural_diff_data(
            before,
            after,
            side_a_label="working_tree",
            side_b_label=side_b_label,
            side_a_lines=node_line_index(path),
        ),
    }


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    params: dict[str, Any] = read_local_json(local_root(args), args.params_file, label="--params-file") if args.params_file else {}
    node = {
        "parameters": params,
        "type": args.node_type,
        "typeVersion": int(args.typeVersion) if float(args.typeVersion).is_integer() else args.typeVersion,
        "position": _parse_position(args.position),
        "id": str(uuid.uuid4()),
        "name": args.name,
    }
    return add_node_data(args, node)


def render_text(payload: dict[str, object]) -> str:
    return "\n".join(
        [
            f"file: {payload['file']}",
            f"applied: {payload['applied']}",
            f"node_added: {payload['node_added']['name']}",
            f"id: {payload['node_added']['id']}",
        ]
    )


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
