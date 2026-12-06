"""`cloud sync rebaseline`: bases de sync de versões anteriores, sem pull e sem mutação remota.

Para cada workflow já rastreado no estado do profile (layout legado e remote_tree), lê o remoto só com GET, sob a
seleção remota do profile e sem depender do cloudScope (nada é exportado nem gravado no remoto), e compara o conteúdo
editável do arquivo local com o export que o código atual gravaria, na canonicalização do hash de sync. pinData e
staticData (snapshot de execução) nunca entram na base. Igual: registra a base (identidade da conexão, hashes, campos
operacionais ignorados, updatedAt) sem tocar no conteúdo editável do arquivo. Diferente: a base anterior (hash atual
ou o da 227cd92) comprova qual lado mudou. Só o arquivo: a base é o remoto atual e a edição local segue pendente.
Só o remoto (arquivo intocado, layout legado): a base é o remoto do último sync, que o próprio arquivo reproduz. Sem
essa prova: needs_review e nada muda. Arquivo rastreado por mais de um ID (a 227cd92 gravava workflows de slug igual
no mesmo caminho) é shared_file: nunca recebe base nem vira local_edit. Do arquivo de workflow, o --write só remove
pinData/staticData vazios ({}/null, gravados pela 227cd92 em todo pull), ou todos com --strip-operational, na unidade
cuja base registra; o estado é gravado uma vez, de forma atômica.
"""
from __future__ import annotations

import copy
import hashlib
import json
import shlex
from pathlib import Path
from typing import Any

from common.api import NotFound
from common.capabilities import _identity
from common.export_safety import ExportSafetyError, assert_versionable_export
from common.file_lock import atomic_write_text
from common.pagination import TRANSPORT_ERRORS
from common.project_config import ProjectRootError, active_profile, ensure_inside_root, load_project_config
from common.remote_scope import fetch_selected_workflows, selected_workflow_context, validate_selected_detail
from common.sync_state import file_index, ids_on_file, load_state, save_state, shared_file_ids, sync_content_hash, tree_namespace_key
from common.workflow_model import READ_ONLY
from n8n_cloud._shared import clean_workflow_payload
from n8n_cloud.remote_sync import _export, connection_host, shared_file_step
from n8n_local._shared import read_workflow_json

OPERATIONAL = ("pinData", "staticData")
ELIGIBLE = ("missing_identity", "missing_hash", "other_identity", "operational_in_base")
MAIN_READ_ONLY = ("id", "versionId", "meta", "active", "tags", "createdAt", "updatedAt")  # 227cd92: READ_ONLY_TOP_LEVEL
RUNTIME = tuple(sorted(READ_ONLY | set(OPERATIONAL)))  # runtime/publicação: a 227cd92 os guardava no arquivo e no hash
FLAGS = ("operational_fields", "strip_operational", "local_edit", "remote_changed")


def _situation(record: dict[str, Any], identity: str, host: str) -> str:
    current = record.get("connection_identity")
    if current and current != identity:
        # Host salvo diferente é outra conexão: nem --adopt-other-identity atravessa hosts.
        return "other_host" if (record.get("host") or None) not in (None, host) else "other_identity"
    if not current:
        return "missing_identity"
    return "base_ok" if record.get("remote_hash") and record.get("local_hash") else "missing_hash"


