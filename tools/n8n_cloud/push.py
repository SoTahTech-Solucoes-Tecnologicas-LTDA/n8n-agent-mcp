"""
# `push.py`

## O que faz
Envia um workflow JSON local via `PUT /api/v1/workflows/{id}`.

## Quando usar
Depois de validar e revisar uma alteração local.

## Comando mínimo
```bash
n8n-agent cloud push n8n-workflows/workflow.json
```

## Flags principais
- `--id`
- `--no-validate`
- `--activate-after`

## Exemplo curto de saída
```text
pushed: true
workflow: id
```
"""

from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.sync_state import _tree_record_for_file, ids_on_file, load_state, shared_file_ids, upsert_workflow_state, sync_content_hash
from common.api import N8nApiError
from common.capabilities import _identity, request_schema
from common.workflow_model import update_workflow_dto, publication_status
from common.remote_scope import selected_workflow_context, validate_selected_detail
from n8n_cloud.workflow_write import discover_write_contract, publication, preserve_omitted_operational, reconcile_save
from n8n_cloud._shared import add_cloud_args, build_client, handle_cloud_error, validate_before_push
from n8n_cloud.remote_sync import connection_host, shared_file_step, tree_layout_enabled
from n8n_local._shared import project_root, read_workflow_json, resolve_workflow_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Envia workflow local para n8n.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    parser.add_argument("workflow")
    parser.add_argument("--id", dest="workflow_id")
    parser.add_argument("--no-validate", action="store_true")
    parser.add_argument("--activate-after", action="store_true", help="Deprecated: explicit publish after saving draft; prefer cloud publish.")
    parser.add_argument("--force", action="store_true", help="Explicitly overwrite remote divergence/no sync base; does not bypass safe draft capability checks.")
    return parser


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _missing_base_step(root: Path, state: dict, record: dict, workflow_id: str, path: Path, identity: str, host: str,
                       tracked: str | None = None) -> str:
    """Próximo passo acionável para push sem base desta conexão (sem identidades, hosts ou segredos)."""
    profile = shlex.quote(str(state.get("profile") or "default"))
    wid = shlex.quote(workflow_id)
    namespaces = state.get("tree_namespaces") if isinstance(state.get("tree_namespaces"), dict) else {}
    for namespace in namespaces.values():
        managed = (namespace.get("workflows") or {}).get(workflow_id) if isinstance(namespace, dict) else None
        if (isinstance(managed, dict) and isinstance(managed.get("file"), str) and (root / managed["file"]).resolve() == path.resolve()
                and namespace.get("connection_identity") != identity):
            if (namespace.get("host") or None) not in (None, host):
                return "Arquivo de namespace remote_tree de outro host (outra conexão): use o profile e a conexão daquele host; bases não atravessam hosts."
            return (f"Arquivo de namespace remote_tree ligado a outra identidade da conexão (chave girada ou pasta movida): "
                    f"rode `n8n-agent cloud sync rebind --profile {profile}` e, após revisar o plano, repita com --write.")
    if not record and tracked:
        relative = shlex.quote(_relative(root, path))
        compare = (f"compare com `n8n-agent local diff {relative} --against {shlex.quote(tracked)}` e leve as mudanças ao arquivo rastreado"
                   if (root / tracked).is_file() else f"se este arquivo é aquele, renomeado ou movido, volte-o para {tracked} e repita o push")
        adopt = "" if tree_layout_enabled(root) else (f" Para adotar este arquivo, descartando as edições dele, rode "
                                                      f"`n8n-agent cloud pull {wid} --path {relative} --profile {profile}`.")
        return (f"O estado deste profile rastreia o workflow em outro arquivo ({tracked}); a base é daquele caminho e este arquivo "
                f"(cópia antiga ou paralela?) não a usa: {compare}.{adopt}")
    if not record:
        return "Sem base registrada para este arquivo nesta conexão: faça pull explícito (`cloud pull <id> --path <arquivo>`) ou use --force após revisar."
    if record.get("connection_identity") in (None, "", identity):
        return (f"Base de versão anterior ou incompleta (sem identidade da conexão ou hashes): rode `n8n-agent cloud sync rebaseline "
                f"--profile {profile} --id {wid}` e, após revisar o plano, repita com --write; o rebaseline só "
                "registra base comprovada e, do arquivo, só remove pinData/staticData vazios.")
    if (record.get("host") or None) not in (None, host):
        return "Base registrada para outro host (outra conexão): use o profile e a conexão daquele host; bases não atravessam hosts."
    return (f"Base registrada por outra identidade da conexão (chave girada ou pasta movida?): confirme e rode "
            f"`n8n-agent cloud sync rebaseline --profile {profile} --id {wid} --adopt-other-identity`; para outra instância, faça pull nesta conexão.")


