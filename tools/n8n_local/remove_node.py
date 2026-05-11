"""
# `remove_node.py`

## O que faz
Remove um node e limpa conexões órfãs relacionadas.

## Quando usar
Quando um node não deve mais existir no workflow.

## Comando mínimo
```bash
n8n-agent local remove-node workflow.json --name "Old Node" --apply
```

## Flags principais
- `--id`
- `--name`
- `--force`
- `--apply`

## Exemplo curto de saída
```text
removed: Old Node
applied: false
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
from n8n_local._shared import node_index, node_line_index, project_root, read_workflow_json, resolve_workflow_file, save_workflow, structural_diff_data, validate_workflow_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Remove node de workflow n8n.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--id")
    target.add_argument("--name")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--apply", action="store_true")
    return parser


def _is_trigger(node: dict[str, object]) -> bool:
    short = str(node.get("type") or "").rsplit(".", 1)[-1].lower()
    return "trigger" in short or "webhook" in short


def _remove_connection_targets(connections: dict[str, object], removed: str) -> None:
    connections.pop(removed, None)
    for kinds in connections.values():
        if not isinstance(kinds, dict):
            continue
        for kind, outputs in list(kinds.items()):
            if not isinstance(outputs, list):
                continue
            groups = [outputs] if outputs and all(isinstance(item, dict) for item in outputs) else outputs
            for targets in groups:
                if isinstance(targets, list):
                    targets[:] = [target for target in targets if not (isinstance(target, dict) and target.get("node") == removed)]


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    before = read_workflow_json(path)
    after = copy.deepcopy(before)
    index = node_index(after, node_id=args.id, name=args.name)
    node = after["nodes"][index]
    triggers = [item for item in after.get("nodes") or [] if isinstance(item, dict) and _is_trigger(item)]
    if _is_trigger(node) and len(triggers) <= 1 and not args.force:
        raise SystemExit("Abortado: este é o único trigger do workflow. Use --force para remover.")
    removed_name = str(node.get("name"))
    del after["nodes"][index]
    _remove_connection_targets(after.setdefault("connections", {}), removed_name)
    validation = validate_workflow_data(after)
    if args.apply and validation["ok"]:
        save_workflow(path, after)
    side_b_label = "applied_file" if args.apply else "dry_run_proposed"
    return {
        "file": path,
        "applied": bool(args.apply and validation["ok"]),
        "removed": removed_name,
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
    return f"file: {payload['file']}\napplied: {payload['applied']}\nremoved: {payload['removed']}"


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
