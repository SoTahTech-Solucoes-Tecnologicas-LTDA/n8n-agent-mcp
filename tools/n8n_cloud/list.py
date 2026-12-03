"""
# `list.py`

## O que faz
Lista workflows remotos pelo endpoint público `/api/v1/workflows`.

## Quando usar
Para inventário cloud compacto, sem MCP e sem JSON completo no contexto.

## Comando mínimo
```bash
n8n-agent cloud list
```

## Flags principais
- `--name-regex`
- `--active`
- `--tag`

## Exemplo curto de saída
```text
workflows: 33
  id name active=false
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
from common.text import compile_user_regex
from n8n_local._shared import project_root
from n8n_cloud._shared import (
    add_cloud_args,
    add_scope_arg,
    build_client,
    fetch_workflows_for_args,
    handle_cloud_error,
    maybe_filter_by_scope,
    render_scope_lines,
    workflow_light_record,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lista workflows remotos n8n.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    add_scope_arg(parser)
    parser.add_argument("--name-regex")
    parser.add_argument("--active", action="store_true")
    parser.add_argument("--tag")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    client = build_client(args)
    warnings: list[dict[str, object]] = []
    name_regex = compile_user_regex(args.name_regex, field="name_regex", warnings=warnings)
    records = []
    remote_workflows, scope_payload, scope_warnings = maybe_filter_by_scope(
        root,
        fetch_workflows_for_args(client, root, args),
        enabled=bool(args.scope),
    )
    warnings.extend(scope_warnings)
    for workflow in remote_workflows:
        record = workflow_light_record(workflow)
        if name_regex and not name_regex.search(str(record.get("name") or "")):
            continue
        if args.active and not record.get("active"):
            continue
        if args.tag and args.tag not in (record.get("tags") or []):
            continue
        records.append(record)
    records.sort(key=lambda item: str(item.get("updatedAt") or ""), reverse=True)
    payload: dict[str, object] = {
        "host": client.host,
        "scope": scope_payload,
        "workflows": records[: args.max_results],
        "total": len(records),
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    lines = [f"host: {payload['host']}", *render_scope_lines(payload["scope"]), f"workflows: {payload['total']}"]
    for warning in payload.get("warnings", []):
        lines.append(
            f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
        )
    if summary_only:
        return "\n".join(lines)
    for workflow in payload["workflows"]:
        lines.append(f"  {workflow['id']} {workflow['name']} active={workflow['active']} nodes={workflow['nodes_count']}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
