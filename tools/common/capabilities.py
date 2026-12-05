"""Public API capability discovery, isolated by connection identity.

Discovery advertises API-key scopes, not project authorization or license grants.
Its OpenAPI specification version is deliberately never a server version.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from common.api import AuthError, N8nApiError, NotFound
from common.pagination import TRANSPORT_ERRORS


def _identity(client: Any, profile: str | None, root: Any) -> str:
    parts = urlsplit(client.host.rstrip("/"))
    host = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.removesuffix("/api/v1").rstrip("/"), "", ""))
    if root:
        from common.project_config import active_profile, load_project_config
        profile = active_profile(load_project_config(Path(root)), profile)
    else:
        profile = profile or os.environ.get("N8N_AGENT_PROFILE") or "default"
    values = [host, str(Path(root).resolve()) if root else "", profile, client.api_key]
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _cache_path(identity: str) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "n8n-agent" / "capabilities" / f"{identity}.json"


def discover_capabilities(client: Any, *, profile: str | None = None, root: Any = None,
                          refresh: bool = False, ttl: int = 300) -> dict[str, Any]:
    if ttl < 0:
        raise ValueError("ttl must be nonnegative")
    identity = _identity(client, profile, root)
    path = _cache_path(identity)
    if not refresh and ttl:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            age = time.time() - cached["stored_at"]
            if cached.get("identity") == identity and 0 <= age < ttl:
                report = cached["report"]
                if isinstance(report, dict) and report.get("status") == "supported":
                    return {**copy.deepcopy(report), "cached": True}
        except (OSError, ValueError, TypeError, KeyError):
            pass
    report: dict[str, Any] = {"status": "unknown", "source": "public_api_discovery", "cached": False,
                              "resources": {}, "scopes": [], "server_version": None}
    try:
        response = client.get("/discover", params={"include": "schemas"})
    except AuthError:
        report.update(status="unauthenticated", diagnostic="API key rejected (401). Check the selected connection.")
    except PermissionError:
        report.update(status="forbidden", diagnostic="Discovery denied (403). API-key scopes, project permissions or license may restrict access; the response alone does not identify which.")
    except NotFound:
        report.update(status="unsupported", diagnostic="Discovery unavailable (404). Use the explicit public API gateway and version-specific documentation; capabilities remain unknown.")
    except TRANSPORT_ERRORS:
        report["diagnostic"] = "Discovery failed. No capabilities inferred; retry with refresh."
    else:
        data = response.get("data") if isinstance(response, dict) else None
        if isinstance(data, dict) and isinstance(data.get("resources"), dict) and isinstance(data.get("scopes"), list):
            report.update(status="supported", resources=data["resources"], scopes=data["scopes"], specUrl=data.get("specUrl"),
                          diagnostic="Advertised endpoints reflect API-key scopes; project access and license are checked by each operation.")
        else:
            report["diagnostic"] = "Unrecognized discovery response. No capabilities inferred."
    # Only successful discovery is cached; an expired success must not survive a failed refresh.
    try:
        if report["status"] == "supported" and ttl:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".capabilities-", suffix=".tmp")
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump({"identity": identity, "stored_at": time.time(), "report": report}, stream)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        elif refresh or report["status"] != "supported":
            path.unlink(missing_ok=True)
    except OSError:
        # Cache is optional, never a prerequisite for connecting.
        pass
    return copy.deepcopy(report)


def _advertised_endpoint(report: dict[str, Any], method: str, endpoint: str) -> dict[str, Any] | None:
    endpoint = endpoint.removesuffix("/").removeprefix("/api/v1")
    for resource in report.get("resources", {}).values():
        if not isinstance(resource, dict):
            continue
        for operation in resource.get("endpoints", []):
            if not isinstance(operation, dict) or str(operation.get("method", "")).upper() != method.upper():
                continue
            template = str(operation.get("path", "")).removeprefix("/api/v1").rstrip("/")
            pattern = re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template))
            if re.fullmatch(pattern, endpoint):
                return operation
    return None


def capability_state(report: dict[str, Any], method: str, endpoint: str) -> str:
    if report.get("status") != "supported":
        return "unknown"
    return "supported" if _advertised_endpoint(report, method, endpoint) is not None else "not_advertised"


def request_schema(report: dict[str, Any], method: str, endpoint: str) -> dict[str, Any] | None:
    operation = _advertised_endpoint(report, method, endpoint)
    schema = operation.get("requestSchema") if operation else None
    return copy.deepcopy(schema) if isinstance(schema, dict) else None
