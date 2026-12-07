"""
# `mode.py`

Controla modo operacional do projeto: local-only ou cloud-ok.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, common_output_subparser, emit_result
from common.project_mode import clear_mode, is_local_only, mode_path, read_mode, write_mode
from common.runtime import display_path, resolve_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Controla modo local-only/cloud do projeto.")
    add_common_output_args(parser, include_max_results=False)
    common = common_output_subparser(include_max_results=False)
    subparsers = parser.add_subparsers(dest="command", required=True)
    local = subparsers.add_parser("local-only", parents=[common], help="Bloqueia cloud tools neste projeto.")
    local.add_argument("--reason")
    subparsers.add_parser("cloud-ok", parents=[common], help="Remove bloqueio local-only.")
    subparsers.add_parser("show", parents=[common], help="Mostra modo atual.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    if args.command == "local-only":
        path = write_mode(root, local_only=True, reason=args.reason)
        return {"root": root, "mode_file": path, "local_only": True}
    if args.command == "cloud-ok":
        clear_mode(root)
        return {"root": root, "mode_file": mode_path(root), "local_only": False}
    if args.command == "show":
        mode = read_mode(root)
        return {"root": root, "mode_file": mode_path(root), "local_only": is_local_only(root), "mode": mode}
    raise SystemExit(f"Comando desconhecido: {args.command}")


def render_text(payload: dict[str, Any]) -> str:
    lines = [
        f"root: {display_path(payload['root'])}",
        f"local_only: {payload['local_only']}",
        f"mode_file: {display_path(payload['mode_file'])}",
    ]
    mode = payload.get("mode")
    if isinstance(mode, dict) and mode.get("reason"):
        lines.append(f"reason: {mode['reason']}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    payload = collect_payload(args)
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
