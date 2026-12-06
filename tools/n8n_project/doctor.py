"""Read-only installation, project and connection diagnostics (offline by default)."""
from __future__ import annotations

import argparse
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any

from common.capabilities import discover_capabilities
from common.cli import add_common_output_args, emit_result
from common.native_mcp import NativeMCPClient, NativeMCPError, compare_identity, native_connection, safe_url, structured_result, rest_personal_project_evidence, compare_personal_project_access
from common.project_config import (CONFIG_FILENAMES, KEY_COMMAND, KEY_FIELDS, LOCAL_CONFIG_FILENAMES, api_key_present, config_secret_fields, credentials_cli,
                                   find_project_config, load_project_config, load_secret_store, require_project_root, resolve_project_credentials, secret_store_path, tracked_by_git, tracked_index_name)
from common.project_mode import assert_cloud_allowed, is_local_only
from common.runtime import resolve_root
from n8n_cloud._shared import add_cloud_args, build_client
from n8n_project.registration import CLIENTS, asset_root, claude_protection, register_client, validate_skill



def _plaintext_key(record: Any) -> bool:
    """Registro do store com chave em texto; marcadores como "<redacted>" não contam."""
    return isinstance(record, dict) and any(isinstance(value := record.get(name), str) and value and not (value.startswith("<") and value.endswith(">")) for name in KEY_FIELDS)


def _plaintext_backups(directory: Path) -> list[str]:
    """Backups do store pessoal (backups/ ao lado dele) com chave em texto: só caminhos, nunca valores."""
    found = []
    try:
        paths = sorted(directory.glob("**/*.json")) if directory.is_dir() else []
    except OSError:
        return found
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            records = [*(data.get("instances") or {}).values(),
                       *(profile for project in (data.get("projects") or {}).values() if isinstance(project, dict) for profile in (project.get("profiles") or {}).values())]
        except (OSError, ValueError, AttributeError):
            continue
        if any(_plaintext_key(record) for record in records):
            found.append(path.relative_to(directory.parent).as_posix())
    return found


