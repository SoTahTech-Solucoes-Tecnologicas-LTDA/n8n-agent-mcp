"""Explicit manual runs, read-only version inspection and safe draft rollback."""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.capabilities import capability_state, discover_capabilities, request_schema
from common.cli import add_common_output_args
from common.dependencies import collect_dependencies
from common.execution_model import execution_metadata
from common.operational_io import emit_operational_result, read_object_input, validate_operational_output
from common.pagination import TRANSPORT_ERRORS, collect_pages
from common.project_config import require_project_root
from common.remote_scope import selected_workflow_context, validate_selected_detail
from common.workflow_model import canonical_workflow, publication_status, update_workflow_dto, workflow_hash
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error
from n8n_cloud.workflow_write import discover_write_contract, reconcile_save
from n8n_local._shared import project_root

ACTIONS = ("run", "watch", "history", "version", "dependencies", "rollback")
# History name/description label the version; they are not workflow content.
RESTORE_FIELDS = ("nodes", "connections", "nodeGroups", "settings")


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(label + " is required.")
    return quote(value, safe="")


def workflow_dependencies(client: Any, workflow_id: str, *, params: dict[str, Any] | None = None,
                          max_pages: int = 1000) -> dict[str, Any]:
    return collect_dependencies(client, f"/workflows/{_id(workflow_id, 'workflow_id')}/dependencies", params=params, max_pages=max_pages)


def diagnose_references(workflow: dict[str, Any], dependencies: dict[str, Any]) -> dict[str, Any]:
    """Resolve explicit portable IDs against accessible dependencies, never evaluate expressions."""
    expected: set[tuple[str, str]] = set()
    dynamic = 0
    def reference(kind: str, value: Any) -> None:
        nonlocal dynamic
        if isinstance(value, dict):
            value = value.get("value")
        if isinstance(value, str) and value:
            if "{{" in value or value.startswith("="):
                dynamic += 1
            else:
                expected.add((kind, value))
    settings = workflow.get("settings")
    if isinstance(settings, dict):
        reference("errorWorkflow", settings.get("errorWorkflow"))
    for node in workflow.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        credentials = node.get("credentials")
        if isinstance(credentials, dict):
            for value in credentials.values():
                if isinstance(value, dict):
                    reference("credential", value.get("id"))
        parameters = node.get("parameters")
        if isinstance(parameters, dict):
            if node.get("type") == "n8n-nodes-base.executeWorkflow":
                reference("subWorkflow", parameters.get("workflowId"))
            if node.get("type") == "n8n-nodes-base.dataTable":
                reference("dataTable", parameters.get("dataTableId"))
    accessible = {(item["type"], item["id"]) for item in dependencies.get("data", []) if isinstance(item, dict) and all(isinstance(item.get(key), str) for key in ("type", "id"))}
    pending = [{"type": kind, "id": identifier, "state": "unresolved", "reason": "not_in_accessible_dependencies"}
               for kind, identifier in sorted(expected - accessible)]
    tables = [{"id": identifier, "action": "cloud data-tables schema-export", "schema_only": True}
              for kind, identifier in sorted(accessible) if kind == "dataTable" and isinstance(identifier, str)]
    return {"explicit_references_checked": len(expected), "pending": pending, "dynamic_references_not_evaluated": dynamic,
            "dependency_catalog_complete": dependencies.get("complete", False), "schema_export_candidates": tables,
            "diagnostic": "An unresolved ID may be inaccessible, absent or omitted by an incomplete catalogue; it is never proof of deletion. Only explicit built-in references are inspected. Secret values and table rows are not inspected or migrated."}


def _capability(report: dict[str, Any], method: str, endpoint: str) -> dict[str, Any] | None:
    state = capability_state(report, method, endpoint)
    if state != "supported":
        return {"ok": False, "blocked": True, "reason": "capability_not_advertised" if state == "not_advertised" else "capability_unknown",
                "capability": state, "discovery_status": report.get("status"),
                "diagnostic": "This operation requires its public endpoint in discovery; scopes, project permissions and license remain operation-specific."}
    return None


def _safe_failure(exc: BaseException) -> dict[str, Any]:
    status = getattr(exc, "status_code", None)
    return {"code": "request_failed", "http_status": status if isinstance(status, int) else None,
            "diagnostic": "Request failed; server body and operational data omitted."}