def _tracked(state: dict[str, Any], profile: str, identity: str, host: str) -> list[dict[str, Any]]:
    """Uma unidade por arquivo rastreado; o espelho legado de um registro de namespace segue o namespace."""
    legacy = state.get("workflows") if isinstance(state.get("workflows"), dict) else {}
    namespaces = state.get("tree_namespaces") if isinstance(state.get("tree_namespaces"), dict) else {}
    namespaces = {key: value for key, value in namespaces.items() if isinstance(value, dict) and isinstance(value.get("workflows"), dict)}

    def current(key: str, namespace: dict[str, Any]) -> bool:
        project = namespace.get("remote_project_id")
        return (namespace.get("profile", state.get("profile")) == profile and bool(project) and namespace.get("connection_identity") == identity
                and key == tree_namespace_key(identity, str(project)))
    # Projeto já gerenciado pelo namespace atual: um órfão dele é árvore paralela de versão anterior, que o rebind recusa.
    populated = {namespace.get("remote_project_id") for key, namespace in namespaces.items() if namespace["workflows"] and current(key, namespace)}
    units, managed = [], set()
    for key, namespace in namespaces.items():
        is_current = current(key, namespace)
        # Órfão do mesmo host (ou sem host salvo) é do rebind; namespace de outro host é outra conexão e fica fora.
        orphan = not is_current and namespace.get("profile", state.get("profile")) == profile and (namespace.get("host") or None) in (None, host)
        for workflow_id, record in namespace["workflows"].items():
            if not isinstance(record, dict) or not isinstance(record.get("file"), str) or not record["file"]:
                continue
            managed.add((str(workflow_id), record["file"]))
            mirror = legacy.get(workflow_id) if isinstance(legacy.get(workflow_id), dict) and legacy[workflow_id].get("file") == record["file"] else None
            if is_current:
                pairs = [(("namespace", key, workflow_id), record)] + ([(("legacy", workflow_id), mirror)] if mirror is not None else [])
                situation = next((s for s in (_situation(r, identity, host) for _, r in pairs) if s != "base_ok"), "base_ok")
                units.append({"id": str(workflow_id), "file": record["file"], "layout": "remote_tree", "situation": situation, "pairs": pairs})
            elif orphan:
                situation = "parallel_tree" if namespace.get("remote_project_id") in populated else "rebind_required"
                units.append({"id": str(workflow_id), "file": record["file"], "layout": "remote_tree", "situation": situation, "pairs": []})
    for workflow_id, record in legacy.items():
        if isinstance(record, dict) and isinstance(record.get("file"), str) and record["file"] and (str(workflow_id), record["file"]) not in managed:
            units.append({"id": str(workflow_id), "file": record["file"], "layout": "legacy",
                          "situation": _situation(record, identity, host), "pairs": [(("legacy", workflow_id), record)]})
    return units


def _no_operational(root: Path, unit: dict[str, Any]) -> bool:
    try:
        return not set(OPERATIONAL) & set(read_workflow_json(ensure_inside_root(root, root / unit["file"], label="arquivo rastreado")))
    except (ValueError, OSError, ProjectRootError):
        return False


def _main_hash(data: Any) -> str:
    """canonical_hash da 227cd92: JSON com chaves ordenadas, sem a canonicalização atual."""
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _main_export(data: dict[str, Any]) -> dict[str, Any]:
    """clean_workflow_payload da 227cd92 (sem --keep-meta), aplicado ao remoto no pull e ao arquivo no push."""
    payload = {key: copy.deepcopy(value) for key, value in data.items() if key not in MAIN_READ_ONLY}
    if isinstance(payload.get("settings"), dict):
        payload["settings"].pop("binaryMode", None)
        if not payload["settings"]:
            payload.pop("settings")
    return payload


def _unchanged(record: dict[str, Any], remote: dict[str, Any], local: dict[str, Any]) -> tuple[bool, bool]:
    """(remoto, arquivo) ainda iguais aos da base registrada, pelo hash atual ou pelo da 227cd92.

    O hash da 227cd92 cobria runtime/publicação (staticData, activeVersionId, triggerCount...), que o arquivo guarda com
    os valores do último pull: com eles no lugar dos atuais, a igualdade prova que só o conteúdo não editável do remoto
    mudou (poller, publicação na UI).
    """
    projected = {key: value for key, value in remote.items() if key not in RUNTIME} | {key: local[key] for key in RUNTIME if key in local}
    remote_now = {_main_hash(_main_export(remote)), _main_hash(remote), _main_hash(_main_export(projected))}
    try:
        remote_now.add(sync_content_hash(remote, record.get("ignored_operational_fields")))
    except (TypeError, ValueError):
        pass  # política operacional inválida no registro: sem prova pelo hash atual
    local_now = {sync_content_hash(local), _main_hash(local), _main_hash(_main_export(local))}
    remote_same, local_same = (isinstance(record.get(key), str) and record[key] in found
                               for key, found in (("remote_hash", remote_now), ("local_hash", local_now)))
    return remote_same, local_same


