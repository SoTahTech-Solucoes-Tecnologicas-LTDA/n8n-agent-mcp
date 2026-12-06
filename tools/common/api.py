from __future__ import annotations

import json as json_module
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, unquote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from common.project_config import connection_url
from common.runtime import get_n8n_credentials

try:
    import requests
except ModuleNotFoundError:  # pragma: no cover
    requests = None  # type: ignore[assignment]


class N8nApiError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, method: str | None = None,
                 endpoint: str | None = None, ambiguous: bool = False):
        super().__init__(message)
        self.status_code, self.method, self.endpoint = status_code, method, endpoint
        self.ambiguous = ambiguous


class AuthError(N8nApiError): pass
class NotFound(N8nApiError): pass
class Conflict(N8nApiError): pass
class ServerError(N8nApiError): pass
class Forbidden(N8nApiError, PermissionError): pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _retry_delay(value: Any, attempt: int) -> float:
    try:
        delay = float(value)
    except (ValueError, TypeError):
        try:
            date = parsedate_to_datetime(str(value))
            delay = (date - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            delay = 2 ** attempt
    return max(0, min(delay, 30))


@dataclass(slots=True)
class N8nClient:
    host: str
    api_key: str
    timeout: int = 30
    verbose: bool = False

    def __post_init__(self) -> None:
        connection_url(self.host)  # host fora da validação estrita: CredentialSecurityError antes de qualquer rede

    @classmethod
    def from_env(cls, *, root: Any = None, profile: str | None = None, timeout: int = 30, verbose: bool = False) -> "N8nClient":
        # A selected profile is authoritative: never fall through to another profile/n8nac.
        # Recusas de segurança (segredo versionado, chave de outro host) e falhas do comando de segredo são RuntimeError.
        import os
        from common.project_config import active_profile, connection_credentials, load_project_config
        selected = profile or os.environ.get("N8N_AGENT_PROFILE")
        if root is not None:
            config = load_project_config(root)
            if selected or config.get("profiles"):
                selected = active_profile(config, selected)
        if selected:
            from pathlib import Path
            resolved = connection_credentials(root or Path.cwd(), profile=selected)
            if not resolved.get("host") or not resolved.get("api_key"):
                raise RuntimeError(f"Perfil {selected!r} sem host/API key completos; configure esta conexão explicitamente.")
            return cls(host=str(resolved["host"]), api_key=str(resolved["api_key"]), timeout=timeout, verbose=verbose)
        host, api_key = get_n8n_credentials(root)
        return cls(host=host, api_key=api_key, timeout=timeout, verbose=verbose)

    @property
    def base_url(self) -> str:
        # Montada dos componentes validados, nunca da string recebida: o destino é o servidor que o vínculo comparou.
        host = connection_url(self.host)
        return host if host.endswith("/api/v1") else f"{host}/api/v1"

    def _url(self, endpoint: str) -> str:
        parsed = urlsplit(endpoint)
        if parsed.query or parsed.fragment:
            raise ValueError("Use params for API queries; endpoint fragments are not supported.")
        decoded_path = parsed.path
        for _ in range(5):
            decoded = unquote(decoded_path)
            if decoded == decoded_path:
                break
            decoded_path = decoded
        if "\\" in decoded_path or any(part in {".", ".."} for part in decoded_path.split("/")):
            raise ValueError("Path traversal is not allowed in API endpoints.")
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            target, base = urlsplit(endpoint), urlsplit(self.base_url)
            if (target.scheme, target.netloc) != (base.scheme, base.netloc) or not target.path.startswith(base.path.rstrip("/") + "/"):
                raise ValueError("Absolute API URL must remain inside the selected connection's /api/v1.")
            return endpoint
        if endpoint.startswith("//"):
            raise ValueError("Protocol-relative API URLs are not supported.")
        return f"{self.base_url}/{endpoint.lstrip('/')}"

    def request(self, method: str, endpoint: str, **kwargs: Any) -> Any:
        method = method.upper()
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("X-N8N-API-KEY", self.api_key)
        headers.setdefault("Content-Type", "application/json")
        url = self._url(endpoint)
        if requests is None:
            return self._request_urllib(method, url, headers=headers, **kwargs)
        kwargs.pop("allow_redirects", None)
        readable = method in {"GET", "HEAD", "OPTIONS"}
        for attempt in range(3 if readable else 1):
            started = time.monotonic()
            try:
                response = requests.request(method, url, headers=headers, timeout=self.timeout, allow_redirects=False, **kwargs)
            except requests.exceptions.RequestException:
                if readable and attempt < 2:
                    time.sleep(_retry_delay(None, attempt))
                    continue
                raise ServerError(f"{method} API transport failed; remote state {'unchanged by read' if readable else 'unknown; reconcile before retry'}.",
                                  method=method, endpoint=urlsplit(url).path, ambiguous=not readable) from None
            status = response.status_code
            self._log(method, status, started)
            if readable and (status == 429 or status >= 500) and attempt < 2:
                time.sleep(_retry_delay(response.headers.get("Retry-After"), attempt))
                continue
            return self._result(method, url, status, response.text)

    def _log(self, method: str, status: int, started: float) -> None:
        if self.verbose:
            # No URL/query/body/headers: IDs and query strings may contain personal data.
            print(f"{method} API -> {status} ({time.monotonic() - started:.2f}s)", file=sys.stderr)

    def _result(self, method: str, url: str, status: int, text: str) -> Any:
        if 200 <= status < 300:
            if not text:
                return None
            try:
                return json_module.loads(text)
            except ValueError:
                return text
        error_type = {401: AuthError, 403: Forbidden, 404: NotFound, 409: Conflict}.get(status, ServerError if status >= 500 or status == 429 else N8nApiError)
        raise error_type(f"{method} API returned HTTP {status}; response body omitted.", status_code=status, method=method,
                         endpoint=urlsplit(url).path, ambiguous=method not in {"GET", "HEAD", "OPTIONS"})

    def _request_urllib(self, method: str, url: str, *, headers: dict[str, str], **kwargs: Any) -> Any:
        params, json_payload, body = kwargs.pop("params", None), kwargs.pop("json", None), kwargs.pop("data", None)
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        if json_payload is not None:
            body = json_module.dumps(json_payload).encode()
        elif isinstance(body, str):
            body = body.encode()
        readable = method in {"GET", "HEAD", "OPTIONS"}
        opener = build_opener(_NoRedirect())
        for attempt in range(3 if readable else 1):
            started = time.monotonic()
            try:
                with opener.open(Request(url, data=body, headers=headers, method=method), timeout=self.timeout) as response:
                    text, status, retry_after = response.read().decode(), response.status, response.headers.get("Retry-After")
            except HTTPError as exc:
                status, text, retry_after = exc.code, "", exc.headers.get("Retry-After")
            except (TimeoutError, OSError):
                if readable and attempt < 2:
                    time.sleep(_retry_delay(None, attempt))
                    continue
                raise ServerError(f"{method} API transport failed; remote state {'unchanged by read' if readable else 'unknown; reconcile before retry'}.",
                                  method=method, endpoint=urlsplit(url).path, ambiguous=not readable) from None
            self._log(method, status, started)
            if readable and (status == 429 or status >= 500) and attempt < 2:
                time.sleep(_retry_delay(retry_after, attempt))
                continue
            return self._result(method, url, status, text)

    def get(self, endpoint: str, **kwargs: Any) -> Any: return self.request("GET", endpoint, **kwargs)
    def post(self, endpoint: str, **kwargs: Any) -> Any: return self.request("POST", endpoint, **kwargs)
    def put(self, endpoint: str, **kwargs: Any) -> Any: return self.request("PUT", endpoint, **kwargs)
    def patch(self, endpoint: str, **kwargs: Any) -> Any: return self.request("PATCH", endpoint, **kwargs)
    def delete(self, endpoint: str, **kwargs: Any) -> Any: return self.request("DELETE", endpoint, **kwargs)
