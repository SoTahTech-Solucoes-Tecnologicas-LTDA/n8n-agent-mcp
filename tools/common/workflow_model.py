"""Distinct read, comparison and public write representations.

The default write contract follows the public workflow DTOs examined for 2.50.6.
Server-advertised properties can extend it, but readonly fields never become writes.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

READ_ONLY = frozenset({"id", "versionId", "activeVersionId", "activeVersion", "active", "isArchived",
                       "triggerCount", "versionCounter", "sourceWorkflowId", "createdAt", "updatedAt",
                       "meta", "tags", "parentFolder", "shared", "projectId", "publicationStatus", "readiness"})
WRITE_FIELDS = frozenset({"name", "description", "nodes", "connections", "settings", "staticData",
                          "pinData", "nodeGroups", "parentFolderId"})
IGNORED_SETTINGS = frozenset({"binaryMode", "engineType", "credentialResolverId"})
NODE_READ_ONLY = frozenset({"createdAt", "updatedAt", "extendsCredential"})


def canonical_workflow(data: dict[str, Any]) -> dict[str, Any]:
    """Compare editable content without losing unknown node parameters/extensions."""
    result = copy.deepcopy({key: value for key, value in data.items() if key not in READ_ONLY})
    result["settings"] = result.get("settings") or {}
    for key in IGNORED_SETTINGS:
        result["settings"].pop(key, None)
    if result.get("description") is None:
        result.pop("description", None)
    for node in result.get("nodes") or []:
        if isinstance(node, dict):
            for key in NODE_READ_ONLY:
                node.pop(key, None)
    return result


def workflow_hash(data: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(canonical_workflow(data), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _write_dto(data: dict[str, Any], *, create: bool, schema: dict[str, Any] | None) -> dict[str, Any]:
    canonical = canonical_workflow(data)
    properties = (schema or {}).get("properties", {})
    supported = WRITE_FIELDS | ({"projectId"} if create else set())
    supported |= {key for key, definition in properties.items()
                  if isinstance(definition, dict) and not definition.get("readOnly") and key not in READ_ONLY}
    unknown = set(canonical) - supported
    if unknown:
        raise ValueError("Workflow fields require an advertised write schema: " + ", ".join(sorted(unknown)))
    result = {key: value for key, value in canonical.items() if key in supported}
    if create and data.get("projectId") is not None:
        result["projectId"] = str(data["projectId"])
    if isinstance(schema, dict):
        denied = {key for key in result if isinstance(properties.get(key), dict) and properties[key].get("readOnly")}
        if schema.get("additionalProperties") is False:
            denied |= set(result) - set(properties)
        if denied:
            raise ValueError("Selected server does not advertise writable fields: " + ", ".join(sorted(denied)))
    # Folder moves are explicit via parentFolderId; never infer from a GET parentFolder object.
    if "parentFolderId" not in data:
        result.pop("parentFolderId", None)
    return result


def create_workflow_dto(data: dict[str, Any], schema: dict[str, Any] | None = None) -> dict[str, Any]:
    return _write_dto(data, create=True, schema=schema)


def update_workflow_dto(data: dict[str, Any], schema: dict[str, Any] | None = None) -> dict[str, Any]:
    return _write_dto(data, create=False, schema=schema)


def publication_status(data: dict[str, Any]) -> dict[str, Any]:
    active_id = data.get("activeVersionId")
    published = bool(active_id) if "activeVersionId" in data else bool(data.get("active"))
    service = data.get("publicationStatus")
    states = {"in_progress", "published", "partial", "failed", "not_published"}
    service = service if isinstance(service, dict) else {}
    reported = {key: service.get(key) for key in ("status", "liveVersionId", "pendingVersionId", "versionId") if key in service}
    triggers = service.get("triggers") or []
    reported["triggers_activated"] = sum(1 for item in triggers if isinstance(item, dict) and item.get("status") == "activated")
    reported["triggers_failed"] = sum(1 for item in triggers if isinstance(item, dict) and item.get("status") == "failed")
    readiness = service.get("status") if service.get("status") in states else "unknown"
    return {"reported_publication_status": reported if service else None, "draft_version_id": data.get("versionId"), "published_version_id": active_id,
            "published": published, "has_unpublished_changes": bool(active_id and active_id != data.get("versionId")),
            "readiness": readiness,
            "readiness_diagnostic": "Reported by publication service; no webhook execution performed." if readiness != "unknown" else "Publication state does not verify webhook or trigger readiness."}
