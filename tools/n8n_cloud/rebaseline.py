"""`cloud sync rebaseline`: bases de sync de versões anteriores, sem pull e sem mutação remota.

Para cada workflow rastreado no estado do profile (layout legado e remote_tree), lê o remoto só com
GET, sob as guardas de seleção/escopo dos comandos de pull, e compara o arquivo local com o export que
o código atual gravaria, na canonicalização do hash de sync. Igual: registra a base (identidade da
conexão, hashes, campos operacionais omitidos, updatedAt) sem tocar no arquivo. Diferente: needs_review
e nada muda. Arquivos de workflow nunca são gravados; o estado é gravado uma vez, de forma atômica.
"""
from __future__ import annotations

import copy
import hashlib
import shlex
from pathlib import Path
from typing import Any

from common.api import NotFound
from common.capabilities import _identity
from common.cloud_scope import filter_workflows_by_scope, load_cloud_scope
from common.export_safety import ExportSafetyError, assert_versionable_export
from common.pagination import TRANSPORT_ERRORS
from common.project_config import ProjectRootError, active_profile, ensure_inside_root, load_project_config
from common.remote_scope import fetch_selected_workflows, selected_workflow_context, validate_selected_detail
from common.sync_state import load_state, save_state, sync_content_hash, tree_namespace_key
from n8n_cloud._shared import assert_scope_is_safe_for_bulk_write, clean_workflow_payload
from n8n_cloud.remote_sync import _export, connection_host
from n8n_local._shared import read_workflow_json

OPERATIONAL = ("pinData", "staticData")
ELIGIBLE = ("missing_identity", "missing_hash", "other_identity")


def _situation(record: dict[str, Any], identity: str) -> str:
    current = record.get("connection_identity")
    if current and current != identity:
        return "other_identity"
    if not current:
        return "missing_identity"
    return "base_ok" if record.get("remote_hash") and record.get("local_hash") else "missing_hash"


def _tracked(state: dict[str, Any], profile: str, identity: str, host: str) -> list[dict[str, Any]]:
    """Uma unidade por arquivo rastreado; o espelho legado de um registro de namespace segue o namespace."""
    legacy = state.get("workflows") if isinstance(state.get("workflows"), dict) else {}
    namespaces = state.get("tree_namespaces") if isinstance(state.get("tree_namespaces"), dict) else {}
    units, managed = [], set()
    for key, namespace in namespaces.items():
        if not isinstance(namespace, dict) or not isinstance(namespace.get("workflows"), dict):
            continue
        project = namespace.get("remote_project_id")
        current = (namespace.get("profile", state.get("profile")) == profile and bool(project) and namespace.get("connection_identity") == identity
                   and key == tree_namespace_key(identity, str(project)))
        # Órfão do mesmo host (ou sem host salvo) é do rebind; namespace de outro host é outra conexão e fica fora.
        orphan = not current and namespace.get("profile", state.get("profile")) == profile and (namespace.get("host") or None) in (None, host)
        for workflow_id, record in namespace["workflows"].items():
            if not isinstance(record, dict) or not isinstance(record.get("file"), str) or not record["file"]:
                continue
            managed.add((str(workflow_id), record["file"]))
            mirror = legacy.get(workflow_id) if isinstance(legacy.get(workflow_id), dict) and legacy[workflow_id].get("file") == record["file"] else None
            if current:
                pairs = [(("namespace", key, workflow_id), record)] + ([(("legacy", workflow_id), mirror)] if mirror is not None else [])
                situation = next((s for s in (_situation(r, identity) for _, r in pairs) if s != "base_ok"), "base_ok")
                units.append({"id": str(workflow_id), "file": record["file"], "layout": "remote_tree", "situation": situation, "pairs": pairs})
            elif orphan:
                units.append({"id": str(workflow_id), "file": record["file"], "layout": "remote_tree", "situation": "rebind_required", "pairs": []})
    for workflow_id, record in legacy.items():
        if isinstance(record, dict) and isinstance(record.get("file"), str) and record["file"] and (str(workflow_id), record["file"]) not in managed:
            units.append({"id": str(workflow_id), "file": record["file"], "layout": "legacy",
                          "situation": _situation(record, identity), "pairs": [(("legacy", workflow_id), record)]})
    return units


