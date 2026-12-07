"""
# `pull.py`

## O que faz
Baixa um workflow remoto por ID e escreve no disco.

## Quando usar
Antes de editar um workflow que pode ter sido alterado na UI do n8n.

## Comando mínimo
```bash
n8n-agent cloud pull wFkn10gchPHZxnQ0
```

## Flags principais
- `--path`
- `--keep-meta`
- `--dry-run`

## Exemplo curto de saída
```text
workflow: id
path: n8n-workflows/name.json
written: true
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
from common.fs import write_json_canonical
from common.export_safety import assert_versionable_export
from common.sync_state import file_index, ids_on_file, shared_file_ids, upsert_workflow_state, sync_content_hash, load_state
from common.capabilities import _identity
from common.project_config import active_profile, load_project_config
from n8n_cloud._shared import (
    add_cloud_args,
    add_scope_arg,
    build_client,
    clean_workflow_payload,
    assert_scope_is_safe_for_bulk_write,
    handle_cloud_error,
    local_destination,
    maybe_filter_by_scope,
    render_scope_lines,
    resolve_project_output_path,
)
from n8n_cloud.remote_sync import connection_host, shared_file_step
from n8n_local._shared import canonical_hash, node_line_index, project_root, read_workflow_json, structural_diff_data


def _refuse_shared(root: Path, args: argparse.Namespace, state: dict[str, object], workflow_ids: list[str]) -> None:
    """Sem --path, nunca grava no lugar um arquivo rastreado por mais de um ID: apagaria a cópia local do outro workflow."""
    index = file_index(root, state)
    for workflow_id in workflow_ids:
        record = (state.get("workflows") or {}).get(workflow_id)
        if isinstance(record, dict) and isinstance(record.get("file"), str) and record["file"]:
            shared = shared_file_ids(root, state, workflow_id, root / record["file"], index)
            if shared:
                raise ValueError(shared_file_step(root, active_profile(load_project_config(root), getattr(args, "profile", None)), record["file"],
                                                  ids_on_file(root, state, root / record["file"], index), sorted({workflow_id, *shared})))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Puxa workflow remoto para JSON local.")
    add_common_output_args(parser)
    add_cloud_args(parser)
    add_scope_arg(parser)
    parser.add_argument("workflow_id", nargs="?")
    parser.add_argument("--path")
    parser.add_argument("--keep-meta", action="store_true")
    parser.add_argument("--include-operational-data", action="store_true", help="Explicitly include pinned/static execution data; review before versioning.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-external-path", action="store_true", help="Permite --path fora do root do projeto.")
    parser.add_argument("--allow-all-scope", action="store_true", help="Permite pull por escopo quando cloudScope.mode=all.")
    return parser


def _unproven(root: Path, record: object, identity: str, host: str) -> bool:
    """Arquivo rastreado deste profile para o ID sem a identidade atual (versão anterior, chave girada ou pasta movida).

    Host salvo diferente é outra conexão: segue o caminho próprio por conexão, sem bloquear.
    """
    return (isinstance(record, dict) and record.get("connection_identity") != identity and (record.get("host") or None) in (None, host)
            and isinstance(record.get("file"), str) and bool(record["file"]) and (root / record["file"]).is_file())


def _tracked_without_base(root: Path, args: argparse.Namespace, blocked: list[tuple[str, dict[str, object]]]) -> str:
    profile = shlex.quote(active_profile(load_project_config(root), getattr(args, "profile", None)))
    single = blocked[0] if len(blocked) == 1 else None
    adopt = any(record.get("connection_identity") for _, record in blocked)
    listing = ", ".join(f"{wid} → {record['file']}" for wid, record in blocked[:10]) + (f" e mais {len(blocked) - 10}" if len(blocked) > 10 else "")
    rebaseline = (f"n8n-agent cloud sync rebaseline --profile {profile}" + (f" --id {shlex.quote(single[0])}" if single else "")
                  + (" --adopt-other-identity" if adopt else ""))
    overwrite = (f"n8n-agent cloud pull {shlex.quote(single[0])} --path {shlex.quote(str(single[1]['file']))}" if single
                 else "n8n-agent cloud pull <id> --path <arquivo>") + f" --profile {profile}"
    return (f"Workflow já rastreado neste profile sem a identidade desta conexão ({listing}). Nada foi gravado: sem --path, o pull "
            "gravaria uma cópia paralela nome--<hash>.json e deixaria o arquivo rastreado, com suas edições, para trás. "
            f"Registre a base sem pull com `{rebaseline}` (plano; depois repita com --write)"
            + (", se a chave foi girada ou a pasta movida (mesma instância; outra instância pede outro profile)" if adopt else "")
            + f". Para descartar as edições locais, sobrescreva o arquivo rastreado: `{overwrite}`.")


def _plan_pull_one(
    args: argparse.Namespace,
    *,
    root: Path,
    client: object,
    remote: dict[str, object],
    selection_context: dict[str, object] | None = None,
    reserved_paths: set[Path] | None = None,
) -> dict[str, object]:
    workflow_id = str(remote.get("id") or args.workflow_id or "")
    remote_full = client.get(f"/workflows/{workflow_id}") if workflow_id else remote
    remote = remote_full if isinstance(remote_full, dict) else remote
    from common.remote_scope import validate_selected_detail
    validate_selected_detail(remote, selection_context)
    payload = remote if args.keep_meta else clean_workflow_payload(remote)
    excluded = []
    if not getattr(args, "include_operational_data", False):
        payload = dict(payload)
        for field in ("pinData", "staticData"):
            if field in payload:
                payload.pop(field)
                excluded.append(field)
    assert_versionable_export(payload)
    if args.path:
        target = resolve_project_output_path(root, args.path, allow_external=bool(args.allow_external_path))
    else:
        from common.project_config import workflow_relative_path
        from n8n_local._shared import workflows_root
        import hashlib
        identity = _identity(client, getattr(args, "profile", None), root)
        state = load_state(root, getattr(args, "profile", None))
        if reserved_paths is None:  # o lote já conferiu todos os IDs antes de planejar
            _refuse_shared(root, args, state, [workflow_id])
        record = (state.get("workflows") or {}).get(workflow_id, {})
        if record.get("connection_identity") == identity and record.get("file") and (root / record["file"]).exists():
            target = resolve_project_output_path(root, record["file"], allow_external=bool(args.allow_external_path))
        elif _unproven(root, record, identity, connection_host(client)):
            raise ValueError(_tracked_without_base(root, args, [(workflow_id, record)]))
        else:
            config = load_project_config(root)
            if config.get("sync", {}).get("layout") == "by_profile":
                target = workflows_root(root) / workflow_relative_path(root, remote, config, profile=getattr(args, "profile", None))
                target = resolve_project_output_path(root, target)
            else:
                target = local_destination(root, remote)
            if target.exists() or target in (reserved_paths or set()):
                # No identity proof for this path: do not overwrite another profile,
                # connection or an untracked file simply because its name/ID matches.
                suffix = hashlib.sha256((identity + ":" + workflow_id).encode()).hexdigest()[:12]
                target = target.with_name(f"{target.stem}--{suffix}.json")
                if target.exists() or target in (reserved_paths or set()):
                    raise ValueError("Destino sem identidade comprovada já existe; revise e informe --path explicitamente.")
    if reserved_paths is not None:
        if target in reserved_paths:
            raise ValueError("Batch export destination collision; no files written.")
        reserved_paths.add(target)
    before = read_workflow_json(target) if target.exists() else {}
    assert_versionable_export(before)
    result = {
        "workflow": {"id": remote.get("id"), "name": remote.get("name")},
        "path": target,
        "written": not args.dry_run,
        "excluded_operational_fields": excluded,
        "diff": structural_diff_data(
            before,
            payload,
            side_a_label="local_file",
            side_b_label="remote_n8n",
            side_a_lines=node_line_index(target) if before else None,
        )
        if before
        else {"created": True, "compare": {"side_a": "local_file", "side_b": "remote_n8n"}},
    }

    return {"result": result, "remote": remote, "payload": payload, "excluded": excluded, "target": target}


def _apply_pull_plan(args: argparse.Namespace, root: Path, client: object, plan: dict[str, object]) -> dict[str, object]:
    remote, payload, excluded, target = (plan[key] for key in ("remote", "payload", "excluded", "target"))
    if not args.dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        write_json_canonical(target, payload)
        upsert_workflow_state(
            root,
            profile=getattr(args, "profile", None),
            workflow_id=str(remote.get("id") or args.workflow_id),
            name=remote.get("name"),
            file=target,
            remote_updated_at=remote.get("updatedAt"),
            remote_hash=sync_content_hash(remote, excluded),
            ignored_operational_fields=excluded,
            connection_identity=_identity(client, getattr(args, "profile", None), root),
            local_hash=canonical_hash(payload),
            host=connection_host(client),
        )
    return plan["result"]


def _pull_one(args: argparse.Namespace, *, root: Path, client: object, remote: dict[str, object],
              selection_context: dict[str, object] | None = None) -> dict[str, object]:
    plan = _plan_pull_one(args, root=root, client=client, remote=remote, selection_context=selection_context)
    return _apply_pull_plan(args, root, client, plan)


def pull_selected_scope(
    client: object,
    root: Path,
    *,
    profile: str | None = None,
    allow_all_scope: bool = False,
    dry_run: bool = False,
    max_results: int = 100,
    args: argparse.Namespace | None = None,
) -> dict[str, object]:
    """Pull all remote workflows matching the configured scope (works across all projects when projectId is None)."""
    args = args or argparse.Namespace(
        root=str(root),
        profile=profile,
        dry_run=dry_run,
        keep_meta=False,
        include_operational_data=False,
        path=None,
        allow_external_path=False,
        workflow_id=None,
        max_results=max_results,
        remote_project_id=None,
        remote_folder_id=None,
        recursive=None,
        archived=None,
        allow_all_scope=allow_all_scope,
    )
    assert_scope_is_safe_for_bulk_write(root, allow_all_scope=bool(allow_all_scope))
    from common.remote_scope import fetch_selected_workflows
    selected_catalog = fetch_selected_workflows(client, root, profile=profile, args=args)
    remote_workflows, scope_payload, scope_warnings = maybe_filter_by_scope(root, selected_catalog["data"], enabled=True)
    identity, host = _identity(client, profile, root), connection_host(client)
    state = load_state(root, profile)
    tracked, batch = state.get("workflows") or {}, list(dict.fromkeys(str(remote.get("id")) for remote in remote_workflows))
    _refuse_shared(root, args, state, batch)  # antes de qualquer escrita, como os demais bloqueios do lote
    blocked = [(wid, tracked[wid]) for wid in batch if _unproven(root, tracked.get(wid), identity, host)]
    if blocked:
        raise ValueError(_tracked_without_base(root, args, blocked))  # todos de uma vez, antes de qualquer escrita
    # Preflight the entire batch, including existing files and diffs, before any
    # write/state mutation. A later unsafe workflow cannot leave silent partial output.
    reserved_paths: set[Path] = set()
    plans = [_plan_pull_one(args, root=root, client=client, remote=remote, reserved_paths=reserved_paths,
                            selection_context={"selectors": selected_catalog["selectors"], "listed": remote})
             for remote in remote_workflows]
    records = [_apply_pull_plan(args, root, client, plan) for plan in plans]
    written = sum(1 for item in records if item.get("written"))
    payload: dict[str, object] = {
        "scope": scope_payload,
        "workflows": records[:max_results],
        "total": len(records),
        "written": written,
        "dry_run": bool(args.dry_run),
    }
    if scope_warnings:
        payload["warnings"] = scope_warnings
    return payload


def collect_payload(args: argparse.Namespace) -> dict[str, object]:
    root = project_root(args)
    from n8n_cloud.remote_sync import tree_layout_enabled, sync_remote_tree
    from common.remote_scope import remote_selectors
    if tree_layout_enabled(root):
        if args.path or args.keep_meta or getattr(args, "include_operational_data", False):
            raise ValueError("remote_tree usa export sanitizado e caminho gerenciado; remova --path/--keep-meta/--include-operational-data ou use layout legado explicitamente.")
        if bool(args.scope) == bool(args.workflow_id):
            raise ValueError("Informe workflow_id ou --scope, exclusivamente.")
        result = sync_remote_tree(root, build_client(args), profile=args.profile,
                                  selectors=remote_selectors(root, profile=args.profile, args=args),
                                  only_id=args.workflow_id, scope=bool(args.scope),
                                  allow_all_scope=args.allow_all_scope, write=not args.dry_run)
        from n8n_cloud.remote_sync import present_sync_plan
        return {**present_sync_plan(result, max_results=args.max_results), "remote_tree": True}
    if args.scope and args.workflow_id:
        raise SystemExit("Use workflow_id ou --scope, não ambos.")
    if not args.scope and not args.workflow_id:
        raise SystemExit("Informe workflow_id para pull unitário ou use --scope para pull do escopo do projeto.")
    if args.scope and args.path:
        raise SystemExit("--path só é permitido no pull unitário; pull por escopo usa sync.pathRules/workflowsDir.")

    client = build_client(args)
    if not args.scope:
        from common.remote_scope import selected_workflow_context
        context = selected_workflow_context(client, root, args.workflow_id, profile=args.profile, args=args)
        return _pull_one(args, root=root, client=client, remote={"id": args.workflow_id}, selection_context=context)

    return pull_selected_scope(
        client,
        root,
        profile=args.profile,
        allow_all_scope=bool(args.allow_all_scope),
        dry_run=bool(args.dry_run),
        max_results=args.max_results,
        args=args,
    )


def render_text(payload: dict[str, object]) -> str:
    if payload.get("remote_tree"):
        import json
        return json.dumps(payload, ensure_ascii=False, indent=2)
    if "scope" in payload:
        lines = [*render_scope_lines(payload["scope"]), f"workflows: {payload['total']}", f"written: {payload['written']}"]
        for warning in payload.get("warnings", []):
            lines.append(
                f"warning: {warning['field']} regex inválida; usando busca literal escaped={warning['escaped']}"
            )
        for item in payload["workflows"]:
            workflow = item["workflow"]
            lines.append(f"  {workflow['id']} {workflow['name']} -> {item['path']} written={item['written']}")
        return "\n".join(lines)
    return "\n".join(
        [
            f"workflow: {payload['workflow']['id']} {payload['workflow']['name']}",
            f"path: {payload['path']}",
            f"written: {payload['written']}",
        ]
    )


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
    if payload.get("remote_tree") and (payload.get("blocked") or payload.get("partial") or not payload.get("complete")):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
