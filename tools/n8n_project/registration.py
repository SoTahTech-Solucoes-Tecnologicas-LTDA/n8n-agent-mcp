"""Explicit, non-destructive registration of packaged skill and local MCP."""
from __future__ import annotations

import argparse
import hashlib
from importlib import resources
import json
import os
from pathlib import Path
import shutil
from typing import Any

import tomlkit
import yaml

from common.cli import add_common_output_args, emit_result
from common.file_lock import FileLockError, root_lock
from common.fs import SECRETS_HINT, ProtectedPathError, _opened_path, path_refusal
from common.project_config import find_project_config, secret_store_path
from common.runtime import resolve_root

CLIENTS = ("codex", "claude", "gemini", "copilot")
NAME = "n8n-agent"
HOME_OVERRIDES = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR", "gemini": "GEMINI_CLI_HOME", "copilot": "COPILOT_HOME"}
# Arquivos locais do n8n-agent negados em qualquer pasta ("//**/" é absoluto no Claude Code, vale fora do cwd).
# .env (inclusive tools/.env): a versão 227cd92 lia N8N_API_KEY dali, e o arquivo pode continuar com a chave em texto.
PROTECTED_PATTERNS = ("//**/n8n-agent.local.json", "//**/.n8n-agent.local.json", "//**/.n8n-agent/state/**", "//**/.env")
STRICT_SANDBOX = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}
NO_FILE_MECHANISM = ("--protect-secrets só é aplicado ao Claude Code, o único cliente com mecanismo oficial e estável, baseado em arquivo, "
                     "para negar leitura de caminhos ao agente sem desligar o MCP local. Para Codex, Gemini CLI e Copilot CLI veja "
                     "docs/SEGURANCA_CREDENCIAIS.md (configuração manual e limites). Nada foi gravado.")


def asset_root():
    return resources.files("n8n_agent.assets")


def validate_skill(text: str) -> dict[str, Any]:
    if not text.startswith("---\n"):
        raise ValueError("Skill sem frontmatter YAML.")
    parts = text.split("---", 2)
    if len(parts) != 3:
        raise ValueError("Frontmatter YAML sem fechamento.")
    data = yaml.safe_load(parts[1])
    if not isinstance(data, dict) or any(not isinstance(data.get(k), str) or not data[k].strip() for k in ("name", "description")):
        raise ValueError("Skill exige name e description textuais.")
    if data["name"] != NAME:
        raise ValueError("Nome da skill não corresponde ao diretório distribuído.")
    return data


def _locations(client: str, scope: str, root: Path, home: Path) -> tuple[Path, Path]:
    base = root if scope == "project" else home
    config = {
        "codex": ".codex/config.toml",
        "claude": ".mcp.json" if scope == "project" else ".claude.json",
        "gemini": ".gemini/settings.json",
        "copilot": ".github/mcp.json" if scope == "project" else ".copilot/mcp-config.json",
    }[client]
    skills = {"codex": ".agents/skills", "claude": ".claude/skills", "gemini": ".gemini/skills", "copilot": ".github/skills" if scope == "project" else ".copilot/skills"}[client]
    # Respect explicit client homes for personal configuration, never for project files.
    if scope == "user":
        override = os.environ.get(HOME_OVERRIDES[client]) if home == Path.home() else None
        if override:
            directory = Path(override).expanduser().resolve()
            if client == "codex":
                return directory / "config.toml", base / skills / NAME / "SKILL.md"
            if client == "claude":
                return directory / ".claude.json", directory / "skills" / NAME / "SKILL.md"
            if client == "gemini":
                return directory / ".gemini/settings.json", directory / ".gemini/skills" / NAME / "SKILL.md"
            return directory / "mcp-config.json", directory / "skills" / NAME / "SKILL.md"
    return base / config, base / skills / NAME / "SKILL.md"


def _digest(content: bytes | None) -> str | None:
    return hashlib.sha256(content).hexdigest() if content is not None else None


def _text(content: bytes | None) -> str:
    """Como Path.read_text (UTF-8 estrito, quebras de linha universais); destino ausente vira texto vazio."""
    return "" if content is None else content.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _scope_bases(client: str, scope: str, root: Path, home: Path) -> tuple[Path, ...]:
    """Escopo dos destinos: o projeto; no pessoal, o HOME e a pasta pessoal explícita do cliente (CODEX_HOME etc.)."""
    if scope == "project":
        return (root,)
    override = os.environ.get(HOME_OVERRIDES[client]) if home == Path.home() else None
    return (home, Path(override).expanduser().resolve()) if override else (home,)


