from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from common.file_lock import atomic_write_text


MODE_ENV = "N8N_AGENT_LOCAL_ONLY"


def mode_path(root: Path) -> Path:
    return (root.resolve() / ".n8n-agent" / "mode.json").resolve()


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "local", "local-only"}


def read_mode(root: Path) -> dict[str, Any]:
    path = mode_path(root)
    if not path.exists():
        return {"localOnly": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"localOnly": False}
    return data if isinstance(data, dict) else {"localOnly": False}


def write_mode(root: Path, *, local_only: bool, reason: str | None = None) -> Path:
    path = mode_path(root)
    payload = {"localOnly": bool(local_only)}
    if reason:
        payload["reason"] = reason
    # Atômico: leitura concorrente de arquivo parcial seria tratada como modo conectado.
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def clear_mode(root: Path) -> None:
    try:
        mode_path(root).unlink()
    except FileNotFoundError:
        pass


def is_local_only(root: Path) -> bool:
    if _truthy(os.environ.get(MODE_ENV)):
        return True
    return bool(read_mode(root).get("localOnly"))


def assert_cloud_allowed(root: Path, *, allow_cloud: bool = False, operation: str = "cloud") -> None:
    if allow_cloud or not is_local_only(root):
        return
    raise SystemExit(
        f"Cloud bloqueada por local-only mode para operação {operation}. "
        "Use --allow-cloud só quando o usuário pedir explicitamente acesso remoto, "
        "ou rode `n8n-agent project mode cloud-ok` para sair do modo local-only."
    )
