"""
# `read.py`

Lê um exemplo de node por ID ou caminho dentro da biblioteca.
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
from n8n_examples._shared import example_root, find_record, read_example
from n8n_local._shared import local_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lê exemplo de node n8n.")
    add_common_output_args(parser, include_format_overrides=False, include_max_results=False)
    parser.add_argument("ref", help="ID ou caminho do exemplo.")
    parser.add_argument("--out", help="Diretório de exemplos. Default vem do n8n-agent.json.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = local_root(args)
    out_root = example_root(root, args.out)
    record = find_record(out_root, args.ref)
    if not record:
        raise SystemExit(f"Exemplo não encontrado: {args.ref}")
    return {"examples_dir": out_root, "record": record, "content": read_example(out_root, record)}


def render_text(payload: dict[str, Any]) -> str:
    return str(payload["content"]).rstrip()


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except ValueError as exc:  # entrada do manifest fora da biblioteca ou na área de segredos
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