def _version_metadata(version: Any) -> dict[str, Any]:
    if not isinstance(version, dict):
        raise ValueError("Version response must be an object.")
    metadata = {key: version[key] for key in ("versionId", "workflowId", "createdAt", "updatedAt", "autosaved")
                if key in version and (version[key] is None or isinstance(version[key], (str, bool)))}
    for field in ("name", "description"):
        if field in version and (version[field] is None or isinstance(version[field], str)):
            metadata["named_version_" + field] = version[field]
    return metadata


def watch_execution(client: Any, execution_id: str, *, wait_timeout: float = 60, poll_interval: float = 1,
                    include_data: bool = False, cancel_event: Any = None) -> dict[str, Any]:
    """Cancel only local observation. A daemon read respects the local deadline even during slow GET/retries."""
    endpoint = f"/executions/{_id(execution_id, 'execution_id')}"
    if not math.isfinite(wait_timeout) or wait_timeout <= 0 or not math.isfinite(poll_interval) or poll_interval < 0:
        raise ValueError("wait-timeout must be positive and poll-interval nonnegative, both finite.")
    deadline = time.monotonic() + wait_timeout
    result: dict[str, Any] = {"ok": False, "executionId": execution_id, "state": "watching", "remote_cancel_requested": False,
                              "diagnostic": "Local cancellation/timeout does not stop the remote workflow."}
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                result.update(state="local_cancelled", local_cancelled=True)
                return result
            if time.monotonic() >= deadline:
                result.update(state="timeout", timed_out=True)
                return result
            completed = threading.Event()
            observation: dict[str, Any] = {}
            def read() -> None:
                try:
                    observation["data"] = client.get(endpoint, params={"includeData": "true" if include_data else "false"})
                except BaseException as exc:
                    observation["error"] = exc
                finally:
                    completed.set()
            threading.Thread(target=read, daemon=True, name="n8n-execution-observation").start()
            while not completed.wait(min(0.05, max(0, deadline - time.monotonic()))):
                if cancel_event is not None and cancel_event.is_set():
                    result.update(state="local_cancelled", local_cancelled=True)
                    return result
                if time.monotonic() >= deadline:
                    result.update(state="timeout", timed_out=True)
                    return result
            if "error" in observation:
                result.update(state="observation_failed", error=_safe_failure(observation["error"]))
                return result
            data = observation["data"]
            if not isinstance(data, dict) or data.get("id") != execution_id:
                result.update(state="invalid_response", reason="execution_id_mismatch")
                return result
            try:
                metadata = execution_metadata(data)
            except ValueError:
                result.update(state="invalid_response")
                return result
            result["execution"] = metadata
            if include_data:
                result["detail"] = data
            if metadata["terminal"]:
                result.update(state="terminal", ok=metadata["outcome"] == "success")
                return result
            if cancel_event is not None:
                cancel_event.wait(min(poll_interval, max(0, deadline - time.monotonic())))
            else:
                time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
    except KeyboardInterrupt:
        result.update(state="local_cancelled", local_cancelled=True)
        return result


