"""Public Data Tables API: explicit operational data, remote previews and portable schemas."""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.api import AuthError, NotFound
from common.capabilities import capability_state, discover_capabilities
from common.cli import add_common_output_args, emit_result
from common.pagination import TRANSPORT_ERRORS, collect_pages
from common.project_config import ensure_inside_root
from n8n_cloud._shared import add_cloud_args, build_client
from n8n_local._shared import project_root

TYPES = {"string", "number", "boolean", "date"}
SYSTEM_COLUMNS = {"id", "createdAt", "updatedAt"}
ACTIONS = ("list", "get", "create", "rename", "delete", "columns", "column-create", "column-update", "column-delete", "rows", "rows-insert", "rows-update", "rows-upsert", "rows-delete", "rows-clear", "dependencies", "schema-export")
READ_ACTIONS = {"list", "get", "columns", "rows", "dependencies", "schema-export"}
PREVIEW_ACTIONS = {"rows-update", "rows-upsert", "rows-delete"}
DESTRUCTIVE_ACTIONS = {"delete", "column-delete", "rows-delete", "rows-clear"}


class DataTableError(RuntimeError):
    def __init__(self, message: str, *, code: str = "invalid_request"):
        super().__init__(message)
        self.code = code


def _name(value: Any, *, column: bool = False, system: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DataTableError("Nome obrigatório e não vazio.")
    value = value.strip()
    if len(value) > (63 if column else 128) or (column and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value)):
        raise DataTableError("Nome inválido: tabela até 128 caracteres; coluna até 63, letras/números/underscore sem número inicial.")
    if column and not system and value in SYSTEM_COLUMNS:
        raise DataTableError("Colunas de sistema são somente leitura.")
    return value


def _columns(columns: Any) -> list[dict[str, str]]:
    if not isinstance(columns, list):
        raise DataTableError("Schema requer lista columns.")
    result = []
    seen = set()
    for column in columns:
        if not isinstance(column, dict) or set(column) != {"name", "type"}:
            raise DataTableError("Coluna de criação aceita apenas name/type, sem IDs ou metadados.")
        name = _name(column["name"], column=True)
        if not isinstance(column["type"], str) or column["type"] not in TYPES:
            raise DataTableError("Tipo de coluna deve ser string, number, boolean ou date.")
        if name in seen:
            raise DataTableError("Nomes de colunas repetidos.")
        seen.add(name)
        result.append({"name": name, "type": column["type"]})
    return result


def create_table_dto(schema: dict[str, Any], *, project_id: str | None = None) -> dict[str, Any]:
    """Accept a portable schema, never a GET response, CSV session fileId or row data."""
    if not isinstance(schema, dict) or set(schema) != {"name", "columns"}:
        raise DataTableError("Schema de criação aceita somente name e columns; dados/IDs operacionais não são importados.")
    body: dict[str, Any] = {"name": _name(schema["name"]), "columns": _columns(schema["columns"])}
    if project_id:
        body["projectId"] = project_id
    return body


def versionable_schema(table: dict[str, Any]) -> dict[str, Any]:
    """Only editable structure in source order; no project binding, IDs, dates or rows."""
    if not isinstance(table, dict) or not isinstance(table.get("columns"), list):
        raise DataTableError("Resposta de tabela sem columns; schema não exportado.", code="invalid_response")
    if any(not isinstance(column, dict) or not isinstance(column.get("index", 0), int) for column in table["columns"]):
        raise DataTableError("Resposta contém índice de coluna inválido.", code="invalid_response")
    columns = sorted(table["columns"], key=lambda column: column.get("index", 0))
    safe_columns = [{"name": column.get("name"), "type": column.get("type")} for column in columns if isinstance(column, dict)]
    if len(safe_columns) != len(columns):
        raise DataTableError("Resposta contém coluna inválida; schema não exportado.", code="invalid_response")
    return create_table_dto({"name": table.get("name"), "columns": safe_columns})


