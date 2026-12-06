"""Plan/apply local remote-tree synchronization without remote mutations or deletions."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.capabilities import _identity
from common.export_safety import assert_versionable_export, ExportSafetyError
from common.cli import add_common_output_args, emit_result
from common.cloud_scope import filter_workflows_by_scope, load_cloud_scope
from common.pagination import TRANSPORT_ERRORS
from common.project_config import active_profile, ensure_inside_root, load_project_config
from common.remote_scope import add_remote_args, fetch_selected_workflows, remote_selectors, validate_selected_detail
from common.sync_state import load_state, mark_left_file, save_state, sync_content_hash, tree_namespace_key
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


def connection_host(client: Any) -> str:
    """Host normalizado como em _identity, sem chave nem credenciais da URL: vincula o namespace ao servidor."""
    parts = urlsplit(str(client.host).rstrip("/"))
    netloc = parts.netloc.rpartition("@")[2].lower()
    return urlunsplit((parts.scheme.lower(), netloc, parts.path.removesuffix("/api/v1").rstrip("/"), "", ""))


def shared_file_step(root: Path, profile: str, file: str, on_file: list[str], involved: list[str]) -> str:
    """Arquivo rastreado por mais de um ID: um arquivo novo para cada ID que ainda aponta para ele; nada é sobrescrito."""
    p, path = shlex.quote(profile), Path(file)
    if tree_layout_enabled(root):
        separate = (f"`n8n-agent cloud sync pull --write --force --profile {p}` (revise o plano antes: grava na árvore um arquivo por ID "
                    "visível no projeto do profile e descarta edições locais gerenciadas; ID de outro projeto pede --remote-project-id)")
    else:
        def fresh(wid: str) -> str:
            candidate = path.with_name(f"{path.stem}--{slugify(wid) or _digest(wid)}.json")
            return (candidate if not (root / candidate).exists() else path.with_name(f"{candidate.stem}-{_digest(file + wid)}.json")).as_posix()
        separate = ", ".join(f"`n8n-agent cloud pull {shlex.quote(wid)} --path {shlex.quote(fresh(wid))} --profile {p}`" for wid in on_file)
    return (f"{file} é rastreado por mais de um workflow ({', '.join(involved)}): a 227cd92 gravava no mesmo arquivo workflows cujo "
            "nome vira o mesmo slug, e ele guarda o conteúdo de um só deles. Nada foi registrado, enviado nem gravado. Separe um arquivo "
            f"novo para cada ID que ainda aponta para ele: {separate}. Depois compare (`n8n-agent local diff {shlex.quote(file)} --against "
            "<arquivo novo>`), leve a edição local ao arquivo do workflow certo e envie com push normal; o arquivo antigo fica sem "
            "registro e pode ser removido.")


def namespace_prefix(namespace: dict[str, Any], profile: str, project: str, identity: str) -> str:
    """Prefixo (relativo a workflowsDir) salvo no namespace; sem ele, o derivado da identidade que o criou."""
    value = namespace.get("path_prefix")
    if value is None:
        value = f"{_segment(profile, profile)}/{_segment(project, str(namespace.get('connection_identity') or identity) + project)}"
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9-]+(?:/[a-z0-9-]+)*", value):
        raise ValueError("path_prefix inválido no estado do namespace remote_tree; restaure o arquivo de estado. Nada foi gravado.")
    return value


def foreign_namespaces(state: dict[str, Any], *, profile: str, project: str, identity: str, host: str,
                       visible: set[str]) -> list[dict[str, Any]]:
    """Namespaces do mesmo profile e projeto ligados a outra identidade (chave girada ou pasta movida).

    Host salvo diferente é outra conexão e nunca entra. Sem host salvo (versão anterior), a origem
    só é comprovada pelo vínculo explícito; visible conta os workflows gerenciados ainda visíveis.
    """
    found = []
    namespaces = state.get("tree_namespaces")
    for key, namespace in (namespaces.items() if isinstance(namespaces, dict) else ()):
        workflows = namespace.get("workflows") if isinstance(namespace, dict) else None
        if (not isinstance(workflows, dict) or not workflows or namespace.get("connection_identity") == identity
                or namespace.get("profile", state.get("profile")) != profile or namespace.get("remote_project_id") != project
                or (namespace.get("host") or None) not in (None, host)):
            continue
        found.append({"namespace": key, "host_verified": namespace.get("host") == host, "managed": len(workflows),
                      "visible": len(set(workflows) & visible)})
    return found


def _rebind_candidates(state: dict[str, Any], **kwargs: Any) -> list[dict[str, Any]]:
    """Órfãos que um sync duplicaria: host comprovado, ou sem host salvo mas com workflow gerenciado visível."""
    return [c for c in foreign_namespaces(state, **kwargs) if c["host_verified"] or c["visible"]]


def _rebind_steps(profile: str, project: str, candidates: list[dict[str, Any]]) -> list[str]:
    command = f"n8n-agent cloud sync rebind --profile {shlex.quote(profile)} --remote-project-id {shlex.quote(project)}"
    if len(candidates) == 1 and candidates[0]["host_verified"]:
        return [f"{command}  # plano: confirma projeto e workflows visíveis", f"{command} --write  # mantém caminhos e bases"]
    return [f"{command} --from-namespace {c['namespace']}  # revise o plano e repita com --write" for c in candidates]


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
    assert_versionable_export(data)
    return data, ignored


def _legacy_unproven(root: Path, state: dict[str, Any], workflow_id: str, legacy: Any, identity: str, host: str) -> bool:
    """Arquivo do layout legado (não espelho de namespace) sem base desta conexão: um create o deixaria fora do estado."""
    if not (isinstance(legacy, dict) and legacy.get("connection_identity") != identity and (legacy.get("host") or None) in (None, host)
            and isinstance(legacy.get("file"), str) and legacy["file"] and (root / legacy["file"]).is_file()):
        return False
    namespaces = state.get("tree_namespaces") if isinstance(state.get("tree_namespaces"), dict) else {}
    return not any(isinstance(n, dict) and isinstance(n.get("workflows"), dict) and isinstance(n["workflows"].get(workflow_id), dict)
                   and n["workflows"][workflow_id].get("file") == legacy["file"] for n in namespaces.values())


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
    host = connection_host(client)
    namespace = tree_namespace_key(identity, project)
    state = load_state(root, profile)
    previous = state.get("tree_namespaces", {}).get(namespace, {})
    if previous and (previous.get("connection_identity") != identity or previous.get("remote_project_id") != project):
        raise ValueError("Namespace de sync não corresponde à conexão/projeto selecionados.")
    report = {"namespace": namespace, "profile": profile, "remote_project_id": project, "selectors": catalog["selectors"],
              "actions": [], "complete": True, "conflicts": 0, "dry_run_kind": "remote_read_local_plan", "deletions": 0,
              "written": 0, "partial": False}
    orphans = [] if previous.get("workflows") else _rebind_candidates(state, profile=profile, project=project, identity=identity,
                                                                      host=host, visible={str(w.get("id")) for w in catalog["data"]})
    if orphans:
        # A identidade mudou (chave girada ou pasta movida): um namespace novo duplicaria a árvore. Nada é gravado.
        return {**report, "complete": False, "rebind_required": {
            "candidates": orphans, "next_steps": _rebind_steps(profile, project, orphans),
            "diagnostic": "Namespace deste profile e projeto está ligado a outra identidade da conexão (chave girada ou pasta "
                          "do repositório movida). Nada foi gravado: vincule-o explicitamente com cloud sync rebind; namespace "
                          "sem host salvo (versão anterior) exige --from-namespace."}}, [], {}
    prefix_value = namespace_prefix(previous, profile, project, identity)
    managed = previous.get("workflows", {})
    candidates = catalog["data"]
    if only_id:
        candidates = [f for f in candidates if str(f.get("id")) == str(only_id)]
        if not candidates:
            raise ValueError("Workflow não visível no projeto/pasta/política selecionados; nenhum arquivo removido.")
    elif scope:
        candidates = filter_workflows_by_scope(candidates, load_cloud_scope(root)["scope"])
    folder_by_id = {str(f["id"]): f for f in catalog["folders"]}
    prefix = workflows_root(root) / prefix_value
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
        record, unproven = managed.get(workflow_id), None
        if not record:
            legacy = state.get("workflows", {}).get(workflow_id)
            # Preserve C's migration rule: adopt only exact profile+connection, not name.
            if isinstance(legacy, dict) and legacy.get("connection_identity") == identity and legacy.get("remote_project_id") in {None, project}:
                record = legacy
            elif _legacy_unproven(root, state, workflow_id, legacy, identity, host):
                unproven = legacy
        record = record or {}
        try:
            remote = client.get(f"/workflows/{workflow_id}")
            if not isinstance(remote, dict) or str(remote.get("id")) != workflow_id or "parentFolder" not in remote:
                raise ValueError("GET não confirmou ID e relação parentFolder.")
            validate_selected_detail(remote, {"selectors": catalog["selectors"], "listed": listed})
            folder_id = str((remote.get("parentFolder") or {}).get("id") or "0")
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
            if unproven is not None and not force:
                conflict = conflict or "legacy_unproven"
            item = {"id": workflow_id, "name": remote.get("name"), "action": "conflict" if conflict else action,
                    "changes": changes, "from": source.relative_to(root).as_posix() if source else None,
                    "to": target.relative_to(root).as_posix(), "folder_id": folder_id, "conflict": conflict}
            if conflict == "legacy_unproven":
                p = shlex.quote(profile)
                item.update({"from": unproven["file"], "diagnostic": (
                    "Arquivo legado rastreado sem a base desta conexão (versão anterior, chave girada ou pasta movida): o sync criaria "
                    "uma cópia na árvore e deixaria o arquivo, com eventuais edições, fora do estado. Registre a base sem pull com "
                    f"`n8n-agent cloud sync rebaseline --profile {p}` (plano; depois --write"
                    + (", com --adopt-other-identity se a chave foi girada ou a pasta movida" if unproven.get("connection_identity") else "")
                    + "): o sync seguinte adota e move o arquivo sem duplicar. Para abandoná-lo (fica no disco, sem registro), revise o "
                    f"plano e rode `n8n-agent cloud sync pull --write --force --profile {p}`.")})
            actions.append(item)
            writes.append({"item": item, "target": target, "source": source, "source_hash": _file_hash(source) if source else None,
                           "target_hash": _file_hash(target), "payload": payload, "record": {
                "id": workflow_id, "name": remote.get("name"), "file": item["to"], "remote_folder_id": folder_id,
                "remote_project_id": project, "connection_identity": identity, "ignored_operational_fields": ignored,
                "remote_hash": sync_content_hash(remote, ignored), "local_hash": sync_content_hash(payload), "remote_updatedAt": remote.get("updatedAt")}})
        except ExportSafetyError as exc:
            complete = False
            actions.append({"id": workflow_id, "action": "blocked", "reason": "unsafe_versionable_export",
                            "paths": list(exc.paths)[:20], "diagnostic": "Inline secret content; use credential/environment references."})
        except (ValueError, OSError, *TRANSPORT_ERRORS):
            complete = False
            actions.append({"id": workflow_id, "action": "unknown", "diagnostic": "Leitura/caminho/árvore não comprovado; nenhuma exclusão inferida."})
    visible = {str(f.get("id")) for f in candidates}
    if not only_id:
        actions.extend({"id": wid, "action": "out_of_scope", "from": record.get("file"), "retained": True}
                       for wid, record in managed.items() if wid not in visible)
    # host (sem chave) e prefixo gravados no primeiro sync: o rebind troca a identidade sem mover arquivos.
    metadata = {"connection_identity": identity, "remote_project_id": project, "profile": profile, "host": host, "path_prefix": prefix_value,
                "folders": {fid: {"id": fid, "name": f.get("name"), "parentFolderId": f.get("parentFolderId"), "path": folder_paths[fid].as_posix()} for fid, f in folder_by_id.items()}}
    report.update(actions=actions, complete=complete, conflicts=sum(a["action"] == "conflict" for a in actions))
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
            mark_left_file(root, state, item["id"], state.setdefault("workflows", {}).get(item["id"]), target)
            state["workflows"][item["id"]] = entry["record"]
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


def _parallel_tree(namespaces: dict[str, Any], target: str, sources: list[str]) -> ValueError:
    """Árvore paralela de versão anterior: o namespace atual já gerencia o projeto; só a revisão manual decide."""
    current = namespaces[target]["workflows"]
    pairs = [f"{wid}: {record.get('file')} × {current[wid].get('file')}" for source in sources
             for wid, record in (namespaces[source].get("workflows") or {}).items()
             if isinstance(record, dict) and isinstance(current.get(wid), dict)]
    return ValueError("O namespace da conexão atual já tem registros (árvore paralela de versão anterior); rebind ambíguo recusado. "
                      "Mantenha a árvore da conexão atual, compare os arquivos duplicados e remova manualmente as cópias órfãs e o "
                      "namespace órfão do estado" + (f" ({'; '.join(pairs[:10])})" if pairs else "") + ". Nada foi alterado.")


def rebind_namespace(root: Path, client: Any, *, profile: str | None = None, selectors: dict[str, Any] | None = None,
                     from_namespace: str | None = None, write: bool = False, max_results: int = 10) -> dict[str, Any]:
    """Liga explicitamente um namespace órfão à identidade atual, mantendo caminhos e bases; só lê o remoto."""
    if max_results < 0:
        raise ValueError("max-results deve ser não negativo.")
    profile = active_profile(load_project_config(root), profile)
    selectors = selectors or remote_selectors(root, profile=profile)
    if not selectors.get("projectId"):
        raise ValueError("rebind exige projeto remoto explícito em profiles.<profile>.remote.projectId ou --remote-project-id.")
    catalog = fetch_selected_workflows(client, root, profile=profile, selectors=selectors, require_folders=True)
    project, identity, host = catalog["selectors"]["projectId"], _identity(client, profile, root), connection_host(client)
    target = tree_namespace_key(identity, project)
    state = load_state(root, profile)
    namespaces = state.get("tree_namespaces") if isinstance(state.get("tree_namespaces"), dict) else {}
    visible = {str(w.get("id")) for w in catalog["data"]}
    report = {"action": "rebind", "profile": profile, "remote_project_id": project, "to_namespace": target,
              "dry_run": not write, "written": False, "complete": True}
    if from_namespace:
        source = namespaces.get(from_namespace)
        if not isinstance(source, dict) or not isinstance(source.get("workflows"), dict):
            raise ValueError("Namespace informado não existe no estado deste profile; use a chave mostrada em rebind_required.")
        if from_namespace == target:
            raise ValueError("O namespace informado já pertence à conexão atual; nada a vincular.")
        if source.get("profile", state.get("profile")) != profile or source.get("remote_project_id") != project:
            raise ValueError("Namespace informado é de outro profile ou projeto remoto; rebind nunca atravessa projetos.")
        if (source.get("host") or None) not in (None, host):
            raise ValueError("Namespace informado pertence a outro host; rebind nunca atravessa hosts. Use a conexão daquele host.")
    else:
        candidates = _rebind_candidates(state, profile=profile, project=project, identity=identity, host=host, visible=visible)
        if not candidates:
            return {**report, "status": "nothing_to_rebind", "from_namespace": None}
        if isinstance(namespaces.get(target), dict) and namespaces[target].get("workflows"):
            raise _parallel_tree(namespaces, target, [c["namespace"] for c in candidates])  # --from-namespace também seria recusado
        if len(candidates) > 1 or not candidates[0]["host_verified"]:
            raise ValueError("Origem do rebind não comprovada (namespace sem host salvo, de versão anterior, ou mais de um "
                             "candidato): confirme que é a mesma instância e informe --from-namespace com uma destas chaves: "
                             + ", ".join(c["namespace"] for c in candidates))
        from_namespace = candidates[0]["namespace"]
        source = namespaces[from_namespace]
    managed, host_verified = source["workflows"], source.get("host") == host
    if managed and not host_verified and not set(managed) & visible:
        raise ValueError("Namespace sem host salvo e nenhum workflow gerenciado visível nesta conexão; o mesmo projeto não "
                         "foi comprovado. Nada foi alterado.")
    if isinstance(namespaces.get(target), dict) and namespaces[target].get("workflows"):
        raise _parallel_tree(namespaces, target, [from_namespace])
    previous_identity = source.get("connection_identity")
    if not previous_identity and source.get("path_prefix") is None:
        raise ValueError("Namespace sem identidade nem prefixo salvos; os caminhos não podem ser mantidos. Nada foi alterado.")
    prefix = namespace_prefix(source, profile, project, identity)
    legacy = state.get("workflows") if isinstance(state.get("workflows"), dict) else {}
    # Registros legados correspondentes: espelho exato (mesmo arquivo e identidade anterior) do registro do namespace.
    mirrors = [wid for wid, record in managed.items() if isinstance(record, dict) and isinstance(legacy.get(wid), dict)
               and legacy[wid].get("file") == record.get("file") and legacy[wid].get("connection_identity") == previous_identity]
    # Push confirmado depois da troca (sem namespace da identidade atual, só o registro legado avança): o legado do mesmo
    # arquivo já tem a identidade atual, logo a base mais nova; o namespace a adota, senão o sync acusa local_modified falso.
    advanced = [wid for wid, record in managed.items() if isinstance(record, dict) and isinstance(legacy.get(wid), dict)
                and legacy[wid].get("file") == record.get("file") and legacy[wid].get("connection_identity") == identity]
    missing = sorted(set(managed) - visible)
    report.update(status="planned", from_namespace=from_namespace, host_verified=host_verified, managed=len(managed),
                  visible=len(managed) - len(missing), missing=missing[:max_results], missing_total=len(missing),
                  legacy_records=len(mirrors), advanced_bases=len(advanced), path_prefix=prefix)
    if missing:
        report["diagnostic"] = "Workflows gerenciados não visíveis nesta conexão/seleção mantêm registros e arquivos (out_of_scope no sync)."
    if not write:
        return report
    rebound = copy.deepcopy(source)
    rebound.update(connection_identity=identity, host=host, path_prefix=prefix)
    for record in rebound["workflows"].values():
        if isinstance(record, dict):
            record["connection_identity"] = identity
    for wid in mirrors:
        legacy[wid]["connection_identity"] = identity
    for wid in advanced:  # como no push com namespace atual: o namespace avança e o legado volta a espelhá-lo
        rebound["workflows"][wid].update({key: copy.deepcopy(value) for key, value in legacy[wid].items() if key != "remote_project_id"})
        legacy[wid] = copy.deepcopy(rebound["workflows"][wid])
    del namespaces[from_namespace]
    namespaces[target] = rebound
    save_state(root, state, profile)
    return {**report, "status": "rebound", "dry_run": False, "written": True}


def present_sync_plan(report: dict[str, Any], *, max_results: int = 10) -> dict[str, Any]:
    if max_results < 0:
        raise ValueError("max-results deve ser não negativo.")
    actions = report.get("actions", [])
    return {**report, "actions": actions[:max_results], "actions_total": len(actions),
            "returned": min(len(actions), max_results), "truncated": len(actions) > max_results}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Plano/sync da árvore remota por IDs, rebind de namespace e rebaseline de bases antigas; "
                                                 "sem exclusões automáticas e sem mutações remotas.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    add_remote_args(parser)
    parser.add_argument("action", choices=("plan", "pull", "rebind", "rebaseline"))
    parser.add_argument("--write", action="store_true", help="pull/rebind/rebaseline: aplica no disco/estado local; sem esta flag apenas planeja.")
    parser.add_argument("--allow-all-scope", action="store_true")
    parser.add_argument("--force", action="store_true", help="Sobrescreve modificações locais gerenciadas; não ignora ocupação por outro arquivo.")
    parser.add_argument("--from-namespace", help="rebind: chave do namespace de origem; exigida sem host salvo ou com mais de um candidato.")
    parser.add_argument("--id", dest="workflow_ids", action="append",
                        help="rebaseline: só este workflow rastreado (repetível), com a guarda de seleção do pull unitário.")
    parser.add_argument("--adopt-other-identity", action="store_true",
                        help="rebaseline: inclui registros legados de outra identidade da conexão (chave girada ou pasta movida).")
    parser.add_argument("--strip-operational", action="store_true",
                        help="rebaseline: o --write também remove do arquivo pinData/staticData não vazios (os vazios saem sempre).")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.action == "plan" and args.write:
        raise ValueError("plan não aceita --write; use sync pull --write.")
    misplaced = [flag for flag, value, allowed in (("--force", args.force, {"plan", "pull"}), ("--from-namespace", args.from_namespace, {"rebind"}),
                                                   ("--id", args.workflow_ids, {"rebaseline"}),
                                                   ("--adopt-other-identity", args.adopt_other_identity, {"rebaseline"}),
                                                   ("--strip-operational", getattr(args, "strip_operational", False), {"rebaseline"}))
                 if value and args.action not in allowed]
    if misplaced:
        raise ValueError(f"{', '.join(misplaced)} não se aplica a sync {args.action}.")
    root = project_root(args)
    client = build_client(args)
    if args.action == "rebind":
        return rebind_namespace(root, client, profile=args.profile, selectors=remote_selectors(root, profile=args.profile, args=args),
                                from_namespace=args.from_namespace, write=args.write, max_results=args.max_results)
    if args.action == "rebaseline":
        from n8n_cloud.rebaseline import rebaseline_bases
        return present_sync_plan(rebaseline_bases(root, client, profile=args.profile, args=args, workflow_ids=args.workflow_ids,
                                                  allow_all_scope=args.allow_all_scope, adopt_other_identity=args.adopt_other_identity,
                                                  write=args.write), max_results=args.max_results)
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
    if payload.get("partial") or payload.get("blocked") or not payload["complete"] or payload.get("needs_review"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
