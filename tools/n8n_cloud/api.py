"""
# `api.py`

Chamada controlada à API pública do n8n usando credenciais do n8n-agent.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.capabilities import discover_capabilities, request_schema
from common.pagination import collect_pages
from common.cli import add_common_output_args, emit_result
from common.fs import ProtectedPathError
from common.project_config import ensure_inside_root, redact
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error
from n8n_local._shared import project_root


SAFE_PREFIXES = (
    "/discover",
    "/data-tables",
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
    parser.add_argument("--paginate", action="store_true", help="Coleta páginas de uma lista GET pública; verifica nextCursor ou count.")
    parser.add_argument("--pagination-mode", choices=("auto", "cursor", "offset"), default="auto", help="auto usa skip/take em pastas e cursor nas demais listas.")
    parser.add_argument("--max-pages", type=int, default=1000, help="Limite de coleta, separado de --max-results (apresentação).")
    parser.add_argument("--validate-schema", action="store_true", help="Valida corpo pelo requestSchema do discovery; falha se indisponível.")
    parser.add_argument("--refresh-discovery", action="store_true", help="Atualiza cache usado na validação de schema.")
    return parser


def _endpoint(value: str, *, allow_sensitive: bool = False) -> str:
    text = str(value).strip()
    if text.startswith("http://") or text.startswith("https://"):
        raise SystemExit("Use endpoint relativo, não URL absoluta.")
    if not text.startswith("/"):
        text = f"/{text}"
    if not re.fullmatch(r"/[A-Za-z0-9_.~/-]+", text) or "//" in text or any(part in {".", ".."} for part in text.split("/")):
        raise SystemExit("Endpoint inválido. Use caminho público simples e --param para query; escapes, fragmentos e segmentos relativos não são permitidos.")
    text = text.rstrip("/")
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
            raise SystemExit("--param inválido, use key=value.")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit("--param inválido, chave vazia.")
        result[key] = value
    return result


def _body(args: argparse.Namespace, *, root: Path) -> Any:
    if args.body_json is not None and args.body_file is not None:
        raise SystemExit("Use --body-json ou --body-file, não ambos.")
    if args.body_json is not None:
        try:
            return json.loads(args.body_json)
        except (ValueError, TypeError):
            raise SystemExit("--body-json deve conter JSON válido.") from None
    if args.body_file is not None:
        from common.fs import confined_path, read_confined_text
        # Relativo ao root; nunca envia arquivo da área de segredos ou de fora do projeto (recusa tratada em main, sem traceback).
        path = confined_path(root, args.body_file, label="body-file")
        try:
            return json.loads(read_confined_text(root, path))
        except ProtectedPathError:
            raise
        except OSError:
            raise SystemExit(f"body-file ilegível: {args.body_file}. Informe um arquivo JSON existente dentro de {root}.") from None
        except (ValueError, UnicodeError):
            raise SystemExit("body-file deve conter JSON UTF-8 válido.") from None
    return None


def _summarize_response(value: Any, *, max_results: int, schema_response: bool = False) -> Any:
    # Public schemas describe fields named password/token; redacting those keys
    # destroys the schema. Only known read-only schema endpoints opt out.
    if not schema_response:
        value = redact(value)
    if isinstance(value, dict):
        summarized = dict(value)
        data = summarized.get("data")
        if isinstance(data, list):
            summarized["data"] = data[:max_results]
            summarized["data_total"] = len(data)
            summarized.setdefault("collected", len(data))
            summarized.setdefault("complete", False if summarized.get("nextCursor") else None)
            summarized.setdefault("pagination", {"mode": "single_page", "reason": "pagination_not_requested"})
            summarized["returned"] = len(summarized["data"])
            summarized["truncated"] = len(data) > max_results
        return summarized
    if isinstance(value, list):
        return {"data": value[:max_results], "data_total": len(value), "collected": len(value), "complete": None, "pagination": {"mode": "single_page", "reason": "pagination_not_requested"}, "returned": len(value[:max_results]), "truncated": len(value) > max_results}
    return value


def _validate_body(client: Any, args: argparse.Namespace, root: Path, method: str, endpoint: str, body: Any) -> None:
    from jsonschema import validators
    from jsonschema.exceptions import SchemaError, ValidationError
    from referencing import Registry
    from referencing.exceptions import NoSuchResource

    report = discover_capabilities(client, profile=getattr(args, "profile", None), root=root,
                                   refresh=bool(getattr(args, "refresh_discovery", False)))
    schema = request_schema(report, method, endpoint)
    if schema is None:
        raise SystemExit(f"Schema indisponível (discovery: {report['status']}); corpo não validado, operação não enviada.")

    def reject_external(uri: str) -> Any:
        raise NoSuchResource(ref=uri)

    try:
        validator_type = validators.validator_for(schema)
        validator_type.check_schema(schema)
        validator_type(schema, registry=Registry(retrieve=reject_external)).validate(body)
    except ValidationError as exc:
        # schema_path names the contract, never the submitted value or secret field values.
        location = "/".join(str(part) for part in exc.schema_path)
        raise SystemExit(f"Corpo incompatível com schema ({location}); operação não enviada.") from None
    except SchemaError:
        raise SystemExit("Schema anunciado inválido; operação não enviada.") from None
    except Exception:
        raise SystemExit("Schema não resolvido localmente; referências externas não são buscadas. Operação não enviada.") from None


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    method = args.method.upper()
    if method in WRITE_METHODS and not args.write:
        raise SystemExit(f"{method} requer --write.")
    endpoint = _endpoint(args.endpoint, allow_sensitive=bool(args.allow_sensitive))
    params = _params(args.param)
    root = project_root(args)
    body = _body(args, root=root)
    if method == "GET" and (args.body_json is not None or args.body_file is not None):
        raise SystemExit("GET não aceita body.")
    if args.paginate and method != "GET":
        raise SystemExit("--paginate só é permitido em GET de listas públicas.")
    if args.max_results < 0 or getattr(args, "max_pages", 1000) < 1:
        raise SystemExit("--max-results deve ser não negativo e --max-pages positivo.")
    if getattr(args, "validate_schema", False) and body is None:
        raise SystemExit("--validate-schema requer um corpo JSON.")

    client = build_client(args)
    if getattr(args, "validate_schema", False):
        _validate_body(client, args, root, method, endpoint, body)
    if args.paginate:
        response = collect_pages(client, endpoint, params=params, mode=getattr(args, "pagination_mode", "auto"), max_pages=getattr(args, "max_pages", 1000))
    else:
        kwargs: dict[str, Any] = {}
        if params:
            kwargs["params"] = params
        if body is not None:
            kwargs["json"] = body
        response = client.request(method, endpoint, **kwargs)
    if endpoint == "/credentials" or (endpoint.startswith("/credentials/") and not endpoint.startswith("/credentials/schema/")):
        response = {"redacted": True, "reason": "Credential values and arbitrary data are suppressed by the gateway. Use dedicated credential operations for safe references."}
    return {
        "host": client.host,
        "method": method,
        "endpoint": endpoint,
        "params": redact(params),
        "write": method in WRITE_METHODS,
        "response": _summarize_response(response, max_results=args.max_results, schema_response=method == "GET" and (endpoint == "/discover" or endpoint.startswith("/credentials/schema/"))),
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
    except ProtectedPathError as exc:  # caminho recusado (fora do projeto ou área de segredos): mensagem, sem traceback
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: render_text(data, summary_only=args.summary_only))


if __name__ == "__main__":
    main()
