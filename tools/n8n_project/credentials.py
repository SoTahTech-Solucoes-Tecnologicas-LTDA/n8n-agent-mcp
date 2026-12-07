"""
# `credentials.py`

Grava/lista credenciais do projeto no store local do usuário.
"""

from __future__ import annotations

import argparse
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, common_output_subparser, emit_result
from common.api import N8nApiError, N8nClient
from common.file_lock import FileLockError
from common.gitignore_check import git_toplevel
from common.project_mode import assert_cloud_allowed
from common.project_config import (
    CredentialSecurityError,
    KEY_COMMAND,
    KEY_FIELDS,
    active_profile,
    api_key_present,
    connection_credentials,
    credential_status,
    find_project_config,
    load_project_config,
    load_secret_store,
    resolve_project_credentials,
    secret_store_path,
    set_project_credentials,
)
from common.runtime import display_path, resolve_root
from common.secret_refs import SecretCommandError, parse_secret_command, secret_command

COMMAND_HELP = "sem shell; executado só quando uma conexão precisa do valor, que nunca é gravado. Ex.: \"op read op://Cofre/item/credential\", \"security find-generic-password -s n8n-agent -a prod -w\", \"secret-tool lookup service n8n-agent account prod\", \"pass show n8n/prod\", \"bw get password n8n-prod\"."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia credenciais locais do n8n-agent.")
    add_common_output_args(parser, include_max_results=False)
    common = common_output_subparser(include_max_results=False)
    subparsers = parser.add_subparsers(dest="command", required=True)

    set_cmd = subparsers.add_parser("set", parents=[common], help="Salva credenciais para um perfil.")
    set_cmd.add_argument("--profile")
    set_cmd.add_argument("--host", help="Host do registro; a chave do registro só é enviada a ele.")
    set_cmd.add_argument("--api-key", help="Evite: fica no histórico do shell. Prefira --api-key-stdin ou --api-key-command.")
    set_cmd.add_argument("--api-key-stdin", action="store_true")
    set_cmd.add_argument("--api-key-command", help="Comando que imprime a API key na primeira linha; o store guarda o comando, não a chave; " + COMMAND_HELP)
    set_cmd.add_argument("--native-token-command", help="Comando que imprime o token do MCP nativo (segredo nativeMcpToken); " + COMMAND_HELP)
    set_cmd.add_argument("--credential-ref", help="Vincula o profile a uma instância global existente; remove host/chave/comando próprios do profile.")
    set_cmd.add_argument("--instance", help="Salva host/API key em instances.<nome> e aponta o profile para essa instância, removendo a conexão direta do profile.")
    set_cmd.add_argument("--no-link", action="store_true", help="Com --instance: altera só a instância global (vale para todos os repositórios vinculados), sem vincular nem alterar o profile deste repositório.")
    set_cmd.add_argument(
        "--secret",
        action="append",
        default=[],
        help="Segredo extra KEY=VALUE. Pode repetir.",
    )

    list_cmd = subparsers.add_parser("list", parents=[common], help="Lista perfis com status redigido.")
    list_cmd.add_argument("--instances", action="store_true", help="Inclui instâncias globais salvas.")

    test_cmd = subparsers.add_parser("test", parents=[common], help="Testa host/API key do profile chamando a API n8n.")
    test_cmd.add_argument("--profile")
    test_cmd.add_argument("--timeout", type=int, default=15)
    test_cmd.add_argument(
        "--allow-cloud",
        action="store_true",
        help="Ignora bloqueio local-only para este teste explícito de credencial.",
    )
    return parser


def _parse_secret(value: str) -> tuple[str, str]:
    # O argumento pode ser o próprio segredo: a mensagem nunca o repete.
    if "=" not in value:
        raise SystemExit("Esperado KEY=VALUE em --secret; valor omitido.")
    key, secret = value.split("=", 1)
    key = key.strip()
    if not key:
        raise SystemExit("Nome de segredo vazio em --secret (use KEY=VALUE); valor omitido.")
    return key, secret


def connection_status(resolved: dict[str, Any]) -> dict[str, Any]:
    return {"credential_ref": resolved.get("credential_ref"), **credential_status(resolved)}


