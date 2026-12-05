"""
# `credentials.py`

Grava/lista credenciais do projeto no store local do usuário.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.api import N8nApiError, N8nClient
from common.file_lock import FileLockError
from common.project_mode import assert_cloud_allowed
from common.project_config import (
    active_profile,
    load_project_config,
    load_secret_store,
    resolve_project_credentials,
    secret_store_path,
    set_project_credentials,
)
from common.runtime import display_path, resolve_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia credenciais locais do n8n-agent.")
    add_common_output_args(parser, include_max_results=False)
    subparsers = parser.add_subparsers(dest="command", required=True)

    set_cmd = subparsers.add_parser("set", help="Salva credenciais para um perfil.")
    set_cmd.add_argument("--profile")
    set_cmd.add_argument("--host")
    set_cmd.add_argument("--api-key")
    set_cmd.add_argument("--api-key-stdin", action="store_true")
    set_cmd.add_argument("--credential-ref", help="Referência de instância global já salva no credentials store.")
    set_cmd.add_argument("--instance", help="Salva host/API key em instances.<nome> e aponta o profile para essa instância.")
    set_cmd.add_argument(
        "--secret",
        action="append",
        default=[],
        help="Segredo extra KEY=VALUE. Pode repetir.",
    )

    list_cmd = subparsers.add_parser("list", help="Lista perfis com status redigido.")
    list_cmd.add_argument("--instances", action="store_true", help="Inclui instâncias globais salvas.")

    test_cmd = subparsers.add_parser("test", help="Testa host/API key do profile chamando a API n8n.")
    test_cmd.add_argument("--profile")
    test_cmd.add_argument("--timeout", type=int, default=15)
    test_cmd.add_argument(
        "--allow-cloud",
        action="store_true",
        help="Ignora bloqueio local-only para este teste explícito de credencial.",
    )
    return parser


def _parse_secret(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise SystemExit(f"Esperado KEY=VALUE em --secret: {value}")
    key, secret = value.split("=", 1)
    key = key.strip()
    if not key:
        raise SystemExit(f"Nome de segredo vazio em --secret: {value}")
    return key, secret


def _set_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    profile = active_profile(config, args.profile)
    api_key = args.api_key
    if args.api_key_stdin:
        api_key = sys.stdin.read().strip()
    secrets = dict(_parse_secret(item) for item in args.secret)
    if not any([args.host, api_key, secrets, args.credential_ref, args.instance]):
        raise SystemExit("Nada para salvar. Informe --host, --api-key/--api-key-stdin, --secret, --credential-ref ou --instance.")
    path = set_project_credentials(
        root,
        profile=profile,
        host=args.host,
        api_key=api_key,
        secrets=secrets,
        credential_ref=args.credential_ref,
        instance=args.instance,
    )
    resolved = resolve_project_credentials(root, profile=profile)
    return {
        "store": path,
        "project_id": config.get("id"),
        "profile": profile,
        "credential_ref": resolved.get("credential_ref"),
        "host_set": bool(resolved.get("host")),
        "api_key_set": bool(resolved.get("api_key")),
        "extra_secrets": sorted((resolved.get("secrets") or {}).keys()),
    }


def _list_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    store = load_secret_store()
    project = (store.get("projects") or {}).get(str(config.get("id") or ""), {})
    stored_profiles = project.get("profiles") if isinstance(project.get("profiles"), dict) else {}
    config_profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    profile_names = sorted(set(config_profiles or {}) | set(stored_profiles or {}) | {active_profile(config)})
    records = []
    for name in profile_names:
        item = (stored_profiles or {}).get(name, {})
        item = item if isinstance(item, dict) else {}
        resolved = resolve_project_credentials(root, profile=name)
        records.append(
            {
                "profile": name,
                "active": name == active_profile(config),
                "credential_ref": resolved.get("credential_ref"),
                "host_set": bool(resolved.get("host")),
                "api_key_set": bool(resolved.get("api_key")),
                "extra_secrets": sorted((resolved.get("secrets") or {}).keys()),
            }
        )
    payload: dict[str, Any] = {
        "store": secret_store_path(),
        "project_id": config.get("id"),
        "profiles": records,
        "total": len(records),
    }
    if args.instances:
        payload["instances"] = [
            {
                "name": name,
                "host_set": bool(item.get("host") or item.get("N8N_HOST")) if isinstance(item, dict) else False,
                "api_key_set": bool(item.get("api_key") or item.get("apiKey") or item.get("N8N_API_KEY")) if isinstance(item, dict) else False,
                "extra_secrets": sorted((item.get("secrets") or {}).keys()) if isinstance(item, dict) and isinstance(item.get("secrets"), dict) else [],
            }
            for name, item in sorted((store.get("instances") or {}).items())
        ]
    return payload


def _test_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    profile = active_profile(config, args.profile)
    resolved = resolve_project_credentials(root, profile=profile)
    if not resolved.get("host") or not resolved.get("api_key"):
        raise SystemExit(f"Credencial incompleta para profile {profile}: host_set={bool(resolved.get('host'))} api_key_set={bool(resolved.get('api_key'))}")
    assert_cloud_allowed(root, allow_cloud=bool(args.allow_cloud), operation="credentials test")
    client = N8nClient(host=str(resolved["host"]), api_key=str(resolved["api_key"]), timeout=args.timeout)
    try:
        response = client.get("/workflows", params={"limit": 1})
    except N8nApiError as exc:
        raise SystemExit(str(exc)) from exc
    data = response.get("data") if isinstance(response, dict) else response
    visible = len(data) if isinstance(data, list) else None
    return {
        "project_id": config.get("id"),
        "profile": profile,
        "credential_ref": resolved.get("credential_ref"),
        "host": resolved.get("host"),
        "ok": True,
        "visible_workflows_in_probe": visible,
    }


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "set":
        return _set_payload(args)
    if args.command == "list":
        return _list_payload(args)
    if args.command == "test":
        return _test_payload(args)
    raise SystemExit(f"Comando desconhecido: {args.command}")


def render_text(payload: dict[str, Any]) -> str:
    lines = []
    if payload.get("store"):
        lines.append(f"store: {display_path(payload['store'])}")
    lines.append(f"project_id: {payload['project_id']}")
    if "profile" in payload:
        lines.append(f"profile: {payload['profile']}")
        if payload.get("credential_ref"):
            lines.append(f"credential_ref: {payload['credential_ref']}")
        if payload.get("ok"):
            lines.append(f"host: {payload['host']}")
            lines.append("ok: true")
            return "\n".join(lines)
        lines.append(f"credentials: host_set={payload['host_set']} api_key_set={payload['api_key_set']} extra={','.join(payload['extra_secrets']) or '-'}")
        return "\n".join(lines)
    lines.append(f"profiles: {payload['total']}")
    for record in payload["profiles"]:
        marker = "*" if record.get("active") else "-"
        ref = f" ref={record['credential_ref']}" if record.get("credential_ref") else ""
        lines.append(f"  {marker} {record['profile']}: host_set={record['host_set']} api_key_set={record['api_key_set']}{ref} extra={','.join(record['extra_secrets']) or '-'}")
    if "instances" in payload:
        lines.append(f"instances: {len(payload['instances'])}")
        for record in payload["instances"]:
            lines.append(f"  {record['name']}: host_set={record['host_set']} api_key_set={record['api_key_set']} extra={','.join(record['extra_secrets']) or '-'}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except FileLockError as exc:  # store pessoal ocupado por outra execução: mensagem acionável, sem traceback
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