def run_workflow(client: Any, workflow_id: str, *, destination_node: str, mode: str = "inclusive",
                 run_data: dict[str, Any] | None = None, dirty_node_names: list[str] | None = None,
                 report: dict[str, Any] | None = None, expected_version_id: str | None = None,
                 root: Path | None = None, profile: str | None = None) -> dict[str, Any]:
    endpoint = f"/workflows/{_id(workflow_id, 'workflow_id')}/run"
    if not isinstance(destination_node, str) or not destination_node.strip() or mode not in {"inclusive", "exclusive"}:
        raise ValueError("destination-node and mode inclusive/exclusive are required.")
    if run_data is not None and not isinstance(run_data, dict):
        raise ValueError("runData must be an object.")
    if dirty_node_names is not None and (not isinstance(dirty_node_names, list) or any(not isinstance(name, str) for name in dirty_node_names)):
        raise ValueError("dirtyNodeNames must be an array of strings.")
    report = report if report is not None else discover_capabilities(client)
    blocked = _capability(report, "POST", endpoint)
    if blocked:
        return blocked
    body: dict[str, Any] = {"runData": run_data or {}, "destinationNode": {"nodeName": destination_node, "mode": mode}}
    if dirty_node_names:
        body["dirtyNodeNames"] = dirty_node_names
    schema = request_schema(report, "POST", endpoint)
    if schema:
        from jsonschema import Draft202012Validator
        # Discovery schemas are self-contained; reject refs rather than fetching remote documents.
        def has_ref(value: Any) -> bool:
            return isinstance(value, dict) and ("$ref" in value or any(has_ref(v) for v in value.values())) or isinstance(value, list) and any(has_ref(v) for v in value)
        if has_ref(schema):
            return {"ok": False, "blocked": True, "reason": "unresolved_run_schema"}
        try:
            valid = Draft202012Validator(schema).is_valid(body)
        except Exception:
            valid = False
        if not valid:
            return {"ok": False, "blocked": True, "reason": "run_contract_mismatch"}
    selection = selected_workflow_context(client, root, workflow_id, profile=profile) if root is not None else None
    current = client.get(f"/workflows/{_id(workflow_id, 'workflow_id')}")
    if not isinstance(current, dict) or not any(isinstance(node, dict) and node.get("name") == destination_node for node in current.get("nodes", [])):
        return {"ok": False, "blocked": True, "reason": "destination_node_not_found"}
    validate_selected_detail(current, selection)
    if expected_version_id and current.get("versionId") != expected_version_id:
        return {"ok": False, "blocked": True, "reason": "remote_version_changed", "publication": publication_status(current)}
    result: dict[str, Any] = {"ok": False, "operation": "run", "workflowId": workflow_id, "state": "unknown",
                              "publication": publication_status(current), "runs": "latest_saved_draft", "observed_draft_version_id": current.get("versionId"),
                              "concurrency": "The API executes the saved head; it offers no atomic version precondition for run."}
    try:
        response = client.post(endpoint, json=body)
    except TRANSPORT_ERRORS as exc:
        # A lost response cannot be matched safely to an execution by name/time. Never repeat POST.
        result.update(error=_safe_failure(exc), retry_safe=False,
                      diagnostic="Execution may have started. Inspect execution history before any deliberate retry.")
        return result
    execution_id = response.get("executionId") if isinstance(response, dict) else None
    if not isinstance(execution_id, str) or not execution_id.strip():
        result.update(reason="missing_execution_id", retry_safe=False)
        return result
    result.update(ok=True, state="started", executionId=execution_id)
    return result


