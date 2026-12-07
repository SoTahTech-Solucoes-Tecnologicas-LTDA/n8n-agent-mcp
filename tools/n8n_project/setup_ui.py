"""Interactive terminal menus, numbered choice resolvers, and discovery hints for project setup."""
from __future__ import annotations

import json
from typing import Any


_CLIENT_HINTS: dict[str, str] = {
    "codex": ".codex/config.toml + .agents/skills/n8n-agent",
    "claude": ".mcp.json + .claude/skills/n8n-agent",
    "gemini": ".gemini/settings.json + .gemini/skills/n8n-agent",
    "copilot": ".github/mcp.json + .github/skills/n8n-agent",
}

_PROJECT_ID_HINTS = (
    "Onde achar o ID real do projeto:\n"
    "  • Navegador (n8n): abra seu projeto/pasta → veja .../projects/<ID>/workflows na URL\n"
    "  • Terminal: n8n-agent cloud api GET /workflows --param limit=5  (campo shared[].projectId)"
)


def order_folders(folders_data: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """Return folders as (depth, record) ordered deterministically as a display tree."""
    valid = [item for item in folders_data if isinstance(item, dict) and item.get("id")]
    by_id = {str(item["id"]): item for item in valid}

    def parent_of(item: dict[str, Any]) -> str:
        raw = item.get("parentFolderId")
        if not raw and isinstance(item.get("parentFolder"), dict):
            raw = item["parentFolder"].get("id")
        return str(raw or "0")

    children: dict[str, list[dict[str, Any]]] = {}
    for item in valid:
        parent = parent_of(item)
        key = parent if parent in by_id and parent != str(item["id"]) else "0"
        children.setdefault(key, []).append(item)
    for group in children.values():
        group.sort(key=lambda f: (str(f.get("name", "")).casefold(), str(f.get("id", ""))))

    ordered: list[tuple[int, dict[str, Any]]] = []
    seen: set[str] = set()

    def walk(parent_id: str, depth: int) -> None:
        for item in children.get(parent_id, []):
            fid = str(item["id"])
            if fid in seen:
                continue
            seen.add(fid)
            ordered.append((depth, item))
            walk(fid, depth + 1)

    walk("0", 0)
    for item in sorted(valid, key=lambda f: (str(f.get("name", "")).casefold(), str(f.get("id", "")))):
        fid = str(item["id"])
        if fid not in seen:
            seen.add(fid)
            ordered.append((0, item))
    return ordered


def resolve_mode_answer(answer: str) -> str:
    """Resolve numbered/short mode answers while keeping explicit text untouched."""
    normalized = answer.strip().casefold()
    if normalized in {"1", "local", "local-only"}:
        return "local-only"
    if normalized in {"2", "conectado", "connected"}:
        return "conectado"
    return answer.strip()


def resolve_instance_answer(answer: str, listing: list[dict[str, Any]]) -> str:
    """Resolve numbered instance selection (`0` -> direta, `1..N` -> instance name)."""
    value = answer.strip()
    if value == "0":
        return "direta"
    if any(item.get("name") == value for item in listing):
        return value
    if value.isdigit() and listing:
        index = int(value)
        if 1 <= index <= len(listing):
            return str(listing[index - 1]["name"])
        raise ValueError(f"Opção de conexão inválida ({value}); escolha entre 0 e {len(listing)}, um nome ou 'direta'.")
    return value


def resolve_project_answer(answer: str, projects: dict[str, Any]) -> str:
    """Resolve numbered project choice (`0`/`todos` -> all projects, `1..N` -> id) or explicit input."""
    value = answer.strip()
    data = [item for item in (projects.get("data") or []) if isinstance(item, dict) and item.get("id")]
    if any(str(item["id"]) == value for item in data):
        return value
    if value == "0" or value.casefold() in {"todos", "all"}:
        return "todos"
    if value.isdigit() and data:
        index = int(value)
        if 1 <= index <= len(data):
            return str(data[index - 1]["id"])
    return value


def resolve_folder_answer(answer: str, ordered: list[tuple[int, dict[str, Any]]]) -> str:
    """Resolve numbered folder selection (`t` -> todas, `0` -> root, `1..N` -> folder id)."""
    value = answer.strip()
    if value.casefold() in {"t", "todas"}:
        return "todas"
    if value == "0":
        return "0"
    if any(str(folder["id"]) == value for _, folder in ordered):
        return value
    if value.isdigit() and ordered:
        index = int(value)
        if 1 <= index <= len(ordered):
            return str(ordered[index - 1][1]["id"])
    return value


def resolve_bootstrap_answer(answer: str) -> str:
    """Resolve numbered bootstrap choice (`1` -> empty, `2` -> pull)."""
    value = answer.strip()
    return {"1": "empty", "2": "pull"}.get(value.casefold(), value)


def resolve_clients_answer(answer: str, available: tuple[str, ...]) -> list[str]:
    """Resolve numbered or named client list (`1,2`, `todos`, `codex,claude`)."""
    raw = answer.strip()
    if not raw:
        return []
    if raw.casefold() in {"todos", "all", "*"}:
        return list(available)
    selected: list[str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if token.isdigit():
            index = int(token)
            if 1 <= index <= len(available):
                token = available[index - 1]
        selected.append(token)
    return list(dict.fromkeys(selected))


def _format_instances(listing: list[dict[str, Any]]) -> str:
    lines = ["\nConexão REST com o n8n:"]
    lines.append("  [0] direta  (host e API key salvos só para este projeto/profile)")
    for idx, item in enumerate(listing, start=1):
        lines.append(f"  [{idx}] {item.get('name')}  ({item.get('host') or '-'})")
    if listing:
        lines.append(f"Dica: digite 0..{len(listing)}, o nome acima, ou um novo nome para cadastrar outra instância global.")
    else:
        lines.append("Dica: Enter usa 'direta', ou digite um nome novo para salvar uma instância global reutilizável.")
    lines.append("Onde achar a API key (se nova/direta): n8n Web → Settings → n8n API → Create an API key.")
    return "\n".join(lines)


def _format_projects(projects: dict[str, Any]) -> str:
    data = [item for item in (projects.get("data") or []) if isinstance(item, dict)]
    if projects.get("status") == "available" and data:
        lines = [f"\nProjetos disponíveis no n8n ({len(data)}):"]
        lines.append("  [0] todos  — manipular todos os projetos acessíveis (sem filtrar por um projeto)")
        for idx, item in enumerate(data, start=1):
            ptype = item.get("type") or "-"
            lines.append(f"  [{idx}] {item.get('name') or '(sem nome)'}  (id: {item.get('id')}, tipo: {ptype})")
        lines.append(f"Dica: digite 0..{len(data)}, 'todos', o ID, 'personal', ou 'novo:NOME' para criar projeto.")
        lines.append("Onde confirmar no navegador: URL .../projects/<ID>/workflows")
        return "\n".join(lines)
    if projects.get("status") == "available":
        return "\nNenhum projeto específico listado pela API.\nOpções: 'todos' (todos os projetos acessíveis), 'personal' ou 'novo:NOME'."
    status = projects.get("status") or "indisponível"
    lines = [f"\nListagem de projetos indisponível ({status} — ex.: licença sem feat:projectRole:admin ou sem scope project:list)."]
    lines.extend([
        "Opções:",
        "  • todos       — manipular todos os projetos acessíveis (não exige projectId; Enter para usar este)",
        "  • personal    — tentar listar pastas do seu projeto pessoal",
        "  • <ID_REAL>   — restringir a um projeto específico (só precisa para filtrar por pasta ou layout remote_tree)",
        "  • novo:NOME   — criar projeto (se permitido pela licença)",
        _PROJECT_ID_HINTS,
    ])
    return "\n".join(lines)


def _format_folders(folders: dict[str, Any]) -> str:
    if not folders.get("complete"):
        status = folders.get("status") or "incomplete"
        diag = folders.get("diagnostic") or "Catálogo de pastas incompleto."
        lines = [f"\nCatálogo de pastas indisponível ({status}): {diag}"]
        if status == "not_found":
            lines.append(_PROJECT_ID_HINTS)
        return "\n".join(lines)
    ordered = order_folders(folders.get("data") or [])
    if not ordered:
        return "\nNenhuma pasta encontrada neste projeto.\nOpções: 'todas' (sem filtro), '0' (raiz) ou 'nova:NOME' para criar."
    lines = [f"\nPastas do projeto ({len(ordered)}):"]
    lines.append("  [0] / (raiz do projeto)")
    lines.append("  [t] todas (sem filtro de pasta — todo o projeto)")
    for idx, (depth, folder) in enumerate(ordered, start=1):
        indent = "  " * depth
        wcount = folder.get("workflowCount")
        wf_info = f", {wcount} wfs" if isinstance(wcount, int) else ""
        lines.append(f"  {indent}[{idx}] {folder.get('name') or '(sem nome)'}  (id: {folder.get('id')}{wf_info})")
    lines.append(f"Dica: digite 1..{len(ordered)}, '0' (raiz), 't'/'todas', o ID da pasta, ou 'nova:NOME' para criar.")
    lines.append("Onde achar na UI: ao abrir a pasta no n8n, a URL mostra .../folders/<ID>.")
    return "\n".join(lines)


def _format_plan(plan: dict[str, Any]) -> str:
    lines = ["\nResumo do plano de configuração:"]
    lines.append(f"  • Diretório: {plan.get('root')}")
    lines.append(f"  • Profile:   {plan.get('profile')}  (local_only={plan.get('local_only')})")
    if plan.get("instance"):
        lines.append(f"  • Instância: {plan.get('instance')}")
    lines.append(f"  • Bootstrap: {plan.get('bootstrap')}")
    if plan.get("remote"):
        lines.append("  • Ações remotas (exigem confirmação):")
        for action in plan["remote"]:
            lines.append("    - " + json.dumps(action, ensure_ascii=False))
    return "\n".join(lines)


def _format_sync_plan(sync_plan: dict[str, Any]) -> str:
    actions = sync_plan.get("actions") or []
    summary = sync_plan.get("summary") or {}
    total = sync_plan.get("total")
    count = total if isinstance(total, int) else len(actions)
    lines = [f"\nPlano de pull ({count} workflow(s)):"]
    if summary:
        lines.append("  " + ", ".join(f"{k}={v}" for k, v in summary.items()))
    return "\n".join(lines)


def _format_clients(available: list[str]) -> str:
    lines = ["\nClientes para registrar MCP + skill neste projeto:"]
    for idx, name in enumerate(available, start=1):
        hint = _CLIENT_HINTS.get(name, "")
        lines.append(f"  [{idx}] {name:<8}" + (f" ({hint})" if hint else ""))
    lines.append("Dica: digite os números (ex.: 1,2), nomes (codex,claude), 'todos', ou Enter para pular.")
    return "\n".join(lines)


def format_terminal_event(raw: str) -> str:
    """Format JSON UI events emitted by `run_setup` into readable interactive terminal menus."""
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(payload, dict):
        return raw
    if "root" in payload and len(payload) == 1:
        return (
            "\n=== Setup guiado n8n-agent ===\n"
            f"Pasta alvo: {payload['root']}\n"
            "Dicas:\n"
            "  • 'Profile' separa conexões e estado no mesmo repositório (ex.: default, staging, prod, dev).\n"
            "  • 'Modo': [1] local-only (só arquivos locais) | [2] conectado (conecta na REST API do n8n)."
        )
    if "instances" in payload:
        return _format_instances(payload["instances"])
    if "projects" in payload:
        return _format_projects(payload["projects"])
    if "folders" in payload:
        return _format_folders(payload["folders"])
    if "bootstrap_options" in payload:
        all_projects = bool(payload.get("all_projects")) if isinstance(payload, dict) else False
        pull_note = "baixar workflows dos projetos acessíveis conforme escopo" if all_projects else "baixar workflows do projeto/pasta (exige ID real do projeto)"
        return (
            "\nConteúdo inicial dos workflows:\n"
            "  [1] empty — só estrutura local (recomendado para iniciar)\n"
            f"  [2] pull  — {pull_note}\n"
            "Dica: no 'pull', tags são filtradas pelo nome exato (visível no topo do workflow no n8n)."
        )
    if "clients_menu" in payload:
        return _format_clients(list(payload["clients_menu"]))
    if "native_mcp_hint" in payload:
        return (
            "\nMCP nativo do n8n (opcional):\n"
            "  Só configure se o Instance-level MCP estiver ativo em n8n Web → Settings → Instance-level MCP → Connect.\n"
            "  Enter usa 'não' e pula esta etapa."
        )
    if "setup_plan" in payload:
        return _format_plan(payload["setup_plan"])
    if "sync_plan" in payload:
        return _format_sync_plan(payload["sync_plan"])
    return raw