def _verify(root: Path, client: Any, unit: dict[str, Any], context: dict[str, Any] | None, identity: str, host: str,
            strip_all: bool = False) -> dict[str, Any]:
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
        export = _export(remote)[0] if unit["layout"] == "remote_tree" else clean_workflow_payload(remote)
        payload = {key: value for key, value in export.items() if key not in OPERATIONAL}
        assert_versionable_export(payload)
        # Snapshot de execução nunca entra na base: nem o do remoto nem o que o arquivo guarda (o push o exige removido).
        stale = [field for field in OPERATIONAL if field in local]
        # Vazios ({}/null, da 227cd92) não guardam estado: saem do arquivo no --write; os demais só com --strip-operational.
        strip = [field for field in stale if json.loads(raw) == local and (strip_all or local[field] in ({}, [], None))]
        kept = {key: value for key, value in local.items() if key not in strip}
        ignored = [field for field in OPERATIONAL if field in remote or field in local]
        export_hash, record = sync_content_hash(payload), unit["pairs"][0][1]
        same = sync_content_hash(local, stale) == export_hash
        remote_same, local_same = _unchanged(record, remote, local)
        base = {"connection_identity": identity, "host": host, "remote_hash": sync_content_hash(remote, ignored),
                "local_hash": sync_content_hash(kept), "ignored_operational_fields": ignored, "remote_updatedAt": remote.get("updatedAt")}
        previous = {"remote_hash": sync_content_hash(local, ignored), "remote_updatedAt": record.get("remote_updatedAt")}
    except NotFound:
        return {"action": "missing_remote"}
    except ExportSafetyError as exc:
        return {"action": "blocked", "reason": "unsafe_versionable_export", "paths": list(exc.paths)[:20]}
    except ProjectRootError:
        return {"action": "unknown", "diagnostic": "Arquivo rastreado fora do projeto; use pull com --path explícito."}
    except (ValueError, OSError, *TRANSPORT_ERRORS):
        return {"action": "unknown", "diagnostic": "Leitura local/remota ou seleção não comprovada; nada foi alterado."}
    found: dict[str, Any] = {key: value for key, value in (("operational_fields", [f for f in stale if f not in strip]),
                                                            ("strip_operational", strip)) if value}
    if same:
        pass
    elif remote_same:
        # Remoto igual ao da base anterior: só o arquivo mudou. A base é o remoto atual e a edição segue pendente.
        if not local_same:
            base["local_hash"], found["local_edit"] = export_hash, True
    elif local_same and unit["layout"] == "legacy":
        # Arquivo intocado desde o último pull/push: a base é o remoto daquele momento, que o próprio arquivo reproduz.
        base.update(previous)
        found["remote_changed"] = True
    else:
        return {"action": "needs_review", "reason": "content_differs", **found}
    return {"action": "rebaseline", "base": base, "file_hash": hashlib.sha256(raw).hexdigest(), **found,
            **({"stripped": json.dumps(kept, ensure_ascii=False, indent=2) + "\n"} if strip else {})}


def _locate(state: dict[str, Any], locator: tuple[str, ...]) -> Any:
    if locator[0] == "namespace":
        return ((state.get("tree_namespaces") or {}).get(locator[1]) or {}).get("workflows", {}).get(locator[2])
    return (state.get("workflows") or {}).get(locator[1])


def _command(profile: str, args: Any, workflow_ids: list[str] | None, adopt_other_identity: bool) -> str:
    """O mesmo rebaseline revisado (--id, --remote-*, --adopt-other-identity): o --write grava exatamente o plano."""
    parts = [f"n8n-agent cloud sync rebaseline --profile {shlex.quote(profile)}", *(f"--id {shlex.quote(str(v))}" for v in workflow_ids or [])]
    for flag, attr in (("--remote-project-id", "remote_project_id"), ("--remote-folder-id", "remote_folder_id"), ("--archived", "archived")):
        if getattr(args, attr, None) is not None:
            parts.append(f"{flag} {shlex.quote(str(getattr(args, attr)))}")
    if getattr(args, "recursive", None) is not None:
        parts.append("--recursive" if args.recursive else "--no-recursive")
    return " ".join(parts + (["--adopt-other-identity"] if adopt_other_identity else [])
                    + (["--strip-operational"] if getattr(args, "strip_operational", False) else []))


