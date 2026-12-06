"""Small read-only Streamable HTTP MCP bridge. No editor/private API fallback.

No retries or redirects carry bearer credentials. Tokens stay in env or the
personal credential store; the REST API key is never a fallback token.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import shlex
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests

from common.project_config import active_profile, connection_url, credentials_cli, host_identity, load_project_config, load_secret_store, require_project_root, same_host
from common.project_mode import assert_cloud_allowed
from common.secret_refs import SecretCommandError, run_secret_command, secret_command

READ_TOOLS = frozenset({"search_nodes", "get_node_types", "explore_node_resources", "validate_node_config", "list_credentials", "search_projects", "get_instance_context", "get_workflow_details", "search_workflows", "get_node_usage", "get_workflow_sdk_reference"})


class NativeMCPError(RuntimeError):
    def __init__(self, status: str, diagnostic: str):
        self.status = status
        super().__init__(diagnostic)


def safe_url(value: str | None) -> str | None:
    if not value:
        return None
    if any(char == "\\" or char.isspace() or not char.isprintable() for char in str(value).strip()):
        return "<invalid-url>"  # parsers divergem nessa forma: mostrar um host seria enganoso
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port else ""
        return urlunsplit((parsed.scheme, host + port, parsed.path, "", ""))
    except ValueError:
        return "<invalid-url>"


@dataclass(repr=False)
class NativeConnection:
    url: str | None
    token: str | None = field(repr=False)
    profile: str
    namespace: str
    token_command: list[str] | None = field(default=None, repr=False)  # referência por comando, executada só ao conectar
    blocked: str | None = None  # token salvo cuja URL efetiva não é a do mesmo registro: nunca é enviado


def _secret(value: Any) -> str | None:
    if isinstance(value, dict):
        env = value.get("env") or value.get("envVar")
        return os.environ.get(str(env)) if env else value.get("value")
    if isinstance(value, str):
        return os.environ.get(value, value)
    return None


def native_connection(root: Path, profile: str | None = None) -> NativeConnection:
    """Resolve only personal secrets/env, never keys/tokens in versioned config.

    Token por comando ({"command": [...]}) não é executado aqui: o namespace usa o comando, não o valor. Como a chave
    REST, o token salvo (profile ou instância) só vai à nativeMcpUrl do mesmo registro: N8N_MCP_URL ou URL de outro
    registro diferente deixam a conexão em `blocked`. N8N_MCP_TOKEN, como a chave REST do ambiente, só vai à N8N_MCP_URL
    ou a uma nativeMcpUrl salva junto do mesmo token.
    """
    root = require_project_root(Path(root), operation="native MCP")
    try:
        config = load_project_config(root)
        selected = active_profile(config, profile)
        store = load_secret_store()
        stored = (store.get("projects", {}).get(str(config.get("id")), {}).get("profiles", {}).get(selected, {}))
        profile_config = config.get("profiles", {}).get(selected, {})
        ref = profile_config.get("credentialRef") or profile_config.get("credential_ref") or stored.get("credentialRef") or stored.get("credential_ref")
        instance = store.get("instances", {}).get(str(ref), {}) if ref else {}
        records = {"profile": dict(stored.get("secrets", {})), "instance": dict(instance.get("secrets", {}))}
    except (ValueError, OSError, TypeError, AttributeError):
        raise NativeMCPError("invalid_configuration", "Configuração pessoal de profiles/segredos inválida; conteúdo omitido por segurança.") from None
    secrets = {**records["instance"], **records["profile"]}
    url = os.environ.get("N8N_MCP_URL") or _secret(secrets.get("nativeMcpUrl"))
    token_ref = secrets.get("nativeMcpToken")
    command = None if os.environ.get("N8N_MCP_TOKEN") else secret_command(token_ref.get("command") if isinstance(token_ref, dict) else None)
    token = os.environ.get("N8N_MCP_TOKEN") or (None if command else _secret(token_ref))
    blocked = None
    env_token = os.environ.get("N8N_MCP_TOKEN")
    if env_token and url and not os.environ.get("N8N_MCP_URL") and not any(
            _secret(record.get("nativeMcpToken")) == env_token and same_host(_secret(record.get("nativeMcpUrl")), url) for record in records.values()):
        # Como a chave REST do ambiente: um N8N_MCP_TOKEN exportado para outra instância não vai para a URL salva deste repositório.
        blocked = ("O token do ambiente (N8N_MCP_TOKEN) só é enviado à URL do ambiente (N8N_MCP_URL) ou a uma nativeMcpUrl salva junto do mesmo token, mas a URL "
                   "efetiva vem do store pessoal: o token não é enviado. Defina N8N_MCP_URL com a URL deste token, ou remova N8N_MCP_TOKEN do ambiente para usar o "
                   "token salvo. Nenhuma requisição foi feita.")
    if (token or command) and not env_token:
        owner = "profile" if "nativeMcpToken" in records["profile"] else "instance"
        bound = _secret(records[owner].get("nativeMcpUrl"))
        if not same_host(bound, url):
            label, target = (f"da instância {ref!r}", f"--instance {shlex.quote(str(ref))} --no-link") if owner == "instance" else (f"do profile {selected!r}", f"--profile {shlex.quote(selected)}")
            origin = "N8N_MCP_URL do ambiente" if os.environ.get("N8N_MCP_URL") else "nativeMcpUrl de outro registro do store pessoal"
            blocked = (f"O token do MCP nativo {label} no store pessoal só é enviado à nativeMcpUrl do mesmo registro, mas "
                       + (f"a URL efetiva vem de {origin} e é outra" if bound else "esse registro não tem nativeMcpUrl")
                       + f": o token não é enviado. Remova a URL divergente ou salve URL e token juntos com `{credentials_cli(root)} set {target} "
                       "--secret nativeMcpUrl=URL --native-token-command \"...\"`. Nenhuma requisição foi feita.")
    namespace = hashlib.sha256(json.dumps([str(root.resolve()), selected, url, token if not command else {"command": command}]).encode()).hexdigest()
    return NativeConnection(url, token, selected, namespace, command, blocked)


class NativeMCPClient:
    def __init__(self, url: str, token: str | None, *, timeout: float = 30, session: Any = None, total_timeout: float | None = None):
        if host_identity(url) is None:  # mesma validação estrita do host REST (sem credenciais, query, fragmento, barra invertida ou espaços)
            raise NativeMCPError("invalid_configuration", "URL MCP deve ser HTTP(S), sem credenciais, query ou fragmento; copie Server URL em Connect.")
        if timeout <= 0:
            raise ValueError("timeout deve ser positivo")
        # Destino montado das partes validadas, como no REST: o que same_host comparou é o que recebe o bearer (IDN, maiúsculas).
        self.url, self._token, self.timeout = connection_url(url), token, timeout
        self.deadline = time.monotonic() + total_timeout if total_timeout is not None else None
        self._session = session or requests.Session()
        self._session_id: str | None = None
        self._protocol: str | None = None
        self._counter = 0
        self._tools: list[dict[str, Any]] | None = None
        self.identity = compare_identity(None, None)
        self.namespace: str | None = None

    @classmethod
    def from_profile(cls, root: Path, *, profile: str | None = None, allow_cloud: bool = False, timeout: float = 30):
        require_project_root(root, operation="native MCP")
        assert_cloud_allowed(root, allow_cloud=allow_cloud, operation="native MCP")
        connection = native_connection(root, profile)
        if connection.blocked:  # antes de executar o comando de segredo e de qualquer rede
            raise NativeMCPError("host_binding", connection.blocked)
        if not connection.url:
            raise NativeMCPError("not_configured", "MCP nativo opcional sem URL; use N8N_MCP_URL ou segredo nativeMcpUrl do profile.")
        token = connection.token
        if not token and connection.token_command:
            try:  # só agora, para conectar: o valor fica em memória
                token = run_secret_command(connection.token_command, label="token do MCP nativo")
            except SecretCommandError as exc:
                raise NativeMCPError("authentication_required", str(exc)) from None
        if not token:
            raise NativeMCPError("authentication_required", "MCP usa token próprio N8N_MCP_TOKEN/nativeMcpToken; para OAuth conclua autenticação no cliente oficial.")
        client = cls(connection.url, token, timeout=timeout)
        client.namespace = connection.namespace
        return client

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._session.close()
        self._session_id = None
        self._protocol = None
        self._tools = None

    def _headers(self):
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol:
            headers["MCP-Protocol-Version"] = self._protocol
        return headers

    def _post(self, method: str, params: dict[str, Any] | None = None, *, notification: bool = False) -> Any:
        self._counter += 1
        request_id = self._counter
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notification:
            body["id"] = request_id
        response = None
        deadline = min(time.monotonic() + self.timeout, self.deadline or float("inf"))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise NativeMCPError("timeout", "Prazo total MCP esgotado; nenhuma chamada adicional enviada.")
        try:
            response = self._session.post(self.url, json=body, headers=self._headers(), timeout=remaining, allow_redirects=False, stream=True)
            code = response.status_code
            if code == 401:
                raise NativeMCPError("unauthenticated", "MCP nativo 401: autenticação própria recusada; confira Connect/token ou OAuth no cliente oficial.")
            if code == 403:
                raise NativeMCPError("forbidden", "MCP nativo 403: confira scopes/permissões/licença; a resposta não identifica sozinha a causa.")
            if code == 404:
                raise NativeMCPError("unavailable", "MCP nativo 404: rota/proxy, recurso desabilitado ou versão sem suporte; REST continua independente.")
            if 300 <= code < 400:
                raise NativeMCPError("redirect_refused", "Redirecionamento MCP recusado para não encaminhar o bearer; use URL final de Connect.")
            if code >= 400:
                raise NativeMCPError("http_error", f"MCP nativo HTTP {code}; resposta omitida por segurança.")
            if notification:
                if code not in (200, 202, 204):
                    raise NativeMCPError("invalid_response", "Notificação MCP não foi aceita.")
                return None
            session_id = response.headers.get("Mcp-Session-Id")
            if session_id:
                self._session_id = session_id
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if content_type == "application/json":
                # Stream bounded content, including JSON, rather than reading unbounded bodies.
                content = bytearray()
                for chunk in response.iter_content(chunk_size=8192):
                    if time.monotonic() > deadline:
                        raise NativeMCPError("timeout", "MCP excedeu prazo; requisição não repetida.")
                    content.extend(chunk)
                    if len(content) > 8 * 1024 * 1024:
                        raise NativeMCPError("response_limit", "Resposta MCP excede limite de 8 MiB; consulte dados mais específicos.")
                message = json.loads(content)
                return self._result(message, request_id)
            if content_type == "text/event-stream":
                fields: list[str] = []
                size = 0
                buffer = bytearray()
                for chunk in response.iter_content(chunk_size=1024):
                    if time.monotonic() > deadline:
                        raise NativeMCPError("timeout", "Stream MCP excedeu prazo; requisição não repetida.")
                    size += len(chunk)
                    if size > 8 * 1024 * 1024:
                        raise NativeMCPError("response_limit", "Stream MCP excedeu limite; resultado incompleto.")
                    buffer.extend(chunk)
                    while b"\n" in buffer:
                        raw_line, _, rest = buffer.partition(b"\n")
                        buffer = bytearray(rest)
                        line = raw_line.rstrip(b"\r").decode("utf-8")
                        if not line:
                            if fields:
                                message = json.loads("\n".join(fields))
                                if isinstance(message, dict) and message.get("id") == request_id:
                                    return self._result(message, request_id)
                                fields = []
                        elif line.startswith("data:"):
                            fields.append(line[5:].lstrip(" "))
                raise NativeMCPError("invalid_response", "Stream MCP terminou sem resposta correspondente; resultado desconhecido.")
            raise NativeMCPError("invalid_response", "MCP não retornou JSON ou SSE reconhecível.")
        except (requests.Timeout, requests.ConnectionError):
            raise NativeMCPError("timeout_or_transport", "MCP sem resposta no prazo/conexão interrompida; não houve retry.") from None
        except (ValueError, UnicodeError, requests.RequestException):
            raise NativeMCPError("invalid_response", "Resposta/transporte MCP inválido; conteúdo omitido por segurança.") from None
        except KeyboardInterrupt:
            # Cancellation is explicit and best effort; never replay original request.
            if not notification:
                try:
                    self._post("notifications/cancelled", {"requestId": request_id, "reason": "Client cancelled"}, notification=True)
                except (NativeMCPError, KeyboardInterrupt):
                    pass
            raise
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _result(message: Any, request_id: int) -> Any:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or message.get("id") != request_id:
            raise NativeMCPError("invalid_response", "Resposta JSON-RPC MCP não corresponde à requisição.")
        if "error" in message:
            raise NativeMCPError("rpc_error", "Servidor MCP recusou a chamada; detalhe remoto omitido por segurança.")
        if "result" not in message:
            raise NativeMCPError("invalid_response", "Resposta MCP não contém result.")
        return message["result"]

    def initialize(self) -> dict[str, Any]:
        result = self._post("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "n8n-agent", "version": "0.1.0"}})
        if not isinstance(result, dict) or result.get("protocolVersion") not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25") or not isinstance(result.get("serverInfo"), dict):
            raise NativeMCPError("invalid_handshake", "Handshake MCP inválido/versão não suportada; nenhum suporte inferido.")
        self._protocol = result["protocolVersion"]
        self._post("notifications/initialized", notification=True)
        return result

    def list_tools(self, *, max_pages: int = 100) -> list[dict[str, Any]]:
        if not self._protocol:
            self.initialize()
        tools, cursor, seen = [], None, set()
        for _ in range(max_pages):
            result = self._post("tools/list", {"cursor": cursor} if cursor else {})
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list) or not all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in result["tools"]):
                raise NativeMCPError("invalid_response", "Lista de ferramentas MCP inválida.")
            tools.extend(result["tools"])
            cursor = result.get("nextCursor")
            if not cursor:
                self._tools = tools
                return tools
            if not isinstance(cursor, str) or cursor in seen:
                raise NativeMCPError("incomplete", "Cursor MCP inválido/repetido; lista de ferramentas incompleta.")
            seen.add(cursor)
        raise NativeMCPError("incomplete", "Limite de páginas MCP atingido; lista de ferramentas incompleta.")

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, cross_connection_ids: bool = False) -> dict[str, Any]:
        if cross_connection_ids:
            require_matching_identity(self.identity)
        if name not in READ_TOOLS:
            raise NativeMCPError("write_blocked", "Bridge MCP permite somente ferramentas de leitura conhecidas; nenhuma mutação/execução é enviada.")
        tools = self._tools if self._tools is not None else self.list_tools()
        tool = next((t for t in tools if t["name"] == name), None)
        if tool is None:
            raise NativeMCPError("unsupported", "Ferramenta de leitura não anunciada pela instância.")
        if tool.get("annotations", {}).get("readOnlyHint") is False:
            raise NativeMCPError("write_blocked", "Instância anunciou ferramenta como não somente leitura.")
        result = self._post("tools/call", {"name": name, "arguments": arguments or {}})
        if not isinstance(result, dict) or result.get("isError"):
            raise NativeMCPError("tool_error", "Ferramenta MCP falhou; detalhe remoto omitido por segurança.")
        return result


def structured_result(result: dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for item in result.get("content", []):
        if item.get("type") == "text":
            try:
                value = json.loads(item.get("text", ""))
                if isinstance(value, dict):
                    return value
            except (TypeError, ValueError):
                pass
    return None


def compare_identity(rest: dict[str, Any] | None, native: dict[str, Any] | None) -> dict[str, Any]:
    """Only actor-bound, authoritative evidence may prove account equivalence.

    Evidence: {actor_bound: True, authority: <instance identity>, subject: <user id>}
    or personal_project_id known to belong to the authenticated actor. A visible
    project, including one typed personal, is NOT actor-bound evidence by itself.
    """
    outcome = {"status": "unverified", "cross_id_reuse_allowed": False, "rest_operations_allowed": True,
               "diagnostic": "Identidade REST/MCP não verificável; não reutilize IDs entre conexões. REST permanece independente."}
    if not rest or not native or rest.get("actor_bound") is not True or native.get("actor_bound") is not True:
        return outcome
    if not rest.get("authority") or not native.get("authority"):
        return outcome
    comparable = [(rest["authority"], native["authority"])]
    comparable.extend((rest[field], native[field]) for field in ("subject", "personal_project_id") if rest.get(field) and native.get(field))
    if any(a != b for a, b in comparable):
        return {**outcome, "status": "mismatch", "diagnostic": "REST/MCP pertencem a atores/projetos pessoais diferentes; reutilização cruzada de IDs bloqueada."}
    if len(comparable) > 1:
        return {**outcome, "status": "verified", "cross_id_reuse_allowed": True, "diagnostic": "Identidade comparada por evidência vinculada ao ator e à mesma autoridade."}
    return outcome


def require_matching_identity(identity: dict[str, Any]) -> None:
    if identity.get("status") != "verified" or not identity.get("cross_id_reuse_allowed"):
        raise NativeMCPError("identity_unverified" if identity.get("status") != "mismatch" else "identity_mismatch", "IDs obtidos por outra conexão exigem identidade REST/MCP verificada; resolva referências separadamente.")


def rest_personal_project_evidence(client: Any) -> dict[str, Any] | None:
    """Read the authenticated REST actor's personal alias, never create a folder.

    Public n8n folder controller resolves personal through req.user; field project
    selects the homeProject relation. Empty/forbidden/missing relation => unknown.
    """
    try:
        result = client.get("/projects/personal/folders", params={"take": 1, "skip": 0, "select": '["id","project"]'})
    except Exception:
        return None
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, list) or not data:
        return None
    project = data[0].get("homeProject") if isinstance(data[0], dict) else None
    if not isinstance(project, dict) or project.get("type") != "personal" or not isinstance(project.get("id"), str):
        return None
    return {"actor_bound": True, "authority": safe_url(client.host), "personal_project_id": project["id"], "source": "public_personal_folder_alias"}


def compare_personal_project_access(rest: dict[str, Any] | None, native_projects: dict[str, Any] | None, *, native_authority: str | None) -> dict[str, Any]:
    """Detect incompatible project contexts; visibility never proves actor equality."""
    outcome = compare_identity(None, None)
    if not rest or rest.get("actor_bound") is not True or not rest.get("personal_project_id") or not native_projects:
        return outcome
    if safe_url(rest.get("authority")) != safe_url(native_authority):
        return outcome
    data = native_projects.get("data")
    count = native_projects.get("count")
    if native_projects.get("error") or not isinstance(data, list) or not isinstance(count, int) or count != len(data):
        return outcome
    if not all(isinstance(p, dict) and p.get("type") == "personal" and isinstance(p.get("id"), str) for p in data):
        return outcome
    if rest["personal_project_id"] not in {p["id"] for p in data}:
        return {**outcome, "status": "mismatch", "kind": "project_context", "diagnostic": "Projeto pessoal do ator REST ausente no conjunto pessoal completo do MCP; contexto incompatível, IDs cruzados bloqueados. Nenhuma escrita realizada."}
    return {**outcome, "diagnostic": "Projeto pessoal REST é visível no MCP, mas visibilidade não prova mesma conta; identidade permanece não verificável."}
