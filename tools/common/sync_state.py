from __future__ import annotations

import json
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common.file_lock import atomic_write_text
from common.project_config import active_profile, load_project_config

def state_dir(root: Path) -> Path:
    return (root.resolve() / ".n8n-agent" / "state").resolve()


def _state_names(profile: str) -> tuple[str, str]:
    """(nome legado, sem digest, da 227cd92; nome atual, com digest do profile) do arquivo de estado."""
    safe = "".join(char.lower() if char.isalnum() else "-" for char in profile).strip("-") or "default"
    return f"{safe}.json", f"{safe}-{hashlib.sha256(profile.encode()).hexdigest()[:12]}.json"


def state_path(root: Path, profile: str | None = None) -> Path:
    return state_dir(root) / _state_names(active_profile(load_project_config(root), profile))[1]


def superseded_legacy_state(path: Path, state: Any) -> bool:
    """Estado legado (nome sem digest) de um profile que já tem o arquivo atual: load_state o ignora, e quem lê o diretório também."""
    profile = state.get("profile") if isinstance(state, dict) else None
    if not isinstance(profile, str) or not profile:
        return False
    legacy, current = _state_names(profile)
    return path.name == legacy and (path.parent / current).exists()


def load_state(root: Path, profile: str | None = None) -> dict[str, Any]:
    path = state_path(root, profile)
    selected = active_profile(load_project_config(root), profile)
    if not path.exists():
        legacy = state_dir(root) / _state_names(selected)[0]
        if legacy.exists():
            candidate = json.loads(legacy.read_text(encoding="utf-8"))
            # Sanitized legacy filenames can collide; recorded identity must match exactly.
            if candidate.get("profile") == selected:
                return candidate
        return {"version": 1, "profile": selected, "workflows": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data.get("workflows"), dict):
        data["workflows"] = {}
    return data


