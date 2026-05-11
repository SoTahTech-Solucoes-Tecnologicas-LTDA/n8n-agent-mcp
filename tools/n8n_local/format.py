"""
# `format.py`

## O que faz
Re-serializa workflows JSON em ordem canônica de chaves.

## Quando usar
Para manter diffs limpos depois de edições locais.

## Comando mínimo
```bash
n8n-agent local format workflow.json --apply
```

## Flags principais
- `--all`
- `--folder`
- `--apply`

## Exemplo curto de saída
```text
formatted: 1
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
from n8n_local._shared import canonical_workflow, iter_workflow_files, node_line_index, project_root, read_workflow_json, resolve_workflow_file, save_workflow, structural_diff_data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Formata workflows JSON locais.")
    add_common_output_args(parser, include_max_depth=True)
    parser.add_argument("workflow", nargs="?")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--folder")
    parser.add_argument("--apply", action="store_true")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    if args.all:
        paths = iter_workflow_files(root, args, folder=args.folder)
    elif args.workflow:
        paths = [resolve_workflow_file(root, args.workflow, args)]
    else:
        raise SystemExit("Informe um workflow ou use --all.")

    results = []
    for path in paths:
        try:
            before = read_workflow_json(path)
        except ValueError as exc:
            if args.all:
                results.append({"file": path.relative_to(root), "skipped": True, "reason": str(exc), "changed": False, "applied": False})
                continue
            raise
        after = canonical_workflow(copy.deepcopy(before))
        changed = before != after
        if args.apply and changed:
            save_workflow(path, after)
        results.append(
            {
                "file": path.relative_to(root),
                "changed": changed,
                "applied": bool(args.apply and changed),
                "diff": structural_diff_data(
                    before,
                    after,
                    side_a_label="working_tree",
                    side_b_label="canonical_format",
                    side_a_lines=node_line_index(path),
                ),
            }
        )
    return {
        "formatted": sum(1 for item in results if not item.get("skipped")),
        "skipped": sum(1 for item in results if item.get("skipped")),
        "applied": bool(args.apply),
        "results": results,
    }


def render_text(payload: dict[str, object]) -> str:
    lines = [f"formatted: {payload['formatted']}", f"skipped: {payload.get('skipped', 0)}", f"applied: {payload['applied']}"]
    for item in payload["results"]:
        if item.get("skipped"):
            lines.append(f"  {item['file']}: skipped={item['reason']}")
            continue
        lines.append(f"  {item['file']}: changed={item['changed']} applied={item['applied']}")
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
