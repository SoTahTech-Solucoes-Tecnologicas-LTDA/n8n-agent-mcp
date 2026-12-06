"""
# `ingest.py`

Extrai nodes de workflows e salva exemplos sanitizados em TOON.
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
from common.fs import cli_path
from common.n8n_index import node_incoming, node_outgoing, parse_workflow
from common.text import compile_user_regex
from common.toon import dump as dump_toon
from n8n_examples._shared import (
    example_id,
    example_relative_path,
    example_root,
    load_manifest,
    sanitized_node,
    save_manifest,
    upsert_manifest_record,
)
from n8n_local._shared import iter_workflow_files, local_root, read_workflow_json, resolve_workflow_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cria biblioteca TOON de exemplos de nodes n8n.")
    add_common_output_args(parser, include_max_depth=True)
    parser.add_argument("workflow", nargs="*", help="Workflow(s) alvo. Use --all para varrer todos.")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--folder")
    parser.add_argument("--out", help="Diretório de exemplos. Default vem do n8n-agent.json.")
    parser.add_argument("--type", dest="node_type")
    parser.add_argument("--name-regex")
    parser.add_argument("--keep-credential-names", action="store_true")
    return parser


def _candidate_paths(args: argparse.Namespace) -> list[Path]:
    root = local_root(args)
    if args.all:
        return iter_workflow_files(root, args, folder=args.folder)
    if not args.workflow:
        raise SystemExit("Informe workflow(s) ou use --all.")
    return [resolve_workflow_file(root, value, args) for value in args.workflow]


def _edge_record(edge: Any, type_by_name: dict[str, str], *, incoming: bool) -> dict[str, Any]:
    other = edge.from_node if incoming else edge.to_node
    return {
        "node": other,
        "type": type_by_name.get(other),
        "kind": edge.kind,
        "from_index": edge.from_index,
        "to_index": edge.to_index,
    }


def _example_payload(path: Path, root: Path, workflow_name: str, node: dict[str, Any], workflow_map: Any, *, keep_credential_names: bool) -> dict[str, Any]:
    node_name = str(node.get("name") or "")
    type_by_name = {info.name: info.short_type for info in workflow_map.nodes}
    line_by_name = {info.name: f"{info.lines[0]}-{info.lines[1]}" for info in workflow_map.nodes}
    incoming = [_edge_record(edge, type_by_name, incoming=True) for edge in node_incoming(workflow_map, node_name)]
    outgoing = [_edge_record(edge, type_by_name, incoming=False) for edge in node_outgoing(workflow_map, node_name)]
    return {
        "source": {
            "workflow": workflow_name,
            "file": path.relative_to(root).as_posix(),
            "node": node_name,
            "lines": line_by_name.get(node_name),
        },
        "node": sanitized_node(node, keep_credential_names=keep_credential_names),
        "connections": {
            "in": incoming,
            "out": outgoing,
        },
    }


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = local_root(args)
    out_root = example_root(root, args.out)
    manifest = load_manifest(out_root)
    warnings: list[dict[str, object]] = []
    name_regex = compile_user_regex(args.name_regex, field="name_regex", warnings=warnings)
    records: list[dict[str, Any]] = []

    for path in _candidate_paths(args):
        try:
            data = read_workflow_json(path)
            workflow_map = parse_workflow(path)
        except ValueError as exc:
            warnings.append(
                {
                    "field": "workflow",
                    "file": path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix(),
                    "message": str(exc),
                    "skipped": True,
                }
            )
            continue
        workflow_name = str(data.get("name") or path.stem)
        for node in data.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            node_name = str(node.get("name") or "")
            full_type = str(node.get("type") or "")
            short_type = full_type.rsplit(".", 1)[-1]
            if args.node_type and args.node_type not in {short_type, full_type} and not full_type.endswith(args.node_type):
                continue
            if name_regex and not name_regex.search(node_name):
                continue

            example = _example_payload(
                path,
                root,
                workflow_name,
                node,
                workflow_map,
                keep_credential_names=args.keep_credential_names,
            )
            record_id = example_id(example)
            credentials = example["node"].get("credentials") if isinstance(example["node"], dict) else {}
            record = {
                "id": record_id,
                "node_type": short_type,
                "full_type": full_type,
                "source_workflow": workflow_name,
                "source_file": path.relative_to(root).as_posix(),
                "source_node": node_name,
                "credential_types": sorted(credentials.keys()) if isinstance(credentials, dict) else [],
            }
            record["file"] = example_relative_path(record).as_posix()
            destination = cli_path(out_root, record["file"], label="exemplo")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(dump_toon({**record, **example}) + "\n", encoding="utf-8")
            upsert_manifest_record(manifest, record)
            records.append(record)

    save_manifest(out_root, manifest)
    payload: dict[str, Any] = {
        "examples_dir": out_root,
        "created_or_updated": len(records),
        "examples": records[: args.max_results],
        "total_examples_in_manifest": len(manifest.get("examples") or []),
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def render_text(payload: dict[str, Any], *, summary_only: bool) -> str:
    lines = [
        f"examples_dir: {payload['examples_dir']}",
        f"created_or_updated: {payload['created_or_updated']}",
        f"total_examples_in_manifest: {payload['total_examples_in_manifest']}",
    ]
    for warning in payload.get("warnings", []):
        if warning.get("skipped"):
            lines.append(f"warning: skipped {warning.get('file')}: {warning.get('message')}")
        else:
            lines.append(f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}")
    if summary_only:
        return "\n".join(lines)
    for item in payload["examples"]:
        lines.append(f"  {item['id']} {item['node_type']} {item['source_workflow']}::{item['source_node']} -> {item['file']}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    payload = collect_payload(args)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
