"""
# `search.py`

## O que faz
Busca nodes em vários workflows locais por tipo, nome, parâmetro, credencial ou expressão.

## Quando usar
Para perguntas como “onde usamos este endpoint?” sem abrir todos os JSONs.

## Comando mínimo
```bash
n8n-agent local search --param-regex student-report
```

## Flags principais
- `--type`
- `--name-regex`
- `--param-regex`
- `--credential`
- `--has-expression`
- `--folder`

## Exemplo curto de saída
```text
hits: 1
  workflow.json :: HTTP Request parameters.url
```
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.n8n_index import parse_workflow
from common.text import compile_user_regex
from n8n_local._shared import (
    LOCAL_SEARCH_DEFAULT_EXCLUDES,
    flattened,
    iter_workflow_files,
    project_root,
    read_workflow_json,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Busca em workflows n8n locais.")
    add_common_output_args(parser, include_max_depth=True)
    parser.add_argument("--type", dest="node_type")
    parser.add_argument("--name-regex")
    parser.add_argument("--param-regex")
    parser.add_argument("--credential")
    parser.add_argument("--has-expression", action="store_true")
    parser.add_argument("--folder")
    return parser


def _match_paths(value: Any, regex: re.Pattern[str]) -> list[str]:
    matches: list[str] = []
    for path, item in flattened(value).items():
        if isinstance(item, str) and regex.search(item):
            matches.append(path)
    return matches


def _has_expression(value: Any) -> list[str]:
    regex = re.compile(r"={{|{{")
    return _match_paths(value, regex)


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    warnings: list[dict[str, object]] = []
    name_regex = compile_user_regex(args.name_regex, field="name_regex", warnings=warnings)
    param_regex = compile_user_regex(args.param_regex, field="param_regex", warnings=warnings)
    hits: list[dict[str, object]] = []

    for path in iter_workflow_files(
        root,
        args,
        folder=args.folder,
        extra_defaults=LOCAL_SEARCH_DEFAULT_EXCLUDES,
    ):
        try:
            data = read_workflow_json(path)
            workflow_map = parse_workflow(path)
        except ValueError:
            continue
        except Exception as exc:
            hits.append({"file": path.relative_to(root), "error": str(exc)})
            continue
        line_by_name = {node.name: f"{node.lines[0]}-{node.lines[1]}" for node in workflow_map.nodes}
        for node in data.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            node_name = str(node.get("name") or "")
            full_type = str(node.get("type") or "")
            short_type = full_type.rsplit(".", 1)[-1]
            if args.node_type and args.node_type not in {full_type, short_type} and not full_type.endswith(args.node_type):
                continue
            if name_regex and not name_regex.search(node_name):
                continue
            match_paths: list[str] = []
            if param_regex:
                match_paths.extend(f"parameters.{item}" for item in _match_paths(node.get("parameters") or {}, param_regex))
            if args.credential:
                credentials = node.get("credentials") or {}
                if args.credential not in credentials:
                    continue
                match_paths.append(f"credentials.{args.credential}")
            if args.has_expression:
                expression_paths = _has_expression(node.get("parameters") or {})
                if not expression_paths:
                    continue
                match_paths.extend(f"parameters.{item}" for item in expression_paths)
            if param_regex and not match_paths:
                continue
            if not any([args.node_type, name_regex, param_regex, args.credential, args.has_expression]):
                continue
            hits.append(
                {
                    "file": path.relative_to(root),
                    "workflow": data.get("name"),
                    "node_name": node_name,
                    "node_type": short_type,
                    "full_type": full_type,
                    "lines": line_by_name.get(node_name),
                    "match_path": sorted(set(match_paths)) or ["node"],
                }
            )

    payload: dict[str, object] = {"root": root, "hits": hits[: args.max_results], "total_hits": len(hits)}
    if warnings:
        payload["warnings"] = warnings
    return payload


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    lines = [f"root: {payload['root']}", f"hits: {payload['total_hits']}"]
    for warning in payload.get("warnings", []):
        lines.append(
            f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
        )
    if summary_only:
        return "\n".join(lines)
    for hit in payload["hits"]:
        if "error" in hit:
            lines.append(f"  {hit['file']}: error={hit['error']}")
            continue
        lines.append(f"  {hit['file']} :: {hit['node_name']} [{hit['node_type']}] lines={hit['lines']} path={','.join(hit['match_path'])}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    emit_result(args, collect_payload(args), lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