def rollback_version(client: Any, workflow_id: str, version_id: str, *, expected_version_id: str,
                     root: Path | None = None, profile: str | None = None) -> dict[str, Any]:
    endpoint = f"/workflows/{_id(workflow_id, 'workflow_id')}"
    version_endpoint = endpoint + f"/versions/{_id(version_id, 'version_id')}"
    contract = discover_write_contract(client, root=root, profile=profile)
    for method, path in (("GET", version_endpoint), ("PUT", endpoint)):
        blocked = _capability(contract["report"], method, path)
        if blocked:
            return blocked
    selection = selected_workflow_context(client, root, workflow_id, profile=profile) if root is not None else None
    current = client.get(endpoint)
    if not isinstance(current, dict) or not isinstance(current.get("versionId"), str):
        return {"ok": False, "blocked": True, "reason": "current_version_unverifiable"}
    validate_selected_detail(current, selection)
    if not expected_version_id or current["versionId"] != expected_version_id:
        return {"ok": False, "blocked": True, "reason": "remote_version_changed", "publication": publication_status(current)}
    before = publication_status(current)
    if before["published"] and not contract["draft_parameter"]:
        return {"ok": False, "blocked": True, "reason": "safe_draft_save_not_proven", "publication": before}
    version = client.get(version_endpoint)
    if not isinstance(version, dict) or version.get("versionId") != version_id or version.get("workflowId", workflow_id) != workflow_id:
        return {"ok": False, "blocked": True, "reason": "selected_version_unverifiable"}
    if not isinstance(version.get("nodes"), list) or not isinstance(version.get("connections"), dict):
        return {"ok": False, "blocked": True, "reason": "version_content_unavailable"}
    intended = canonical_workflow(current)
    intended.pop("parentFolderId", None)  # Rollback never moves a workflow.
    restored = []
    preserved = ["name", "description"]
    for field in RESTORE_FIELDS:
        if field in version and version[field] is not None:
            intended[field] = copy.deepcopy(version[field])
            restored.append(field)
        else:
            preserved.append(field)
    payload = update_workflow_dto(intended, request_schema(contract["report"], "PUT", endpoint))
    # Verify the observation used to construct this partial historical restore immediately before save.
    latest = client.get(endpoint)
    if not isinstance(latest, dict) or latest.get("versionId") != expected_version_id or workflow_hash(latest) != workflow_hash(current) or publication_status(latest) != before:
        return {"ok": False, "blocked": True, "reason": "remote_diverged_before_save"}
    validate_selected_detail(latest, selection)
    mutation_error = None
    try:
        client.put(endpoint, json=payload, **({"params": {"publishIfActive": "false"}} if contract["draft_parameter"] else {}))
    except TRANSPORT_ERRORS as exc:
        mutation_error = _safe_failure(exc)
    observed, state = reconcile_save(client, workflow_id, payload)
    after = publication_status(observed) if isinstance(observed, dict) else {"state": "unknown"}
    publication_unchanged = isinstance(observed, dict) and before["published"] == after["published"] and before["published_version_id"] == after["published_version_id"]
    result = {"ok": state == "saved" and publication_unchanged and mutation_error is None,
              "operation": "rollback", "workflowId": workflow_id, "selected_version_id": version_id,
              "selected_version": _version_metadata(version),
              "draft_state": state, "publication": after, "publication_before": before,
              "publication_unchanged": publication_unchanged, "published_by_this_operation": False,
              "restored_fields": restored, "preserved_current_fields": preserved,
              "operational_fields": "Preserved from current workflow; never restored from history.",
              "partial": bool(mutation_error or state != "saved" or not publication_unchanged),
              "concurrency": "Expected version and content checked before save; no atomic CAS. Inspect the resulting draft before publishing.",
              "limitation": "Only returned historical content fields are restored. Version name/description are labels; workflow name/description stay current. Missing/null content retains current values; this is not a full historical snapshot restore."}
    if mutation_error:
        result["error"] = mutation_error
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Execução explícita, versões, dependências e rollback para rascunho pela API pública.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--workflow-id")
    parser.add_argument("--execution-id")
    parser.add_argument("--version-id")
    parser.add_argument("--expected-version-id", help="Versão editada observada: obrigatória no rollback, preflight opcional no run (sem CAS).")
    parser.add_argument("--destination-node")
    parser.add_argument("--mode", choices=("inclusive", "exclusive"), default="inclusive")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--run-data-file")
    inputs.add_argument("--run-data-stdin", action="store_true")
    inputs.add_argument("--run-data-env", help="Nome de variável com runData JSON; o valor não entra nos argumentos.")
    parser.add_argument("--dirty-node", action="append", default=[])
    parser.add_argument("--wait", action="store_true", help="Acompanha a execução iniciada; cancelar só interrompe a espera local.")
    parser.add_argument("--wait-timeout", type=float, default=60)
    parser.add_argument("--poll-interval", type=float, default=1)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--cursor")
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--include-data", action="store_true", help="Expõe dados operacionais de execução ou conteúdo da versão, explicitamente.")
    parser.add_argument("--export-data", action="store_true", help="Permite output com dados somente fora do projeto.")
    parser.add_argument("--write", action="store_true", help="Autoriza execução ou salvar rollback como rascunho; não publica.")
    parser.add_argument("--dry-run", action="store_true", help="Plano local, sem rede/escritas; não comprova capacidade remota.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = require_project_root(project_root(args), operation="lifecycle")
    action = args.action
    if action == "watch":
        _id(args.execution_id, "execution-id")
    else:
        _id(args.workflow_id, "workflow-id")
    if action in {"version", "rollback"}:
        _id(args.version_id, "version-id")
    if action == "rollback" and not args.expected_version_id:
        raise ValueError("rollback requires --expected-version-id from an observed current draft.")
    if not 1 <= args.limit <= 250 or args.max_pages < 1 or args.max_results < 0:
        raise ValueError("limit must be 1..250, max-pages positive and max-results nonnegative.")
    if not math.isfinite(args.wait_timeout) or args.wait_timeout <= 0 or not math.isfinite(args.poll_interval) or args.poll_interval < 0:
        raise ValueError("wait-timeout must be positive and poll-interval nonnegative, both finite.")
    if action == "run" and not args.destination_node:
        raise ValueError("run requires --destination-node.")
    if action != "run" and (args.run_data_file or args.run_data_stdin or args.run_data_env or args.dirty_node or args.wait):
        raise ValueError("run-data, dirty-node and wait are exclusive to run.")
    if args.include_data and action not in {"watch", "run", "version"}:
        raise ValueError("include-data is available for watch, run --wait or version.")
    if args.include_data and action == "run" and not args.wait:
        raise ValueError("run --include-data requires --wait.")
    validate_operational_output(args, root)
    # Even input is read only on an explicit run request; never echo values in a plan.
    run_data = read_object_input(args, prefix="run_data") if action == "run" else {}
    if args.dry_run:
        return {"ok": True, "action": action, "dry_run": True, "state": "local_plan", "network": False,
                "mutation_planned": action in {"run", "rollback"}, "capability": "not_checked",
                "diagnostic": "Local plan only; no remote readiness, execution or historical content was validated."}
    if action in {"run", "rollback"} and not args.write:
        return {"ok": False, "blocked": True, "reason": "write_required", "network": False}
    client = build_client(args)
    if action == "rollback":
        return rollback_version(client, args.workflow_id, args.version_id, expected_version_id=args.expected_version_id, root=root, profile=args.profile)
    if action == "watch":
        return watch_execution(client, args.execution_id, wait_timeout=args.wait_timeout, poll_interval=args.poll_interval, include_data=args.include_data)
    report = discover_capabilities(client, root=root, profile=args.profile)
    if action == "run":
        result = run_workflow(client, args.workflow_id, destination_node=args.destination_node, mode=args.mode,
                              run_data=run_data, dirty_node_names=args.dirty_node, report=report, expected_version_id=args.expected_version_id,
                              root=root, profile=args.profile)
        if args.wait and result.get("executionId"):
            watch = watch_execution(client, result["executionId"], wait_timeout=args.wait_timeout, poll_interval=args.poll_interval, include_data=args.include_data)
            result.update(observation=watch, ok=watch["ok"])
        return result
    endpoint = f"/workflows/{_id(args.workflow_id, 'workflow-id')}/" + (f"versions/{_id(args.version_id, 'version-id')}" if action == "version" else action)
    blocked = _capability(report, "GET", endpoint)
    if blocked:
        return blocked
    current = client.get(f"/workflows/{_id(args.workflow_id, 'workflow-id')}")
    if not isinstance(current, dict):
        raise ValueError("Workflow response must be an object.")
    result = {"ok": True, "action": action, "workflowId": args.workflow_id, "publication": publication_status(current)}
    if action == "version":
        version = client.get(endpoint)
        result["version"] = _version_metadata(version)
        result["restorable_fields"] = [field for field in RESTORE_FIELDS if field in version and version[field] is not None]
        result["content_omitted"] = not args.include_data
        if args.include_data:
            result["content"] = {field: version[field] for field in RESTORE_FIELDS if field in version}
        return result
    params = {"limit": args.limit, **({"cursor": args.cursor} if args.cursor else {})}
    response = workflow_dependencies(client, args.workflow_id, params=params, max_pages=args.max_pages) if action == "dependencies" else collect_pages(client, endpoint, params=params, max_pages=args.max_pages)
    if action == "history":
        response["data"] = [_version_metadata(version) for version in response["data"]]
    if action == "dependencies":
        result["reference_diagnostics"] = diagnose_references(current, response)
    total = len(response["data"])
    response["data"] = response["data"][:args.max_results]
    response.update(presented=len(response["data"]), presentation_truncated=len(response["data"]) < total)
    result.update(response=response, complete=response["complete"], ok=response["complete"])
    if action == "dependencies":
        result["reference_diagnostic"] = "Accessible references only; inaccessibleCount is pending access, not proof of no dependency. No credentials, table rows or dependent workflow content are exported."
    return result


def render_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_operational_result(args, payload, render_text)
    if not payload.get("ok", True):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
