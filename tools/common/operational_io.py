"""Explicit operational inputs and restricted, opt-in exports."""
from __future__ import annotations

import json
import os
import sys
from copy import copy
from pathlib import Path
from typing import Any, Callable

from common.cli import emit_result, json_ready, summary_ready
from common.toon import dump as dump_toon


def read_object_input(args: Any, *, prefix: str) -> dict[str, Any]:
    file = getattr(args, prefix + "_file", None)
    stdin = getattr(args, prefix + "_stdin", False)
    variable = getattr(args, prefix + "_env", None)
    if file:
        from common.fs import path_refusal
        if path_refusal(Path(getattr(args, "root", None) or Path.cwd()))(Path(file)) == "secret":
            raise ValueError("Operational input file is in the secrets area (personal store, *.local.json, .env or .n8n-agent/state); refused.")
    try:
        content = Path(file).read_text(encoding="utf-8") if file else sys.stdin.read() if stdin else os.environ[variable] if variable else "{}"
        data = json.loads(content, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (OSError, ValueError, KeyError):
        raise ValueError("Operational input must contain valid JSON; file/variable/content omitted from this diagnostic.") from None
    if not isinstance(data, dict):
        raise ValueError("Operational input must be a JSON object.")
    return data


def validate_operational_output(args: Any, root: Path) -> None:
    if getattr(args, "export_data", False) and not getattr(args, "include_data", False):
        raise ValueError("--export-data requires --include-data.")
    if getattr(args, "include_data", False) and getattr(args, "output", None):
        destination = Path(args.output).expanduser().resolve()
        if not getattr(args, "export_data", False) or destination.is_relative_to(root.resolve()):
            raise ValueError("Operational output requires --export-data and a destination outside the project.")
        if Path(args.output).expanduser().is_symlink():
            raise ValueError("Operational output cannot replace a symbolic link.")


def emit_operational_result(args: Any, payload: Any, render_text: Callable[[Any], str]) -> None:
    if getattr(args, "dry_run", False):
        # A local plan stays on stdout even when a destination was requested.
        plan_args = copy(args)
        plan_args.output = None
        emit_result(plan_args, payload, render_text)
        return
    if not getattr(args, "include_data", False) or not getattr(args, "output", None):
        emit_result(args, payload, render_text)
        return
    prepared = summary_ready(payload) if getattr(args, "summary_only", False) else json_ready(payload)
    content = json.dumps(prepared, ensure_ascii=False, indent=2) if args.format == "json" else dump_toon(prepared) if args.format == "toon" else render_text(payload)
    destination = Path(args.output).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(content)
