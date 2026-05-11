"""
# `list.py`

## O que faz
Lista workflows JSON locais com metadados leves.

## Quando usar
Quando você precisa escolher qual workflow inspecionar sem abrir JSON inteiro.

## Comando mínimo
```bash
n8n-agent local list
```

## Flags principais
- `--name`
- `--folder`
- `--with-credentials`
- `--sort-by`

## Exemplo curto de saída
```text
workflows:
  n8n-workflows/cs-dispatcher.json nodes=10 connections=9
```
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.runtime import display_path
from common.text import compile_user_regex, human_size
from n8n_local._shared import iter_workflow_files, project_root, workflow_record


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lista workflows JSON locais.")
    add_common_output_args(parser, include_max_depth=True)
    parser.add_argument("--name", help="Regex no nome do workflow.")
    parser.add_argument("--folder", help="Subpasta dentro de n8n-workflows.")
    parser.add_argument("--with-credentials", action="store_true")
    parser.add_argument("--sort-by", choices=("lines", "nodes", "name"), default="name")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    warnings: list[dict[str, object]] = []
    name_regex = compile_user_regex(args.name, field="name", warnings=warnings)
    records = []
    skipped = []
    for path in iter_workflow_files(root, args, folder=args.folder):
        try:
            record = workflow_record(path, root)
        except ValueError as exc:
            skipped.append({"file": path.relative_to(root), "reason": str(exc)})
            continue
        except Exception as exc:
            records.append({"file": path.relative_to(root), "error": str(exc)})
            continue
        if name_regex and not name_regex.search(str(record.get("name") or "")):
            continue
        if args.with_credentials and not record["has_credentials"]:
            continue
        records.append(record)

    if args.sort_by == "lines":
        records.sort(key=lambda item: (-int(item.get("lines", 0)), str(item.get("file"))))
    elif args.sort_by == "nodes":
        records.sort(key=lambda item: (-int(item.get("nodes_count", 0)), str(item.get("file"))))
    else:
        records.sort(key=lambda item: str(item.get("name") or "").lower())

    payload: dict[str, object] = {
        "root": root,
        "summary": {
            "workflows": len(records),
            "skipped_non_workflows": len(skipped),
            "total_lines": sum(int(item.get("lines", 0)) for item in records),
            "total_size": sum((root / item["file"]).stat().st_size for item in records if "file" in item and (root / item["file"]).exists()),
        },
        "workflows": records[: args.max_results],
        "skipped": skipped[: args.max_results] if args.verbose else [],
        "total_matches": len(records),
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    summary = payload["summary"]
    lines = [
        f"root: {payload['root']}",
        f"workflows: {summary['workflows']}",
        f"skipped_non_workflows: {summary['skipped_non_workflows']}",
        f"total_lines: {summary['total_lines']}",
        f"total_size: {human_size(summary['total_size'])}",
    ]
    for warning in payload.get("warnings", []):
        lines.append(
            f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
        )
    if summary_only:
        return "\n".join(lines)
    lines.append("results:")
    for item in payload["workflows"]:
        if "error" in item:
            lines.append(f"  {display_path(item['file'])}: error={item['error']}")
            continue
        lines.append(
            f"  {display_path(item['file'])}: nodes={item['nodes_count']} connections={item['connections_count']} lines={item['lines']} active={item['active']}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    emit_result(args, collect_payload(args), lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
