from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json as json_module

from common.runtime import get_n8n_credentials

try:
    import requests
except ModuleNotFoundError:  # pragma: no cover
    requests = None  # type: ignore[assignment]


class N8nApiError(RuntimeError):
    pass


class AuthError(N8nApiError):
    pass


class NotFound(N8nApiError):
    pass


class Conflict(N8nApiError):
    pass


class ServerError(N8nApiError):
    pass


@dataclass(slots=True)
class N8nClient:
    host: str
    api_key: str
    timeout: int = 30
    verbose: bool = False

    @classmethod
    def from_env(cls, *, root: Any = None, profile: str | None = None, timeout: int = 30, verbose: bool = False) -> "N8nClient":
        if profile:
            from common.project_config import resolve_project_credentials

            resolved = resolve_project_credentials(root, profile=profile)
            host = resolved.get("host")
            api_key = resolved.get("api_key")
            if host and api_key:
                return cls(host=str(host), api_key=str(api_key), timeout=timeout, verbose=verbose)
        host, api_key = get_n8n_credentials(root)
        return cls(host=host, api_key=api_key, timeout=timeout, verbose=verbose)

    @property
    def base_url(self) -> str:
        host = self.host.rstrip("/")
        return host if host.endswith("/api/v1") else f"{host}/api/v1"

    def _url(self, endpoint: str) -> str:
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            return endpoint
        return f"{self.base_url}/{endpoint.lstrip('/')}"

    def request(self, method: str, endpoint: str, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("X-N8N-API-KEY", self.api_key)
        headers.setdefault("Content-Type", "application/json")
        url = self._url(endpoint)
        if requests is None:
            return self._request_urllib(method, url, headers=headers, **kwargs)
        last_error: Exception | None = None
        for attempt in range(3):
            started = time.monotonic()
            response = requests.request(
                method.upper(),
                url,
                headers=headers,
                timeout=self.timeout,
                **kwargs,
            )
            elapsed = time.monotonic() - started
            if self.verbose:
                print(f"{method.upper()} {url} -> {response.status_code} ({elapsed:.2f}s)")
            if response.status_code in {429} or 500 <= response.status_code <= 599:
                last_error = ServerError(response.text)
                if attempt < 2:
                    time.sleep(2**attempt)
                    continue
            if 200 <= response.status_code < 300:
                if not response.text:
                    return None
                try:
                    return response.json()
                except ValueError:
                    return response.text
            message = response.text
            if response.status_code == 401:
                raise AuthError(message)
            if response.status_code == 403:
                raise PermissionError(message)
            if response.status_code == 404:
                raise NotFound(message)
            if response.status_code == 409:
                raise Conflict(message)
            if response.status_code >= 500:
                raise ServerError(message)
            raise N8nApiError(message)
        if last_error:
            raise last_error
        raise N8nApiError(f"Falha ao chamar {method.upper()} {url}")

    def _request_urllib(self, method: str, url: str, *, headers: dict[str, str], **kwargs: Any) -> Any:
        params = kwargs.pop("params", None)
        json_payload = kwargs.pop("json", None)
        data = kwargs.pop("data", None)
        if params:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{urlencode(params)}"
        body = data
        if json_payload is not None:
            body = json_module.dumps(json_payload).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")

        last_error: Exception | None = None
        for attempt in range(3):
            started = time.monotonic()
            request = Request(url, data=body, headers=headers, method=method.upper())
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    text = response.read().decode("utf-8")
                    status = response.status
            except HTTPError as exc:
                status = exc.code
                text = exc.read().decode("utf-8", errors="replace")
            except (TimeoutError, OSError) as exc:
                last_error = ServerError(str(exc))
                if attempt < 2:
                    time.sleep(2**attempt)
                    continue
                raise last_error from exc
            elapsed = time.monotonic() - started
            if self.verbose:
                print(f"{method.upper()} {url} -> {status} ({elapsed:.2f}s)")
            if status in {429} or 500 <= status <= 599:
                last_error = ServerError(text)
                if attempt < 2:
                    time.sleep(2**attempt)
                    continue
            if 200 <= status < 300:
                if not text:
                    return None
                try:
                    return json_module.loads(text)
                except ValueError:
                    return text
            if status == 401:
                raise AuthError(text)
            if status == 403:
                raise PermissionError(text)
            if status == 404:
                raise NotFound(text)
            if status == 409:
                raise Conflict(text)
            if status >= 500:
                raise ServerError(text)
            raise N8nApiError(text)
        if last_error:
            raise last_error
        raise N8nApiError(f"Falha ao chamar {method.upper()} {url}")

    def get(self, endpoint: str, **kwargs: Any) -> Any:
        return self.request("GET", endpoint, **kwargs)

    def post(self, endpoint: str, **kwargs: Any) -> Any:
        return self.request("POST", endpoint, **kwargs)

    def put(self, endpoint: str, **kwargs: Any) -> Any:
        return self.request("PUT", endpoint, **kwargs)

    def patch(self, endpoint: str, **kwargs: Any) -> Any:
        return self.request("PATCH", endpoint, **kwargs)

    def delete(self, endpoint: str, **kwargs: Any) -> Any:
        return self.request("DELETE", endpoint, **kwargs)
