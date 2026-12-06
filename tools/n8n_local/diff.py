"""
# `diff.py`

## O que faz
Compara estruturalmente dois workflows JSON locais.

## Quando usar
Para revisar mudanças por node, conexões e settings sem diff textual grande.

## Comando mínimo
```bash
n8n-agent local diff workflow.json --against outro.json
```

## Flags principais
- `--against git|PATH`
- `--node`

## Exemplo curto de saída
```text
nodes_changed:
  HTTP Request parameters.url old -> new
```
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.n8n_index import coerce_workflow_data
from n8n_local._shared import local_root, node_line_index, read_workflow_json, resolve_workflow_file, structural_diff_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Diff estrutural entre workflows JSON.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("workflow")
    parser.add_argument("--against", required=True, help="git ou caminho de outro JSON.")
    parser.add_argument("--node", help="Foca em um node.")
    return parser


def _git_head_json(path: Path, root: Path) -> dict[str, object]:
    rel = path.relative_to(root)
    # Nada do .git/config do projeto (editável por um agente) executa programa: sem fsmonitor, hooks nem textconv.
    result = subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "show", "--no-textconv", f"HEAD:{rel.as_posix()}"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return coerce_workflow_data(json.loads(result.stdout), f"git HEAD:{rel.as_posix()}")


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = local_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    after = read_workflow_json(path)
    if args.against == "git":
        before = _git_head_json(path, root)
        against = "git HEAD"
        side_a_label = "git_HEAD"
        side_a_lines = None
    else:
        against_path = resolve_workflow_file(root, args.against, args, label="--against")
        before = read_workflow_json(against_path)
        against = str(against_path)
        side_a_label = "against_file"
        side_a_lines = node_line_index(against_path)
    return {
        "workflow": path,
        "against": against,
        "diff": structural_diff_data(
            before,
            after,
            node=args.node,
            side_a_label=side_a_label,
            side_b_label="working_tree",
            side_a_lines=side_a_lines,
            side_b_lines=node_line_index(path),
        ),
    }


def render_text(payload: dict[str, object]) -> str:
    diff = payload["diff"]
    lines = [f"workflow: {payload['workflow']}", f"against: {payload['against']}"]
    for key in ("nodes_added", "nodes_removed", "nodes_changed", "connections_added", "connections_removed", "connections_changed", "settings_changed", "workflow_fields_changed"):
        lines.append(f"{key}: {len(diff.get(key) or [])}")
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
