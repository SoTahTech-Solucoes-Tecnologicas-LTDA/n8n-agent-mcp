"""Discover the selected public API connection without probing private routes."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.capabilities import discover_capabilities
from common.cli import add_common_output_args, emit_result
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error
from n8n_local._shared import project_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Descobre capacidades por conexão; não infere versão instalada nem licença.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    parser.add_argument("--refresh", action="store_true", help="Invalida cache da conexão e consulta novamente.")
    parser.add_argument("--cache-ttl", type=int, default=300, help="Validade do cache em segundos; 0 desabilita leitura e escrita.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.cache_ttl < 0:
        raise SystemExit("--cache-ttl deve ser não negativo.")
    client = build_client(args)
    return discover_capabilities(client, profile=args.profile, root=project_root(args), refresh=args.refresh, ttl=args.cache_ttl)


def render_text(payload: dict[str, Any]) -> str:
    return "\n".join([f"status: {payload['status']}", f"cached: {payload['cached']}",
                       f"resources: {', '.join(payload['resources']) or '-'}", payload["diagnostic"]])


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
