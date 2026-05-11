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

from common.cli import add_common_output_args, emit_result
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error, response_items


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lista ou detalha execuções n8n.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    parser.add_argument("--workflow-id")
    parser.add_argument("--status", choices=("success", "error", "running"))
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--detail")
    return parser


def _summarize_run_data(data: dict[str, Any]) -> dict[str, Any]:
    run_data = data.get("data", {}).get("resultData", {}).get("runData", {})
    summary: dict[str, Any] = {}
    if not isinstance(run_data, dict):
        return summary
    for node_name, runs in run_data.items():
        if not isinstance(runs, list):
            continue
        items = []
        for run in runs[-10:]:
            main = run.get("data", {}).get("main", []) if isinstance(run, dict) else []
            count = 0
            if isinstance(main, list):
                for branch in main:
                    if isinstance(branch, list):
                        count += len(branch)
            items.append({"executionTime": run.get("executionTime"), "items": count})
        summary[node_name] = items
    return summary


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    client = build_client(args)
    if args.detail:
        response = client.get(f"/executions/{args.detail}", params={"includeData": "true"})
        return {"detail": response, "run_data_summary": _summarize_run_data(response if isinstance(response, dict) else {})}
    params: dict[str, object] = {"limit": args.limit}
    if args.workflow_id:
        params["workflowId"] = args.workflow_id
    if args.status:
        params["status"] = args.status
    response = client.get("/executions", params=params)
    executions = response_items(response)
    payload = {
        "filters": {
            "workflow_id": args.workflow_id,
            "status": args.status,
            "limit": args.limit,
        },
        "executions": [
            {
                "id": item.get("id"),
                "workflowId": item.get("workflowId"),
                "status": item.get("status") or ("error" if item.get("stoppedAt") and item.get("mode") == "error" else item.get("finished")),
                "startedAt": item.get("startedAt"),
                "stoppedAt": item.get("stoppedAt"),
                "mode": item.get("mode"),
            }
            for item in executions
        ],
        "total": len(executions),
    }
    if not executions:
        payload["message"] = "nenhuma execução encontrada para estes filtros"
    return payload


def render_text(payload: dict[str, object], *, summary_only: bool) -> str:
    if "detail" in payload:
        detail = payload["detail"]
        return f"execution: {detail.get('id') if isinstance(detail, dict) else '-'}\nnodes: {len(payload['run_data_summary'])}"
    filters = payload.get("filters") or {}
    lines = [
        f"executions: {payload['total']}",
        f"filters: workflow_id={filters.get('workflow_id') or '-'} status={filters.get('status') or '-'} limit={filters.get('limit') or '-'}",
    ]
    if summary_only:
        return "\n".join(lines)
    if not payload["executions"]:
        lines.append("message: nenhuma execução encontrada para estes filtros")
        return "\n".join(lines)
    for item in payload["executions"]:
        lines.append(f"  {item['id']} workflow={item['workflowId']} status={item['status']} started={item['startedAt']}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
