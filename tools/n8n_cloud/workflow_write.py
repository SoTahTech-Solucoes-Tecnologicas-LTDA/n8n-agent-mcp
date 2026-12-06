"""Verified draft writes and explicit publication; never retry mutations here."""
from __future__ import annotations

import copy
import re
import yaml
from typing import Any

from common.api import N8nApiError
from common.capabilities import capability_state, discover_capabilities, request_schema
from common.remote_scope import selected_workflow_context, validate_selected_detail
from common.workflow_model import publication_status, workflow_hash


def resolve_local_ref(document: dict[str, Any], value: Any) -> dict[str, Any]:
    """Resolve only local JSON pointers; never dereference remote URLs."""
    for _ in range(10):
        if not isinstance(value, dict):
            return {}
        reference = value.get("$ref")
        if not reference:
            return value
        if not str(reference).startswith("#/"):
            return {}
        target: Any = document
        for part in reference[2:].split("/"):
            if not isinstance(target, dict):
                return {}
            target = target.get(part.replace("~1", "/").replace("~0", "~"))
        value = target
    return {}


def discover_write_contract(client: Any, *, root: Any = None, profile: str | None = None) -> dict[str, Any]:
    report = discover_capabilities(client, root=root, profile=profile)
    contract = {"report": report, "draft_parameter": False, "spec": {}}
    spec_url = report.get("specUrl")
    if spec_url:
        try:
            # Relative spec URLs are converted without leaving this connection's API root.
            if str(spec_url).startswith("/api/v1/"):
                spec_url = str(spec_url).removeprefix("/api/v1")
            elif str(spec_url).startswith("/"):
                return contract
            spec = client.get(str(spec_url))
            if isinstance(spec, str):
                spec = yaml.safe_load(spec)
            if isinstance(spec, dict):
                contract["spec"] = spec
                operation = {}
                for path, path_item in spec.get("paths", {}).items():
                    normalized = str(path).removeprefix("/api/v1")
                    if re.fullmatch(r"/workflows/\{[^}]+\}", normalized):
                        path_item = resolve_local_ref(spec, path_item)
                        operation = resolve_local_ref(spec, path_item.get("put", {}))
                        parameters = path_item.get("parameters", []) + operation.get("parameters", [])
                        for param in parameters:
                            param = resolve_local_ref(spec, param)
                            if param.get("in") == "query" and param.get("name") == "publishIfActive":
                                contract["draft_parameter"] = True
        except (N8nApiError, PermissionError, OSError, ValueError, yaml.YAMLError):
            pass
    return contract


def publication(client: Any, workflow_id: str, *, publish: bool, version_id: str | None = None,
                contract: dict[str, Any] | None = None, root: Any = None, profile: str | None = None,
                source_args: Any = None) -> dict[str, Any]:
    if root is not None:
        selection = selected_workflow_context(client, root, workflow_id, profile=profile, args=source_args)
        current = client.get(f"/workflows/{workflow_id}")
        if not isinstance(current, dict) or str(current.get("id")) != str(workflow_id):
            raise ValueError("Workflow read did not confirm publication source; no mutation attempted.")
        validate_selected_detail(current, selection)
    contract = contract or discover_write_contract(client, root=root, profile=profile)
    report = contract["report"]
    action, legacy = ("publish", "activate") if publish else ("unpublish", "deactivate")
    endpoint = f"/workflows/{workflow_id}/{action}"
    route = action
    if capability_state(report, "POST", endpoint) != "supported":
        endpoint = f"/workflows/{workflow_id}/{legacy}"
        route = legacy
        # Legacy public routes are tried only for explicit publication intent.
        if report.get("status") == "supported" and capability_state(report, "POST", endpoint) != "supported":
            raise ValueError(f"Public API does not advertise {action} or {legacy} for this connection.")
    body: dict[str, Any] = {}
    if version_id:
        schema = request_schema(report, "POST", endpoint) or {}
        if "versionId" not in schema.get("properties", {}):
            raise ValueError("Selected-version publication requires an advertised versionId request schema.")
        body["versionId"] = version_id
    mutation_error = None
    try:
        client.post(endpoint, json=body)
    except (N8nApiError, PermissionError, TimeoutError, OSError) as exc:
        mutation_error = str(exc)
    result = {"operation": action, "route": route, "requested_version_id": version_id,
              "publication_confirmed": False, "state": "unknown", "readiness": "unknown"}
    try:
        remote = client.get(f"/workflows/{workflow_id}")
        if not isinstance(remote, dict):
            result["reconciliation_error"] = "Malformed workflow read; publication state unknown."
            return result
        status = publication_status(remote)
        result.update(publication=status, state="verified", observed=remote, readiness=status["readiness"])
        target_version = version_id or remote.get("versionId")
        if publish:
            if "activeVersionId" in remote:
                result["publication_confirmed"] = bool(status["published"] and target_version and status["published_version_id"] == target_version)
            else:
                result["publication_confirmed"] = bool(status["published"] and mutation_error is None)
        else:
            result["publication_confirmed"] = not status["published"]

    except (N8nApiError, PermissionError, TimeoutError, OSError):
        result["reconciliation_error"] = "Publication state could not be read. Do not retry automatically."
    if mutation_error:
        result["error"] = mutation_error
    return result


def reconcile_save(client: Any, workflow_id: str, intended: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    try:
        observed = client.get(f"/workflows/{workflow_id}")
    except (N8nApiError, PermissionError, TimeoutError, OSError):
        return None, "unknown"
    if not isinstance(observed, dict):
        return None, "unknown"
    comparable = preserve_omitted_operational(intended, observed)
    if "nodeGroups" not in comparable and "nodeGroups" in observed:
        comparable["nodeGroups"] = copy.deepcopy(observed["nodeGroups"])
    folder_matches = True
    if "parentFolderId" in comparable:
        expected_folder = comparable.pop("parentFolderId")
        if "parentFolder" in observed:
            actual_folder = (observed.get("parentFolder") or {}).get("id")
        elif "parentFolderId" in observed:
            actual_folder = observed["parentFolderId"]
        else:
            return observed, "unknown"
        folder_matches = expected_folder == actual_folder
    observed_content = {key: value for key, value in observed.items() if key != "parentFolderId"}
    return observed, "saved" if folder_matches and workflow_hash(observed_content) == workflow_hash(comparable) else "different"


def preserve_omitted_operational(data: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(data)
    for key in ("pinData", "staticData"):
        if key not in result and key in remote:
            result[key] = copy.deepcopy(remote[key])
    return result
