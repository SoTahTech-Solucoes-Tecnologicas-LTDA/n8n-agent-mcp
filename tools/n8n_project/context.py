"""
# `context.py`

Instala contexto opcional do n8n-agent no projeto alvo.
"""

from __future__ import annotations

import argparse
from importlib import resources
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, common_output_subparser, emit_result
from common.runtime import display_path, resolve_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Instala contexto opcional do n8n-agent.")
    add_common_output_args(parser, include_max_results=False)
    common = common_output_subparser(include_max_results=False)
    subparsers = parser.add_subparsers(dest="command", required=True)

    install = subparsers.add_parser("install", parents=[common], help="Copia docs opcionais para context/n8n-agent.")
    install.add_argument("--dir", default="context/n8n-agent")
    install.add_argument("--force", action="store_true")

    show = subparsers.add_parser("show", parents=[common], help="Lista templates de contexto disponíveis.")
    show.add_argument("--dir", default="context/n8n-agent")
    return parser


def _template_files() -> list[Any]:
    root = resources.files("n8n_agent").joinpath("templates/context")
    return sorted([item for item in root.iterdir() if item.name.endswith(".md")], key=lambda item: item.name)


def _target_dir(args: argparse.Namespace) -> Path:
    root = resolve_root(args.root)
    target = Path(args.dir)
    return target.resolve() if target.is_absolute() else (root / target).resolve()


def _install_payload(args: argparse.Namespace) -> dict[str, Any]:
    target = _target_dir(args)
    target.mkdir(parents=True, exist_ok=True)
    written = []
    skipped = []
    for template in _template_files():
        destination = target / template.name
        if destination.exists() and not args.force:
            skipped.append(destination)
            continue
        destination.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        written.append(destination)
    return {"target_dir": target, "written": written, "skipped": skipped}


def _show_payload(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "target_dir": _target_dir(args),
        "templates": [item.name for item in _template_files()],
    }


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "install":
        return _install_payload(args)
    if args.command == "show":
        return _show_payload(args)
    raise SystemExit(f"Comando desconhecido: {args.command}")


def render_text(payload: dict[str, Any]) -> str:
    lines = [f"target_dir: {display_path(payload['target_dir'])}"]
    if "templates" in payload:
        lines.append("templates:")
        lines.extend(f"  {name}" for name in payload["templates"])
        return "\n".join(lines)
    lines.append(f"written: {len(payload['written'])}")
    for path in payload["written"]:
        lines.append(f"  + {display_path(path)}")
    lines.append(f"skipped: {len(payload['skipped'])}")
    for path in payload["skipped"]:
        lines.append(f"  = {display_path(path)}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    payload = collect_payload(args)
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
