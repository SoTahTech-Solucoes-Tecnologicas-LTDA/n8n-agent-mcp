"""
# `config.py`

Gerencia o `n8n-agent.json` do projeto.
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

from common.cli import add_common_output_args, emit_result
from common.project_config import (
    active_profile,
    examples_dir,
    find_local_config,
    find_project_config,
    load_project_config,
    master_prompt_path,
    project_fingerprint,
    redact,
    resolve_project_credentials,
    workflows_dir,
)
from common.project_mode import is_local_only, mode_path, read_mode
from common.runtime import display_path, resolve_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia config do projeto n8n-agent.")
    add_common_output_args(parser, include_max_results=False)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="Cria n8n-agent.json.")
    init.add_argument("--name")
    init.add_argument("--id")
    init.add_argument("--profile", default="default")
    init.add_argument("--host")
    init.add_argument("--workflows-dir", default="n8n-workflows")
    init.add_argument("--examples-dir", default=".n8n-agent/examples")
    init.add_argument("--sync-layout", choices=("flat", "by_tag", "by_tag_or_flat", "by_profile"), default="flat")
    init.add_argument("--force", action="store_true")

    show = subparsers.add_parser("show", help="Mostra config resolvida.")
    show.add_argument("--profile")
    show.add_argument("--with-secrets-status", action="store_true")
    return parser


def _init_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    path = root / "n8n-agent.json"
    if path.exists() and not args.force:
        raise SystemExit(f"Config já existe: {display_path(path)}. Use --force para substituir.")
    profile_data: dict[str, Any] = {}
    if args.host:
        profile_data["host"] = args.host.rstrip("/")
    payload = {
        "version": 1,
        "name": args.name or root.name,
        "id": args.id or project_fingerprint(root),
        "activeProfile": args.profile,
        "workflowsDir": args.workflows_dir,
        "prompts": {
            "master": "prompts/PROMPT_INICIAL_N8N_AGENTE.md",
            "contextFiles": ["context/n8n-agent/*.md", "context/*.md"],
        },
        "examples": {
            "dir": args.examples_dir,
        },
        "sync": {
            "layout": args.sync_layout,
            "pathRules": [],
        },
        "cloudScope": {
            "mode": "manifest",
            "tags": [],
            "nameRegex": None,
            "workflowIds": [],
            "includeInactive": True,
        },
        "profiles": {
            args.profile: profile_data,
        },
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"created": path, "config": payload}


def _show_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    profile = active_profile(config, getattr(args, "profile", None))
    payload: dict[str, Any] = {
        "root": root,
        "config_file": find_project_config(root),
        "local_config_file": find_local_config(root),
        "project_id": config.get("id"),
        "name": config.get("name"),
        "active_profile": profile,
        "workflows_dir": workflows_dir(root, config),
        "examples_dir": examples_dir(root, config),
        "master_prompt": master_prompt_path(root, config),
        "mode": {
            "local_only": is_local_only(root),
            "mode_file": mode_path(root),
            "project_mode": read_mode(root),
        },
        "config": redact({key: value for key, value in config.items() if not key.startswith("_")}),
    }
    if args.with_secrets_status:
        creds = resolve_project_credentials(root, profile=profile)
        payload["credentials"] = {
            "profile": creds.get("profile"),
            "host_set": bool(creds.get("host")),
            "api_key_set": bool(creds.get("api_key")),
            "extra_secrets": sorted((creds.get("secrets") or {}).keys()),
        }
    return payload


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "init":
        return _init_payload(args)
    if args.command == "show":
        return _show_payload(args)
    raise SystemExit(f"Comando desconhecido: {args.command}")


def render_text(payload: dict[str, Any]) -> str:
    if "created" in payload:
        return f"created: {display_path(payload['created'])}"
    lines = [
        f"root: {display_path(payload['root'])}",
        f"project_id: {payload['project_id']}",
        f"profile: {payload['active_profile']}",
        f"workflows_dir: {display_path(payload['workflows_dir'])}",
        f"examples_dir: {display_path(payload['examples_dir'])}",
        f"master_prompt: {display_path(payload['master_prompt'])}",
        f"local_only: {payload['mode']['local_only']}",
    ]
    credentials = payload.get("credentials")
    if isinstance(credentials, dict):
        lines.append(f"credentials: host_set={credentials['host_set']} api_key_set={credentials['api_key_set']} extra={','.join(credentials['extra_secrets']) or '-'}")
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    payload = collect_payload(args)
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
