"""
# `init.py`

Inicializa um projeto n8n versionável para uso com a CLI global.
"""

from __future__ import annotations

import argparse
import json
import sys
from importlib import resources
from pathlib import Path
from typing import Any

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.cloud_scope import write_cloud_scope
from common.file_lock import FileLockError, atomic_write_text, root_lock
from common.project_config import project_fingerprint, public_host
from common.runtime import display_path, resolve_root


GITIGNORE_DEFAULTS = """# n8n-agent local/runtime files
.env
*.local.json
n8n-agent.local.json
.n8n-agent/state/
.n8n-agent/tmp/
.n8n-agent/mode.json

# n8n local secrets/legacy
tools/.env
tools/exclude.toml
**/env.json
!**/env.example.json
**/n8nac-config.json

# Python/build/editor
__pycache__/
*.py[cod]
.venv/
dist/
build/
*.egg-info/
.pytest_cache/
.DS_Store
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inicializa projeto n8n versionável.")
    add_common_output_args(parser, include_max_results=False)
    parser.add_argument("--name")
    parser.add_argument("--id")
    parser.add_argument("--profile", default="default")
    parser.add_argument("--host")
    parser.add_argument("--workflows-dir", default="n8n-workflows")
    parser.add_argument("--examples-dir", default=".n8n-agent/examples")
    parser.add_argument("--sync-layout", choices=("flat", "by_tag", "by_tag_or_flat", "by_profile"), default="flat")
    parser.add_argument("--with-readme", action="store_true")
    parser.add_argument("--with-mcp", action="store_true")
    parser.add_argument("--with-context", action="store_true")
    parser.add_argument("--force", action="store_true")
    return parser


def _write_text(path: Path, content: str, *, force: bool, written: list[Path], skipped: list[Path]) -> None:
    if path.exists() and not force:
        skipped.append(path)
        return
    atomic_write_text(path, content)
    written.append(path)


def _write_json(path: Path, payload: dict[str, Any], *, force: bool, written: list[Path], skipped: list[Path]) -> None:
    _write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", force=force, written=written, skipped=skipped)


def _config_payload(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    profile_data: dict[str, Any] = {}
    if args.host:
        profile_data["host"] = public_host(args.host)  # nunca usuário/senha/token de URL no arquivo versionado
    return {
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


def _readme_content(name: str, workflows_dir: str, profile: str) -> str:
    return f"""# {name}

Projeto n8n versionável usando `n8n-agent`.

## Fluxo recomendado

```bash
n8n-agent project credentials set --profile {profile} --host https://n8n.example.com --api-key-stdin
n8n-agent project scope init --tag "{name}"
n8n-agent cloud list --scope --profile {profile}
n8n-agent cloud pull --scope --profile {profile}
n8n-agent examples ingest --all
```

Workflows locais ficam em `{workflows_dir}/`. Segredos ficam fora do repo em `~/.config/n8n-agent/credentials.json`.
"""


def _scripts_readme() -> str:
    return """# Scripts

Coloque automações auxiliares do projeto aqui. Evite salvar segredos neste diretório.
"""


def _install_context(root: Path, *, force: bool, written: list[Path], skipped: list[Path]) -> None:
    target = root / "context" / "n8n-agent"
    template_root = resources.files("n8n_agent").joinpath("templates/context")
    for template in sorted([item for item in template_root.iterdir() if item.name.endswith(".md")], key=lambda item: item.name):
        destination = target / template.name
        _write_text(destination, template.read_text(encoding="utf-8"), force=force, written=written, skipped=skipped)


def _ensure_gitignore(root: Path, *, written: list[Path], skipped: list[Path]) -> None:
    # Roda antes de existir o lock do root (que fica em .n8n-agent/state/); é convergente: escritores
    # simultâneos acrescentam as mesmas linhas, e a gravação atômica impede ler arquivo truncado.
    path = root / ".gitignore"
    if not path.exists():
        atomic_write_text(path, GITIGNORE_DEFAULTS)
        written.append(path)
        return
    current = path.read_text(encoding="utf-8", errors="ignore")
    missing = [line for line in GITIGNORE_DEFAULTS.splitlines() if line and line not in current]
    if not missing:
        skipped.append(path)
        return
    with_header = "\n# n8n-agent defaults\n" + "\n".join(missing) + "\n"
    atomic_write_text(path, current.rstrip() + with_header)
    written.append(path)


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    root = resolve_root(args.root)
    # Verificação e criação dos arquivos do root sob o lock compartilhado com setup, register e scope.
    with root_lock(root):
        return _initialize(root, args)


def _initialize(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    skipped: list[Path] = []
    config_path = root / "n8n-agent.json"
    if config_path.exists() and not args.force:
        raise SystemExit(f"Config já existe: {display_path(config_path)}. Use --force para substituir.")

    config = _config_payload(root, args)
    _write_json(config_path, config, force=args.force, written=written, skipped=skipped)
    (root / args.workflows_dir).mkdir(parents=True, exist_ok=True)
    (root / ".n8n-agent").mkdir(parents=True, exist_ok=True)
    scope_path = root / ".n8n-agent" / "cloud-scope.json"
    if scope_path.exists() and not args.force:
        skipped.append(scope_path)
    else:
        write_cloud_scope(root, config["cloudScope"])
        written.append(scope_path)

    _ensure_gitignore(root, written=written, skipped=skipped)
    _write_text(root / "scripts" / "README.md", _scripts_readme(), force=args.force, written=written, skipped=skipped)
    if args.with_readme:
        _write_text(root / "README.md", _readme_content(config["name"], args.workflows_dir, args.profile), force=args.force, written=written, skipped=skipped)
    if args.with_mcp:
        from n8n_project.registration import register_client
        try:
            registration = register_client("claude", "project", root, components="mcp", apply=True)
        except ValueError as exc:
            raise SystemExit(f"Projeto inicializado; MCP pendente: {exc}") from None
        if not registration["applied"]:
            raise SystemExit("Registro MCP incompleto; execute project register --client claude para recuperar.")
        written.extend(Path(path) for path in registration["written"])
    if args.with_context:
        _install_context(root, force=args.force, written=written, skipped=skipped)

    return {
        "root": root,
        "config_file": config_path,
        "workflows_dir": root / args.workflows_dir,
        "written": written,
        "skipped": skipped,
        "next_steps": ["n8n-agent project register --client codex --scope project (revise; acrescente --apply)", "Recarregue/aprove o MCP no cliente; MCP nativo é opcional e tem autenticação própria."],
    }


def render_text(payload: dict[str, Any]) -> str:
    lines = [
        f"root: {display_path(payload['root'])}",
        f"config_file: {display_path(payload['config_file'])}",
        f"workflows_dir: {display_path(payload['workflows_dir'])}",
        f"written: {len(payload['written'])}",
    ]
    for path in payload["written"]:
        lines.append(f"  + {display_path(path)}")
    lines.append(f"skipped: {len(payload['skipped'])}")
    for path in payload["skipped"]:
        lines.append(f"  = {display_path(path)}")
    lines.extend(payload.get("next_steps", []))
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        payload = collect_payload(args)
    except (FileLockError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)


if __name__ == "__main__":
    main()