def save_state(root: Path, state: dict[str, Any], profile: str | None = None) -> Path:
    path = state_path(root, profile)
    # Atômico: rebind/rebaseline reescrevem bases de todos os workflows; interrupção nunca deixa JSON parcial.
    atomic_write_text(path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    return path


def tree_namespace_key(connection_identity: str, remote_project_id: str) -> str:
    """Chave do namespace remote_tree (conexão + projeto); planner e saves confirmados usam a mesma."""
    return hashlib.sha256(f"{connection_identity}:{remote_project_id}".encode()).hexdigest()[:12]


def _tree_record_for_file(root: Path, state: dict[str, Any], workflow_id: str, file: Path,
                          connection_identity: str | None) -> dict[str, Any] | None:
    """Registro remote_tree da mesma conexão + projeto que gerencia exatamente este arquivo."""
    namespaces = state.get("tree_namespaces")
    if not connection_identity or not isinstance(namespaces, dict):
        return None
    for key, namespace in namespaces.items():
        if not isinstance(namespace, dict) or not isinstance(namespace.get("workflows"), dict):
            continue
        project, record = namespace.get("remote_project_id"), namespace["workflows"].get(workflow_id)
        # Ownership exata (chave, metadados e registro); nunca por nome nem só pelo ID.
        if (project and key == tree_namespace_key(connection_identity, project) and isinstance(record, dict)
                and namespace.get("connection_identity") == record.get("connection_identity") == connection_identity
                and record.get("remote_project_id") == project and isinstance(record.get("file"), str)
                and (root / record["file"]).resolve() == file.resolve()):
            return record
    return None


def _record_maps(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Registros legados e de todos os namespaces remote_tree do estado."""
    namespaces = state.get("tree_namespaces") if isinstance(state.get("tree_namespaces"), dict) else {}
    return [records for records in [state.get("workflows"), *(n.get("workflows") for n in namespaces.values() if isinstance(n, dict))]
            if isinstance(records, dict)]


def file_index(root: Path, state: dict[str, Any]) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """Registros por caminho absoluto; os registros guardam o caminho resolvido relativo ao root resolvido."""
    base, index = str(root.resolve()), {}
    for records in _record_maps(state):
        for wid, record in records.items():
            if isinstance(record, dict) and isinstance(record.get("file"), str) and record["file"]:
                index.setdefault(os.path.normpath(os.path.join(base, record["file"])), []).append((str(wid), record))
    return index


def shared_file_ids(root: Path, state: dict[str, Any], workflow_id: str, file: Path, index: dict[str, Any] | None = None) -> list[str]:
    """Outros IDs ligados a este arquivo: registro (legado ou de namespace) no mesmo caminho, ou que já o deixou (shared_file_with).

    A 227cd92 gravava no mesmo arquivo workflows cujo nome vira o mesmo slug (acentos, mesmo nome em dois projetos); o
    conteúdo é de um só deles, e nenhum pode usá-lo como base, enviá-lo sem --force nem gravá-lo no lugar.
    """
    found: set[str] = set()
    for wid, record in (file_index(root, state) if index is None else index).get(str(file.resolve()), []):
        left = record.get("shared_file_with")
        found.update([wid, *(map(str, left) if isinstance(left, list) else ())])
    return sorted(found - {str(workflow_id)})


def ids_on_file(root: Path, state: dict[str, Any], file: Path, index: dict[str, Any] | None = None) -> list[str]:
    return sorted({wid for wid, _ in (file_index(root, state) if index is None else index).get(str(file.resolve()), [])})


def mark_left_file(root: Path, state: dict[str, Any], workflow_id: str, previous: Any, file: Path) -> None:
    """Quem continua no arquivo que este ID deixou fica marcado até um pull explícito próprio refazer o registro:
    sem a marca, o último registro do arquivo compartilhado herdaria o conteúdo de outro workflow como edição local."""
    if not isinstance(previous, dict) or not isinstance(previous.get("file"), str) or not previous["file"]:
        return
    old = (root / previous["file"]).resolve()
    if old == file.resolve():
        return
    for wid, record in file_index(root, state).get(str(old), []):
        if wid != str(workflow_id):
            record["shared_file_with"] = sorted({*map(str, record.get("shared_file_with") or []), str(workflow_id)})


def workflow_file_by_remote_id(root: Path, workflow_id: str, profile: str | None = None) -> Path | None:
    state = load_state(root, profile)
    record = (state.get("workflows") or {}).get(str(workflow_id))
    if not isinstance(record, dict) or not record.get("file"):
        return None
    path = (root / str(record["file"])).resolve()
    return path if path.exists() else None


def upsert_workflow_state(
    root: Path,
    *,
    profile: str | None = None,
    workflow_id: str,
    name: str | None,
    file: Path,
    remote_updated_at: str | None = None,
    remote_hash: str | None = None,
    local_hash: str | None = None,
    connection_identity: str | None = None,
    remote_project_id: str | None = None,
    ignored_operational_fields: list[str] | None = None,
    host: str | None = None,
) -> dict[str, Any]:
    state = load_state(root, profile)
    state["updatedAt"] = datetime.now(timezone.utc).isoformat()
    workflows = state.setdefault("workflows", {})
    try:
        file_value = file.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        file_value = file.resolve().as_posix()
    mark_left_file(root, state, str(workflow_id), workflows.get(str(workflow_id)), file)
    workflows[str(workflow_id)] = {
        "id": str(workflow_id),
        "name": name,
        "file": file_value,
        "remote_updatedAt": remote_updated_at,
        "remote_hash": remote_hash,
        "local_hash": local_hash,
        "connection_identity": connection_identity,
        "remote_project_id": remote_project_id,
        "ignored_operational_fields": list(ignored_operational_fields or []),
        "last_seen_at": state["updatedAt"],
        # Host normalizado (sem chave nem credenciais): distingue chave girada/pasta movida de outra instância.
        **({"host": host} if host else {}),
    }
    managed = _tree_record_for_file(root, state, str(workflow_id), file, connection_identity)
    if managed is not None:
        # O mesmo save confirmado avança o namespace remote_tree (preservando pasta/projeto dele),
        # e o registro legado volta a espelhá-lo como no sync; outros namespaces ficam intocados.
        managed.pop("shared_file_with", None)
        managed.update({key: value for key, value in workflows[str(workflow_id)].items() if key != "remote_project_id"})
        workflows[str(workflow_id)] = dict(managed)
    save_state(root, state, profile)
    return workflows[str(workflow_id)]


def sync_content_hash(data: dict[str, Any], ignored_operational_fields: list[str] | None = None) -> str:
    """Hash the editable content actually exported, never operational snapshots."""
    from common.workflow_model import workflow_hash
    projected = dict(data)
    for field in ignored_operational_fields or []:
        if field not in {"pinData", "staticData"}:
            raise ValueError("Invalid operational exclusion in sync state")
        projected.pop(field, None)
    return workflow_hash(projected)
