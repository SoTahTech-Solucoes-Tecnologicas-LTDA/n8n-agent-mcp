from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common.file_lock import atomic_write_text
from common.project_config import load_project_config
from common.text import compile_user_regex


CLOUD_SCOPE_RELATIVE = Path(".n8n-agent/cloud-scope.json")
SCOPE_MODES = {"manifest", "all"}

DEFAULT_CLOUD_SCOPE: dict[str, Any] = {
    "version": 1,
    "mode": "manifest",
    "tags": [],
    "nameRegex": None,
    "workflowIds": [],
    "includeInactive": True,
}


def cloud_scope_path(root: Path) -> Path:
    # Sem resolver links: um cloud-scope.json que aponte para fora do projeto é recusado na leitura/escrita.
    return root.resolve() / CLOUD_SCOPE_RELATIVE


def _confined_scope_path(root: Path) -> Path:
    from common.fs import confined_path
    return confined_path(root, CLOUD_SCOPE_RELATIVE, label=CLOUD_SCOPE_RELATIVE.as_posix())


def _dedupe_text(values: Any) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    if not isinstance(values, list):
        return result
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def normalize_cloud_scope(value: dict[str, Any] | None) -> dict[str, Any]:
    data = dict(DEFAULT_CLOUD_SCOPE)
    if isinstance(value, dict):  # só chaves conhecidas: o arquivo nunca ecoa conteúdo alheio
        data.update({key: item for key, item in value.items() if key in DEFAULT_CLOUD_SCOPE or key in ("name_regex", "workflow_ids")})
    mode = str(data.get("mode") or "manifest").strip()
    if mode not in SCOPE_MODES:
        mode = "manifest"
    name_regex = data.get("nameRegex") or data.get("name_regex")
    data["version"] = int(data.get("version") or 1)
    data["mode"] = mode
    data["tags"] = _dedupe_text(data.get("tags"))
    data["workflowIds"] = _dedupe_text(data.get("workflowIds") or data.get("workflow_ids"))
    data["nameRegex"] = str(name_regex).strip() if name_regex else None
    data["includeInactive"] = bool(data.get("includeInactive", True))
    for legacy_key in ("name_regex", "workflow_ids"):
        data.pop(legacy_key, None)
    return data


def _merge_scope(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = dict(left)
    for key, value in right.items():
        if key in {"tags", "workflowIds"}:
            merged[key] = _dedupe_text([*merged.get(key, []), *(value if isinstance(value, list) else [])])
            continue
        if value is not None:
            merged[key] = value
    return normalize_cloud_scope(merged)


def load_cloud_scope(root: Path, config: dict[str, Any] | None = None) -> dict[str, Any]:
    root = root.resolve()
    data = config or load_project_config(root)
    scope = normalize_cloud_scope(data.get("cloudScope") if isinstance(data.get("cloudScope"), dict) else None)
    source = "defaults"
    for key, label in (("_configFile", "n8n-agent.json"), ("_localConfigFile", "local config")):
        config_path = data.get(key)
        if not config_path:
            continue
        try:
            raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(raw, dict) and isinstance(raw.get("cloudScope"), dict):
            source = label
    from common.fs import read_confined_text
    path = cloud_scope_path(root)
    file_exists = path.exists() or path.is_symlink()
    if file_exists:
        file_scope = json.loads(read_confined_text(root, _confined_scope_path(root)))
        scope = _merge_scope(scope, file_scope if isinstance(file_scope, dict) else {})
        source = CLOUD_SCOPE_RELATIVE.as_posix()
    return {
        "scope": scope,
        "path": path,
        "file_exists": file_exists,
        "source": source,
        "selectors": scope_selector_count(scope),
        "empty": scope_is_empty(scope),
    }


def write_cloud_scope(root: Path, scope: dict[str, Any]) -> Path:
    # Atômico; quem lê-modifica-grava o escopo segura file_lock.root_lock. Nunca grava por link para fora do projeto.
    path = _confined_scope_path(root)
    atomic_write_text(path, json.dumps(normalize_cloud_scope(scope), ensure_ascii=False, indent=2) + "\n")
    return path


def scope_selector_count(scope: dict[str, Any]) -> int:
    normalized = normalize_cloud_scope(scope)
    return (
        len(normalized.get("workflowIds") or [])
        + len(normalized.get("tags") or [])
        + (1 if normalized.get("nameRegex") else 0)
    )


def scope_is_empty(scope: dict[str, Any]) -> bool:
    normalized = normalize_cloud_scope(scope)
    return normalized.get("mode") != "all" and scope_selector_count(normalized) == 0


def tag_names(workflow: dict[str, Any]) -> list[str]:
    tags = workflow.get("tags")
    if not isinstance(tags, list):
        return []
    names: list[str] = []
    for tag in tags:
        if isinstance(tag, dict):
            value = tag.get("name") or tag.get("id")
        else:
            value = tag
        if value:
            names.append(str(value))
    return names


def workflow_matches_scope(
    workflow: dict[str, Any],
    scope: dict[str, Any],
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> bool:
    normalized = normalize_cloud_scope(scope)
    if not normalized.get("includeInactive", True) and workflow.get("active") is not True:
        return False
    if normalized.get("mode") == "all":
        return True

    workflow_id = str(workflow.get("id") or "")
    if workflow_id and workflow_id in set(normalized.get("workflowIds") or []):
        return True

    wanted_tags = set(normalized.get("tags") or [])
    if wanted_tags and wanted_tags.intersection(tag_names(workflow)):
        return True

    regex = compile_user_regex(normalized.get("nameRegex"), field="cloudScope.nameRegex", warnings=warnings)
    if regex and regex.search(str(workflow.get("name") or "")):
        return True

    return False


def filter_workflows_by_scope(
    workflows: list[dict[str, Any]],
    scope: dict[str, Any],
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    return [workflow for workflow in workflows if workflow_matches_scope(workflow, scope, warnings=warnings)]


def scope_status_payload(
    root: Path,
    *,
    enabled: bool,
    total_remote: int | None = None,
    matched: int | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    loaded = load_cloud_scope(root, config)
    scope = loaded["scope"]
    payload: dict[str, Any] = {
        "enabled": enabled,
        "mode": scope.get("mode"),
        "source": loaded.get("source"),
        "file": loaded.get("path"),
        "file_exists": loaded.get("file_exists"),
        "selectors": loaded.get("selectors"),
        "empty": loaded.get("empty"),
        "workflowIds": list(scope.get("workflowIds") or []),
        "tags": list(scope.get("tags") or []),
        "nameRegex": scope.get("nameRegex"),
        "includeInactive": bool(scope.get("includeInactive", True)),
    }
    if total_remote is not None:
        payload["remote_total"] = total_remote
    if matched is not None:
        payload["matched"] = matched
    return payload
