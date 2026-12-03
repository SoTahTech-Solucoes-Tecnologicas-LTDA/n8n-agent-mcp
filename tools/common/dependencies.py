"""Dependency pagination preserves inaccessible references as explicit pending work."""
from __future__ import annotations

from typing import Any

from common.pagination import collect_pages


def collect_dependencies(client: Any, endpoint: str, *, params: dict[str, Any] | None = None,
                         max_pages: int = 1000) -> dict[str, Any]:
    inaccessible: list[int | None] = []

    class DependencyPages:
        def get(self, endpoint: str, **kwargs: Any) -> Any:
            response = client.get(endpoint, **kwargs)
            count = response.get("inaccessibleCount") if isinstance(response, dict) else None
            inaccessible.append(count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None)
            return response

    result = collect_pages(DependencyPages(), endpoint, params=params, max_pages=max_pages)
    result["accessible_complete"] = result["complete"]
    known = bool(inaccessible) and all(count is not None for count in inaccessible)
    result["inaccessibleCount"] = max(inaccessible) if known else None
    if not known or result["inaccessibleCount"]:
        result["complete"] = False
        if result["accessible_complete"]:
            result["pagination"]["reason"] = "inaccessible_dependencies" if known else "missing_access_metadata"
    # Public references only. Never propagate credential values or operational rows.
    items = result["data"]
    valid = [item for item in items if isinstance(item, dict) and all(isinstance(item.get(key), str) for key in ("type", "id", "name"))]
    result["data"] = [{key: item[key] for key in ("type", "id", "name", "projectId") if key in item and isinstance(item[key], str)} for item in valid]
    if len(valid) != len(items):
        result["complete"] = False
        result["accessible_complete"] = False
        result["pagination"]["reason"] = "invalid_dependency_reference"
    return result
