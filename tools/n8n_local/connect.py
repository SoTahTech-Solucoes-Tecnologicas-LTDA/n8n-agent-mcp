"""
# `connect.py`

## O que faz
Adiciona ou remove conexões entre nodes, incluindo AI sub-nodes.

## Quando usar
Depois de criar/remover nodes ou corrigir roteamento.

## Comando mínimo
```bash
n8n-agent local connect workflow.json --from A --to B --apply
```

## Flags principais
- `--from`
- `--to`
- `--from-index`
- `--to-index`
- `--kind`
- `--remove`
- `--ai-link agent=Agent target=Memory kind=ai_memory`
- `--apply`

## Exemplo curto de saída
```text
applied: false
connection: A[0] -> B[0] kind=main
```
"""

from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from n8n_local._shared import node_line_index, project_root, read_workflow_json, resolve_workflow_file, save_workflow, structural_diff_data, validate_workflow_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Edita conexões de workflow n8n.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow")
    parser.add_argument("--from", dest="from_node")
    parser.add_argument("--to", dest="to_node")
    parser.add_argument("--from-index", type=int, default=0)
    parser.add_argument("--to-index", type=int, default=0)
    parser.add_argument("--kind", default="main")
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--ai-link", nargs=3, metavar=("agent=Agent", "target=Memory", "kind=ai_memory"))
    parser.add_argument("--apply", action="store_true")
    return parser


def _parse_ai_link(values: list[str]) -> tuple[str, str, str]:
    parsed = {}
    for item in values:
        if "=" not in item:
            raise SystemExit("--ai-link espera pares chave=valor.")
        key, value = item.split("=", 1)
        parsed[key] = value
    if not {"agent", "target", "kind"} <= set(parsed):
        raise SystemExit("--ai-link requer agent=, target= e kind=.")
    return parsed["target"], parsed["agent"], parsed["kind"]


def _node_names(data: dict[str, object]) -> set[str]:
    return {str(node.get("name")) for node in data.get("nodes") or [] if isinstance(node, dict)}


def _ensure_slot(connections: dict[str, object], source: str, kind: str, index: int) -> list[dict[str, object]]:
    source_block = connections.setdefault(source, {})
    if not isinstance(source_block, dict):
        raise SystemExit(f"Bloco de conexão inválido para {source}.")
    outputs = source_block.setdefault(kind, [])
    if not isinstance(outputs, list):
        raise SystemExit(f"Conexões inválidas para {source}.{kind}.")
    while len(outputs) <= index:
        outputs.append([])
    if not isinstance(outputs[index], list):
        outputs[index] = []
    return outputs[index]


def _add_connection(data: dict[str, object], source: str, target: str, kind: str, from_index: int, to_index: int) -> bool:
    slot = _ensure_slot(data.setdefault("connections", {}), source, kind, from_index)
    connection = {"node": target, "type": kind, "index": to_index}
    if any(item == connection for item in slot):
        return False
    slot.append(connection)
    return True


def _remove_connection(data: dict[str, object], source: str, target: str | None, kind: str | None) -> int:
    removed = 0
    connections = data.get("connections") or {}
    source_names = [source] if source else list(connections.keys())
    for source_name in source_names:
        source_block = connections.get(source_name)
        if not isinstance(source_block, dict):
            continue
        kinds = [kind] if kind else list(source_block.keys())
        for item_kind in kinds:
            outputs = source_block.get(item_kind)
            if not isinstance(outputs, list):
                continue
            for targets in outputs:
                if not isinstance(targets, list):
                    continue
                before = len(targets)
                targets[:] = [
                    item
                    for item in targets
                    if not isinstance(item, dict) or (target and item.get("node") != target)
                ]
                removed += before - len(targets)
    return removed


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    before = read_workflow_json(path)
    after = copy.deepcopy(before)

    if args.ai_link:
        source, target, kind = _parse_ai_link(args.ai_link)
        from_index = 0
        to_index = 0
    else:
        source = args.from_node
        target = args.to_node
        kind = args.kind
        from_index = args.from_index
        to_index = args.to_index
    if not source or not target:
        raise SystemExit("Informe --from/--to ou --ai-link.")

    names = _node_names(after)
    if source not in names:
        raise SystemExit(f"Node de origem não existe: {source}")
    if target not in names:
        raise SystemExit(f"Node de destino não existe: {target}")

    if args.remove:
        changed = _remove_connection(after, source, target, kind)
        action = "removed"
    else:
        changed = int(_add_connection(after, source, target, kind, from_index, to_index))
        action = "added" if changed else "already_exists"
    validation = validate_workflow_data(after)
    if args.apply and validation["ok"]:
        save_workflow(path, after)
    side_b_label = "applied_file" if args.apply else "dry_run_proposed"
    return {
        "file": path,
        "applied": bool(args.apply and validation["ok"]),
        "action": action,
        "changed": changed,
        "connection": {"from": source, "from_index": from_index, "to": target, "to_index": to_index, "kind": kind},
        "validation": validation,
        "diff": structural_diff_data(
            before,
            after,
            side_a_label="working_tree",
            side_b_label=side_b_label,
            side_a_lines=node_line_index(path),
        ),
    }


def render_text(payload: dict[str, object]) -> str:
    conn = payload["connection"]
    return "\n".join(
        [
            f"file: {payload['file']}",
            f"applied: {payload['applied']}",
            f"action: {payload['action']}",
            f"connection: {conn['from']}[{conn['from_index']}] -> {conn['to']}[{conn['to_index']}] kind={conn['kind']}",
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
