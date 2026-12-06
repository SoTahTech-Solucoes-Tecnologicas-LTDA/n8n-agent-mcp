"""
# `edit_node.py`

## O que faz
Edita cirurgicamente um node por dotted-path, patch, rename, credential ou enable/disable.

## Quando usar
Quando você já localizou o node e precisa alterar só um pedaço do JSON.

## Comando mínimo
```bash
n8n-agent local edit-node workflow.json --name HTTP --set parameters.url=https://x --apply
```

## Flags principais
- `--id` / `--name`
- `--set`
- `--set-json`
- `--patch-file`
- `--rename-node`
- `--set-credential`
- `--enable` / `--disable`
- `--apply`

## Exemplo curto de saída
```text
applied: false
changes:
  parameters.url: old -> new
```
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from n8n_local._shared import (
    local_root,
    node_index,
    node_line_index,
    parse_assignment,
    read_local_json,
    read_workflow_json,
    rename_node_everywhere,
    resolve_workflow_file,
    save_workflow,
    set_dotted,
    structural_diff_data,
    validate_workflow_data,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Edita um node de workflow n8n.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--id")
    target.add_argument("--name")
    parser.add_argument("--set", dest="set_values", action="append", default=[])
    parser.add_argument("--set-json", action="append", default=[])
    parser.add_argument("--patch-file")
    parser.add_argument("--rename-node", action="append", default=[])
    parser.add_argument("--set-credential", action="append", default=[])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--enable", action="store_true")
    mode.add_argument("--disable", action="store_true")
    parser.add_argument("--apply", action="store_true", help="Confirma escrita. Sem isso é dry-run.")
    return parser


def _merge_patch(target: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in patch.items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge_patch(target[key], value)
        else:
            target[key] = value


def _target_node(data: dict[str, Any], args: argparse.Namespace) -> dict[str, Any] | None:
    if not args.id and not args.name:
        return None
    index = node_index(data, node_id=args.id, name=args.name)
    return data["nodes"][index]


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = local_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    before = read_workflow_json(path)
    after = copy.deepcopy(before)
    side_b_label = "applied_file" if args.apply else "dry_run_proposed"
    changes: list[dict[str, object]] = []

    for rename in args.rename_node:
        old_name, new_name = parse_assignment(rename)
        rename_node_everywhere(after, old_name, new_name)
        changes.append({"path": "name", "working_tree": old_name, side_b_label: new_name})

    node = _target_node(after, args)
    if node is None and any([args.set_values, args.set_json, args.patch_file, args.set_credential, args.enable, args.disable]):
        raise SystemExit("Informe --id ou --name para editar parâmetros do node.")

    if node is not None:
        for assignment in args.set_values:
            key, raw_value = parse_assignment(assignment)
            old = set_dotted(node, key, raw_value)
            changes.append({"path": key, "working_tree": old, side_b_label: raw_value})
        for assignment in args.set_json:
            key, raw_value = parse_assignment(assignment)
            value = json.loads(raw_value)
            old = set_dotted(node, key, value)
            changes.append({"path": key, "working_tree": old, side_b_label: value})
        if args.patch_file:
            patch = read_local_json(root, args.patch_file, label="--patch-file")
            parameters = node.setdefault("parameters", {})
            before_parameters = copy.deepcopy(parameters)
            _merge_patch(parameters, patch)
            changes.append({"path": "parameters", "working_tree": before_parameters, side_b_label: parameters})
        for credential in args.set_credential:
            cred_type, cred_value = parse_assignment(credential)
            if ":" in cred_value:
                cred_id, cred_name = cred_value.split(":", 1)
            else:
                cred_id = cred_name = cred_value
            credentials = node.setdefault("credentials", {})
            old = credentials.get(cred_type)
            credentials[cred_type] = {"id": cred_id, "name": cred_name}
            changes.append({"path": f"credentials.{cred_type}", "working_tree": old, side_b_label: credentials[cred_type]})
        if args.disable:
            old = node.get("disabled")
            node["disabled"] = True
            changes.append({"path": "disabled", "working_tree": old, side_b_label: True})
        if args.enable:
            old = node.get("disabled")
            node.pop("disabled", None)
            changes.append({"path": "disabled", "working_tree": old, side_b_label: None})

    validation = validate_workflow_data(after)
    if not validation["ok"]:
        return {
            "file": path,
            "compare": {"side_a": "working_tree", "side_b": side_b_label},
            "applied": False,
            "blocked": True,
            "changes": changes,
            "validation": validation,
        }
    if args.apply:
        save_workflow(path, after)
    return {
        "file": path,
        "compare": {"side_a": "working_tree", "side_b": side_b_label},
        "applied": bool(args.apply),
        "blocked": False,
        "changes": changes,
        "diff": structural_diff_data(
            before,
            after,
            node=args.name,
            side_a_label="working_tree",
            side_b_label=side_b_label,
            side_a_lines=node_line_index(path),
        ),
    }


def render_text(payload: dict[str, object]) -> str:
    lines = [f"file: {payload['file']}", f"applied: {payload['applied']}"]
    if payload.get("blocked"):
        lines.append("blocked: validation_failed")
    compare = payload.get("compare") or {}
    if compare:
        lines.append(f"compare: {compare.get('side_a')} vs {compare.get('side_b')}")
    lines.append("changes:")
    for change in payload.get("changes", []):
        side_a = compare.get("side_a", "side_a")
        side_b = compare.get("side_b", "side_b")
        lines.append(f"  {change['path']}: {side_a}={change.get(side_a)} | {side_b}={change.get(side_b)}")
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