def table_dependencies(client: Any, table_id: str, *, params: dict[str, Any] | None = None, max_pages: int = 1000) -> dict[str, Any]:
    inaccessible: list[int | None] = []
    class DependencyPages:
        def get(self, endpoint, **kwargs):
            response = client.get(endpoint, **kwargs)
            count = response.get("inaccessibleCount") if isinstance(response, dict) else None
            inaccessible.append(count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None)
            return response
    result = collect_pages(DependencyPages(), f"/data-tables/{quote(table_id, safe='')}/dependencies", params=params, max_pages=max_pages)
    result["accessible_complete"] = result["complete"]
    known = bool(inaccessible) and all(count is not None for count in inaccessible)
    result["inaccessibleCount"] = max(inaccessible) if known else None
    if not known or result["inaccessibleCount"]:
        result["complete"] = False
        if result["accessible_complete"]:
            result["pagination"]["reason"] = "inaccessible_dependencies" if known else "missing_access_metadata"
    return result


def validate_filter(value: Any, *, mutation: bool = False, legacy: bool = False) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - {"type", "filters"} or (not isinstance(value.get("type", "and"), str) or value.get("type", "and") not in {"and", "or"}) or not isinstance(value.get("filters", []), list):
        raise DataTableError("Filtro requer type and/or e lista filters.")
    records = value.get("filters", [])
    if mutation and not records:
        raise DataTableError("Mutação de linhas requer filtro não vazio; limpar tudo usa rows-clear explicitamente.")
    conditions = {"eq", "neq", "like", "ilike", "gt", "gte", "lt", "lte"}
    if not legacy:
        conditions |= {"isEmpty", "isNotEmpty"}
    result = []
    for record in records:
        if not isinstance(record, dict) or set(record) - {"columnName", "condition", "value"} or "value" not in record:
            raise DataTableError("Cada filtro requer columnName, condition e value primitivo/null.")
        condition = record.get("condition", "eq")
        if not isinstance(condition, str) or condition not in conditions or not _primitive(record["value"]):
            raise DataTableError("Condição/valor de filtro incompatível com esta operação.")
        result.append({"columnName": _name(record.get("columnName"), column=True, system=True), "condition": condition, "value": record["value"]})
    return {"type": value.get("type", "and"), "filters": result}


def _primitive(value: Any) -> bool:
    return value is None or isinstance(value, (str, bool, int)) or (isinstance(value, float) and math.isfinite(value))