def _next_steps(units: list[dict[str, Any]], profile: str, write: bool, command: str) -> list[str]:
    p = shlex.quote(profile)
    actions = {unit["action"] for unit in units}
    review = {unit["layout"] for unit in units if unit["action"] == "needs_review"}
    recorded = [unit for unit in units if unit["action"] in ("rebaseline", "rebased")]
    steps = []
    if "rebaseline" in actions and not write:
        steps.append(f"Plano apenas: `{command} --write` registra as bases; " + (
            "dos arquivos, só remove os campos listados em strip_operational." if any(unit.get("strip_operational") for unit in recorded)
            else "arquivos não são alterados."))
    if any(unit.get("local_edit") for unit in recorded):
        steps.append(f"local_edit: o remoto não mudou desde a base anterior; a base é a do remoto e a edição local segue pendente: "
                     f"`n8n-agent cloud push <arquivo> --id <id> --profile {p}` a envia e é bloqueado se o remoto mudar antes.")
    if any(unit.get("remote_changed") for unit in recorded):
        steps.append(f"remote_changed: o remoto mudou desde o último sync e o arquivo não foi editado; a base é a do último sync e "
                     f"`n8n-agent cloud pull <id> --profile {p}` atualiza o arquivo no lugar.")
    if any(unit.get("strip_operational") for unit in recorded):
        steps.append(f"strip_operational: o --write {'removeu' if write else 'remove'} do arquivo só pinData/staticData (os vazios da "
                     "227cd92, ou todos com --strip-operational); o remoto mantém os dele e o push seguinte não os reenvia.")
    if any(unit.get("operational_fields") for unit in units):
        strip = command if "--strip-operational" in command else f"{command} --strip-operational"
        steps.append("operational_fields: o arquivo guarda pinData/staticData (snapshot de execução, possivelmente defasado), que ficam "
                     "fora da base. Remova esses campos do arquivo antes do push: o remoto mantém os dele e o pull atual não os exporta. "
                     f"Para o rebaseline removê-los (só esses campos), revise e rode `{strip} --write`. "
                     "Reenviar o snapshot antigo reverteria o estado de execução dos triggers.")
    if any(unit["situation"] == "operational_in_base" for unit in recorded):
        steps.append("operational_in_base: a base anterior (create de versão anterior) cobria pinData/staticData que o arquivo não tem; "
                     "refeita sem eles, execuções do trigger não viram remote_diverged no push.")
    if "legacy" in review:
        steps.append(f"needs_review (content_differs): arquivo e remoto mudaram desde a base anterior, ou ela não comprova qual lado mudou. "
                     f"Compare com `n8n-agent cloud diff <id> --against <arquivo> --profile {p}`. Para manter a edição local com proteção, "
                     f"guarde-a (o arquivo é versionado no Git), rode `n8n-agent cloud pull <id> --path <arquivo> --profile {p}`, reaplique "
                     f"a edição e envie com `n8n-agent cloud push <arquivo> --id <id> --profile {p}`, que bloqueia se o remoto mudar de novo.")
    if "remote_tree" in review:
        steps.append(f"needs_review em remote_tree: guarde a edição local (o arquivo é versionado no Git), atualize com "
                     f"`n8n-agent cloud sync pull --write --force --profile {p}` (revise o plano antes: descarta edições locais "
                     "gerenciadas), reaplique a edição e faça push normal.")
    if "other_identity" in actions:
        steps.append(f"other_identity: base registrada por outra identidade da conexão. Se a chave foi girada ou a pasta movida (mesma "
                     f"instância), confirme e rode `{command} --adopt-other-identity`; se for outra instância, faça pull explícito nesta "
                     "conexão (`cloud pull <id> --path <arquivo>`).")
    if "other_host" in actions:
        steps.append("other_host: base registrada para outro host (outra conexão); bases não atravessam hosts. Use o profile daquele "
                     "host, ou faça pull explícito nesta conexão (`cloud pull <id> --path <arquivo>`).")
    if "rebind_required" in actions:
        steps.append(f"rebind_required: namespace remote_tree de outra identidade; rode `n8n-agent cloud sync rebind --profile {p}` "
                     "(plano) e depois com --write.")
    if "parallel_tree" in actions:
        steps.append("parallel_tree: árvore paralela de versão anterior; o namespace da conexão atual já gerencia o mesmo projeto e o "
                     "rebind recusa. Mantenha os arquivos da conexão atual, compare com as cópias órfãs listadas e remova-as "
                     "manualmente, junto com o namespace órfão no estado; nada é apagado automaticamente.")
    if "out_of_selection" in actions:
        steps.append("out_of_selection: fora da seleção remota do profile (projeto, pasta, arquivados); ajuste profiles.<profile>.remote "
                     "ou os seletores --remote-*.")
    return steps