def _refusal(path: Path, bases: tuple[Path, ...], *, own_local: bool = False) -> str | None:
    """"secret", "outside", "link" ou None, sem ler conteúdo (links resolvidos antes). own_local: o
    .claude/settings.local.json, *.local.json por desenho, só vale como arquivo comum numa pasta aprovada."""
    if own_local and (path.is_symlink() or (path.exists() and path.stat().st_nlink > 1)):
        return "link"
    reasons = [path_refusal(base)(path.parent if own_local else path) for base in bases]
    return "secret" if "secret" in reasons else None if None in reasons else "outside"


def _guard(path: Path, bases: tuple[Path, ...], scope: str, *, own_local: bool = False) -> Path:
    """Caminho real de um destino do registro; link simbólico ou hardlink para a área de segredos ou para fora do escopo
    é recusado antes de qualquer leitura ou escrita."""
    reason = _refusal(path, bases, own_local=own_local)
    if reason is None:
        return Path(os.path.realpath(path))
    detail = {
        "secret": f"aponta para a área de segredos ({SECRETS_HINT}); remova o link simbólico ou hardlink (ou escolha outra pasta)",
        "link": "é link simbólico ou hardlink, e esse arquivo pessoal (*.local.json) só vale como arquivo comum; recrie-o assim",
        "outside": (f"aponta para fora do projeto ({bases[0]}); use arquivo e pasta comuns dentro dele ou, para a configuração pessoal, --scope user"
                    if scope == "project" else f"aponta para fora de {' e '.join(map(str, bases))} (HOME e pasta pessoal do cliente); aponte o link "
                    "para dentro do HOME, defina a pasta pessoal que o cliente usa (CODEX_HOME, CLAUDE_CONFIG_DIR, GEMINI_CLI_HOME ou COPILOT_HOME) "
                    "ou registre com --scope project"),
    }[reason]
    raise ProtectedPathError(f"Registro recusado: {path} {detail} e repita. Links simbólicos são resolvidos antes da verificação; "
                             "o destino não foi lido e nada foi gravado.")


def _read_target(path: Path, bases: tuple[Path, ...], scope: str, *, own_local: bool = False) -> tuple[bytes | None, str]:
    """Conteúdo atual (None se ausente) e caminho real de um destino; o arquivo aberto é conferido de novo, contra link
    trocado entre a verificação e a leitura."""
    real = _guard(path, bases, scope, own_local=own_local)
    try:
        fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except (FileNotFoundError, NotADirectoryError):
        return None, str(real)
    with os.fdopen(fd, "rb") as stream:
        opened = _opened_path(fd)
        if opened is not None and _refusal(opened, bases, own_local=own_local):
            raise ProtectedPathError(f"Registro recusado: {path} mudou durante a leitura (link trocado). Remova links simbólicos do caminho e "
                                     "repita; nada foi gravado.")
        return stream.read(), str(real)


def claude_settings_path(scope: str, root: Path, home: Path) -> Path:
    if scope == "project":
        return root / ".claude" / "settings.json"
    override = os.environ.get("CLAUDE_CONFIG_DIR") if home == Path.home() else None
    return (Path(override).expanduser().resolve() if override else home / ".claude") / "settings.json"


def _claude_path(path: Path, home: Path, *, permission: bool) -> str:
    """Caminho no formato do Claude Code: "~/..." sob HOME; senão absoluto ("//..." em permissões, "/..." no sandbox)."""
    for base in dict.fromkeys((home, home.resolve())):
        try:
            return "~/" + path.relative_to(base).as_posix()
        except ValueError:
            continue
    posix = path.as_posix()
    if path.drive:  # Windows: C:/x vira /c/x, forma POSIX usada pelo Claude Code
        posix = "/" + path.drive[0].lower() + posix[len(path.drive):]
    return "/" + posix if permission else posix


def protection_rules(home: Path, *, personal: bool | None = None) -> dict[str, list[str]]:
    """Regras do Claude Code que negam ao agente o store pessoal, n8n-agent.local.json, .n8n-agent/state/ e arquivos .env.

    O diretório do store entra pelo caminho usado e, se for link simbólico (ou estiver sob um), também pelo destino
    real. personal=True só as regras com caminho absoluto pessoal (fora do HOME), personal=False só as portáveis
    ("~/..." e "//**/..."), que podem ir para um arquivo versionado; None, todas.
    """
    store = Path(os.path.abspath(secret_store_path().parent))
    rules: dict[str, list[str]] = {"deny": [], "denyRead": []}
    for path in dict.fromkeys((store, store.resolve())):
        pattern = _claude_path(path, home, permission=True)
        if (personal is None or personal != pattern.startswith("~/")) and f"Read({pattern}/**)" not in rules["deny"]:
            rules["deny"] += [f"Read({pattern}/**)", f"Edit({pattern}/**)"]
            rules["denyRead"].append(_claude_path(path, home, permission=False))
    if not personal:
        rules["deny"] += [f"{tool}({pattern})" for pattern in PROTECTED_PATTERNS for tool in ("Read", "Edit")]
    return rules