def _row_data(data: Any, *, schema: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(data, dict) or not data:
        raise DataTableError("Dados de linha requerem objeto não vazio.")
    columns = {column["name"]: column["type"] for column in _columns(schema["columns"])} if schema else None
    for name, value in data.items():
        if _name(name, column=True) != name:
            raise DataTableError("Nome de campo não pode conter espaços externos.")
        if not _primitive(value):
            raise DataTableError("Valores de linha devem ser string, number finito, boolean, data ISO ou null.")
        if columns is None:
            continue
        kind = columns.get(name)
        if kind is None:
            raise DataTableError("Campo não pertence ao schema de colunas fornecido.")
        if value is None:
            continue
        valid = ((kind == "string" and isinstance(value, str)) or
                 (kind == "number" and isinstance(value, (int, float)) and not isinstance(value, bool)) or
                 (kind == "boolean" and isinstance(value, bool)))
        if kind == "date" and isinstance(value, str):
            try:
                valid = datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
            except ValueError:
                valid = False
        if not valid:
            raise DataTableError("Valor incompatível com tipo de coluna no schema fornecido.")
    return data


def _json(value: str) -> Any:
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        raise DataTableError("JSON inválido; conteúdo omitido.") from None


def _json_file(value: str, root: Path) -> Any:
    path = Path(value)
    path = path if path.is_absolute() else root / path
    path = ensure_inside_root(root, path, label="entrada JSON")
    try:
        return _json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        raise DataTableError("Não foi possível ler JSON de entrada.") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Data Tables públicas; dados operacionais não fazem parte do sync/export de schema.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--table-id")
    parser.add_argument("--column-id")
    parser.add_argument("--name")
    parser.add_argument("--type", dest="column_type", choices=sorted(TYPES))
    parser.add_argument("--index", type=int)
    parser.add_argument("--project-id")
    parser.add_argument("--columns-json", help="Lista de name/type para create; somente estrutura.")
    parser.add_argument("--schema-file", help="Schema name/columns dentro do projeto; create ou validação local de dados.")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--data-file", help="JSON explícito de seed/dados dentro do projeto; não faz parte de sync automático.")
    inputs.add_argument("--data-stdin", action="store_true")
    inputs.add_argument("--data-env", help="Nome de variável com JSON explícito de dados.")
    parser.add_argument("--filter-json", help="Objeto de filtro estruturado (JSON); não é expressão SQL.")
    parser.add_argument("--search", help="Busca textual de rows.")
    parser.add_argument("--sort-by", help="Coluna:asc/desc para rows; name/createdAt/updatedAt/size:asc/desc para list.")
    parser.add_argument("--limit", type=int, default=100, help="Itens por página, de 1 a 250; separado de max-results.")
    parser.add_argument("--cursor", help="Inicia coleta neste cursor; resultado informa cobertura desde o cursor.")
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--return-type", choices=("count", "id", "all"), default="count")
    parser.add_argument("--include-data", action="store_true", help="Permite exibir valores operacionais solicitados explicitamente.")
    parser.add_argument("--export-data", action="store_true", help="Permite output operacional somente fora do projeto.")
    parser.add_argument("--write", action="store_true", help="Persiste a mutação selecionada; sem write update/upsert/delete-rows são previews remotos.")
    parser.add_argument("--confirm-destructive", action="store_true", help="Confirma remoção de tabela/coluna/linhas em modo write.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Valida/plano local: nenhuma rede ou escrita.")
    mode.add_argument("--preview", action="store_true", help="Preview remoto com dryRun:true, para update/upsert/delete-rows; pode exigir leitura.")
    return parser


def _plan(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    applicable = (
        (args.search is not None, {"rows"}, "search"),
        (args.sort_by is not None, {"list", "rows"}, "sort-by"),
        (args.project_id is not None, {"create"}, "project-id"),
        (args.column_id is not None, {"column-update", "column-delete"}, "column-id"),
        (args.index is not None, {"column-create", "column-update"}, "index"),
        (args.name is not None, {"create", "rename", "column-create", "column-update"}, "name"),
        (args.columns_json is not None, {"create"}, "columns-json"),
        (args.cursor is not None, {"list", "rows", "dependencies"}, "cursor"),
        (args.data_file is not None or args.data_stdin or args.data_env is not None, {"rows-insert", "rows-update", "rows-upsert"}, "dados"),
        (args.schema_file is not None, {"create", "rows-insert", "rows-update", "rows-upsert"}, "schema-file"),
        (args.return_type != "count", {"rows-insert"}, "return-type"),
    )
    for supplied, actions, option in applicable:
        if supplied and args.action not in actions:
            raise DataTableError(f"Opção {option} não se aplica a esta ação; nenhum parâmetro é ignorado silenciosamente.")
    if args.max_results < 0 or not 1 <= args.limit <= 250 or args.max_pages < 1 or (args.index is not None and args.index < 0):
        raise DataTableError("max-results/index não negativos; limit entre 1 e 250; max-pages positivo.")
    if args.action in {"list", "create"} and args.table_id:
        raise DataTableError("List/create não recebem table-id.")
    for identifier in (args.table_id, args.column_id):
        if identifier is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
            raise DataTableError("ID inválido; use identificador simples do recurso.")
    if args.action not in {"list", "create"} and not args.table_id:
        raise DataTableError("Esta operação requer --table-id.")
    if args.action in {"column-update", "column-delete"} and not args.column_id:
        raise DataTableError("Esta operação requer --column-id.")
    if args.column_type and args.action != "column-create":
        raise DataTableError("Type só é definido na criação de coluna; PATCH aceita apenas name/index.")
    if args.preview and args.action not in PREVIEW_ACTIONS:
        raise DataTableError("Preview remoto disponível somente para rows-update/rows-upsert/rows-delete.")
    remote_preview = args.action in PREVIEW_ACTIONS and (args.preview or not args.write)
    if args.action not in READ_ACTIONS and not remote_preview and not args.write and not args.dry_run:
        raise DataTableError("Mutação requer --write explícito ou --dry-run local.")
    if args.action in DESTRUCTIVE_ACTIONS and args.write and not remote_preview and not args.dry_run and not args.confirm_destructive:
        raise DataTableError("Remoção persistente requer --confirm-destructive além de --write.")
    if args.action == "rows-clear" and args.filter_json:
        raise DataTableError("Rows-clear não recebe filtro; exclusão filtrada usa rows-delete.")
    if args.output and args.action.startswith("rows"):
        path = Path(args.output).resolve()
        if not args.export_data or path == root.resolve() or root.resolve() in path.parents:
            raise DataTableError("Output de dados operacionais requer --export-data e caminho fora do projeto.")
    schema = create_table_dto(_json_file(args.schema_file, root)) if args.schema_file else None
    body: dict[str, Any] | None = None
    params: dict[str, Any] = {}
    base = "/data-tables" + (f"/{quote(args.table_id, safe='')}" if args.table_id else "")
    endpoint = base
    method = "GET"
    if args.action in {"list", "rows", "dependencies"}:
        params["limit"] = args.limit
        if args.cursor:
            params["cursor"] = args.cursor
    if args.filter_json:
        raw_filter = _json(args.filter_json)
        if args.action == "list":
            if not isinstance(raw_filter, dict) or set(raw_filter) - {"id", "name", "projectId"}:
                raise DataTableError("Filtro de tabelas aceita id, name e projectId.")
            for key, value in raw_filter.items():
                if not isinstance(value, str) and not (key != "projectId" and isinstance(value, list) and all(isinstance(item, str) for item in value)):
                    raise DataTableError("Filtro de tabelas requer string ou lista de strings; projectId é uma string.")
            params["filter"] = json.dumps(raw_filter, separators=(",", ":"))
        elif args.action not in {"rows", *PREVIEW_ACTIONS}:
            raise DataTableError("Filtro não suportado para esta ação.")
    if args.action == "list" and args.sort_by:
        if args.sort_by not in {f"{column}:{direction}" for column in ("name", "createdAt", "updatedAt", "size") for direction in ("asc", "desc")}:
            raise DataTableError("Ordenação de tabelas inválida.")
        params["sortBy"] = args.sort_by
    elif args.action == "rows":
        if args.sort_by:
            column, separator, direction = args.sort_by.partition(":")
            _name(column, column=True, system=True)
            if not separator or direction.lower() not in {"asc", "desc"}:
                raise DataTableError("Ordenação de rows requer columnName:asc/desc.")
            params["sortBy"] = f"{column}:{direction.lower()}"
        if args.search is not None:
            params["search"] = args.search
    if args.action == "create":
        if schema and (args.name or args.columns_json):
            raise DataTableError("Use schema-file ou name/columns-json, sem misturar.")
        body = create_table_dto(schema or {"name": args.name, "columns": _json(args.columns_json or "[]")}, project_id=args.project_id)
        method = "POST"
    elif args.action == "rename":
        method, body = "PATCH", {"name": _name(args.name)}
    elif args.action == "delete":
        method = "DELETE"
    elif args.action.startswith("column"):
        endpoint += "/columns"
        if args.action in {"column-update", "column-delete"}:
            endpoint += f"/{quote(args.column_id, safe='')}"
        if args.action == "column-create":
            method = "POST"
            body = _columns([{"name": args.name, "type": args.column_type}])[0]
            if args.index is not None:
                body["index"] = args.index
        elif args.action == "column-update":
            method, body = "PATCH", {}
            if args.name is not None:
                body["name"] = _name(args.name, column=True)
            if args.index is not None:
                body["index"] = args.index
            if not body:
                raise DataTableError("PATCH coluna requer name ou index; type não é editável.")
        elif args.action == "column-delete":
            method = "DELETE"
    elif args.action.startswith("rows"):
        endpoint += "/rows"
        if args.action == "rows-clear":
            method, endpoint = "DELETE", endpoint + "/clear"
        elif args.action in PREVIEW_ACTIONS or args.action == "rows":
            row_filter = validate_filter(_json(args.filter_json) if args.filter_json else {}, mutation=args.action in PREVIEW_ACTIONS, legacy=args.action in {"rows-update", "rows-upsert"})
            if args.action in {"rows", "rows-delete"}:
                if args.filter_json:
                    params["filter"] = json.dumps(row_filter, separators=(",", ":"))
                if args.action == "rows-delete":
                    method, endpoint = "DELETE", endpoint + "/delete"
                    params.update(dryRun=str(remote_preview).lower(), returnData=str(args.include_data).lower())
            else:
                method = "PATCH" if args.action == "rows-update" else "POST"
                endpoint += "/" + args.action.removeprefix("rows-")
                body = {"filter": row_filter, "dryRun": remote_preview, "returnData": args.include_data}
        if args.action in {"rows-insert", "rows-update", "rows-upsert"}:
            if args.data_stdin:
                data = _json(sys.stdin.read())
            elif args.data_file:
                data = _json_file(args.data_file, root)
            elif args.data_env:
                import os
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.data_env) or args.data_env not in os.environ:
                    raise DataTableError("Referência de ambiente ausente/inválida; nenhum valor exibido.")
                data = _json(os.environ[args.data_env])
            else:
                raise DataTableError("Informe dados explicitamente por data-file/data-stdin/data-env.")
            if args.action == "rows-insert":
                if not isinstance(data, list) or not data:
                    raise DataTableError("Insert requer array data não vazio.")
                body = {"data": [_row_data(row, schema=schema) for row in data], "returnType": args.return_type}
                method = "POST"
            else:
                body["data"] = _row_data(data, schema=schema)
    elif args.action == "dependencies":
        endpoint += "/dependencies"
    return {"method": method, "endpoint": endpoint, "params": params, "body": body, "remote_preview": remote_preview, "validation": "column_schema" if schema else "dto"}


def _public_metadata(value: Any, *, column: bool = False, dependency: bool = False) -> Any:
    if not isinstance(value, dict):
        return None
    allowed = {"id", "name", "type", "projectId"} if dependency else ({"id", "name", "type", "index", "createdAt", "updatedAt", "dataTableId"} if column else {"id", "name", "projectId", "createdAt", "updatedAt", "sizeBytes"})
    result = {key: item for key, item in value.items() if key in allowed and isinstance(item, (str, int, float, bool))}
    if not column and not dependency and isinstance(value.get("columns"), list):
        result["columns"] = [_public_metadata(item, column=True) for item in value["columns"] if isinstance(item, dict)]
    return result


def _presentation(response: Any, args: argparse.Namespace) -> dict[str, Any]:
    operational = args.action.startswith("rows")
    metadata = lambda value: _public_metadata(value, column=args.action.startswith("column"), dependency=args.action == "dependencies")
    if isinstance(response, list):
        items = response
        counts = {"count": len(items)}
        if args.action in PREVIEW_ACTIONS and (args.preview or not args.write):
            counts = {"preview_entries": len(items), "before_count": sum(isinstance(item, dict) and item.get("dryRunState") == "before" for item in items), "after_count": sum(isinstance(item, dict) and item.get("dryRunState") == "after" for item in items)}
        if args.action == "rows-insert" and args.return_type == "id":
            items = [{"id": item["id"]} for item in items if isinstance(item, dict) and isinstance(item.get("id"), int)]
        elif operational and not args.include_data:
            return {**counts, "data_omitted": True}
        elif not operational:
            items = [metadata(item) for item in items if isinstance(item, dict)]
        return {"data": items[:args.max_results], **counts, "shown": len(items[:args.max_results]), "truncated": len(items) > args.max_results}
    if isinstance(response, dict) and isinstance(response.get("data"), list):
        items = response["data"]
        collected_metadata = {key: value for key, value in response.items() if key in {"collected", "complete", "nextCursor", "pagination", "accessible_complete", "inaccessibleCount"}}
        if operational and not args.include_data:
            return {**collected_metadata, "count": len(items), "data_omitted": True}
        if not operational:
            items = [metadata(item) for item in items if isinstance(item, dict)]
        return {**collected_metadata, "data": items[:args.max_results], "shown": len(items[:args.max_results]), "truncated": len(items) > args.max_results}
    if operational:
        if isinstance(response, dict):
            return {key: value for key, value in response.items() if key in {"success", "insertedRows", "deletedCount"} and isinstance(value, (bool, int))}
        if isinstance(response, (bool, int)) or response is None:
            return {"result": response}
        return {"data_omitted": True, "unrecognized_shape": True}
    return {"result": metadata(response)}


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = project_root(args)
    plan = _plan(args, root)
    if args.dry_run:
        # Local validation never instantiates a client, discovers capabilities or writes files.
        return {"operation": args.action, "ok": True, "mode": "local_dry_run", "network": False, "write": False, "method": plan["method"], "endpoint": plan["endpoint"], "validation": plan["validation"], "data_omitted": True}
    client = build_client(args)
    client.verbose = False
    report = discover_capabilities(client, profile=args.profile, root=root)
    capability = capability_state(report, plan["method"], plan["endpoint"])
    if capability == "not_advertised":
        raise DataTableError("Operação não anunciada para esta conexão; confira suporte/scopes/projeto. Nenhuma escrita enviada.", code="not_advertised")
    mode = "remote_preview" if plan["remote_preview"] else ("read" if args.action in READ_ACTIONS else "write")
    base: dict[str, Any] = {"operation": args.action, "ok": True, "mode": mode, "network": True, "write": mode == "write", "capability": capability, "validation": plan["validation"]}
    base.update({key: value for key, value in (("table_id", args.table_id), ("column_id", args.column_id)) if value is not None})
    if args.action == "create":
        base["requested_table_name"] = plan["body"]["name"]
    try:
        if args.action in {"list", "rows", "dependencies"}:
            if args.action == "dependencies":
                response = table_dependencies(client, args.table_id, params=plan["params"], max_pages=args.max_pages)
            else:
                response = collect_pages(client, plan["endpoint"], params=plan["params"], max_pages=args.max_pages)
            base.update(ok=response["complete"], complete=response["complete"], collected=response["collected"], coverage="from_cursor" if args.cursor else "all")
        else:
            kwargs = {}
            if plan["params"]:
                kwargs["params"] = plan["params"]
            if plan["body"] is not None:
                kwargs["json"] = plan["body"]
            response = client.request(plan["method"], plan["endpoint"], **kwargs)
    except TRANSPORT_ERRORS as exc:
        status = getattr(exc, "status_code", None)
        code = "unauthenticated" if isinstance(exc, AuthError) or status == 401 else "forbidden" if isinstance(exc, PermissionError) or status == 403 else "not_found" if isinstance(exc, NotFound) or status == 404 else "remote_failure"
        return {**base, "ok": False, "state": "unknown" if mode == "write" else "failed", "error": {"code": code, "status_code": status, "message": "Operação falhou; confira capacidade, escopo, projeto e estado remoto. Corpos/dados operacionais omitidos; 403 não comprova restrição de licença."}}
    except KeyboardInterrupt:
        return {**base, "ok": False, "state": "unknown" if mode == "write" else "cancelled", "error": {"code": "cancelled", "message": "Operação interrompida; verifique estado antes de repetir escrita."}}
    if args.action == "schema-export":
        base["schema"] = versionable_schema(response)
    else:
        base["response"] = _presentation(response, args)
    return base


def render_text(payload: dict[str, Any]) -> str:
    lines = [f"operation: {payload['operation']}", f"mode: {payload['mode']}", f"ok: {str(payload['ok']).lower()}"]
    if "complete" in payload:
        lines.append(f"collected: {payload['collected']} complete={str(payload['complete']).lower()} coverage={payload['coverage']}")
    if "schema" in payload:
        lines.append(json.dumps(payload["schema"], ensure_ascii=False, indent=2))
    elif "response" in payload:
        lines.append(json.dumps(payload["response"], ensure_ascii=False, indent=2))
    if payload.get("error"):
        lines.append(f"error: {payload['error']['message']}")
    return "\n".join(lines)


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except DataTableError as exc:
        payload = {"operation": args.action, "ok": False, "mode": "not_sent", "error": {"code": exc.code, "message": str(exc)}}
    except KeyboardInterrupt:
        payload = {"operation": args.action, "ok": False, "mode": "not_sent", "error": {"code": "cancelled", "message": "Cancelado antes da operação."}}
    if args.action == "schema-export" and args.output and payload["ok"] and not args.dry_run:
        # Export is itself a create-compatible JSON document, not a response wrapper.
        args.format = "json"
        emit_result(args, payload["schema"], lambda schema: json.dumps(schema, ensure_ascii=False, indent=2))
        return
    # dry-run is local and cannot create --output files.
    if args.dry_run and args.output:
        args.output = None
    emit_result(args, payload, render_text)
    if not payload["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