def _instance_root(root: Path) -> Path:
    """Raiz para --no-link, que altera só a instância global e nenhum repositório. Fora de um projeto (por exemplo, no diretório
    pessoal, de onde se roda `project migrate --scan ~/repos`) a pasta não é repositório: a recusa de store dentro do repositório
    vale para o repositório Git que contém a pasta, se houver; sem ele, para nenhum (raiz inexistente ao lado do store, que nunca o contém)."""
    if find_project_config(root) is not None:
        return root
    return git_toplevel(root) or secret_store_path().parent / "sem-repositorio"


def _set_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    profile = active_profile(config, args.profile)
    api_key = args.api_key
    if args.api_key_stdin:
        api_key = sys.stdin.read().strip()
    secrets: dict[str, Any] = dict(_parse_secret(item) for item in args.secret)
    try:
        command = parse_secret_command(args.api_key_command) if args.api_key_command else None
        if args.native_token_command:
            secrets["nativeMcpToken"] = {"command": parse_secret_command(args.native_token_command)}
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if not any([args.host, api_key, command, secrets, args.credential_ref, args.instance]):
        raise SystemExit("Nada para salvar. Informe --host, --api-key-stdin/--api-key-command, --secret, --native-token-command, --credential-ref ou --instance.")
    if args.no_link and (args.credential_ref or not args.instance):
        raise SystemExit("--no-link só vale com --instance NOME: atualiza a instância global sem vincular nem alterar o profile deste repositório.")
    if args.no_link and not (args.host or api_key or command or secrets):
        raise SystemExit("--no-link altera só a instância: informe --host, --api-key-stdin/--api-key-command, --secret ou --native-token-command.")
    if (api_key or command) and not args.host and not (args.credential_ref and not args.instance):  # essa combinação tem recusa própria abaixo
        # A chave fica presa ao host do mesmo registro, e o host do config do repositório não a vincula sozinho: sem --host aqui
        # (e sem host já salvo no registro), o registro nasceria inutilizável.
        try:
            store = load_secret_store()
        except (OSError, ValueError):
            store = {"projects": {}, "instances": {}}
        target = (store.get("instances") or {}).get(args.instance) if args.instance else \
            ((store.get("projects") or {}).get(str(config.get("id")), {}).get("profiles") or {}).get(profile)
        if not (isinstance(target, dict) and any(target.get(name) for name in ("host", "N8N_HOST"))):
            where = f"--instance {shlex.quote(args.instance)}" if args.instance else f"--profile {shlex.quote(profile)}"
            raise SystemExit(f"A chave (ou o comando) fica presa ao host do mesmo registro, e o registro {where} ainda não tem host: informe --host URL na mesma chamada "
                             "(o host do config do repositório não vincula a chave sozinho). Nada foi gravado.")
    outcome: dict[str, Any] = {}
    try:
        path = set_project_credentials(
            _instance_root(root) if args.no_link else root,
            profile=profile,
            host=args.host,
            api_key=api_key,
            secrets=secrets,
            credential_ref=args.credential_ref,
            instance=args.instance,
            api_key_command=command,
            outcome=outcome,
            link=not args.no_link,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if args.no_link:  # o profile deste repositório não muda: mostra só a instância
        payload = {"store": path, "project_id": config.get("id"), "instance": args.instance, "linked": False, **_instance_status(load_secret_store()["instances"].get(args.instance))}
    else:
        payload = {"store": path, "project_id": config.get("id"), "profile": profile, **connection_status(resolve_project_credentials(root, profile=profile))}
    if (args.credential_ref or args.instance) and not args.no_link:
        payload["direct_connection_replaced"] = outcome["direct_connection_replaced"]
    commands = [command, secrets["nativeMcpToken"]["command"] if args.native_token_command else None]
    if any(argv and shutil.which(argv[0]) is None for argv in commands):
        payload["warnings"] = ["Executável do comando de segredo não encontrado no PATH atual; ele roda no diretório pessoal, sem shell. Use caminho absoluto ou ajuste o PATH."]
    return payload


def _instance_status(item: Any) -> dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    command = secret_command(item.get(KEY_COMMAND))
    return {
        "host_set": bool(item.get("host") or item.get("N8N_HOST")),
        "api_key_set": bool(command or any(item.get(name) for name in KEY_FIELDS)),
        "api_key_source": "command" if command else "instance" if any(item.get(name) for name in KEY_FIELDS) else None,
        "extra_secrets": sorted(item["secrets"]) if isinstance(item.get("secrets"), dict) else [],
    }


def _list_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    store = load_secret_store()
    project = (store.get("projects") or {}).get(str(config.get("id") or ""), {})
    stored_profiles = project.get("profiles") if isinstance(project.get("profiles"), dict) else {}
    config_profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    profile_names = sorted(set(config_profiles or {}) | set(stored_profiles or {}) | {active_profile(config)})
    records = [
        {"profile": name, "active": name == active_profile(config), **connection_status(resolve_project_credentials(root, profile=name))}
        for name in profile_names
    ]
    payload: dict[str, Any] = {
        "store": secret_store_path(),
        "project_id": config.get("id"),
        "profiles": records,
        "total": len(records),
    }
    if args.instances:
        payload["instances"] = [{"name": name, **_instance_status(item)} for name, item in sorted((store.get("instances") or {}).items())]
    return payload


def _test_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    config = load_project_config(root)
    profile = active_profile(config, args.profile)
    presence = resolve_project_credentials(root, profile=profile)
    if presence.get("blocked"):
        raise SystemExit(str(presence["blocked"]))
    if not presence.get("host") or not api_key_present(presence):
        raise SystemExit(f"Credencial incompleta para profile {profile}: host_set={bool(presence.get('host'))} api_key_set={api_key_present(presence)}")
    # local-only antes de pedir o segredo ao gerenciador: nada é executado quando a nuvem está bloqueada.
    assert_cloud_allowed(root, allow_cloud=bool(args.allow_cloud), operation="credentials test")
    try:
        resolved = connection_credentials(root, profile=profile)
    except (CredentialSecurityError, SecretCommandError) as exc:
        raise SystemExit(str(exc)) from None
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


def _status_text(record: dict[str, Any]) -> str:
    source = f" source={record['api_key_source']}" if record.get("api_key_source") else ""
    binding = f" host_binding={record['host_binding']}" if record.get("host_binding") else ""
    blocked = f"\n    BLOQUEADO: {record['action']}" if record.get("blocked") else ""
    return f"host_set={record['host_set']} api_key_set={record['api_key_set']}{source}{binding} extra={','.join(record['extra_secrets']) or '-'}{blocked}"


def render_text(payload: dict[str, Any]) -> str:
    lines = []
    if payload.get("store"):
        lines.append(f"store: {display_path(payload['store'])}")
    lines.append(f"project_id: {payload['project_id']}")
    if payload.get("linked") is False:
        lines.append(f"instance: {payload['instance']} (profile deste repositório não alterado)")
        lines.append(f"credentials: {_status_text(payload)}")
        lines.extend(payload.get("warnings", []))
        return "\n".join(lines)
    if "profile" in payload:
        lines.append(f"profile: {payload['profile']}")
        if payload.get("credential_ref"):
            lines.append(f"credential_ref: {payload['credential_ref']}")
        if payload.get("ok"):
            lines.append(f"host: {payload['host']}")
            lines.append("ok: true")
            return "\n".join(lines)
        lines.append(f"credentials: {_status_text(payload)}")
        if "direct_connection_replaced" in payload:
            lines.append(f"direct_connection_replaced: {payload['direct_connection_replaced']}")
        lines.extend(payload.get("warnings", []))
        return "\n".join(lines)
    lines.append(f"profiles: {payload['total']}")
    for record in payload["profiles"]:
        marker = "*" if record.get("active") else "-"
        ref = f" ref={record['credential_ref']}" if record.get("credential_ref") else ""
        lines.append(f"  {marker} {record['profile']}:{ref} {_status_text(record)}")
    if "instances" in payload:
        lines.append(f"instances: {len(payload['instances'])}")
        for record in payload["instances"]:
            lines.append(f"  {record['name']}: {_status_text(record)}")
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