def _env_file_key(path: Path) -> bool:
    """O arquivo .env define N8N_API_KEY com valor (sem ler o valor para a saída)."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore") if path.is_file() and not path.is_symlink() else ""
    except OSError:
        return False
    return any(re.match(r"\s*(?:export\s+)?N8N_API_KEY\s*=\s*['\"]?[^\s'\"#]", line) for line in text.splitlines())


def secret_exposure(root: Path, config: dict[str, Any], *, home: Path | None = None) -> dict[str, Any]:
    """Onde segredos podem vazar (Git, permissões, agentes), só com nomes de arquivos, profiles e campos; nunca valores."""
    findings: list[dict[str, Any]] = []
    def add(level: str, check: str, detail: str, action: str) -> None:
        findings.append({"level": level, "check": check, "detail": detail, "action": action})
    cli = credentials_cli(root)
    for names, level, check, action in (
        (CONFIG_FILENAMES, "error", "versioned_config_secret", f"Segredos de config versionado nunca são usados: mova chave e segredos com `n8n-agent project migrate --apply --include-personal-store --root {shlex.quote(str(root))}` "
         f"(ou `{cli} set --profile P --host URL --api-key-stdin`) e remova-os do arquivo; num host, deixe só esquema://servidor[:porta]/caminho. Se o arquivo já foi publicado, gere outra chave (ou senha)."),
        (LOCAL_CONFIG_FILENAMES, "warning", "local_config_secret", "Aceita só com o host no mesmo arquivo, mas fica na pasta do repositório, ao alcance dos agentes: prefira o store pessoal com "
         f"`{cli} set --profile P --host URL --api-key-command \"op read op://Cofre/item/credential\"`."),
    ):
        for name in names:
            if level == "warning" and (root / name).is_file() and tracked_by_git(root, root / name):
                continue  # rastreado: vale o erro local_config_tracked (segredo nele nunca é usado), não o "aceito com aviso"
            fields = config_secret_fields(root / name)
            if fields:
                add(level, check, f"{name}: " + "; ".join(f"{f'profile {profile}' if profile else 'nível raiz'}: {', '.join(items)}" for profile, items in sorted(fields.items())), action)
    store = secret_store_path()
    if store.resolve().is_relative_to(root):
        add("error", "store_inside_repository", "O store pessoal fica dentro do repositório.", "Ajuste XDG_CONFIG_HOME para fora do repositório e mova o credentials.json.")
    if os.name != "nt" and store.exists():
        loose = [f"{label} {oct(mode)}" for label, mode, mask in (("credentials.json", store.stat().st_mode & 0o777, 0o077), ("diretório", store.parent.stat().st_mode & 0o777, 0o022)) if mode & mask]
        if loose:
            add("error", "store_permissions", "Store pessoal acessível a grupo/outros: " + ", ".join(loose) + ".", f"chmod 600 {store} && chmod 700 {store.parent}")
    def fix(kind: str, name: str, option: str) -> str:  # comando exato por registro; --no-link não reaponta o profile deste repositório
        return f"`{cli} set --instance {shlex.quote(name)} {option} --no-link`" if kind == "instância" else f"`{cli} set --profile {shlex.quote(name)} {option}`"
    try:
        data = load_secret_store()
        project = data["projects"].get(str(config.get("id")))
        stored = project.get("profiles") if isinstance(project, dict) and isinstance(project.get("profiles"), dict) else {}
        refs = {str(item.get("credentialRef")) for item in stored.values() if isinstance(item, dict) and item.get("credentialRef")}
        refs |= {str(item.get("credentialRef")) for item in (config.get("profiles") or {}).values() if isinstance(item, dict) and item.get("credentialRef")}
        records = [("profile", str(name), item) for name, item in sorted(stored.items())] + [("instância", name, data["instances"].get(name)) for name in sorted(refs)]
        keyed = [(kind, name, item) for kind, name, item in records if isinstance(item, dict) and (item.get(KEY_COMMAND) or any(item.get(key) for key in KEY_FIELDS))]
        plain = [(kind, name, item) for kind, name, item in keyed if not item.get(KEY_COMMAND)]
        if plain:
            add("recommendation", "store_plaintext_key", "Chave em texto no store pessoal: " + ", ".join(f"{kind} {name}" for kind, name, _ in plain) + ".",
                "Para exigir aprovação a cada uso, guarde só a referência por comando: " + "; ".join(
                    fix(kind, name, ("" if item.get("host") or item.get("N8N_HOST") else "--host URL ") + "--api-key-command \"op read op://Cofre/item/credential\"")
                    for kind, name, item in plain)
                + ". Backups antigos do store continuam com a chave em texto: apague-os depois da troca.")
        unbound = [(kind, name) for kind, name, item in keyed if not (item.get("host") or item.get("N8N_HOST"))]
        if unbound:
            add("recommendation", "store_unbound_key", "Chave (em texto ou por comando) sem host no mesmo registro (legado): " + ", ".join(f"{kind} {name}" for kind, name in unbound)
                + "; ela não é enviada até ser vinculada a um host por decisão sua (o host do config do repositório ou do ambiente não a vincula sozinho).",
                "Vincule explicitamente ao host certo; a chave ou o comando salvos continuam: " + "; ".join(fix(kind, name, "--host URL") for kind, name in unbound) + ".")
    except (OSError, ValueError, AttributeError, TypeError):
        pass  # store ilegível já aparece em connection.invalid_configuration
    backups = _plaintext_backups(store.parent / "backups")
    if backups:
        add("recommendation", "store_backup_plaintext_key", f"Backups do store pessoal com chave em texto: {', '.join(backups)} (em {store.parent}).",
            "Os backups guardam as chaves como estavam, inclusive depois da troca por referência por comando. Confira que o store atual funciona "
            f"(`{cli} test`) e apague essas pastas de backup.")
    claude = claude_protection(root, home=home)
    if claude["registered"] and not claude["protected"]:
        add("warning", "claude_unprotected", f"n8n-agent registrado no Claude Code sem {claude['missing_rules']} regra(s) de proteção do store pessoal e de arquivos locais.", "Revise e aplique `n8n-agent project register --client claude --components none --protect-secrets`, depois --apply.")
    from common.gitignore_check import not_ignored  # mesma regra do project migrate (git check-ignore, monorepos)
    missing = not_ignored(root, ("n8n-agent.local.json", ".n8n-agent.local.json"))
    if missing:
        add("warning", "gitignore_local_config", f"O Git não ignoraria {', '.join(missing)} neste repositório.",
            "Acrescente as entradas ao .gitignore ou rode `n8n-agent project migrate --apply`.")
    tracked = [found for name in LOCAL_CONFIG_FILENAMES if (root / name).is_file() and (found := tracked_index_name(root, root / name))]
    if tracked:  # o .gitignore não tira do índice o que já está nele (git add -f ou commit anterior à regra)
        add("error", "local_config_tracked", f"{', '.join(tracked)} rastreado pelo Git: versionado mesmo listado no .gitignore. A execução o trata como config versionado: "
            "segredo nele nunca é usado e host/apiKeyEnv dele não vinculam chave.",
            f"Tire do índice com `git -C {shlex.quote(str(root))} rm --cached -- {' '.join(shlex.quote(name) for name in tracked)}` e faça commit. Se havia chave nele, ela segue no histórico do Git: gere outra no n8n.")
    env_files = [name for name in (".env", "tools/.env") if _env_file_key(root / name)]
    if env_files:  # só o nome da variável; o valor nunca é lido para a saída
        add("warning", "env_file_api_key", f"N8N_API_KEY em texto em {', '.join(env_files)}: esta versão não lê o arquivo, que fica na pasta do repositório, ao alcance dos agentes.",
            f"Mova a chave para o store pessoal com `n8n-agent project migrate --apply --include-personal-store --root {shlex.quote(str(root))}` "
            f"(ou `{cli} set --profile P --host URL --api-key-command \"op read op://Cofre/item/credential\"`) e apague a linha do arquivo.")
    levels = {item["level"] for item in findings}
    return {"status": "error" if "error" in levels else "warning" if "warning" in levels else "ok", "findings": findings}


def _distribution(name: str) -> dict[str, Any]:
    try:
        dist = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return {"installed": False}
    origin = None
    try:
        direct = json.loads(dist.read_text("direct_url.json") or "{}")
        origin = safe_url(direct.get("url"))
    except (ValueError, TypeError):
        origin = "<invalid-metadata>"
    return {"installed": True, "version": dist.version, "location": str(dist.locate_file("")), "origin": origin,
            "entrypoints": {e.name: e.value for e in dist.entry_points if e.group == "console_scripts" and e.name in ("n8n-agent", "n8n-agent-mcp")}}


def installation_report() -> dict[str, Any]:
    package = _distribution("n8n-agent-mcp")
    legacy = _distribution("n8n-agent-tools")
    executables = {name: shutil.which(name) for name in ("n8n-agent", "n8n-agent-mcp")}
    interpreters = {}
    for name, executable in executables.items():
        if executable:
            try:
                with open(executable, "rb") as stream:
                    line = stream.readline(4096).decode("utf-8", errors="replace").strip()
                if line.startswith("#!"):
                    interpreters[name] = line[2:]
            except OSError:
                pass
    divergent = any(interpreter.startswith("/") and Path(interpreter).absolute().parent.parent != Path(sys.prefix).absolute() for interpreter in interpreters.values())
    return {"python": sys.executable, "python_version": sys.version.split()[0], "path_directories": os.get_exec_path(), "module": __file__, "package": package,
            "legacy_package": legacy, "executables": executables, "entrypoint_interpreters": interpreters,
            "status": "divergent" if divergent or legacy["installed"] else "ok" if all(executables.values()) and package["installed"] else "missing",
            "action": "Confira uv tool list/which n8n-agent e reinstale explicitamente a versão pretendida no ambiente correto; este diagnóstico não instala pacotes."}


def local_handshake(command: list[str], root: Path, *, timeout: float = 10) -> dict[str, Any]:
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "n8n-agent-doctor", "version": "0.1.0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    env = os.environ.copy()
    env["N8N_AGENT_ROOT"] = str(root)
    # `python -m` com cwd no projeto poria a raiz do projeto em sys.path: um pacote n8n_agent/ plantado ali rodaria fora do
    # sandbox do cliente com o acesso do usuário (inclusive ao store). PYTHONSAFEPATH desliga isso, também nos subprocessos.
    env["PYTHONSAFEPATH"] = "1"
    # A tools/list handshake needs no connection credentials.
    for key in ("N8N_API_KEY", "N8N_MCP_TOKEN"):
        env.pop(key, None)
    try:
        process = subprocess.run(command, cwd=root, env=env, input="\n".join(json.dumps(item) for item in messages) + "\n", text=True, capture_output=True, timeout=timeout)
        if process.returncode:
            return {"status": "failed", "diagnostic": "Servidor local terminou com erro; confira root, versão e entrypoints. Saída do processo omitida por segurança."}
        replies = [json.loads(line) for line in process.stdout.splitlines() if line.strip()]
        init = next((r for r in replies if r.get("id") == 1), {})
        listed = next((r for r in replies if r.get("id") == 2), {})
        if "error" in init or "error" in listed or not isinstance(init.get("result", {}).get("serverInfo"), dict):
            raise ValueError("invalid handshake")
        if init.get("jsonrpc") != "2.0" or listed.get("jsonrpc") != "2.0" or init.get("result", {}).get("protocolVersion") not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            raise ValueError("invalid protocol")
        tools = listed.get("result", {}).get("tools")
        if not isinstance(tools, list) or not all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in tools):
            raise ValueError("invalid tools")
        if listed.get("result", {}).get("nextCursor"):
            return {"status": "incomplete", "diagnostic": "Handshake anuncia paginação de tools; comparação incompleta, nenhuma equivalência inferida."}
        names = sorted(t["name"] for t in tools)
        return {"status": "ok", "protocol": init["result"].get("protocolVersion"), "tools_count": len(names), "tools": names}
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "diagnostic": "Handshake local cancelado ao atingir prazo; processo encerrado."}
    except (ValueError, TypeError, OSError, AttributeError):
        return {"status": "invalid_handshake", "diagnostic": "Servidor local não retornou initialize/tools-list válidos; confira instalação e entrypoint."}


def _registration_checks(root: Path, *, home: Path | None = None) -> list[dict[str, Any]]:
    checks = []
    for client in CLIENTS:
        for scope in ("project", "user"):
            try:
                plan = register_client(client, scope, root, home=home)
                entries = []
                for item in plan["entries"]:
                    path = Path(item["path"])
                    entry = {"path": item["path"], "installed": path.is_file(), "status": "missing" if not path.is_file() else "matches" if item["action"] == "unchanged" else "different"}
                    if path.name == "SKILL.md" and path.is_file():
                        try:
                            validate_skill(path.read_text(encoding="utf-8"))
                            entry["yaml"] = "valid"
                        except Exception:
                            entry["yaml"] = "invalid"
                    entries.append(entry)
                checks.append({"client": client, "scope": scope, "entries": entries, "conflicts": bool(plan["conflicts"]), "warnings": plan.get("warnings", []), "action": f"Revise project register --client {client} --scope {scope}; use --apply explicitamente."})
            except (ValueError, OSError, TypeError):
                checks.append({"client": client, "scope": scope, "status": "invalid_configuration", "action": "Corrija configuração do cliente; doctor não substitui arquivos nem mostra conteúdo."})
    return checks


def diagnose(root: Path | str, *, profile: str | None = None, online: bool = False, native: bool = False,
             allow_cloud: bool = False, timeout: float = 10, expected_project_id: str | None = None,
             home: Path | None = None, cloud_args: argparse.Namespace | None = None, client: Any | None = None) -> dict[str, Any]:
    root = Path(root).expanduser().resolve()
    sensitive: list[str] = []
    def finish(value):
        if isinstance(value, dict):
            return {key: finish(item) for key, item in value.items()}
        if isinstance(value, list):
            return [finish(item) for item in value]
        if isinstance(value, str):
            for secret in sensitive:
                if secret:
                    value = value.replace(secret, "<redacted>")
        return value
    deadline = time.monotonic() + timeout
    result: dict[str, Any] = {"offline": not online and not native, "installation": installation_report(),
            "project": {"root": str(root), "cwd": str(Path.cwd()), "local_only": is_local_only(root)},
            "rest": {"status": "not_requested"}, "native": {"status": "not_requested", "optional": True},
            "identity": compare_identity(None, None)}
    try:
        require_project_root(root, operation="doctor")
        config = load_project_config(root)
        project_id = config.get("id")
        if expected_project_id is not None and project_id != expected_project_id:
            raise ValueError("wrong project id")
        result["project"].update(status="ok", project_id=project_id, config=str(find_project_config(root)))
    except (ValueError, OSError, RuntimeError, TypeError):
        result["project"].update(status="invalid_root", action="Passe --root do projeto inicializado e confira seu ID; use project init para uma pasta nova.")
        return finish(result)
    try:
        result["secret_exposure"] = secret_exposure(root, config, home=home)
    except (OSError, ValueError, TypeError, AttributeError):
        result["secret_exposure"] = {"status": "unavailable", "findings": [], "action": "Confira permissões de leitura do repositório, do store pessoal e das configurações dos clientes; conteúdo omitido."}
    try:
        # Presença e origem apenas: offline nenhum comando de segredo é executado e o store não é alterado.
        credentials = resolve_project_credentials(root, profile=profile)
        connection = native_connection(root, profile)
        sensitive.extend(str(value) for value in (credentials.get("api_key"), connection.token) if value)
        result["connection"] = {"profile": credentials["profile"], "host": safe_url(credentials["host"]),
                                "credentialRef": credentials["credential_ref"], "api_key_present": api_key_present(credentials),
                                "api_key_source": credentials.get("api_key_source"), "host_binding": credentials.get("host_binding"),
                                "native_url": safe_url(connection.url), "native_token_present": bool(connection.token or connection.token_command),
                                **({"native_status": "blocked", "native_action": connection.blocked} if connection.blocked else {}),
                                **({"status": "blocked", "action": credentials["blocked"]} if credentials.get("blocked") else {})}
    except (ValueError, OSError, RuntimeError, TypeError, AttributeError):
        result["connection"] = {"status": "invalid_configuration", "action": "Corrija o credential store/profile pessoal; conteúdo omitido. Diagnóstico local continua disponível."}
    try:
        skill = asset_root().joinpath("skills/n8n-agent/SKILL.md").read_text(encoding="utf-8")
        validate_skill(skill)
        manifest = json.loads(asset_root().joinpath(".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        result["assets"] = {"skill_yaml": "valid", "plugin_manifest": "present" if manifest.get("skills") else "invalid", "plugin_activation": "client_confirmation_required", "skill_discovery": "client_confirmation_required"}
    except Exception:
        result["assets"] = {"status": "invalid_or_missing", "action": "Instale wheel com assets; não basta copiar o executável."}
    result["registrations"] = _registration_checks(root, home=home)
    result["local_mcp"] = local_handshake([sys.executable, "-P", "-m", "n8n_agent.cli", "mcp", "--root", str(root), "--project-id", str(project_id)], root, timeout=timeout)
    result["path_mcp"] = {}
    for name, executable in result["installation"]["executables"].items():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result["path_mcp"][name] = {"status": "not_run_budget", "diagnostic": "Prazo total de probes locais esgotado; diagnóstico parcial."}
            result["partial"] = True
            continue
        if executable:
            handshake = local_handshake([executable, "mcp"] if name == "n8n-agent" else [executable], root, timeout=remaining)
            if handshake.get("status") == "ok" and result["local_mcp"].get("status") == "ok":
                handshake["matches_runtime_tools"] = handshake["tools"] == result["local_mcp"]["tools"]
                if not handshake["matches_runtime_tools"]:
                    result["installation"]["status"] = "divergent"
            elif handshake.get("status") != "ok":
                result["installation"]["status"] = "divergent"
            result["path_mcp"][name] = handshake
        else:
            result["path_mcp"][name] = {"status": "not_on_path"}
    if online or native:
        try:
            assert_cloud_allowed(root, allow_cloud=allow_cloud, operation="doctor online/native")
        except SystemExit:
            result["rest"] = {"status": "blocked_local_only"} if online else result["rest"]
            result["native"] = {"status": "blocked_local_only", "optional": True} if native else result["native"]
            return finish(result)
    rest_evidence = None
    if online:
        options = cloud_args or argparse.Namespace(root=str(root), profile=profile, allow_cloud=allow_cloud, timeout=timeout)
        try:
            # Cliente já aberto (p. ex. pelo setup): não pede nova aprovação ao gerenciador de segredos.
            client = client or build_client(options)
            sensitive.append(str(getattr(client, "api_key", "") or ""))  # inclusive a obtida por comando de segredo
            report = discover_capabilities(client, root=root, profile=profile, ttl=0)
            result["rest"] = {"status": report["status"], "capabilities": report}
            rest_evidence = rest_personal_project_evidence(client)
            result["rest"]["personal_identity_evidence"] = "actor_bound" if rest_evidence else "unavailable"
            if rest_evidence:
                result["rest"]["personal_project_id"] = rest_evidence["personal_project_id"]
        except (Exception, SystemExit):
            result["rest"] = {"status": "unavailable", "action": "Confira host/profile, presença da chave REST e scopes. Erro bruto omitido."}
    if native:
        try:
            with NativeMCPClient.from_profile(root, profile=profile, allow_cloud=allow_cloud, timeout=timeout) as client:
                client.deadline = time.monotonic() + timeout
                init = client.initialize()
                tools = client.list_tools()
                result["native"] = {"status": "connected", "optional": True, "url": safe_url(client.url), "protocol": init["protocolVersion"], "tools": sorted(t["name"] for t in tools), "tools_count": len(tools), "namespace": client.namespace}
                # Accessible personal projects permit mismatch detection, never proof of same actor.
                if any(t["name"] == "search_projects" for t in tools):
                    try:
                        projects = structured_result(client.call_tool("search_projects", {"type": "personal", "limit": 100}))
                        if projects and isinstance(projects.get("data"), list):
                            result["native"]["accessible_personal_projects_count"] = len([p for p in projects["data"] if isinstance(p, dict) and p.get("type") == "personal"])
                            result["native"]["project_listing_complete"] = isinstance(projects.get("count"), int) and projects["count"] == len(projects["data"])
                            # Compare origins, removing only the explicit transport/API endpoint suffix.
                            from urllib.parse import urlsplit, urlunsplit
                            def authority(url):
                                parsed = urlsplit(url or "")
                                path = parsed.path.removesuffix("/api/v1").removesuffix("/mcp-server/http").rstrip("/")
                                return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, "", ""))
                            rest_origin = {**rest_evidence, "authority": authority(rest_evidence["authority"])} if rest_evidence else None
                            result["identity"] = compare_personal_project_access(rest_origin, projects, native_authority=authority(client.url))
                    except NativeMCPError as exc:
                        result["native"]["identity_probe"] = {"status": exc.status, "diagnostic": str(exc)}
                result["identity"]["rest_operations_allowed"] = True
        except NativeMCPError as exc:
            result["native"] = {"status": exc.status, "optional": True, "diagnostic": str(exc), "action": "Settings → Instance-level MCP → Connect: copie Server URL, confira acesso/token separado ou autentique OAuth no cliente oficial."}
    return finish(result)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Diagnóstico read-only de instalação/projeto. Offline por padrão; não instala nem configura instância.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    parser._option_string_actions["--host"].help = "Só com --online e junto com --api-key: conexão explícita desta execução; o diagnóstico offline não usa este valor."
    parser._option_string_actions["--api-key"].help = "Só com --online e junto com --host; prefira o store pessoal."
    parser.set_defaults(timeout=10)
    parser.add_argument("--online", action="store_true", help="Consulta REST/discovery explicitamente.")
    parser.add_argument("--native", action="store_true", help="Handshake/listagem MCP nativo opcional, com token próprio.")
    parser.add_argument("--project-id", help="ID esperado para detectar root de outro projeto.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.timeout <= 0:
        raise SystemExit("--timeout deve ser positivo")
    return diagnose(resolve_root(args.root), profile=args.profile, online=args.online, native=args.native,
                    allow_cloud=args.allow_cloud, timeout=args.timeout, expected_project_id=args.project_id, cloud_args=args)


def render_text(payload: dict[str, Any]) -> str:
    lines = [f"installation: {payload['installation']['status']}", f"root: {payload['project']['root']} ({payload['project']['status']})", f"REST: {payload['rest']['status']}", f"native MCP: {payload['native']['status']}", f"identity: {payload['identity']['status']}"]
    if payload.get("local_mcp"):
        lines.append(f"local MCP: {payload['local_mcp']['status']}; tools={payload['local_mcp'].get('tools_count', '?')}")
    if payload.get("connection", {}).get("status") == "blocked":
        lines.append(f"conexão bloqueada: {payload['connection']['action']}")
    if payload.get("connection", {}).get("native_status") == "blocked":
        lines.append(f"MCP nativo bloqueado: {payload['connection']['native_action']}")
    if payload.get("secret_exposure"):
        lines.append(f"exposição de segredos: {payload['secret_exposure']['status']}")
        lines.extend(f"  [{item['level']}] {item['check']}: {item['detail']} → {item['action']}" for item in payload["secret_exposure"]["findings"])
    lines.append(payload["identity"]["diagnostic"])
    lines.append(payload["installation"]["action"])
    if payload["project"].get("action"):
        lines.append(payload["project"]["action"])
    if payload["native"].get("diagnostic"):
        lines.append(payload["native"]["diagnostic"])
    return "\n".join(lines)


def main() -> None:
    args = build_parser().parse_args()
    emit_result(args, collect_payload(args), render_text)


if __name__ == "__main__":
    main()
