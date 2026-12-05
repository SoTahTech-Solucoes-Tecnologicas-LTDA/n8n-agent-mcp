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
from common.runtime import resolve_root

CLIENTS = ("codex", "claude", "gemini", "copilot")
NAME = "n8n-agent"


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
        overrides = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR", "gemini": "GEMINI_CLI_HOME", "copilot": "COPILOT_HOME"}
        override = os.environ.get(overrides[client]) if home == Path.home() else None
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


def plan_registration(client: str, scope: str, root: str | Path, *, home: str | Path | None = None, components: str = "both", replace: bool = False) -> dict[str, Any]:
    # INTERNAL: plan entries contain complete existing config; never emit/log them.
    # Public callers (doctor/setup/MCP) must use sanitized register_client instead.
    if client not in CLIENTS or scope not in ("project", "user") or components not in ("both", "skill", "mcp"):
        raise ValueError("Cliente, escopo ou componentes inválidos.")
    root = Path(root).expanduser().resolve()
    config = json.loads((root / "n8n-agent.json").read_text(encoding="utf-8"))
    project_id = config.get("id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("Projeto precisa de id textual para isolar o registro MCP.")
    config_path, skill_path = _locations(client, scope, root, Path(home).expanduser().resolve() if home else Path.home())
    args = ["mcp", "--project-id", project_id]
    if scope == "user":
        args.extend(["--root", str(root)])
    server: dict[str, Any] = {"command": "n8n-agent", "args": args}
    if client == "copilot":
        server.update(type="local", tools=["*"])
    entries: list[dict[str, Any]] = []
    conflicts: list[str] = []
    def entry(path: Path, text: str, conflict: bool = False):
        previous = path.read_bytes() if path.exists() else None
        same = previous == text.encode()
        entries.append({"path": str(path), "action": "unchanged" if same else "conflict" if conflict and not replace else "update" if previous is not None else "create", "before_sha256": _digest(previous), "content": text})
        if conflict and not same:
            conflicts.append(str(path))
    if components in ("both", "skill"):
        skill = asset_root().joinpath("skills/n8n-agent/SKILL.md").read_text(encoding="utf-8")
        validate_skill(skill)
        entry(skill_path, skill, skill_path.exists() and skill_path.read_text(encoding="utf-8") != skill)
    if components in ("both", "mcp"):
        raw = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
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
    warnings = []
    if client == "copilot" and scope == "project" and (root / ".mcp.json").exists():
        warnings.append("Copilot CLI: .mcp.json tem precedência sobre .github/mcp.json; confira /mcp e resolva a sobreposição explicitamente.")
    return {"warnings": warnings, "client": client, "scope": scope, "root": str(root), "project_id": project_id, "components": components, "replace": replace, "entries": entries, "conflicts": conflicts, "can_apply": not conflicts or replace, "applied": False, "executable": shutil.which("n8n-agent"), "instructions": ["Confirme n8n-agent no PATH do cliente antes do handshake.", "Recarregue o cliente; aprove/confie no projeto e no servidor MCP quando solicitado.", "Confirme a descoberta da skill pelo mecanismo do cliente; parse e handshake não comprovam descoberta.", "MCP nativo n8n é opcional, usa URL/token próprios e não é registrado por este comando."]}


def apply_registration_plan(plan: dict[str, Any]) -> dict[str, Any]:
    if not plan["can_apply"]:
        raise ValueError("Conflito de nome; revise o plano e use replace explicitamente.")
    # Validate every precondition before any write; stale plans never overwrite edits.
    for item in plan["entries"]:
        path = Path(item["path"])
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


def register_client(client: str, scope: str, root: str | Path, *, home: str | Path | None = None, components: str = "both", apply: bool = False, replace: bool = False) -> dict[str, Any]:
    plan = plan_registration(client, scope, root, home=home, components=components, replace=replace)
    if apply and scope == "project":
        # Registros simultâneos no mesmo root: replaneja sob o lock, relendo as configurações atuais.
        with root_lock(Path(plan["root"])):
            result = apply_registration_plan(plan_registration(client, scope, root, home=home, components=components, replace=replace))
    else:
        result = apply_registration_plan(plan) if apply else plan
    # Existing config may contain other servers' secrets: never return its full content.
    return {**result, "entries": [{k: v for k, v in item.items() if k != "content"} for item in result["entries"]]}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Planeja/instala skill e MCP por cliente sem substituir configurações alheias.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("--client", choices=CLIENTS, required=True)
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--components", choices=("both", "skill", "mcp"), default="both")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--replace", action="store_true", help="Substitui somente a entrada n8n-agent/skill após revisão.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    return register_client(args.client, args.scope, resolve_root(args.root), components=args.components, apply=args.apply and not args.dry_run, replace=args.replace)


def main() -> None:
    args = build_parser().parse_args()
    try:
        payload = collect_payload(args)
    except (ValueError, OSError, FileLockError) as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, lambda value: json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