def _legacy_export(remote: dict[str, Any], local: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Export do `cloud pull <id>` legado; com dados operacionais só se o arquivo os mantém (--include-operational-data)."""
    payload = clean_workflow_payload(remote)
    if any(field in local for field in OPERATIONAL):
        return payload, []
    ignored = [field for field in OPERATIONAL if field in payload]
    for field in ignored:
        payload.pop(field)
    return payload, ignored


def _verify(root: Path, client: Any, unit: dict[str, Any], context: dict[str, Any] | None, identity: str) -> dict[str, Any]:
    """Somente leitura: GET do remoto e comparação com o arquivo local; nunca grava."""
    try:
        path = ensure_inside_root(root, root / unit["file"], label="arquivo rastreado")
        if not path.is_file():
            return {"action": "local_missing"}
        raw = path.read_bytes()
        local = read_workflow_json(path)
        remote = client.get(f"/workflows/{unit['id']}")
        if not isinstance(remote, dict) or str(remote.get("id")) != unit["id"]:
            raise ValueError("GET não confirmou o ID.")
        validate_selected_detail(remote, context)
        payload, ignored = _export(remote) if unit["layout"] == "remote_tree" else _legacy_export(remote, local)
        assert_versionable_export(payload)
        local_hash, export_hash = sync_content_hash(local), sync_content_hash(payload)
        base = {"connection_identity": identity, "remote_hash": sync_content_hash(remote, ignored), "local_hash": local_hash,
                "ignored_operational_fields": ignored, "remote_updatedAt": remote.get("updatedAt")}
        editable = [sync_content_hash({k: v for k, v in data.items() if k not in OPERATIONAL}) for data in (local, payload)]
    except NotFound:
        return {"action": "missing_remote"}
    except ExportSafetyError as exc:
        return {"action": "blocked", "reason": "unsafe_versionable_export", "paths": list(exc.paths)[:20]}
    except ProjectRootError:
        return {"action": "unknown", "diagnostic": "Arquivo rastreado fora do projeto; use pull com --path explícito."}
    except (ValueError, OSError, *TRANSPORT_ERRORS):
        return {"action": "unknown", "diagnostic": "Leitura local/remota ou seleção não comprovada; nada foi alterado."}
    if local_hash != export_hash:
        return {"action": "needs_review", "reason": "operational_data_differs" if editable[0] == editable[1] else "content_differs"}
    return {"action": "rebaseline", "base": base, "file_hash": hashlib.sha256(raw).hexdigest()}


def _locate(state: dict[str, Any], locator: tuple[str, ...]) -> Any:
    if locator[0] == "namespace":
        return ((state.get("tree_namespaces") or {}).get(locator[1]) or {}).get("workflows", {}).get(locator[2])
    return (state.get("workflows") or {}).get(locator[1])


def _next_steps(units: list[dict[str, Any]], profile: str, write: bool) -> list[str]:
    p = shlex.quote(profile)
    actions = {unit["action"] for unit in units}
    review = {unit["layout"] for unit in units if unit["action"] == "needs_review"}
    steps = []
    if "rebaseline" in actions and not write:
        steps.append(f"Plano apenas: `n8n-agent cloud sync rebaseline --profile {p} --write` registra as bases; arquivos não são alterados.")
    if "legacy" in review:
        steps.append(f"needs_review: compare com `n8n-agent cloud diff <id> --against <arquivo> --profile {p}`. Para manter a edição local, "
                     f"`n8n-agent cloud push <arquivo> --id <id> --force --profile {p}` (sobrescreve o remoto); para descartá-la, "
                     f"`n8n-agent cloud pull <id> --path <arquivo> --profile {p}`.")
    if "remote_tree" in review:
        steps.append(f"needs_review em remote_tree: `n8n-agent cloud push <arquivo> --force --profile {p}` mantém a edição local; "
                     f"`n8n-agent cloud sync pull --write --force --profile {p}` a descarta.")
    if any(unit.get("reason") == "operational_data_differs" for unit in units):
        steps.append("operational_data_differs: o arquivo guarda pinData/staticData diferentes do remoto; remova esses campos do arquivo "
                     "(o pull atual não os exporta) e rode o rebaseline de novo.")
    if "other_identity" in actions:
        steps.append("other_identity: base registrada por outra identidade da conexão. Se a chave foi girada ou a pasta movida, confirme "
                     "e repita com --adopt-other-identity; se for outra instância, faça pull explícito nesta conexão.")
    if "rebind_required" in actions:
        steps.append(f"rebind_required: namespace remote_tree de outra identidade; rode `n8n-agent cloud sync rebind --profile {p}` "
                     "(plano) e depois com --write.")
    if "out_of_scope" in actions:
        steps.append("out_of_scope: fora do cloudScope; ajuste o escopo ou use --id <id> (guarda de seleção do pull unitário).")
    if "out_of_selection" in actions:
        steps.append("out_of_selection: fora da seleção remota do profile (projeto, pasta, arquivados); ajuste profiles.<profile>.remote "
                     "ou os seletores --remote-*.")
    return steps


def rebaseline_bases(root: Path, client: Any, *, profile: str | None = None, args: Any = None, workflow_ids: list[str] | None = None,
                     allow_all_scope: bool = False, adopt_other_identity: bool = False, write: bool = False) -> dict[str, Any]:
    profile = active_profile(load_project_config(root), profile)
    identity, host = _identity(client, profile, root), connection_host(client)
    units = _tracked(load_state(root, profile), profile, identity, host)
    catalog = None
    if workflow_ids:
        wanted = {str(value) for value in workflow_ids}
        unknown = sorted(wanted - {unit["id"] for unit in units})
        if unknown:
            raise ValueError("Workflow não rastreado no estado deste profile: " + ", ".join(unknown) + ". Use pull explícito para criar a base.")
        units = [unit for unit in units if unit["id"] in wanted]
    else:
        # Lote: mesmas guardas do pull --scope (escopo não vazio, mode=all explícito) e seleção remota do profile.
        assert_scope_is_safe_for_bulk_write(root, allow_all_scope=allow_all_scope)
        catalog = fetch_selected_workflows(client, root, profile=profile, args=args)
        listed = {str(workflow.get("id")): workflow for workflow in catalog["data"]}
        in_scope = {str(workflow.get("id")) for workflow in filter_workflows_by_scope(catalog["data"], load_cloud_scope(root)["scope"])}
    for unit in units:
        situation = unit["situation"]
        if situation not in ELIGIBLE or situation == "other_identity" and not adopt_other_identity:
            unit["action"] = situation
            continue
        if catalog is None:
            context = selected_workflow_context(client, root, unit["id"], profile=profile, args=args)
        elif unit["id"] not in listed:
            unit["action"] = "out_of_selection"
            continue
        elif unit["id"] not in in_scope:
            unit["action"] = "out_of_scope"
            continue
        else:
            context = {"selectors": catalog["selectors"], "listed": listed[unit["id"]]}
        unit.update(_verify(root, client, unit, context, identity))
    if write and any(unit["action"] == "rebaseline" for unit in units):
        state = load_state(root, profile)
        for unit in (u for u in units if u["action"] == "rebaseline"):
            targets = [_locate(state, locator) for locator, _ in unit["pairs"]]
            path = root / unit["file"]
            current = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            if any(target != planned for target, (_, planned) in zip(targets, unit["pairs"])) or current != unit["file_hash"]:
                unit.update(action="unknown", diagnostic="Arquivo ou estado mudou durante o rebaseline; nada foi alterado. Rode novamente.")
                continue
            for target in targets:
                target.update(copy.deepcopy(unit["base"]))
            unit["action"] = "rebased"
        if any(unit["action"] == "rebased" for unit in units):
            save_state(root, state, profile)
    counts: dict[str, int] = {}
    for unit in units:
        counts[unit["action"]] = counts.get(unit["action"], 0) + 1
    actions = [{"id": unit["id"], "file": unit["file"], "layout": unit["layout"], "action": unit["action"],
                **({"previous": unit["situation"]} if unit["situation"] in ELIGIBLE else {}),
                **{key: unit[key] for key in ("reason", "paths", "diagnostic") if key in unit}}
               for unit in units if unit["action"] != "base_ok"]
    return {"action": "rebaseline", "profile": profile, "dry_run": not write, "written": counts.get("rebased", 0),
            "complete": not counts.get("unknown") and not counts.get("blocked"), "needs_review": counts.get("needs_review", 0),
            "counts": counts, "actions": actions, "next_steps": _next_steps(units, profile, write)}
