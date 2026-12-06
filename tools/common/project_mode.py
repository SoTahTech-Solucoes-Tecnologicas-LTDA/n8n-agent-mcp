from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from common.file_lock import atomic_write_text


MODE_ENV = "N8N_AGENT_LOCAL_ONLY"


MODE_RELATIVE = Path(".n8n-agent") / "mode.json"


def mode_path(root: Path) -> Path:
    # Sem resolver links: um mode.json que aponte para fora do projeto é recusado na leitura/escrita.
    return root.resolve() / MODE_RELATIVE


def _confined_mode_path(root: Path) -> Path:
    from common.fs import confined_path
    return confined_path(root, MODE_RELATIVE, label=".n8n-agent/mode.json")


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "local", "local-only"}


def read_mode(root: Path) -> dict[str, Any]:
    from common.fs import ProtectedPathError, read_confined_text
    try:
        path = _confined_mode_path(root)
    except ProtectedPathError:
        # Link para fora do projeto ou para a área de segredos: nunca lido; por segurança, bloqueia a nuvem.
        return {"localOnly": True, "reason": ".n8n-agent/mode.json aponta para fora do projeto; remova o link e defina o modo de novo."}
    if not path.exists():
        return {"localOnly": False}
    try:
        data = json.loads(read_confined_text(root, path))
    except Exception:
        return {"localOnly": False}
    if not isinstance(data, dict):
        return {"localOnly": False}
    return {"localOnly": bool(data.get("localOnly")), **({"reason": str(data["reason"])} if data.get("reason") else {})}


def write_mode(root: Path, *, local_only: bool, reason: str | None = None) -> Path:
    path = _confined_mode_path(root)  # nunca grava por link para fora do projeto (ex.: store pessoal)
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
