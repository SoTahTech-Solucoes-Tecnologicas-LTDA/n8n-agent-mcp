"""
# `profile.py`

Gerencia profiles versionáveis do projeto.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, common_output_subparser, emit_result
from common.file_lock import FileLockError, atomic_write_text, root_lock
from common.project_config import (
    active_profile,
    credential_status,
    find_project_config,
    load_project_config,
    load_secret_store,
    public_host,
    resolve_project_credentials,
    shown_host,
)
from common.runtime import display_path, resolve_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia profiles do projeto.")
    add_common_output_args(parser, include_max_results=False)
    common = common_output_subparser(include_max_results=False)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list", parents=[common], help="Lista profiles do config e status de credenciais.")

    set_active = subparsers.add_parser("set-active", parents=[common], help="Define activeProfile no n8n-agent.json.")
    set_active.add_argument("profile")
    set_active.add_argument("--host", help="Host público da instância para gravar no profile versionável.")
    return parser


def _read_project_config_file(root: Path) -> tuple[Path, dict[str, Any]]:
    path = find_project_config(root)
    if path is None:
        raise SystemExit("Config versionável não encontrada. Rode `n8n-agent project init` ou `project config init` primeiro.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"Config inválida: {display_path(path)}")
    return path, data


def _profile_names(root: Path, config: dict[str, Any]) -> list[str]:
    names: set[str] = set()
    profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    names.update(str(name) for name in profiles)
    store = load_secret_store()
    project = (store.get("projects") or {}).get(str(config.get("id") or ""), {})
    stored = project.get("profiles") if isinstance(project.get("profiles"), dict) else {}
    names.update(str(name) for name in stored)
    names.add(active_profile(config))
    return sorted(names)


def _list_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    current = active_profile(config)
    records = []
    for name in _profile_names(root, config):
        credentials = resolve_project_credentials(root, profile=name)
        profile_data = (config.get("profiles") or {}).get(name, {})
        records.append(
            {
                "profile": name,
                "active": name == current,
                "in_config": isinstance(profile_data, dict) and name in (config.get("profiles") or {}),
                "host": shown_host(profile_data.get("host")) if isinstance(profile_data, dict) else None,  # nunca usuário/senha/token de URL
                **credential_status(credentials),
            }
        )
    return {"root": root, "active_profile": current, "profiles": records, "total": len(records)}


def _set_active_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    try:  # o host vai para o arquivo versionado: nunca com usuário/senha/token embutidos
        host = public_host(args.host) if args.host else None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    _read_project_config_file(root)  # erro acionável antes de criar lock em pasta sem projeto
    # Relê e grava sob o lock do root: setup ou outro set-active simultâneos não perdem profiles.
    with root_lock(root):
        path, data = _read_project_config_file(root)
        profiles = data.setdefault("profiles", {})
        if not isinstance(profiles, dict):
            profiles = {}
            data["profiles"] = profiles
        profile_data = profiles.setdefault(args.profile, {})
        if not isinstance(profile_data, dict):
            profile_data = {}
            profiles[args.profile] = profile_data
        if host:
            profile_data["host"] = host
        data["activeProfile"] = args.profile
        atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"root": root, "config_file": path, "active_profile": args.profile, "profile": profile_data}


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "list":
        return _list_payload(args)
    if args.command == "set-active":
        return _set_active_payload(args)
    raise SystemExit(f"Comando desconhecido: {args.command}")


def render_text(payload: dict[str, Any]) -> str:
    lines = [f"root: {display_path(payload['root'])}"]
    if "config_file" in payload:
        lines.append(f"config_file: {display_path(payload['config_file'])}")
        lines.append(f"active_profile: {payload['active_profile']}")
        return "\n".join(lines)
    lines.append(f"active_profile: {payload['active_profile']}")
    lines.append(f"profiles: {payload['total']}")
    for record in payload["profiles"]:
        marker = "*" if record["active"] else "-"
        lines.append(
            f"  {marker} {record['profile']}: "
            f"in_config={record['in_config']} host_set={record['host_set']} "
            f"api_key_set={record['api_key_set']} source={record.get('api_key_source') or '-'} extra={','.join(record['extra_secrets']) or '-'}"
            + (f"\n    BLOQUEADO: {record['action']}" if record.get("blocked") else "")
        )
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except FileLockError as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
