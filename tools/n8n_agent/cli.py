from __future__ import annotations

import importlib
import sys
from collections.abc import Sequence


COMMANDS = {
    ("mcp",): "n8n_agent.mcp_launcher",
    ("nodes",): "n8n_nodes.cli",
    ("doctor",): "n8n_project.doctor",
    ("project", "doctor"): "n8n_project.doctor",
    ("project", "migrate"): "n8n_project.migrate",
    ("project", "register"): "n8n_project.registration",
    ("project", "setup"): "n8n_project.setup",
    ("start",): "n8n_project.setup",
    ("project", "init"): "n8n_project.init",
    ("project", "config"): "n8n_project.config",
    ("project", "credentials"): "n8n_project.credentials",
    ("project", "context"): "n8n_project.context",
    ("project", "mode"): "n8n_project.mode",
    ("project", "profile"): "n8n_project.profile",
    ("project", "scope"): "n8n_project.scope",
    ("context",): "n8n_project.context",
    ("examples", "ingest"): "n8n_examples.ingest",
    ("examples", "search"): "n8n_examples.search",
    ("examples", "read"): "n8n_examples.read",
    ("local", "list"): "n8n_local.list",
    ("local", "index"): "n8n_local.index",
    ("local", "get-node"): "n8n_local.get_node",
    ("local", "get-connections"): "n8n_local.get_connections",
    ("local", "search"): "n8n_local.search",
    ("local", "diff"): "n8n_local.diff",
    ("local", "edit-node"): "n8n_local.edit_node",
    ("local", "add-node"): "n8n_local.add_node",
    ("local", "remove-node"): "n8n_local.remove_node",
    ("local", "connect"): "n8n_local.connect",
    ("local", "format"): "n8n_local.format",
    ("local", "validate"): "n8n_local.validate",
    ("cloud", "list"): "n8n_cloud.list",
    ("cloud", "status"): "n8n_cloud.status",
    ("cloud", "diff"): "n8n_cloud.diff",
    ("cloud", "pull"): "n8n_cloud.pull",
    ("cloud", "push"): "n8n_cloud.push",
    ("cloud", "create"): "n8n_cloud.create",
    ("cloud", "publish"): "n8n_cloud.publish",
    ("cloud", "activate"): "n8n_cloud.activate",
    ("cloud", "lifecycle"): "n8n_cloud.lifecycle",
    ("cloud", "executions"): "n8n_cloud.executions",
    ("cloud", "data-tables"): "n8n_cloud.data_tables",
    ("cloud", "credentials"): "n8n_cloud.credentials",
    ("cloud", "tags"): "n8n_cloud.tags",
    ("cloud", "api"): "n8n_cloud.api",
    ("cloud", "discover"): "n8n_cloud.discover",
    ("cloud", "projects"): "n8n_cloud.projects",
    ("cloud", "folders"): "n8n_cloud.folders",
    ("cloud", "workflow"): "n8n_cloud.workflow",
    ("cloud", "sync"): "n8n_cloud.remote_sync",
    ("paths", "find"): "paths.find_paths",
    ("paths", "tree"): "paths.compact_tree",
    ("paths", "excerpt"): "paths.file_focus_excerpt",
    ("paths", "stats"): "paths.path_stats",
}


HELP = """n8n-agent

Usage:
  n8n-agent mcp
  n8n-agent nodes <list|search|describe|scaffold|options> [...]
  n8n-agent doctor [--online] [--native] [--root ...]
  n8n-agent project setup [...]  # início guiado; --non-interactive/--dry-run disponíveis
  n8n-agent project init [...]
  n8n-agent project migrate [--root R | --scan DIR [--max-depth N]] [--apply] [--include-personal-store]  # projetos de versões anteriores; sem --apply só verifica
  n8n-agent project register --client <codex|claude|gemini|copilot> --scope <project|user> [--apply]
  n8n-agent project config <init|show> [...]
  n8n-agent project credentials [--root R] <set|list|test> [...]  # --root antes do subcomando
  n8n-agent project context <install|show> [...]
  n8n-agent project mode <local-only|cloud-ok|show> [...]
  n8n-agent project profile <list|set-active> [...]
  n8n-agent project scope <init|show|add|remove> [...]
  n8n-agent examples <ingest|search|read> [...]
  n8n-agent local <list|index|get-node|get-connections|search|diff|edit-node|add-node|remove-node|connect|format|validate> [...]
  n8n-agent cloud <list|status|diff|pull|push|create|publish|activate|executions|lifecycle|tags|api|discover|credentials|data-tables|projects|folders|workflow|sync> [...]

Install globally:
  uv tool install git+https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp.git

MCP command for agents:
  n8n-agent mcp
  n8n-agent nodes <list|search|describe|scaffold|options> [...]
  n8n-agent doctor [--online] [--native] [--root ...]
"""


def _resolve(argv: Sequence[str]) -> tuple[str, list[str]] | None:
    for size in (2, 1):
        key = tuple(argv[:size])
        if key in COMMANDS:
            return COMMANDS[key], list(argv[size:])
    return None


def main() -> None:
    argv = sys.argv[1:]
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(HELP)
        return
    resolved = _resolve(argv)
    if resolved is None:
        command = " ".join(argv[:2])
        raise SystemExit(f"Comando desconhecido: {command}\n\n{HELP}")
    module_name, rest = resolved
    module = importlib.import_module(module_name)
    sys.argv = [f"n8n-agent {' '.join(argv[: len(argv) - len(rest)])}", *rest]
    module.main()


if __name__ == "__main__":
    main()