def _protected_settings(raw: str, rules: dict[str, list[str]], strict: bool) -> str:
    """Merge idempotente: acrescenta só as regras ausentes e preserva todas as demais chaves; JSON inválido → recusa."""
    try:
        document = json.loads(raw) if raw.strip() else {}
        permissions = document.setdefault("permissions", {}) if isinstance(document, dict) else None
        sandbox = document.setdefault("sandbox", {}) if isinstance(document, dict) else None
        filesystem = sandbox.setdefault("filesystem", {}) if isinstance(sandbox, dict) else None
        deny = permissions.setdefault("deny", []) if isinstance(permissions, dict) else None
        deny_read = filesystem.setdefault("denyRead", []) if isinstance(filesystem, dict) else None
    except ValueError:
        deny = deny_read = None
    if not isinstance(deny, list) or not isinstance(deny_read, list):
        raise ValueError("Configuração de claude inválida (settings.json precisa de objeto com permissions.deny e sandbox.filesystem.denyRead em lista); arquivo preservado.")
    missing = [rule for rule in rules["deny"] if rule not in deny], [path for path in rules["denyRead"] if path not in deny_read]
    deny.extend(missing[0])
    deny_read.extend(missing[1])
    # O sandbox só é ligado/endurecido com --strict-sandbox explícito.
    changed = [key for key, value in (STRICT_SANDBOX.items() if strict else ()) if sandbox.get(key) is not value]
    sandbox.update({key: STRICT_SANDBOX[key] for key in changed})
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n" if missing[0] or missing[1] or changed else raw


