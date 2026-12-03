"""
# `api.py`

Chamada controlada à API pública do n8n usando credenciais do n8n-agent.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.project_config import ensure_inside_root, redact
from n8n_cloud._shared import add_cloud_args, build_client, fetch_all_workflows, handle_cloud_error
from n8n_local._shared import project_root


SAFE_PREFIXES = (
    "/workflows",
    "/executions",
    "/tags",
    "/variables",
    "/projects",
)
SENSITIVE_PREFIXES = (
    "/credentials",
    "/users",
    "/ldap",
    "/license",
    "/settings",
)
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Chama a API pública n8n via credential store do n8n-agent.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    parser.add_argument("method", choices=("GET", "POST", "PUT", "PATCH", "DELETE"))
    parser.add_argument("endpoint", help="Endpoint relativo da API, ex: /workflows/<id>.")
    parser.add_argument("--param", action="append", default=[], help="Query param key=value. Aceita repetição.")
    parser.add_argument("--body-json", help="JSON enviado no corpo.")
    parser.add_argument("--body-file", help="Arquivo JSON enviado no corpo.")
    parser.add_argument("--write", action="store_true", help="Confirma métodos mutáveis POST/PUT/PATCH/DELETE.")
    parser.add_argument("--allow-sensitive", action="store_true", help="Permite endpoints sensíveis como /credentials.")
    parser.add_argument("--paginate", action="store_true", help="Pagina GET /workflows usando nextCursor.")
    return parser


def _endpoint(value: str, *, allow_sensitive: bool = False) -> str:
    text = str(value).strip()
    if text.startswith("http://") or text.startswith("https://"):
        raise SystemExit("Use endpoint relativo, não URL absoluta.")
    if not text.startswith("/"):
        text = f"/{text}"
    if ".." in text.split("?")[0].split("/"):
        raise SystemExit("Endpoint inválido: '..' não é permitido.")
    if not allow_sensitive and any(text == prefix or text.startswith(f"{prefix}/") for prefix in SENSITIVE_PREFIXES):
        raise SystemExit("Endpoint sensível bloqueado. Use --allow-sensitive somente em tarefa explícita.")
    if not any(text == prefix or text.startswith(f"{prefix}/") for prefix in SAFE_PREFIXES + SENSITIVE_PREFIXES):
        raise SystemExit(
            "Endpoint fora da allowlist. Permitidos: "
            + ", ".join(SAFE_PREFIXES)
            + "."
        )
    return text


def _params(values: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in values:
        if "=" not in item:
            raise SystemExit(f"--param inválido, use key=value: {item}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit(f"--param inválido, chave vazia: {item}")
        result[key] = value
    return result


def _body(args: argparse.Namespace, *, root: Path) -> Any:
    if args.body_json and args.body_file:
        raise SystemExit("Use --body-json ou --body-file, não ambos.")
    if args.body_json:
        return json.loads(args.body_json)
    if args.body_file:
        path = Path(args.body_file)
        if not path.is_absolute():
            path = root / path
        path = ensure_inside_root(root, path, label="body-file")
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def _summarize_response(value: Any, *, max_results: int) -> Any:
    value = redact(value)
    if isinstance(value, dict):
        summarized = dict(value)
        data = summarized.get("data")
        if isinstance(data, list):
            summarized["data"] = data[:max_results]
            summarized["data_total"] = len(data)
        return summarized
    if isinstance(value, list):
        return {"data": value[:max_results], "data_total": len(value)}
    return value


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    method = args.method.upper()
    if method in WRITE_METHODS and not args.write:
        raise SystemExit(f"{method} requer --write.")
    endpoint = _endpoint(args.endpoint, allow_sensitive=bool(args.allow_sensitive))
    params = _params(args.param)
    root = project_root(args)
    body = _body(args, root=root)
    if method == "GET" and body is not None:
        raise SystemExit("GET não aceita body.")
    if args.paginate and not (method == "GET" and endpoint == "/workflows"):
        raise SystemExit("--paginate só é permitido em GET /workflows.")

    client = build_client(args)
    if args.paginate:
        response = fetch_all_workflows(client, params=params)
    else:
        kwargs: dict[str, Any] = {}
        if params:
            kwargs["params"] = params
        if body is not None:
            kwargs["json"] = body
        response = client.request(method, endpoint, **kwargs)
    return {
        "host": client.host,
        "method": method,
        "endpoint": endpoint,
        "params": params,
        "write": method in WRITE_METHODS,
        "response": _summarize_response(response, max_results=args.max_results),
    }


def render_text(payload: dict[str, Any], *, summary_only: bool) -> str:
    lines = [
        f"host: {payload['host']}",
        f"request: {payload['method']} {payload['endpoint']}",
        f"write: {payload['write']}",
    ]
    response = payload.get("response")
    if isinstance(response, dict):
        total = response.get("data_total")
        if total is not None:
            lines.append(f"data_total: {total}")
    if not summary_only:
        lines.append(json.dumps(response, ensure_ascii=False, indent=2))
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
