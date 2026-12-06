from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from common.fs import cli_path, confined_path, read_confined_text
from common.project_config import examples_dir, load_project_config
from common.runtime import display_path
from common.text import slugify


MANIFEST_NAME = "manifest.json"
SENSITIVE_KEY_RE = re.compile(
    r"(api[_-]?key|authorization|bearer|client[_-]?secret|credential|password|private[_-]?key|refresh[_-]?token|secret|token)",
    re.IGNORECASE,
)
SECRET_VALUE_RE = re.compile(r"^(Bearer\s+)?[A-Za-z0-9_\-\.]{32,}$")


def example_root(project_root: Path, out: str | None = None) -> Path:
    """Biblioteca de exemplos (--out ou examples.dir) dentro do projeto e fora da área de segredos."""
    if out:
        return cli_path(project_root, out, label="--out")
    return cli_path(project_root, examples_dir(project_root, load_project_config(project_root)), label="examples.dir")


def manifest_path(root: Path) -> Path:
    # Manifest e arquivos de exemplo não saem da biblioteca, nem por link simbólico.
    return cli_path(root, MANIFEST_NAME, label="manifest de exemplos")


def load_manifest(root: Path) -> dict[str, Any]:
    path = manifest_path(root)
    if not path.exists():
        return {"version": 1, "examples": []}
    # Leitura conferida: o save regrava o manifest no projeto, então nada de fora pode entrar por link trocado.
    data = json.loads(read_confined_text(root, path))
    if not isinstance(data.get("examples"), list):
        data["examples"] = []
    return data


def save_manifest(root: Path, manifest: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    manifest["examples"] = sorted(
        manifest.get("examples") or [],
        key=lambda item: (str(item.get("node_type")), str(item.get("source_workflow")), str(item.get("source_node"))),
    )
    manifest_path(root).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _redact_value(value: Any, path: str = "") -> Any:
    key = path.rsplit(".", 1)[-1]
    if SENSITIVE_KEY_RE.search(key):
        return "<redacted>"
    if isinstance(value, dict):
        # n8n stores headers/query parameters as [{name: "Authorization", value: "..."}].
        # Inspect the semantic name as well as JSON keys, including short secrets.
        semantic_name = value.get("name") or value.get("key")
        sensitive_pair = isinstance(semantic_name, str) and bool(SENSITIVE_KEY_RE.search(semantic_name))
        return {str(child_key): "<redacted>" if sensitive_pair and child_key in {"value", "values"} else _redact_value(child_value, f"{path}.{child_key}" if path else str(child_key)) for child_key, child_value in value.items()}
    if isinstance(value, list):
        return [_redact_value(item, path) for item in value]
    if isinstance(value, str) and SECRET_VALUE_RE.search(value.strip()):
        return "<redacted>"
    return value


def sanitize_credentials(credentials: Any, *, keep_names: bool = False) -> dict[str, Any]:
    if not isinstance(credentials, dict):
        return {}
    sanitized: dict[str, Any] = {}
    for credential_type, value in credentials.items():
        if isinstance(value, dict):
            sanitized[str(credential_type)] = {
                "id": f"<{credential_type}-credential-id>",
                "name": value.get("name") if keep_names and value.get("name") else f"<{credential_type}-credential-name>",
            }
        else:
            sanitized[str(credential_type)] = f"<{credential_type}-credential>"
    return sanitized


def sanitized_node(node: dict[str, Any], *, keep_credential_names: bool = False) -> dict[str, Any]:
    full_type = str(node.get("type") or "")
    short_type = full_type.rsplit(".", 1)[-1]
    payload: dict[str, Any] = {
        "name": node.get("name"),
        "type": short_type,
        "full_type": full_type,
        "typeVersion": node.get("typeVersion"),
        "parameters": _redact_value(node.get("parameters") or {}),
    }
    credentials = sanitize_credentials(node.get("credentials"), keep_names=keep_credential_names)
    if credentials:
        payload["credentials"] = credentials
    for key in (
        "disabled",
        "retryOnFail",
        "maxTries",
        "waitBetweenTries",
        "alwaysOutputData",
        "executeOnce",
        "onError",
        "continueOnFail",
    ):
        if key in node:
            payload[key] = node[key]
    return payload


def example_id(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def example_relative_path(record: dict[str, Any]) -> Path:
    node_type = slugify(str(record["node_type"] or "node"))
    source_node = slugify(str(record["source_node"] or "node"))
    return Path("nodes") / node_type / f"{source_node}-{record['id']}.toon"


def upsert_manifest_record(manifest: dict[str, Any], record: dict[str, Any]) -> None:
    records = [item for item in manifest.get("examples", []) if item.get("id") != record.get("id")]
    records.append(record)
    manifest["examples"] = records


def find_record(root: Path, ref: str) -> dict[str, Any] | None:
    manifest = load_manifest(root)
    normalized = ref.strip()
    for record in manifest.get("examples") or []:
        if normalized in {str(record.get("id")), str(record.get("file"))}:
            return record
        if str(record.get("file", "")).endswith(normalized):
            return record
    return None


def read_example(root: Path, record: dict[str, Any]) -> str:
    # ProtectedPathError (ValueError) para entrada do manifest fora da biblioteca ou na área de segredos.
    return read_confined_text(root, confined_path(root, str(record["file"]), label="exemplo"), errors="ignore")


def display_record(record: dict[str, Any]) -> str:
    creds = ",".join(record.get("credential_types") or []) or "-"
    return f"{record['id']} {record['node_type']} source={record['source_workflow']}::{record['source_node']} creds={creds} file={display_path(record['file'])}"
