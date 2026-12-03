"""Bounded public-API pagination with explicit completeness.

A page cap, malformed page, repeated cursor or transport error never means complete.
Consumers requiring an exhaustive catalogue must check ``complete``.
"""
from __future__ import annotations

from typing import Any

from common.api import N8nApiError, requests

TRANSPORT_ERRORS = (N8nApiError, PermissionError, TimeoutError, OSError)
if requests is not None:
    TRANSPORT_ERRORS += (requests.exceptions.RequestException,)


def collect_pages(client: Any, endpoint: str, *, params: dict[str, Any] | None = None,
                  mode: str = "auto", max_pages: int = 1000) -> dict[str, Any]:
    if mode not in {"auto", "cursor", "offset"}:
        raise ValueError("pagination mode must be auto, cursor or offset")
    if max_pages < 1:
        raise ValueError("max_pages must be positive")
    if mode == "auto":
        mode = "offset" if endpoint.rstrip("/").endswith("/folders") else "cursor"
    query = dict(params or {})
    if mode == "cursor" and any(key in query for key in ("skip", "take")):
        raise ValueError("skip/take require offset pagination")
    if mode == "offset" and any(key in query for key in ("cursor", "limit")):
        raise ValueError("cursor/limit require cursor pagination")
    if mode == "offset":
        try:
            skip, take = int(query.get("skip", 0)), int(query.get("take", 100))
        except (TypeError, ValueError) as exc:
            raise ValueError("skip/take must be integers") from exc
        if skip < 0 or take < 1:
            raise ValueError("skip must be nonnegative and take positive")
        query.update(skip=skip, take=take)
    result: dict[str, Any] = {
        "data": [], "collected": 0, "complete": False,
        "pagination": {"mode": mode, "pages": 0, "max_pages": max_pages, "reason": "page_limit"},
    }
    if mode == "cursor" and query.get("cursor"):
        result["nextCursor"] = query["cursor"]
        result["pagination"]["starts_at_cursor"] = True
    if mode == "offset":
        result["nextSkip"] = query["skip"]
        result["pagination"]["starts_at_skip"] = query["skip"]
    seen = {str(query["cursor"])} if query.get("cursor") else set()
    for _ in range(max_pages):
        try:
            response = client.get(endpoint, params=dict(query))
        except TRANSPORT_ERRORS:
            # Do not echo server bodies: they can contain credential or operational data.
            result["pagination"]["reason"] = "request_failed"
            break
        result["pagination"]["pages"] += 1
        if not isinstance(response, dict) or not isinstance(response.get("data"), list):
            result["pagination"]["reason"] = "invalid_page"
            break
        items = response["data"]
        result["data"].extend(items)
        result["collected"] = len(result["data"])
        if mode == "cursor":
            if "nextCursor" not in response:
                # The public cursor contract includes this field even on its final page.
                result["pagination"]["reason"] = "missing_cursor_metadata"
                break
            cursor = response["nextCursor"]
            if cursor is None or cursor == "":
                result["complete"] = True
                break
            if not isinstance(cursor, str):
                result["pagination"]["reason"] = "invalid_cursor"
                break
            result["nextCursor"] = cursor
            if cursor in seen:
                result["pagination"]["reason"] = "repeated_cursor"
                break
            seen.add(cursor)
            query["cursor"] = cursor
        else:
            count = response.get("count")
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                result["pagination"]["reason"] = "missing_count_metadata"
                break
            result["nextSkip"] = query["skip"] + len(items)
            previous_total = result["pagination"].get("total")
            result["pagination"]["total"] = count
            if previous_total is not None and previous_total != count:
                result["pagination"]["reason"] = "inconsistent_count"
                break
            skip = query["skip"] + len(items)
            if skip >= count:
                result["complete"] = True
                break
            result["nextSkip"] = skip
            if not items:
                result["pagination"]["reason"] = "empty_page_before_total"
                break
            query["skip"] = skip
    if result["complete"]:
        result["pagination"]["reason"] = "exhausted"
        result.pop("nextCursor", None)
        result.pop("nextSkip", None)
    return result
