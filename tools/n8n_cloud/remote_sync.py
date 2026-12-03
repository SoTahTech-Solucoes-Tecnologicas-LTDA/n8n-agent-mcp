"""Plan/apply local remote-tree synchronization without remote mutations or deletions."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.capabilities import _identity
from common.cli import add_common_output_args, emit_result
from common.cloud_scope import filter_workflows_by_scope, load_cloud_scope
from common.pagination import TRANSPORT_ERRORS
from common.project_config import active_profile, ensure_inside_root, load_project_config
from common.remote_scope import add_remote_args, fetch_selected_workflows, remote_selectors
from common.sync_state import load_state, save_state, sync_content_hash
from common.text import slugify
from common.workflow_model import canonical_workflow
from n8n_cloud._shared import add_cloud_args, build_client, assert_scope_is_safe_for_bulk_write, handle_cloud_error
from n8n_local._shared import project_root, workflows_root


def tree_layout_enabled(root: Path) -> bool:
    return load_project_config(root).get("sync", {}).get("layout") == "remote_tree"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def _segment(name: Any, identity: Any) -> str:
    return f"{(slugify(str(name)) or 'item')[:70]}--{_digest(str(identity))}"


def _file_hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _export(remote: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    data = canonical_workflow(remote)
    ignored = []
    for field in ("pinData", "staticData"):
        if field in data:
            data.pop(field)
            ignored.append(field)
    # Folder placement is synchronized by identity, never echoed from GET to PUT.
    data.pop("parentFolderId", None)
    data.pop("homeProject", None)
    return data, ignored


def _build_sync_plan(root: Path, client: Any, *, profile: str | None = None, selectors: dict[str, Any] | None = None,
                     scope: bool = True, allow_all_scope: bool = False, only_id: str | None = None,
                     force: bool = False, enforce_scope_guard: bool = True) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    config = load_project_config(root)
    profile = active_profile(config, profile)
    selectors = selectors or remote_selectors(root, profile=profile)
    if not selectors.get("projectId"):
        raise ValueError("remote_tree exige projeto remoto explícito em profiles.<profile>.remote.projectId ou --remote-project-id.")
    if scope and not only_id and enforce_scope_guard:
        assert_scope_is_safe_for_bulk_write(root, allow_all_scope=allow_all_scope)
    catalog = fetch_selected_workflows(client, root, profile=profile, selectors=selectors, require_folders=True)
    project = catalog["selectors"]["projectId"]
    identity = _identity(client, profile, root)
    namespace = _digest(identity + ":" + project)
    state = load_state(root, profile)
    previous = state.get("tree_namespaces", {}).get(namespace, {})
    if previous and (previous.get("connection_identity") != identity or previous.get("remote_project_id") != project):
        raise ValueError("Namespace de sync não corresponde à conexão/projeto selecionados.")
    managed = previous.get("workflows", {})
    candidates = catalog["data"]
    if only_id:
        candidates = [f for f in candidates if str(f.get("id")) == str(only_id)]
        if not candidates:
            raise ValueError("Workflow não visível no projeto/pasta/política selecionados; nenhum arquivo removido.")
    elif scope:
        candidates = filter_workflows_by_scope(candidates, load_cloud_scope(root)["scope"])
    folder_by_id = {str(f["id"]): f for f in catalog["folders"]}
    prefix = workflows_root(root) / _segment(profile, profile) / _segment(project, identity + project)
    folder_paths = {}
    def folder_path(folder_id: str) -> Path:
        if folder_id == "0": return Path()
        if folder_id in folder_paths: return folder_paths[folder_id]
        folder = folder_by_id.get(folder_id)
        if folder is None: raise ValueError("Workflow referencia pasta ausente da árvore selecionada.")
        parent = str(folder.get("parentFolderId") or (folder.get("parentFolder") or {}).get("id") or "0")
        path = folder_path(parent) / _segment(folder.get("name"), folder_id)
        folder_paths[folder_id] = path
        return path
    for folder_id in folder_by_id:
        folder_path(folder_id)
    actions, writes = [], []
    desired_paths: set[str] = set()
    occupied = {str(p.relative_to(root)).casefold(): p for p in workflows_root(root).rglob("*.json")} if workflows_root(root).exists() else {}
    complete = True
    for listed in candidates:
        workflow_id = str(listed.get("id") or "")
        record = managed.get(workflow_id)
        if not record:
            legacy = state.get("workflows", {}).get(workflow_id)
            # Preserve C's migration rule: adopt only exact profile+connection, not name.
            if isinstance(legacy, dict) and legacy.get("connection_identity") == identity and legacy.get("remote_project_id") in {None, project}:
                record = legacy
        record = record or {}
        try:
            remote = client.get(f"/workflows/{workflow_id}")
            if not isinstance(remote, dict) or str(remote.get("id")) != workflow_id or "parentFolder" not in remote:
                raise ValueError("GET não confirmou ID e relação parentFolder.")
            evidence_projects = []
            if remote.get("projectId") is not None:
                evidence_projects.append(str(remote["projectId"]))
            if isinstance(remote.get("homeProject"), dict) and remote["homeProject"].get("id"):
                evidence_projects.append(str(remote["homeProject"]["id"]))
            if evidence_projects and any(p != project for p in evidence_projects):
                raise ValueError("Projeto mudou entre catálogo e GET; replaneje.")
            if isinstance(remote.get("shared"), list) and remote["shared"] and not any(str(share.get("projectId")) == project for share in remote["shared"] if isinstance(share, dict)):
                raise ValueError("GET não confirmou vínculo com projeto selecionado; replaneje.")
            folder_id = str((remote.get("parentFolder") or {}).get("id") or "0")
            if "parentFolder" in listed and str((listed.get("parentFolder") or {}).get("id") or "0") != folder_id:
                raise ValueError("Pasta mudou entre catálogo e GET; replaneje.")
            relative_folder = folder_path(folder_id)
            for rule in config.get("sync", {}).get("pathRules", []):
                pattern = rule.get("match") or rule.get("nameRegex")
                if pattern and rule.get("path"):
                    try: matched = re.search(pattern, str(remote.get("name") or ""), re.I)
                    except re.error: matched = str(pattern).casefold() in str(remote.get("name") or "").casefold()
                    if matched:
                        relative_folder = Path(str(rule["path"]))
                        if relative_folder.is_absolute() or ".." in relative_folder.parts:
                            raise ValueError("pathRule deve permanecer relativa dentro do namespace remoto.")
                        break
            target = ensure_inside_root(root, prefix / relative_folder / (_segment(remote.get("name"), workflow_id) + ".json"), label="remote-tree target")
            payload, ignored = _export(remote)
            source = ensure_inside_root(root, root / record["file"], label="remote-tree source") if record.get("file") else None
            target_key = str(target.relative_to(root)).casefold()
            conflict = None
            if target_key in desired_paths:
                conflict = "path_collision"
            desired_paths.add(target_key)
            occupant = occupied.get(target_key)
            if occupant is not None and (source is None or occupant.resolve() != source.resolve()):
                # Recover a previous write that completed before state persistence.
                recovered = source is not None and not source.exists() and json.loads(occupant.read_text(encoding="utf-8")) == payload
                if not recovered:
                    conflict = "target_occupied"
            if source is not None and source.exists():
                local_data = json.loads(source.read_text(encoding="utf-8"))
                if record.get("local_hash") and sync_content_hash(local_data) != record["local_hash"] and not force:
                    conflict = "local_modified"
            elif source is not None and not target.exists():
                conflict = "managed_source_missing"
            action = "create" if not record else "update"
            changes = []
            if source is not None:
                changes = (["rename"] if record.get("name") != remote.get("name") else []) + (["move"] if source.parent != target.parent else [])
                if changes:
                    action = "move" if "move" in changes else "rename"
            if record and not changes and source == target and source.exists() and json.loads(source.read_text(encoding="utf-8")) == payload:
                action = "unchanged"
            item = {"id": workflow_id, "name": remote.get("name"), "action": "conflict" if conflict else action,
                    "changes": changes, "from": source.relative_to(root).as_posix() if source else None,
                    "to": target.relative_to(root).as_posix(), "folder_id": folder_id, "conflict": conflict}
            actions.append(item)
            writes.append({"item": item, "target": target, "source": source, "source_hash": _file_hash(source) if source else None,
                           "target_hash": _file_hash(target), "payload": payload, "record": {
                "id": workflow_id, "name": remote.get("name"), "file": item["to"], "remote_folder_id": folder_id,
                "remote_project_id": project, "connection_identity": identity, "ignored_operational_fields": ignored,
                "remote_hash": sync_content_hash(remote, ignored), "local_hash": sync_content_hash(payload), "remote_updatedAt": remote.get("updatedAt")}})
        except (ValueError, OSError, *TRANSPORT_ERRORS):
            complete = False
            actions.append({"id": workflow_id, "action": "unknown", "diagnostic": "Leitura/caminho/árvore não comprovado; nenhuma exclusão inferida."})
    visible = {str(f.get("id")) for f in candidates}
    if not only_id:
        actions.extend({"id": wid, "action": "out_of_scope", "from": record.get("file"), "retained": True}
                       for wid, record in managed.items() if wid not in visible)
    metadata = {"connection_identity": identity, "remote_project_id": project, "profile": profile,
                "folders": {fid: {"id": fid, "name": f.get("name"), "parentFolderId": f.get("parentFolderId"), "path": folder_paths[fid].as_posix()} for fid, f in folder_by_id.items()}}
    report = {"namespace": namespace, "profile": profile, "remote_project_id": project, "selectors": catalog["selectors"],
              "actions": actions, "complete": complete, "conflicts": sum(a["action"] == "conflict" for a in actions),
              "dry_run_kind": "remote_read_local_plan", "deletions": 0, "written": 0, "partial": False}
    return report, writes, metadata


def build_sync_plan(root: Path, client: Any, **kwargs: Any) -> dict[str, Any]:
    """Public report only; workflow payloads/operational data never escape in a plan."""
    return _build_sync_plan(root, client, **kwargs)[0]


def sync_remote_tree(root: Path, client: Any, *, write: bool = False, **kwargs: Any) -> dict[str, Any]:
    report, writes, metadata = _build_sync_plan(root, client, **kwargs)
    report["dry_run"] = not write
    if not write or not report["complete"] or report["conflicts"]:
        report["blocked"] = bool(write and (not report["complete"] or report["conflicts"]))
        return report
    state = load_state(root, report["profile"])
    namespace = state.setdefault("tree_namespaces", {}).setdefault(report["namespace"], {"workflows": {}})
    namespace.update(metadata)
    for entry in writes:
        item, target, source = entry["item"], entry["target"], entry["source"]
        try:
            if source is not None and _file_hash(source) != entry["source_hash"] or _file_hash(target) != entry["target_hash"]:
                item.update(action="conflict", conflict="local_changed_after_plan")
                report["partial"] = True
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".n8n-sync-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(entry["payload"], stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                os.replace(temporary, target)
            finally:
                if os.path.exists(temporary): os.unlink(temporary)
            namespace.setdefault("workflows", {})[item["id"]] = entry["record"]
            state.setdefault("workflows", {})[item["id"]] = entry["record"]
            save_state(root, state, report["profile"])
            if source is not None and source != target and source.exists():
                if _file_hash(source) != entry["source_hash"]:
                    item.update(action="conflict", conflict="source_changed_after_write", source_retained=True)
                    report["partial"] = True
                    continue
                source.unlink()
            item["written"] = True
            report["written"] += 1
        except KeyboardInterrupt:
            item.update(action="cancelled", written=False, diagnostic="Aplicação interrompida; inspecione arquivos e estado antes de retomar.")
            report["partial"] = True
            report["cancelled"] = True
            break
        except (OSError, ValueError):
            item.update(action="partial", written=False, diagnostic="Falha local; verifique caminhos e estado antes de retomar. Nenhum workflow remoto alterado.")
            report["partial"] = True
    return report


def present_sync_plan(report: dict[str, Any], *, max_results: int = 10) -> dict[str, Any]:
    if max_results < 0:
        raise ValueError("max-results deve ser não negativo.")
    actions = report.get("actions", [])
    return {**report, "actions": actions[:max_results], "actions_total": len(actions),
            "returned": min(len(actions), max_results), "truncated": len(actions) > max_results}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Plano/sync da árvore remota por IDs; sem exclusões automáticas e sem mutações remotas.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    add_remote_args(parser)
    parser.add_argument("action", choices=("plan", "pull"))
    parser.add_argument("--write", action="store_true", help="pull: aplica plano ao disco; sem esta flag apenas planeja.")
    parser.add_argument("--allow-all-scope", action="store_true")
    parser.add_argument("--force", action="store_true", help="Sobrescreve modificações locais gerenciadas; não ignora ocupação por outro arquivo.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.action == "plan" and args.write:
        raise ValueError("plan não aceita --write; use sync pull --write.")
    root = project_root(args)
    client = build_client(args)
    return present_sync_plan(sync_remote_tree(root, client, profile=args.profile, selectors=remote_selectors(root, profile=args.profile, args=args),
                            allow_all_scope=args.allow_all_scope, force=args.force, write=args.action == "pull" and args.write), max_results=args.max_results)


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, lambda data: json.dumps(data, ensure_ascii=False, indent=2))
    if payload.get("partial") or payload.get("blocked") or not payload["complete"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
