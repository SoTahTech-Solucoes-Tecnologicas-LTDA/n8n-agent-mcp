"""
# `validate.py`

## O que faz
Valida estruturalmente um workflow JSON local sem chamar API.

## Quando usar
Antes de push ou depois de edição local.

## Comando mínimo
```bash
n8n-agent local validate workflow.json
```

## Flags principais
- `--all`
- `--folder`

## Exemplo curto de saída
```text
ok: true
errors: 0
```
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from n8n_local._shared import (
    iter_workflow_files,
    project_root,
    read_workflow_json,
    resolve_workflow_file,
    validate_workflow_data,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Valida workflows JSON locais.")
    add_common_output_args(parser, include_max_depth=True)
    parser.add_argument("workflow", nargs="?")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--folder")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    if args.all:
        paths = iter_workflow_files(root, args, folder=args.folder)
    elif args.workflow:
        paths = [resolve_workflow_file(root, args.workflow, args)]
    else:
        raise SystemExit("Informe um workflow ou use --all.")

    reports = []
    ok = True
    for path in paths:
        try:
            report = validate_workflow_data(read_workflow_json(path))
        except ValueError as exc:
            if args.all:
                reports.append({"file": path.relative_to(root), "skipped": True, "reason": str(exc), "error": [], "warn": [], "info": [], "ok": True})
                continue
            report = {"ok": False, "error": [{"message": str(exc)}], "warn": [], "info": []}
        except Exception as exc:
            report = {"ok": False, "error": [{"message": str(exc)}], "warn": [], "info": []}
        ok = ok and bool(report.get("ok"))
        reports.append({"file": path.relative_to(root), **report})
    return {"ok": ok, "reports": reports}


def render_text(payload: dict[str, object]) -> str:
    lines = [f"ok: {payload['ok']}"]
    for report in payload["reports"]:
        if report.get("skipped"):
            lines.append(f"{report['file']}: skipped={report['reason']}")
            continue
        lines.append(f"{report['file']}: errors={len(report['error'])} warnings={len(report['warn'])}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    payload = collect_payload(args)
    emit_result(args, payload, render_text)
    if not payload["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