def _diverged_step(root: Path, profile: str, workflow_id: str, path: Path) -> str:
    p, wid, relative = shlex.quote(profile), shlex.quote(workflow_id), shlex.quote(_relative(root, path))
    refresh = (f"`n8n-agent cloud sync pull --write --force --profile {p}` (revise o plano antes)" if tree_layout_enabled(root)
               else f"`n8n-agent cloud pull {wid} --path {relative} --profile {p}`")
    return (f"O remoto mudou desde a base registrada (UI ou outro agente). Compare com `n8n-agent cloud diff {wid} --against {relative} "
            f"--profile {p}`; para manter a edição com proteção, guarde-a (o arquivo é versionado no Git), atualize com {refresh}, "
            "reaplique a edição e repita o push.")


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    path = resolve_workflow_file(root, args.workflow, args)
    data = read_workflow_json(path)
    workflow_id = args.workflow_id or data.get("id")
    if not workflow_id:
        matches = [str(record_id) for record_id, record in (load_state(root, getattr(args, "profile", None)).get("workflows") or {}).items()
                   if isinstance(record, dict) and record.get("file") and (root / str(record["file"])).resolve() == path.resolve()]
        if len(matches) == 1:
            workflow_id = matches[0]
        else:
            raise SystemExit("Informe --id, mantenha id no arquivo ou faça pull para registrar uma identidade única pelo caminho.")
    validation = {"ok": True, "error": [], "warn": [], "info": []}
    if not args.no_validate:
        validation = validate_before_push(data)
        if not validation["ok"]:
            return {"file": path, "pushed": False, "blocked": True, "validation": validation}
    client = build_client(args)
    profile = getattr(args, "profile", None)
    selection = selected_workflow_context(client, root, str(workflow_id), profile=profile, args=args)
    identity = _identity(client, profile, root)
    remote = client.get(f"/workflows/{workflow_id}")
    validate_selected_detail(remote, selection)
    state = load_state(root, profile)
    legacy = (state.get("workflows") or {}).get(str(workflow_id))
    tracked = legacy["file"] if isinstance(legacy, dict) and isinstance(legacy.get("file"), str) and legacy["file"] else None
    if tracked and (root / tracked).resolve() == path.resolve():
        record = legacy
    else:
        # A base é a do arquivo enviado: o registro legado de outro arquivo (cópia antiga ou paralela, ou o último sync do
        # ID em outro projeto de remote_tree) nunca serve; vale só o namespace que gerencia exatamente este arquivo.
        record = _tree_record_for_file(root, state, str(workflow_id), path, identity) or {}
    host = connection_host(client)
    if not getattr(args, "force", False):
        shared = shared_file_ids(root, state, str(workflow_id), path) if record else []
        if shared:
            # Arquivo de mais de um ID (227cd92: slug igual): o conteúdo pode ser de outro workflow; nenhuma base vale para ele.
            return {"file": path, "pushed": False, "blocked": True, "reason": "shared_file", "validation": validation,
                    "next_step": shared_file_step(root, str(state.get("profile") or "default"), _relative(root, path),
                                                  ids_on_file(root, state, path), sorted({str(workflow_id), *shared}))}
        if not record.get("remote_hash") or record.get("connection_identity") != identity:
            return {"file": path, "pushed": False, "blocked": True, "reason": "missing_sync_base_for_connection", "validation": validation,
                    "next_step": _missing_base_step(root, state, record, str(workflow_id), path, identity, host,
                                                    tracked=None if record is legacy else tracked)}
        if any(field in data for field in record.get("ignored_operational_fields", [])):
            return {"file": path, "pushed": False, "blocked": True, "reason": "operational_field_requires_explicit_sync_base", "validation": validation,
                    "next_step": "O arquivo traz pinData/staticData, que a base desta conexão não inclui (snapshot de execução, possivelmente "
                                 "defasado): remova esses campos do arquivo e repita o push; o remoto mantém os dele."}
        if record["remote_hash"] != sync_content_hash(remote, record.get("ignored_operational_fields")):
            return {"file": path, "pushed": False, "blocked": True, "reason": "remote_diverged", "validation": validation,
                    "publication": publication_status(remote),
                    "next_step": _diverged_step(root, str(state.get("profile") or "default"), str(workflow_id), path)}
    contract = discover_write_contract(client, root=root, profile=profile)
    if publication_status(remote)["published"] and not contract["draft_parameter"]:
        return {"file": path, "pushed": False, "blocked": True, "reason": "safe_draft_save_not_proven", "validation": validation}
    intended = preserve_omitted_operational(data, remote)
    payload = update_workflow_dto(intended, request_schema(contract["report"], "PUT", f"/workflows/{workflow_id}"))
    mutation_error = None
    try:
        client.put(f"/workflows/{workflow_id}", json=payload,
                   **({"params": {"publishIfActive": "false"}} if contract["draft_parameter"] else {}))
    except (N8nApiError, PermissionError, TimeoutError, OSError) as exc:
        mutation_error = str(exc)
    # A response alone cannot prove publication/readiness, and a failed response may follow save.
    response, save_state = reconcile_save(client, str(workflow_id), payload)
    ignored_fields = [field for field in record.get("ignored_operational_fields", []) if field not in data]
    if save_state == "saved" and isinstance(response, dict):
        # Só save confirmado avança a base, com os hashes do planner; em remote_tree o mesmo
        # registro do namespace que gerencia este arquivo nesta conexão/projeto avança junto.
        upsert_workflow_state(root, profile=profile, workflow_id=str(workflow_id),
                              name=response.get("name") or data.get("name"), file=path,
                              remote_updated_at=response.get("updatedAt"), remote_hash=sync_content_hash(response, ignored_fields),
                              ignored_operational_fields=ignored_fields, remote_project_id=record.get("remote_project_id"),
                              local_hash=sync_content_hash(data), connection_identity=identity, host=host)
    result = {"file": path, "workflow": {"id": workflow_id, "name": data.get("name")},
              "pushed": save_state == "saved", "draft_state": save_state, "activated": False,
              "partial": bool(mutation_error and save_state == "saved"), "validation": validation,
              "publication": publication_status(response) if isinstance(response, dict) else {"state": "unknown"},
              "concurrency": "Sync-base checked before save; no atomic CAS is offered by this API."}
    if mutation_error:
        result["error"] = mutation_error
    if getattr(args, "activate_after", False) and save_state == "saved" and not mutation_error:
        try:
            published = publication(client, str(workflow_id), publish=True, contract=contract,
                                    root=root, profile=profile, source_args=args)
            published.pop("observed", None)
        except (ValueError, N8nApiError, PermissionError, TimeoutError, OSError) as exc:
            published = {"publication_confirmed": False, "state": "not_attempted", "error": str(exc)}
        result.update(publish_result=published, activated=published["publication_confirmed"],
                      partial=bool(not published["publication_confirmed"] or published.get("error")), deprecation="--activate-after is deprecated; use cloud publish explicitly.")
    return result


def render_text(payload: dict[str, object]) -> str:
    lines = [f"file: {payload['file']}", f"pushed: {payload['pushed']}"]
    if payload.get("blocked"):
        lines.append(f"blocked: {payload.get('reason', 'validation_failed')}")
        if payload.get("next_step"):
            lines.append(f"next_step: {payload['next_step']}")
        return "\n".join(lines)
    lines.append(f"workflow: {payload['workflow']['id']} {payload['workflow'].get('name') or ''}")
    lines.append(f"activated: {payload.get('activated', False)}")
    lines.append(f"draft_state: {payload.get('draft_state', 'unknown')}")
    if payload.get("error"):
        lines.append(str(payload["error"]))
    if payload.get("partial"):
        lines.append("partial: true; inspect publication state before retry")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        handle_cloud_error(exc)
    emit_result(args, payload, render_text)
    if not payload.get("pushed") or payload.get("partial"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
