"""
# `search.py`

Busca exemplos de nodes n8n na biblioteca local.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from n8n_examples._shared import display_record, example_root, load_manifest, read_example
from n8n_local._shared import project_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Busca exemplos de nodes n8n.")
    add_common_output_args(parser)
    parser.add_argument("--out", help="Diretório de exemplos. Default vem do n8n-agent.json.")
    parser.add_argument("--type", dest="node_type")
    parser.add_argument("--full-type")
    parser.add_argument("--credential")
    parser.add_argument("--query")
    parser.add_argument("--with-content", action="store_true")
    return parser


def _matches(record: dict[str, Any], *, node_type: str | None, full_type: str | None, credential: str | None, query: str | None, content: str) -> bool:
    if node_type and node_type.lower() not in {str(record.get("node_type") or "").lower(), str(record.get("full_type") or "").lower()}:
        if node_type.lower() not in str(record.get("full_type") or "").lower():
            return False
    if full_type and full_type.lower() not in str(record.get("full_type") or "").lower():
        return False
    if credential and credential not in (record.get("credential_types") or []):
        return False
    if query:
        haystack = " ".join(
            [
                str(record.get("node_type") or ""),
                str(record.get("full_type") or ""),
                str(record.get("source_workflow") or ""),
                str(record.get("source_node") or ""),
                content,
            ]
        ).lower()
        if query.lower() not in haystack:
            return False
    return True


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = project_root(args)
    out_root = example_root(root, args.out)
    manifest = load_manifest(out_root)
    hits: list[dict[str, Any]] = []
    for record in manifest.get("examples") or []:
        content = ""
        if args.query or args.with_content:
            try:
                content = read_example(out_root, record)
            except Exception:
                content = ""
        if not _matches(
            record,
            node_type=args.node_type,
            full_type=args.full_type,
            credential=args.credential,
            query=args.query,
            content=content,
        ):
            continue
        item = dict(record)
        if args.with_content:
            item["content"] = content
        hits.append(item)
    return {
        "examples_dir": out_root,
        "hits": hits[: args.max_results],
        "total_hits": len(hits),
        "total_examples": len(manifest.get("examples") or []),
    }


def render_text(payload: dict[str, Any], *, summary_only: bool) -> str:
    lines = [
        f"examples_dir: {payload['examples_dir']}",
        f"hits: {payload['total_hits']}",
        f"total_examples: {payload['total_examples']}",
    ]
    if summary_only:
        return "\n".join(lines)
    for record in payload["hits"]:
        lines.append(f"  {display_record(record)}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    payload = collect_payload(args)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
