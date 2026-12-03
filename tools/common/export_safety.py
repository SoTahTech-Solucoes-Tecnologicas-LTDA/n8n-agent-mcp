"""Conservative checks for versionable exports, separate from write/comparison DTOs.

This recognizes known secret shapes. It is not a detector for arbitrary secrets in
free text; callers must still review exports before versioning them.
"""
from __future__ import annotations

import re
from typing import Any

# Exact normalized names: tokenCount, passwordLength, etc. remain ordinary data.
_SECRET_NAMES = frozenset({
    "authorization", "proxyauthorization", "cookie", "setcookie", "apikey", "xapikey",
    "apisecret", "clientsecret", "clientpassword", "accesstoken", "refreshtoken",
    "idtoken", "token", "password", "passwd", "passphrase", "secret", "secretkey",
    "privatekey", "signingkey", "encryptionkey", "bearertoken", "authtoken",
    "authenticationtoken", "credential", "credentials", "connectionstring",
})
# Only these source-code constants may appear in diagnostics. Unknown map keys
# (including credential types/header names) are represented by their entry index.
_PATH_KEYS = frozenset({"nodes", "parameters", "credentials", "data", "value", "values", "pinData", "staticData"})


def _sensitive(name: Any) -> bool:
    return isinstance(name, str) and re.sub(r"[^a-z0-9]", "", name.lower()) in _SECRET_NAMES


def _literal_secret(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    # n8n expressions with runtime references and explicit environment references.
    # A quoted literal inside expression syntax is still a literal secret.
    for expression in re.findall(r"\{\{([\s\S]*?)\}\}", value):
        # Dollar signs inside quoted literals are not runtime references.
        unquoted = re.sub(r"(['\"`])(?:\\.|(?!\1)[\s\S])*?\1", "", expression)
        if re.search(r"\$[A-Za-z_]", unquoted):
            return False
    if re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", value.strip()):
        return False
    return True


class ExportSafetyError(ValueError):
    def __init__(self, paths: list[str]):
        self.paths = tuple(dict.fromkeys(paths))
        shown = ", ".join(self.paths[:20])
        super().__init__(f"Versionable export blocked: inline secret content at {shown}. Use credential/environment references and retry.")


def assert_versionable_export(payload: dict[str, Any]) -> None:
    """Reject recognized inline secrets without mutating or echoing input content."""
    blocked: list[str] = []

    def inspect_secret(value: Any, path: str) -> None:
        if _literal_secret(value):
            blocked.append(path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                inspect_secret(child, f"{path}[{index}]")

    def visit(value: Any, path: str) -> None:
        if isinstance(value, dict):
            # Common header/query/form name/key + value pairs.
            paired = any(_sensitive(value.get(label)) for label in ("name", "key", "headerName"))
            for index, (key, child) in enumerate(value.items()):
                segment = key if key in _PATH_KEYS else f"*[{index}]"
                child_path = f"{path}/{segment}"
                if _sensitive(key) or paired and key in {"value", "values", "headerValue"}:
                    inspect_secret(child, child_path)
                visit(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, f"{path}[{index}]")

    # Inline node credential data must never become a versionable credential DTO.
    nodes = payload.get("nodes")
    for index, node in enumerate(nodes if isinstance(nodes, list) else []):
        credentials = node.get("credentials") if isinstance(node, dict) else None
        if isinstance(credentials, dict):
            for credential_index, credential in enumerate(credentials.values()):
                if isinstance(credential, dict) and "data" in credential:
                    blocked.append(f"/nodes[{index}]/credentials/*[{credential_index}]/data")
    visit(payload, "")
    if blocked:
        raise ExportSafetyError(blocked)
