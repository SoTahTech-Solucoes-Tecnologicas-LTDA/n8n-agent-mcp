"""
# `executions.py`

## O que faz
Lista execuções remotas ou mostra uma execução específica resumida.

## Quando usar
Para depurar o que aconteceu no servidor n8n após um webhook ou ativação.

## Comando mínimo
```bash
n8n-agent cloud executions --workflow-id id --limit 5
```

## Flags principais
- `--workflow-id`
- `--status`
- `--limit`
- `--detail`

## Exemplo curto de saída
```text
executions: 5
  123 success
```
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args
from common.execution_model import execution_metadata
from common.operational_io import emit_operational_result, validate_operational_output
from common.pagination import collect_pages
from common.project_config import require_project_root
from n8n_local._shared import project_root
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lista ou detalha execuções n8n.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    parser.add_argument("--workflow-id")
    parser.add_argument("--status", help="Status conforme contrato remoto, incluindo estados novos; sem enum local restritivo.")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--detail")
    parser.add_argument("--cursor")
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--include-data", action="store_true", help="Inclui dados operacionais no detalhe explicitamente.")
    parser.add_argument("--export-data", action="store_true", help="Permite output operacional somente fora do projeto.")
    return parser


def _summarize_run_data(data: dict[str, Any]) -> dict[str, Any]:
    execution_data = data.get("data")
    result_data = execution_data.get("resultData") if isinstance(execution_data, dict) else None
    run_data = result_data.get("runData", {}) if isinstance(result_data, dict) else {}
    summary: dict[str, Any] = {}
    if not isinstance(run_data, dict):
        return summary
    for node_name, runs in run_data.items():
        if not isinstance(runs, list):
            continue
        items = []
        for run in runs[-10:]:
            node_data = run.get("data") if isinstance(run, dict) else None
            main = node_data.get("main", []) if isinstance(node_data, dict) else []
            count = 0
            if isinstance(main, list):
                for branch in main:
                    if isinstance(branch, list):
                        count += len(branch)
            items.append({"executionTime": run.get("executionTime") if isinstance(run, dict) else None, "items": count})
        summary[node_name] = items
    return summary


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = require_project_root(project_root(args), operation="executions")
    if not 1 <= args.limit <= 250 or args.max_pages < 1 or args.max_results < 0:
        raise ValueError("limit must be 1..250, max-pages positive and max-results nonnegative.")
    if args.include_data and not args.detail:
        raise ValueError("include-data requires --detail.")
    validate_operational_output(args, root)
    client = build_client(args)
    if args.detail:
        from urllib.parse import quote
        response = client.get(f"/executions/{quote(args.detail, safe='')}", params={"includeData": "true" if args.include_data else "false"})
        metadata = execution_metadata(response)
        return {"detail": response if args.include_data else metadata,
                "run_data_summary": _summarize_run_data(response) if args.include_data else {},
                "operational_data_omitted": not args.include_data}
    params: dict[str, object] = {"limit": args.limit, "includeData": "false"}
    if args.workflow_id:
        params["workflowId"] = args.workflow_id
    if args.status:
        params["status"] = args.status
    if args.cursor:
        params["cursor"] = args.cursor
    response = collect_pages(client, "/executions", params=params, max_pages=args.max_pages)
    executions = [execution_metadata(item) for item in response.pop("data")]
    payload = {
        "filters": {"workflow_id": args.workflow_id, "status": args.status, "limit": args.limit},
        "executions": executions[:args.max_results],
        "total": len(executions),
        "presented": min(len(executions), args.max_results),
        "presentation_truncated": len(executions) > args.max_results,
        **response,
    }
    if not executions:
        payload["message"] = "nenhuma execução encontrada para estes filtros" if response["complete"] else "coleta incompleta; ausência de execuções não confirmada"
    return payload


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    if "detail" in payload:
        detail = payload["detail"]
        return f"execution: {detail.get('id') if isinstance(detail, dict) else '-'}\nstatus: {detail.get('status') if isinstance(detail, dict) else '-'}\noperational_data_omitted: {payload.get('operational_data_omitted', True)}\nnodes: {len(payload['run_data_summary'])}"
    filters = payload.get("filters") or {}
    lines = [
        f"executions: {payload['total']}",
        f"complete: {payload.get('complete', False)} presented={payload.get('presented', 0)} presentation_truncated={payload.get('presentation_truncated', False)}",
        f"pagination: {(payload.get('pagination') or {}).get('reason', 'unknown')} nextCursor={payload.get('nextCursor') or '-'}",
        f"filters: workflow_id={filters.get('workflow_id') or '-'} status={filters.get('status') or '-'} limit={filters.get('limit') or '-'}",
    ]
    if summary_only:
        return "\n".join(lines)
    if not payload["executions"]:
        lines.append("message: " + str(payload.get("message") or "nenhuma execução encontrada para estes filtros"))
        return "\n".join(lines)
    for item in payload["executions"]:
        lines.append(f"  {item.get('id')} workflow={item.get('workflowId')} status={item.get('status')} started={item.get('startedAt')}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_operational_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))
    if payload.get("complete") is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
