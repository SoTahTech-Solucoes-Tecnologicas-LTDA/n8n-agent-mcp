"""Bind MCP registration to a project identity before importing the server."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def resolve_registered_root(root: str | None, project_id: str | None) -> Path:
    start = Path(root or os.environ.get("N8N_AGENT_ROOT") or Path.cwd()).expanduser().resolve()
    candidates = [start] if root else [start, *start.parents]
    for candidate in candidates:
        from common.project_config import find_project_config
        config = find_project_config(candidate)
        if config is None or not config.is_file():
            continue
        if project_id is not None:
            try:
                actual = json.loads(config.read_text(encoding="utf-8")).get("id")
            except (ValueError, OSError):
                raise SystemExit("Configuração do projeto inválida.") from None
            if actual != project_id:
                raise SystemExit("Registro MCP pertence a outro projeto; execute project register neste projeto.")
        return candidate
    raise SystemExit("Projeto registrado não encontrado; inicie o cliente dentro do projeto n8n.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor MCP local n8n-agent.")
    parser.add_argument("--root")
    parser.add_argument("--project-id")
    args = parser.parse_args()
    if args.root or args.project_id:
        os.environ["N8N_AGENT_ROOT"] = str(resolve_registered_root(args.root, args.project_id))
    import mcp_server
    mcp_server.main()
