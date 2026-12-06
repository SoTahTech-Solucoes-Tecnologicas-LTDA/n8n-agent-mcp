"""Manage remote node credentials without reading or exporting their secret data.

`project credentials` stores the connection key; this module manages node credentials.
"""
from __future__ import annotations

import argparse
import copy
import getpass
import json
import os
import re
import stat
import sys
import warnings
from pathlib import Path
from typing import Any
from urllib.parse import quote

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.api import AuthError, NotFound
from common.capabilities import capability_state, discover_capabilities
from common.cli import add_common_output_args, emit_result
from common.pagination import TRANSPORT_ERRORS
from n8n_cloud._shared import add_cloud_args, build_client
from n8n_local._shared import project_root

MAX_SECRET_BYTES = 1024 * 1024


class CredentialOperationError(RuntimeError):
    """Safe diagnostic that never retains a server response body or submitted value."""
    def __init__(self, message: str, *, code: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def credential_reference(metadata: dict[str, Any]) -> dict[str, str]:
    """The only representation of a credential that belongs in a workflow node."""
    if not isinstance(metadata.get("id"), str) or not metadata["id"] or not isinstance(metadata.get("name"), str):
        raise CredentialOperationError("Resposta sem referência válida; confirme o estado remoto antes de repetir.", code="invalid_response")
    return {"id": metadata["id"], "name": metadata["name"]}


def _metadata(response: Any) -> dict[str, Any]:
    if isinstance(response, dict) and not response.get("id") and isinstance(response.get("data"), dict):
        response = response["data"]
    if not isinstance(response, dict):
        raise CredentialOperationError("Resposta remota inválida; estado da mutação desconhecido.", code="invalid_response")
    reference = credential_reference(response)
    safe = {key: response[key] for key in ("type", "createdAt", "updatedAt", "isManaged", "isGlobal", "isResolvable", "usageScope")
            if key in response and isinstance(response[key], (str, bool))}
    return {**reference, **safe}


def _safe_remote_error(exc: Exception, *, schema: bool = False) -> CredentialOperationError:
    status = getattr(exc, "status_code", None)
    if isinstance(exc, AuthError) or status == 401:
        return CredentialOperationError("Autenticação REST rejeitada; confira o profile de conexão.", code="unauthenticated", status_code=401)
    if isinstance(exc, PermissionError) or status == 403:
        return CredentialOperationError("Operação negada (403). Scopes, projeto e licença são independentes; falta de credential:read não prova bloqueio de escrita.", code="forbidden", status_code=403)
    if schema and (isinstance(exc, NotFound) or status == 404):
        return CredentialOperationError("Schema indisponível: tipo ausente ou pacote não carregado. Confira o catálogo e --community-package; nenhuma credencial foi criada.", code="credential_type_unavailable", status_code=404)
    return CredentialOperationError("Falha remota; nenhum corpo/valor secreto é exibido. Confirme o estado antes de repetir a mutação.", code="remote_failure", status_code=status)


def _safe_schema(value: Any) -> Any:
    if not isinstance(value, dict):
        return copy.deepcopy(value)
    allowed = {"type", "title", "description", "properties", "required", "additionalProperties", "items", "allOf", "anyOf", "oneOf", "if", "then", "else", "not", "enum", "const", "minLength", "maxLength", "minimum", "maximum", "pattern", "format", "$ref", "$defs", "definitions"}
    result = {}
    for key, item in value.items():
        if key not in allowed:
            continue
        if key in {"properties", "$defs", "definitions"} and isinstance(item, dict):
            result[key] = {name: _safe_schema(field) for name, field in item.items()}
        elif key in {"allOf", "anyOf", "oneOf"} and isinstance(item, list):
            result[key] = [_safe_schema(field) for field in item]
        elif key in {"items", "if", "then", "else", "not", "additionalProperties"}:
            result[key] = _safe_schema(item)
        else:
            result[key] = copy.deepcopy(item)
    return result


def credential_schema(client: Any, credential_type: str) -> dict[str, Any]:
    """Validate availability through the public schema route, never credential:read."""
    try:
        response = client.get(f"/credentials/schema/{quote(credential_type, safe='')}")
    except TRANSPORT_ERRORS as exc:
        raise _safe_remote_error(exc, schema=True) from None
    if isinstance(response, dict) and not isinstance(response.get("properties"), dict) and isinstance(response.get("data"), dict):
        response = response["data"]
    if not isinstance(response, dict) or response.get("type") != "object" or not isinstance(response.get("properties"), dict) or not isinstance(response.get("required", []), list):
        raise CredentialOperationError("Schema de credencial inválido; tipo não validado e mutação bloqueada.", code="invalid_schema")
    schema = _safe_schema(response)
    schema.setdefault("required", [])
    return schema


def _package_status(client: Any, package: str, report: dict[str, Any]) -> dict[str, Any]:
    if capability_state(report, "GET", "/community-packages") == "not_advertised":
        return {"package": package, "state": "unknown", "diagnostic": "Consulta de pacote não anunciada; apenas o schema confirma o carregamento deste tipo de credencial."}
    try:
        response = client.get("/community-packages")
    except TRANSPORT_ERRORS as exc:
        return {"package": package, "state": "unknown", "diagnostic": "Consulta de pacote indisponível; apenas o schema confirma o carregamento deste tipo de credencial."}
    packages = response.get("data") if isinstance(response, dict) else response
    if not isinstance(packages, list):
        return {"package": package, "state": "unknown", "diagnostic": "Formato de pacote não reconhecido; apenas o schema confirma o carregamento deste tipo de credencial."}
    match = next((item for item in packages if isinstance(item, dict) and item.get("packageName") == package), None)
    if match is None:
        raise CredentialOperationError("Pacote community não instalado; criação bloqueada sem reinstalação automática.", code="package_missing")
    if match.get("failedLoading") is True:
        raise CredentialOperationError("Pacote community falhou ao carregar; corrija a instalação fora desta operação.", code="package_failed_loading")
    # Successful schema lookup separately proves that this credential type loaded.
    return {"package": package, "installed": True, "failedLoading": match.get("failedLoading")}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Credenciais remotas de nodes; não altera a chave de conexão de project credentials.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    parser.add_argument("--allow-sensitive", action="store_true", help="Autoriza tarefa explícita de credenciais remotas.")
    parser.add_argument("--write", action="store_true", help="Autoriza a mutação selecionada.")
    parser.add_argument("--refresh-discovery", action="store_true")
    parser.add_argument("action", choices=("schema", "create", "rename", "update", "delete"))
    parser.add_argument("credential_id", nargs="?", help="ID para rename/update/delete; nome do tipo para schema.")
    parser.add_argument("--name")
    parser.add_argument("--type", dest="credential_type", help="Tipo para create/update; update valida sem GET da credencial.")
    parser.add_argument("--project-id", help="Projeto de destino para create.")
    parser.add_argument("--change-type", action="store_true", help="Update: troca explicitamente o tipo com dados completos do novo tipo.")
    parser.add_argument("--community-package", help="Confirma instalação/carregamento do pacote informado.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--data-stdin", action="store_true", help="Objeto JSON secreto lido de stdin.")
    source.add_argument("--data-file", help="JSON fora do projeto, arquivo regular do usuário com permissão 0600/0400.")
    source.add_argument("--data-env", help="Nome da variável contendo objeto JSON, nunca o valor.")
    source.add_argument("--interactive", action="store_true", help="Perguntas ocultas geradas pelo schema; exige terminal.")
    parser.add_argument("--secret-ref", action="append", default=[], metavar="FIELD=ENV_NAME", help="Referência de campo a variável de ambiente; sem valor inline.")
    return parser


def _parse_json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        raise CredentialOperationError("Entrada secreta deve ser JSON válido; valor omitido.", code="invalid_secret_input") from None
    if not isinstance(value, dict):
        raise CredentialOperationError("Entrada secreta deve ser um objeto JSON.", code="invalid_secret_input")
    return value


def _read_protected_file(value: str, root: Path) -> str:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    if path.is_symlink():
        raise CredentialOperationError("Arquivo secreto não pode ser symlink.", code="unsafe_secret_file")
    from common.fs import path_refusal
    if path_refusal(root)(path) == "secret":
        raise CredentialOperationError("Arquivo secreto não pode ser o store pessoal nem arquivo local de segredos; use um arquivo próprio 0600 fora do projeto, stdin ou env ref.", code="unsafe_secret_file")
    path = path.resolve()
    if path == root.resolve() or root.resolve() in path.parents:
        raise CredentialOperationError("Arquivo secreto deve ficar fora do projeto versionável; use stdin ou env ref.", code="unsafe_secret_file")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) not in {0o400, 0o600}:
                raise CredentialOperationError("Arquivo secreto exige proprietário atual e permissão 0600 ou 0400.", code="unsafe_secret_file")
            content = stream.read(MAX_SECRET_BYTES + 1)
    except (OSError, UnicodeError):
        raise CredentialOperationError("Não foi possível ler arquivo secreto protegido; caminho e conteúdo omitidos.", code="unsafe_secret_file") from None
    if len(content.encode("utf-8")) > MAX_SECRET_BYTES:
        raise CredentialOperationError("Entrada secreta excede 1 MiB.", code="invalid_secret_input")
    return content