def rebaseline_bases(root: Path, client: Any, *, profile: str | None = None, args: Any = None, workflow_ids: list[str] | None = None,
                     allow_all_scope: bool = False, adopt_other_identity: bool = False, write: bool = False) -> dict[str, Any]:
    """allow_all_scope fica por compatibilidade: o rebaseline não depende do cloudScope."""
    profile = active_profile(load_project_config(root), profile)
    identity, host = _identity(client, profile, root), connection_host(client)
    state = load_state(root, profile)
    units, index = _tracked(state, profile, identity, host), file_index(root, state)
    for unit in units:
        shared = shared_file_ids(root, state, unit["id"], root / unit["file"], index)
        if shared:  # nunca base nem local_edit: o arquivo guarda o conteúdo de um só dos IDs
            unit.update(situation="shared_file", shared_with=shared, on_file=ids_on_file(root, state, root / unit["file"], index))
        elif (unit["situation"] == "base_ok" and all(r.get("ignored_operational_fields") == [] for _, r in unit["pairs"])
              and _no_operational(root, unit)):
            unit["situation"] = "operational_in_base"  # base do create anterior cobria o runtime: refeita só se mudar
    catalog = None
    if workflow_ids:
        wanted = {str(value) for value in workflow_ids}
        unknown = sorted(wanted - {unit["id"] for unit in units})
        if unknown:
            raise ValueError("Workflow não rastreado no estado deste profile: " + ", ".join(unknown) + ". Use pull explícito para criar a base.")
        units = [unit for unit in units if unit["id"] in wanted]
    else:
        # Lote: só workflows já rastreados, sob a seleção remota do profile. Sem cloudScope nem guarda de escrita em massa:
        # nada é exportado nem gravado no remoto, e o estado local só recebe bases comprovadas.
        catalog = fetch_selected_workflows(client, root, profile=profile, args=args)
        listed = {str(workflow.get("id")): workflow for workflow in catalog["data"]}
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
        else:
            context = {"selectors": catalog["selectors"], "listed": listed[unit["id"]]}
        unit.update(_verify(root, client, unit, context, identity, host, strip_all=bool(getattr(args, "strip_operational", False))))
        if situation == "operational_in_base" and (unit["action"] != "rebaseline" or all(
                unit["base"][key] == unit["pairs"][0][1].get(key) for key in ("remote_hash", "local_hash", "ignored_operational_fields"))):
            unit["action"] = "base_ok"  # a base existente continua válida; só uma base comprovada e diferente a substitui
    if write and any(unit["action"] == "rebaseline" for unit in units):
        state = load_state(root, profile)
        for unit in (u for u in units if u["action"] == "rebaseline"):
            targets = [_locate(state, locator) for locator, _ in unit["pairs"]]
            path = root / unit["file"]
            current = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            if any(target != planned for target, (_, planned) in zip(targets, unit["pairs"])) or current != unit["file_hash"]:
                unit.update(action="unknown", diagnostic="Arquivo ou estado mudou durante o rebaseline; nada foi alterado. Rode novamente.")
                continue
            try:
                if "stripped" in unit:
                    atomic_write_text(path, unit["stripped"])  # só pinData/staticData saem; a base já é a do arquivo sem eles
            except OSError:
                unit.update(action="unknown", diagnostic="Falha ao remover pinData/staticData do arquivo; base não registrada. Rode novamente.")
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
                **{key: unit[key] for key in ("reason", *FLAGS, "shared_with", "paths", "diagnostic") if key in unit}}
               for unit in units if unit["action"] != "base_ok"]
    shared = {unit["file"]: unit for unit in units if unit["action"] == "shared_file"}
    steps = [f"shared_file: {shared_file_step(root, profile, file, unit['on_file'], sorted({unit['id'], *unit['shared_with']}))}"
             for file, unit in shared.items()]
    return {"action": "rebaseline", "profile": profile, "dry_run": not write, "written": counts.get("rebased", 0),
            "complete": not counts.get("unknown") and not counts.get("blocked"),
            "needs_review": counts.get("needs_review", 0) + counts.get("shared_file", 0), "counts": counts, "actions": actions,
            "next_steps": steps + _next_steps(units, profile, write, _command(profile, args, workflow_ids, adopt_other_identity))}
