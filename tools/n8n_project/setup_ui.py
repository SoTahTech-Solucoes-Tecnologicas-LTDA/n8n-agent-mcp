"""Interactive terminal menus, numbered choice resolvers, and discovery hints for project setup."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from n8n_project.tty_menu import MenuOption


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


def known_profiles(root: Path, config: dict[str, Any], default_profile: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Collect known non-secret profile summaries for this repository and global instance names."""
    from common.native_mcp import safe_url
    from common.project_config import project_fingerprint, secret_store_path

    repo_profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    store_profiles: dict[str, Any] = {}
    instance_names: list[str] = []
    try:
        store_path = secret_store_path()
        if store_path.exists():
            raw = json.loads(store_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                instance_names = sorted(k for k in (raw.get("instances") or {}) if isinstance(k, str) and k.strip())
                projects = raw.get("projects") if isinstance(raw.get("projects"), dict) else {}
                for key in (config.get("id"), project_fingerprint(root)):
                    entry = projects.get(key) if key else None
                    if isinstance(entry, dict) and isinstance(entry.get("profiles"), dict):
                        for pname, pdata in entry["profiles"].items():
                            if isinstance(pname, str) and isinstance(pdata, dict):
                                store_profiles.setdefault(pname, pdata)
    except (OSError, ValueError, TypeError):
        pass

    ordered_names = list(dict.fromkeys([default_profile, *sorted(repo_profiles), *sorted(store_profiles)]))
    items: list[dict[str, Any]] = []
    for name in ordered_names:
        repo_entry = repo_profiles.get(name) if isinstance(repo_profiles.get(name), dict) else {}
        store_entry = store_profiles.get(name) if isinstance(store_profiles.get(name), dict) else {}
        parts: list[str] = []
        ref = repo_entry.get("credentialRef") or store_entry.get("credentialRef")
        host = repo_entry.get("host") or store_entry.get("host")
        if ref:
            parts.append(f"instância: {ref}")
        elif host:
            parts.append(f"host: {safe_url(str(host)) or host}")
        remote = repo_entry.get("remote") if isinstance(repo_entry.get("remote"), dict) else {}
        if "projectId" in remote:
            parts.append(f"projeto: {remote['projectId'] or 'todos'}")
        elif name in store_profiles and name not in repo_profiles:
            parts.append("salvo no store pessoal")
        elif not parts:
            parts.append("novo / sem conexão salva")
        items.append({"name": name, "summary": ", ".join(parts), "active": name == default_profile})
    return items, instance_names


def resolve_profile_answer(answer: str, profiles: list[dict[str, Any]], default_profile: str) -> str:
    """Resolve numbered profile choice (`1..N`) or explicit profile name."""
    value = answer.strip()
    if not value:
        return default_profile
    if any(item.get("name") == value for item in profiles):
        return value
    if value.isdigit() and profiles:
        index = int(value)
        if 1 <= index <= len(profiles):
            return str(profiles[index - 1]["name"])
    return value


def profile_menu_options(profiles: list[dict[str, Any]], default_profile: str) -> tuple[list[MenuOption], int]:
    """Build TTY selector options for repository profiles plus custom creation."""
    options = [
        MenuOption(item["name"], item["name"], item.get("summary") or "")
        for item in profiles
    ]
    options.append(MenuOption("__custom__", "+ Criar ou digitar outro profile...", "ex.: default, staging, prod, dev"))
    default_index = next((idx for idx, opt in enumerate(options) if opt.value == default_profile), 0)
    return options, default_index


def mode_menu_options() -> list[MenuOption]:
    return [
        MenuOption("local-only", "local-only", "só arquivos locais e MCP/skill sem chamadas à rede"),
        MenuOption("conectado", "conectado", "valida API REST do n8n, projeto, pastas e escopo"),
    ]


def instance_menu_options(listing: list[dict[str, Any]], selected: str | None) -> tuple[list[MenuOption], int]:
    options = [
        MenuOption(str(item["name"]), str(item["name"]), f"{item.get('host') or '-'}  [instância global]")
        for item in listing
    ]
    options.append(MenuOption("direta", "direta", "host e API key exclusivos deste projeto/profile"))
    options.append(MenuOption("__new_instance__", "+ Cadastrar nova instância global...", "salva no store pessoal para outros projetos"))
    target = selected or "direta"
    default_index = next((idx for idx, opt in enumerate(options) if opt.value == target), len(listing))
    return options, default_index


def project_menu_options(projects: dict[str, Any], current: str | None) -> tuple[list[MenuOption], int]:
    data = [item for item in (projects.get("data") or []) if isinstance(item, dict) and item.get("id")]
    options = [
        MenuOption("todos", "todos", "todos os projetos acessíveis (sem restringir o repo a 1 projeto)"),
    ]
    for item in data:
        options.append(MenuOption(str(item["id"]), str(item.get("name") or item["id"]), f"id: {item['id']} · tipo: {item.get('type') or '-'}"))
    options.append(MenuOption("personal", "personal", "projeto pessoal (alias para listar/criar pastas)"))
    if not data:
        options.append(MenuOption("__custom_id__", "Informar ID real do projeto...", "veja URL .../projects/<ID>/workflows ou cloud api GET /workflows"))
    options.append(MenuOption("__new_project__", "+ Criar novo projeto no n8n...", "POST /projects"))
    target = current or "todos"
    default_index = next((idx for idx, opt in enumerate(options) if opt.value == target), 0)
    return options, default_index


def personal_404_menu_options() -> list[MenuOption]:
    return [
        MenuOption("todos", "Mudar para 'todos'", "manipular todos os projetos acessíveis sem filtro de pasta (recomendado)"),
        MenuOption("__custom_id__", "Informar ID real do projeto...", "copie o <ID> da URL .../projects/<ID>/workflows ou cloud api GET /workflows"),
        MenuOption("keep_personal", "Manter 'personal' sem pastas", "conclui em bootstrap empty; pull exigirá ID real depois"),
    ]


def folder_menu_options(folders_data: list[dict[str, Any]], current: str | None) -> tuple[list[MenuOption], int]:
    ordered = order_folders(folders_data)
    options = [
        MenuOption("todas", "todas (sem filtro de pasta)", "inclui todas as pastas e a raiz do projeto"),
        MenuOption("0", "/ (raiz do projeto)", "somente workflows na raiz, folderId=0"),
    ]
    for depth, folder in ordered:
        prefix = f"{'  ' * depth}{'├─ ' if depth else ''}"
        wcount = folder.get("workflowCount")
        wf_info = f" · {wcount} wfs" if isinstance(wcount, int) else ""
        options.append(MenuOption(str(folder["id"]), f"{prefix}{folder.get('name') or '(sem nome)'}", f"id: {folder['id']}{wf_info}"))
    options.append(MenuOption("__new_folder__", "+ Criar nova pasta...", "POST /folders"))
    target = current or "todas"
    default_index = next((idx for idx, opt in enumerate(options) if opt.value == target), 0)
    return options, default_index


def bootstrap_menu_options(all_projects: bool) -> list[MenuOption]:
    pull_hint = "baixa workflows dos projetos acessíveis conforme escopo" if all_projects else "baixa workflows do projeto/pasta"
    return [
        MenuOption("empty", "empty", "prepara estrutura local sem baixar workflows agora"),
        MenuOption("pull", "pull", pull_hint),
    ]


def scope_menu_options(prior_scope: dict[str, Any]) -> list[MenuOption]:
    mode = prior_scope.get("mode") or "manifest"
    tags = prior_scope.get("tags") or []
    ids = prior_scope.get("workflowIds") or []
    regex = prior_scope.get("nameRegex")
    if mode == "all":
        current = "atual: mode=all (todo o projeto/instância)"
    elif tags or ids or regex:
        current = f"atual: manifest (tags={len(tags)}, ids={len(ids)}, regex={'sim' if regex else 'não'})"
    else:
        current = "atual: manifest vazio (matched=0 até definir filtros ou mode=all)"
    return [
        MenuOption("keep", "Manter escopo atual", current),
        MenuOption("tags", "Filtrar por tags", "recomendado para projetos segmentados (tags no topo do workflow)"),
        MenuOption("regex", "Filtrar por regex no nome", "ex.: ^\\[PROD\\]|cliente-"),
        MenuOption("ids", "Filtrar por IDs específicos", "lista de workflowIds separados por vírgula"),
        MenuOption("all", "Incluir todos os workflows (mode=all)", "enxerga todo o projeto/instância sem filtro extra"),
    ]


def client_menu_options(available: tuple[str, ...]) -> list[MenuOption]:
    return [MenuOption(name, name, _CLIENT_HINTS.get(name, "")) for name in available]


def native_auth_menu_options() -> list[MenuOption]:
    return [
        MenuOption("token", "Access Token (Bearer token)", "copiado em Settings → Instance-level MCP → Connect; habilita doctor --native e catálogo"),
        MenuOption("oauth", "OAuth no cliente oficial", "não salva token aqui (OAuth é feito no cliente; doctor --native fica sem token)"),
    ]


def _format_profiles(profiles: list[dict[str, Any]], instances: list[str] | None = None) -> str:
    lines = ["\nProfiles disponíveis para este projeto:"]
    for idx, item in enumerate(profiles, start=1):
        tag = " [atual]" if item.get("active") else ""
        lines.append(f"  [{idx}] {item['name']}{tag}  ({item.get('summary') or '-'})")
    lines.append("Dica: escolha o número acima, Enter usa o padrão, ou digite qualquer nome novo (ex.: dev, staging, prod).")
    if instances:
        lines.append(f"Instâncias globais salvas no store: {', '.join(instances)} (configuradas no passo de conexão).")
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
    if "profiles" in payload:
        return _format_profiles(payload["profiles"], payload.get("global_instances"))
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