def _env(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or name not in os.environ:
        raise CredentialOperationError("Referência de ambiente ausente ou inválida; conteúdo omitido.", code="invalid_secret_ref")
    value = os.environ[name]
    if len(value.encode("utf-8")) > MAX_SECRET_BYTES:
        raise CredentialOperationError("Entrada secreta excede 1 MiB.", code="invalid_secret_input")
    return value


def _interactive(schema: dict[str, Any], *, partial: bool) -> dict[str, Any]:
    if not sys.stdin.isatty():
        raise CredentialOperationError("Modo interativo exige terminal; MCP deve usar env refs ou arquivo protegido.", code="terminal_required")
    data = {}
    for name, spec in schema["properties"].items():
        if not isinstance(spec, dict):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                text = getpass.getpass(f"{name} [{spec.get('type', 'string')}] (Enter omite): ")
        except getpass.GetPassWarning:
            raise CredentialOperationError("Terminal não oferece entrada oculta; use stdin ou env ref.", code="terminal_required") from None
        except (EOFError, KeyboardInterrupt):
            raise CredentialOperationError("Entrada cancelada; nenhuma mutação enviada.", code="cancelled") from None
        if not text:
            continue
        if spec.get("type") in {"number", "integer", "boolean", "object", "array", "null"} and not text.startswith("="):
            try:
                data[name] = json.loads(text)
            except ValueError:
                raise CredentialOperationError("Campo interativo exige JSON válido; valor omitido.", code="invalid_secret_input") from None
        else:
            data[name] = text
    return data


def _secret_data(args: argparse.Namespace, root: Path, schema: dict[str, Any], *, partial: bool) -> dict[str, Any]:
    if args.interactive:
        data = _interactive(schema, partial=partial)
    elif args.data_stdin:
        text = sys.stdin.read(MAX_SECRET_BYTES + 1)
        if len(text.encode("utf-8")) > MAX_SECRET_BYTES:
            raise CredentialOperationError("Entrada secreta excede 1 MiB.", code="invalid_secret_input")
        data = _parse_json(text)
    elif args.data_file:
        data = _parse_json(_read_protected_file(args.data_file, root))
    elif args.data_env:
        data = _parse_json(_env(args.data_env))
    else:
        data = {}
    for reference in args.secret_ref:
        field, separator, env_name = reference.partition("=")
        if not separator or not field or field in data:
            raise CredentialOperationError("Secret ref inválida ou campo repetido; use FIELD=ENV_NAME.", code="invalid_secret_ref")
        raw = _env(env_name)
        spec = schema["properties"].get(field, {})
        if isinstance(spec, dict) and spec.get("type") in {"number", "integer", "boolean", "object", "array", "null"} and not raw.startswith("="):
            try:
                data[field] = json.loads(raw)
            except ValueError:
                raise CredentialOperationError("Secret ref incompatível com tipo do campo; valor omitido.", code="invalid_secret_input") from None
        else:
            data[field] = raw
    return data


def _validate_data(data: dict[str, Any], schema: dict[str, Any], *, partial: bool) -> dict[str, Any]:
    from jsonschema import Draft7Validator
    from referencing import Registry
    from referencing.exceptions import NoSuchResource

    prepared = copy.deepcopy(data)
    validation = copy.deepcopy(schema)
    if partial:
        # Matches the public controller: existing required fields remain server-side.
        validation["required"] = []
        validation.pop("allOf", None)
    for name, spec in validation["properties"].items():
        if not isinstance(spec, dict):
            continue
        if name in prepared and isinstance(prepared[name], str) and prepared[name].startswith("="):
            validation["properties"][name] = {"type": "string"}
        elif spec.get("type") == "json":
            # n8n's UI json credential field holds JSON text, not a standard JSON-Schema type.
            spec["type"] = "string"
            if name in prepared:
                try:
                    if isinstance(prepared[name], str):
                        json.loads(prepared[name])
                    else:
                        prepared[name] = json.dumps(prepared[name], ensure_ascii=False, allow_nan=False)
                except (ValueError, TypeError):
                    raise CredentialOperationError("Campo type=json deve conter JSON válido; valor omitido.", code="invalid_secret_input") from None
    def reject_external(uri: str):
        raise NoSuchResource(ref=uri)
    try:
        Draft7Validator.check_schema(validation)
        Draft7Validator(validation, registry=Registry(retrieve=reject_external)).validate(prepared)
    except Exception:
        raise CredentialOperationError("Dados incompatíveis ou schema não resolvido localmente; valores e detalhes de validação omitidos.", code="schema_validation_failed") from None
    return prepared


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    args = copy.copy(args)
    if not args.allow_sensitive:
        raise CredentialOperationError("Operação requer --allow-sensitive para credenciais remotas de nodes.", code="sensitive_guard")
    if args.action != "schema" and not args.write:
        raise CredentialOperationError("Mutação de credencial requer --write explícito.", code="write_guard")
    if args.action == "schema":
        if not args.credential_id or args.credential_type:
            raise CredentialOperationError("Schema requer nome do tipo como argumento posicional.", code="invalid_metadata")
        args.credential_type = args.credential_id
    if args.action in {"create", "rename"} and not args.name:
        raise CredentialOperationError("Create/rename requer --name.", code="invalid_metadata")
    if args.action in {"create", "update"} and not args.credential_type:
        raise CredentialOperationError("Create/update requer --type explícito para validar sem leitura da credencial.", code="invalid_metadata")
    if args.action in {"rename", "update", "delete"} and not args.credential_id:
        raise CredentialOperationError("Informe ID da credencial remota.", code="invalid_metadata")
    if args.action == "create" and args.credential_id:
        raise CredentialOperationError("Create não recebe ID posicional.", code="invalid_metadata")
    if args.action in {"rename", "delete"} and args.credential_type:
        raise CredentialOperationError("--type só pode ser usado em create/update; schema usa argumento posicional.", code="invalid_metadata")
    if args.action not in {"create", "rename"} and args.name:
        raise CredentialOperationError("--name só pode ser usado em create/rename.", code="invalid_metadata")
    if args.action not in {"schema", "create", "update"} and args.community_package:
        raise CredentialOperationError("--community-package só se aplica a schema/create/update.", code="invalid_metadata")
    has_input = any((args.data_stdin, args.data_file, args.data_env, args.interactive, args.secret_ref))
    if args.action not in {"create", "update"} and has_input:
        raise CredentialOperationError("Dados secretos só podem ser enviados em create/update.", code="invalid_metadata")
    if args.action != "update" and args.change_type:
        raise CredentialOperationError("--change-type só pode ser usado com update e dados completos.", code="invalid_metadata")
    if args.action != "create" and args.project_id:
        raise CredentialOperationError("--project-id só pode ser usado com create.", code="invalid_metadata")
    for key in ("name", "credential_type", "credential_id"):
        value = getattr(args, key, None)
        if value is not None and (not value.strip() or any(char in value for char in "\r\n\x00")):
            raise CredentialOperationError("Nome, tipo e ID devem ser válidos e não vazios.", code="invalid_metadata")
    if args.action in {"create", "update"} and not any((args.data_stdin, args.data_file, args.data_env, args.interactive, args.secret_ref)):
        raise CredentialOperationError("Informe fonte segura de dados: stdin, arquivo protegido, env ref ou modo interativo.", code="secret_input_required")
    client = build_client(args)
    # Never let a credential request activate verbose transport logging.
    client.verbose = False
    root = project_root(args)
    report = discover_capabilities(client, profile=args.profile, root=root, refresh=args.refresh_discovery)
    endpoint = "/credentials" if args.action == "create" else f"/credentials/{quote(getattr(args, 'credential_id', ''), safe='')}"
    method = {"schema": "GET", "create": "POST", "rename": "PATCH", "update": "PATCH", "delete": "DELETE"}[args.action]
    if args.action == "schema":
        endpoint = f"/credentials/schema/{quote(args.credential_type, safe='')}"
    state = capability_state(report, method, endpoint)
    if state == "not_advertised":
        raise CredentialOperationError("Operação não anunciada para esta conexão; pode faltar scope ou suporte. Nenhuma escrita enviada.", code="not_advertised")
    package = getattr(args, "community_package", None)
    package_status = _package_status(client, package, report) if package else None
    schema = credential_schema(client, args.credential_type) if args.action in {"schema", "create", "update"} else None
    if args.action == "schema":
        return {"operation": "schema", "ok": True, "credential_type": args.credential_type, "schema": schema, "package": package_status, "capability": state}
    body: dict[str, Any] = {}
    if args.action == "rename":
        body["name"] = args.name
    elif args.action in {"create", "update"}:
        partial = args.action == "update" and not args.change_type
        data = _secret_data(args, root, schema, partial=partial)
        if not data:
            raise CredentialOperationError("Dados vazios não iniciam mutação; informe os campos pretendidos.", code="empty_secret_input")
        body["data"] = _validate_data(data, schema, partial=partial)
        if args.action == "create":
            body.update(name=args.name, type=args.credential_type)
            if args.project_id:
                body["projectId"] = args.project_id
        elif args.change_type:
            body.update(type=args.credential_type, isPartialData=False)
        else:
            body["isPartialData"] = True
    try:
        response = client.request(method, endpoint, **({"json": body} if body else {}))
    except KeyboardInterrupt:
        return {"operation": args.action, "ok": False, "state": "unknown", "credential_id": getattr(args, "credential_id", None), "error": {"code": "cancelled", "message": "Escrita interrompida; confirme estado remoto antes de repetir."}}
    except TRANSPORT_ERRORS as exc:
        safe_error = _safe_remote_error(exc)
        return {"operation": args.action, "ok": False, "state": "unknown", "credential_id": getattr(args, "credential_id", None), "error": {"code": safe_error.code, "message": str(safe_error), "status_code": safe_error.status_code}}
    finally:
        # Do not retain the submitted data in response models or diagnostics.
        body.clear()
    if args.action == "delete" and response is None:
        return {"operation": "delete", "ok": True, "state": "confirmed", "credential_id": args.credential_id, "capability": state}
    try:
        metadata = _metadata(response)
    except CredentialOperationError as exc:
        return {"operation": args.action, "ok": False, "state": "unknown", "error": {"code": exc.code, "message": str(exc)}}
    return {"operation": args.action, "ok": True, "state": "confirmed", "credential": metadata, "reference": credential_reference(metadata), "capability": state, "package": package_status}


def render_text(payload: dict[str, Any]) -> str:
    if payload["operation"] == "schema":
        fields = payload["schema"]["properties"]
        return f"credential_type: {payload['credential_type']}\n" + "\n".join(f"  {name}: {spec.get('type', 'schema')}" for name, spec in fields.items() if isinstance(spec, dict))
    lines = [f"operation: {payload['operation']}", f"state: {payload['state']}"]
    if payload.get("reference"):
        lines.append(f"reference: {payload['reference']['id']} {payload['reference']['name']}")
    if payload.get("error"):
        lines.append(f"error: {payload['error']['message']}")
    return "\n".join(lines)


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except CredentialOperationError as exc:
        payload = {"operation": args.action, "ok": False, "state": "not_sent", "error": {"code": exc.code, "message": str(exc), "status_code": exc.status_code}}
    except KeyboardInterrupt:
        payload = {"operation": args.action, "ok": False, "state": "not_sent", "error": {"code": "cancelled", "message": "Operação cancelada antes da escrita."}}
    emit_result(args, payload, render_text)
    if not payload["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
