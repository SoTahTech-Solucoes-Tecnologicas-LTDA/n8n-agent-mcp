"""Identity-aware local selection for read-only status/diff commands."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from common.project_config import active_profile, load_project_config
from common.sync_state import load_state, state_dir, superseded_legacy_state


def _records(state: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], tuple[tuple[Any, Any], ...]]]:
    """Retain every declared ownership constraint, including namespace metadata."""
    groups = [(state.get("workflows", {}), ())]
    namespaces = state.get("tree_namespaces", {})
    if isinstance(namespaces, dict):
        for namespace in namespaces.values():
            if isinstance(namespace, dict):
                groups.append((namespace.get("workflows", {}), ((namespace.get("profile", state.get("profile")),
                                                                namespace.get("connection_identity")),)))
    for group, context in groups:
        if not isinstance(group, dict):
            continue
        for workflow_id, record in group.items():
            if isinstance(record, dict) and isinstance(record.get("file"), str) and record["file"]:
                # Namespace identity can supply a missing per-record identity, but
                # an explicit conflicting record is never silently overridden.
                identity = record.get("connection_identity", context[0][1] if context else None)
                yield str(workflow_id), record, ((state.get("profile"), identity), *context)


def _ownership(root: Path) -> dict[Path, list[tuple[Any, Any]]]:
    owners: dict[Path, list[tuple[Any, Any]]] = {}
    for path in state_dir(root).glob("*.json"):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("Local sync ownership could not be verified; use --against explicitly.") from None
        if not isinstance(state, dict):
            raise ValueError("Local sync ownership could not be verified; use --against explicitly.")
        if superseded_legacy_state(path, state):
            continue  # nome legado de um profile que já tem o estado atual: load_state também o ignora
        for _, record, constraints in _records(state):
            owners.setdefault((root / record["file"]).resolve(), []).extend(constraints)
    return owners


def resolve_managed_local(root: Path, workflow_id: str, *, profile: str | None,
                          connection_identity: str, remote_name: str | None = None,
                          by_id: dict[str, Path] | None = None,
                          by_name: dict[str, list[Path]] | None = None,
                          against: str | None = None) -> dict[str, Any]:
    """Select only exact-identity state or an otherwise unmanaged local file.

    Explicit --against authorizes comparison regardless of automatic ownership.
    Return status identity_mismatch/unmapped instead of guessing an association.
    """
    root = root.resolve()
    if against:
        from common.fs import confined_path
        path = confined_path(root, against, label="--against")  # dentro do projeto e fora da área de segredos
        if not path.is_file():
            raise ValueError("Explicit comparison file not found.")
        return {"path": path, "status": "mapped", "id_mismatch": False, "source": "explicit"}
    selected = active_profile(load_project_config(root), profile)
    owners = _ownership(root)
    state = load_state(root, profile)
    mismatch = False
    candidates: list[tuple[Path, bool, str]] = []
    for record_id, record, constraints in _records(state):
        if record_id != str(workflow_id):
            continue
        if all(owner_profile == selected and identity == connection_identity for owner_profile, identity in constraints):
            candidates.append(((root / record["file"]).resolve(), False, "state"))
        else:
            mismatch = True
    if (by_id or {}).get(str(workflow_id)):
        candidates.append((by_id[str(workflow_id)].resolve(), False, "id"))
    same_name = (by_name or {}).get(str(remote_name or ""), [])
    if len(same_name) == 1:
        candidates.append((same_name[0].resolve(), True, "name"))
    for path, id_mismatch, source in candidates:
        if not path.is_file():
            continue
        if any(owner_profile != selected or identity != connection_identity for owner_profile, identity in owners.get(path, [])):
            mismatch = True
            continue
        return {"path": path, "status": "mapped", "id_mismatch": id_mismatch, "source": source}
    return {"path": None, "status": "identity_mismatch" if mismatch else "unmapped", "id_mismatch": False}