def claude_protection(root: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Somente leitura: n8n-agent registrado no Claude Code e regras de proteção ausentes (contagem, sem conteúdo).

    Regras de deny se acumulam entre escopos, então vale a união de .claude/settings(.local).json e do settings pessoal.
    """
    root = Path(root).expanduser().resolve()
    home = Path(home).expanduser().resolve() if home else Path.home()
    registered = False
    for scope in ("project", "user"):
        config, skill = _locations("claude", scope, root, home)
        try:  # mesma verificação do registro: link para a área de segredos ou para fora do escopo conta como ausente
            content = _read_target(config, _scope_bases("claude", scope, root, home), scope)[0]
            servers = json.loads(_text(content)).get("mcpServers") if content is not None else None
        except (OSError, ValueError, AttributeError):
            servers = None
        registered = registered or skill.is_file() or (isinstance(servers, dict) and NAME in servers)
    present: set[str] = set()
    for scope, path in (("project", root / ".claude" / "settings.json"), ("project", root / ".claude" / "settings.local.json"),
                        ("user", claude_settings_path("user", root, home))):
        try:
            content = _read_target(path, _scope_bases("claude", scope, root, home), scope, own_local=path.name == "settings.local.json")[0]
            data = json.loads(_text(content))
            deny = (data.get("permissions") or {}).get("deny") or []
            deny_read = ((data.get("sandbox") or {}).get("filesystem") or {}).get("denyRead") or []
            present.update(item for item in [*deny, *deny_read] if isinstance(item, str))
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    rules = protection_rules(home)
    missing = [rule for rule in rules["deny"] + rules["denyRead"] if rule not in present]
    return {"registered": registered, "protected": not missing, "missing_rules": len(missing)}


def plan_registration(client: str, scope: str, root: str | Path, *, home: str | Path | None = None, components: str = "both", replace: bool = False,
                      protect_secrets: bool = False, strict_sandbox: bool = False) -> dict[str, Any]:
    # INTERNAL: plan entries contain complete existing config; never emit/log them.
    # Public callers (doctor/setup/MCP) must use sanitized register_client instead.
    if client not in CLIENTS or scope not in ("project", "user") or components not in ("both", "skill", "mcp", "none"):
        raise ValueError("Cliente, escopo ou componentes inválidos.")
    if protect_secrets and client != "claude":
        raise ValueError(NO_FILE_MECHANISM)
    if strict_sandbox and not protect_secrets:
        raise ValueError("--strict-sandbox só vale junto com --protect-secrets.")
    root = Path(root).expanduser().resolve()
    config_file = find_project_config(root)
    if config_file is None:
        raise ValueError("Projeto sem n8n-agent.json (ou n8n-agent.config.json/.n8n-agent.json); rode n8n-agent project init.")
    config = json.loads(config_file.read_text(encoding="utf-8"))
    project_id = config.get("id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("Projeto precisa de id textual para isolar o registro MCP.")
    home_path = Path(home).expanduser().resolve() if home else Path.home()
    config_path, skill_path = _locations(client, scope, root, home_path)
    args = ["mcp", "--project-id", project_id]
    if scope == "user":
        args.extend(["--root", str(root)])
    server: dict[str, Any] = {"command": "n8n-agent", "args": args}
    if client == "copilot":
        server.update(type="local", tools=["*"])
    entries: list[dict[str, Any]] = []
    conflicts: list[str] = []
    bases, local_settings = _scope_bases(client, scope, root, home_path), root / ".claude" / "settings.local.json"
    current: dict[Path, tuple[bytes | None, str]] = {}
    def read(path: Path) -> bytes | None:
        # Destino conferido antes de ler: nada da área de segredos ou de fora do escopo chega ao plano nem aos arquivos gravados.
        if path not in current:
            current[path] = _read_target(path, bases, scope, own_local=scope == "project" and path == local_settings)
        return current[path][0]
    def entry(path: Path, text: str, conflict: bool = False):
        previous = read(path)
        same = previous == text.encode()
        entries.append({"path": str(path), "action": "unchanged" if same else "conflict" if conflict and not replace else "update" if previous is not None else "create", "before_sha256": _digest(previous), "content": text, "real": current[path][1]})
        if conflict and not same:
            conflicts.append(str(path))
    if components in ("both", "skill"):
        skill = asset_root().joinpath("skills/n8n-agent/SKILL.md").read_text(encoding="utf-8")
        validate_skill(skill)
        existing = read(skill_path)
        entry(skill_path, skill, existing is not None and _text(existing) != skill)
    if components in ("both", "mcp"):
        raw = _text(read(config_path))
        try:
            document = tomlkit.parse(raw) if client == "codex" else json.loads(raw) if raw else {}
            if not isinstance(document, (dict, tomlkit.toml_document.TOMLDocument)):
                raise ValueError("Configuração precisa ser objeto.")
            key = "mcp_servers" if client == "codex" else "mcpServers"
            bare_copilot = client == "copilot" and scope == "project" and bool(raw) and key not in document
            servers = document if bare_copilot else document.setdefault(key, {})
            if not isinstance(servers, dict) and not isinstance(servers, tomlkit.items.Table):
                raise ValueError("Mapa de servidores inválido.")
            existing = servers.get(NAME)
            conflict = existing is not None and existing != server
            if not conflict or replace:
                servers[NAME] = server
            text = tomlkit.dumps(document) if client == "codex" else json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        except (ValueError, TypeError, tomlkit.exceptions.ParseError):
            raise ValueError(f"Configuração de {client} inválida; arquivo preservado.") from None
        if conflict and not replace:
            # Keep the proposed replacement in the plan, without writing it.
            servers[NAME] = server
            text = tomlkit.dumps(document) if client == "codex" else json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        entry(config_path, text, conflict)
    personal_rules = protection_rules(home_path, personal=True) if protect_secrets and scope == "project" else {"deny": []}
    if protect_secrets:
        settings = claude_settings_path(scope, root, home_path)
        # No projeto, o settings.json é versionável: caminho absoluto pessoal do store vai para o settings.local.json.
        shared = protection_rules(home_path, personal=False if scope == "project" else None)
        entry(settings, _protected_settings(_text(read(settings)), shared, strict_sandbox))
        if personal_rules["deny"]:
            entry(local_settings, _protected_settings(_text(read(local_settings)), personal_rules, False))
    warnings = []
    if personal_rules["deny"]:
        warnings.append("Claude Code: o store pessoal fica fora do HOME (ou é link simbólico para fora dele); as regras com o caminho absoluto vão para "
                        ".claude/settings.local.json, que é pessoal e não deve ser versionado (o .gitignore do project init ignora *.local.json). "
                        "Para valer em todos os projetos, use --scope user.")
    if client == "copilot" and scope == "project" and (root / ".mcp.json").exists():
        warnings.append("Copilot CLI: .mcp.json tem precedência sobre .github/mcp.json; confira /mcp e resolva a sobreposição explicitamente.")
    if protect_secrets and not strict_sandbox:
        warnings.append("Claude Code: o deny cobre a ferramenta Read e comandos Bash reconhecidos, não scripts arbitrários (python -c, por exemplo). Para bloquear também esses, use o sandbox estrito (--strict-sandbox) e não use modos que pulam permissões; veja docs/SEGURANCA_CREDENCIAIS.md.")
    return {"warnings": warnings, "client": client, "scope": scope, "root": str(root), "project_id": project_id, "components": components, "replace": replace, "entries": entries, "conflicts": conflicts, "can_apply": not conflicts or replace, "applied": False, "executable": shutil.which("n8n-agent"), "instructions": ["Confirme n8n-agent no PATH do cliente antes do handshake.", "Recarregue o cliente; aprove/confie no projeto e no servidor MCP quando solicitado.", "Confirme a descoberta da skill pelo mecanismo do cliente; parse e handshake não comprovam descoberta.", "MCP nativo n8n é opcional, usa URL/token próprios e não é registrado por este comando."]}


def apply_registration_plan(plan: dict[str, Any]) -> dict[str, Any]:
    if not plan["can_apply"]:
        raise ValueError("Conflito de nome; revise o plano e use replace explicitamente.")
    # Validate every precondition before any write; stale plans never overwrite edits.
    for item in plan["entries"]:
        path = Path(item["path"])
        if os.path.realpath(path) != item["real"]:  # link trocado depois do plano: o novo destino não é lido nem gravado
            raise ValueError("Configuração mudou desde o plano; gere um plano novo.")
        before = path.read_bytes() if path.exists() else None
        if _digest(before) != item["before_sha256"]:
            raise ValueError("Configuração mudou desde o plano; gere um plano novo.")
    written = []
    try:
        for item in plan["entries"]:
            if item["action"] == "unchanged":
                continue
            path = Path(item["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            # Exclusive temp avoids partial file contents and preserves permissions.
            import tempfile
            fd, temporary = tempfile.mkstemp(prefix=".n8n-agent-", dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(item["content"])
                if path.exists():
                    os.chmod(temporary, path.stat().st_mode & 0o777)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            written.append(str(path))
    except OSError:
        return {**plan, "applied": False, "state": "partial", "written": written, "error": "Falha local durante registro; confira written e gere novo plano."}
    return {**plan, "applied": True, "state": "complete", "written": written}


def register_client(client: str, scope: str, root: str | Path, *, home: str | Path | None = None, components: str = "both", apply: bool = False, replace: bool = False,
                    protect_secrets: bool = False, strict_sandbox: bool = False) -> dict[str, Any]:
    options = dict(home=home, components=components, replace=replace, protect_secrets=protect_secrets, strict_sandbox=strict_sandbox)
    plan = plan_registration(client, scope, root, **options)
    if apply and scope == "project":
        # Registros simultâneos no mesmo root: replaneja sob o lock, relendo as configurações atuais.
        with root_lock(Path(plan["root"])):
            result = apply_registration_plan(plan_registration(client, scope, root, **options))
    else:
        result = apply_registration_plan(plan) if apply else plan
    # Existing config may contain other servers' secrets: never return its full content.
    return {**result, "entries": [{k: v for k, v in item.items() if k not in ("content", "real")} for item in result["entries"]]}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Planeja/instala skill e MCP por cliente sem substituir configurações alheias.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("--client", choices=CLIENTS, required=True)
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--components", choices=("both", "skill", "mcp", "none"), default="both", help="none: só a proteção de --protect-secrets.")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--replace", action="store_true", help="Substitui somente a entrada n8n-agent/skill após revisão.")
    parser.add_argument("--protect-secrets", action="store_true", help="Claude Code: nega ao agente leitura/edição do store pessoal (caminho usado e destino real de link simbólico), de n8n-agent.local.json, de .n8n-agent/state/ e de arquivos .env (permissions.deny e sandbox.filesystem.denyRead), com merge seguro em .claude/settings.json (caminho absoluto pessoal em .claude/settings.local.json) ou ~/.claude/settings.json.")
    parser.add_argument("--strict-sandbox", action="store_true", help="Com --protect-secrets: liga o sandbox, falha se indisponível e proíbe comandos fora dele.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.strict_sandbox and not args.protect_secrets:
        raise SystemExit("--strict-sandbox só vale junto com --protect-secrets.")
    return register_client(args.client, args.scope, resolve_root(args.root), components=args.components, apply=args.apply and not args.dry_run, replace=args.replace,
                           protect_secrets=args.protect_secrets, strict_sandbox=args.strict_sandbox)


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except (ValueError, OSError, FileLockError) as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, lambda value: json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
