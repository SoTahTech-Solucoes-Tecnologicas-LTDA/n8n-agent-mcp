"""
# `mcp_server.py`

Servidor MCP local para expor as tools do projeto via stdio.

## Comando mínimo
```bash
uv run --project . n8n-agent mcp
```

## Como funciona
- Implementa JSON-RPC 2.0 newline-delimited em stdin/stdout.
- Expõe wrappers seguros para `n8n_local`, `n8n_cloud`, `n8n_examples`, `n8n_project` e `paths`.
- Captura stdout/stderr dos scripts internos e retorna tudo como conteúdo textual MCP.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Callable


KIT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = Path(os.environ.get("N8N_AGENT_ROOT") or Path.cwd()).resolve()
TOOLS_ROOT = KIT_ROOT / "tools"
PYTHON = sys.executable

from common.project_config import VIA_MCP_ENV, credential_status, load_project_config, master_prompt_path, redact, require_project_root, resolve_project_credentials
from common.project_mode import (
    MODE_ENV,
    clear_mode,
    is_local_only,
    mode_path,
    read_mode,
    write_mode,
)
from common.runtime import display_path
from common.toon import dump as dump_toon

if PROJECT_ROOT != KIT_ROOT.resolve():
    PROJECT_ROOT = require_project_root(PROJECT_ROOT, operation="MCP")


SERVER_INSTRUCTIONS = """Use este MCP para workflows n8n JSON do projeto atual.
Fluxo obrigatório: n8n_local_index ou n8n_local_search primeiro; depois n8n_local_get_node/get_connections usando lines/locations; nunca carregue um workflow JSON inteiro sem necessidade.
Edições locais: n8n_local_edit_node é dry-run por padrão; só use apply=true depois de conferir o diff; rode n8n_local_validate nos arquivos alterados.
Cloud: use n8n_cloud_status/list com scope=true para resolver IDs remotos e id_mismatch; compare com n8n_cloud_diff antes de pull/write. Só consulte a instância inteira quando o usuário pedir explicitamente. Push/create/publicação são mutações explícitas: confirme intenção do usuário; push salva rascunho e nunca publica implicitamente.
API: use n8n_cloud_api para casos específicos não cobertos pelas tools; nunca leia arquivos de credenciais nem use API key direta em scripts.
Local-only: se o usuário pedir para trabalhar só local neste chat, chame project_mode_set scope=session mode=local-only e não use n8n_cloud_*; só use allow_cloud=true quando o usuário pedir cloud/sync/pull/push/diff explicitamente.
Exemplos: use n8n_examples_search/read antes de criar nodes desconhecidos ou community nodes; use n8n_examples_ingest para atualizar biblioteca a partir de workflows de referência.
Use TOON como formato padrão. Peça confirmação antes de include_all, antes de tocar mais de 3 workflows, ou antes de qualquer mutação remota fora deste MCP.
Prompt completo disponível via prompt MCP 'n8n_agent_context' e resource 'n8n-agent://prompts/context'."""

PROMPT_RESOURCE_URI = "n8n-agent://prompts/context"


Json = dict[str, Any]
_SESSION_LOCAL_ONLY = False
_SESSION_LOCAL_ONLY_REASON = ""


def _read_initial_prompt() -> str:
    from common.fs import ProtectedPathError, confined_path, read_confined_text
    master = master_prompt_path(PROJECT_ROOT)
    try:  # prompts.master vem do config do repositório (editável): só arquivo do projeto, fora da área de segredos
        return read_confined_text(PROJECT_ROOT, confined_path(PROJECT_ROOT, master, label="prompts.master"), errors="ignore")
    except FileNotFoundError:
        pass
    except ProtectedPathError as exc:
        raise RuntimeError(str(exc)) from None
    candidates = [master, KIT_ROOT / "prompts" / "PROMPT_INICIAL_N8N_AGENTE.md", TOOLS_ROOT / "PROMPT_INICIAL_N8N_AGENTE.md"]
    prompt_path = next((path for path in candidates[1:] if path.exists()), None)
    if prompt_path is not None:
        return prompt_path.read_text(encoding="utf-8", errors="ignore")
    try:
        return resources.files("prompts").joinpath("PROMPT_INICIAL_N8N_AGENTE.md").read_text(encoding="utf-8")
    except Exception:
        paths = ", ".join(display_path(path) for path in candidates)
        raise RuntimeError(f"Prompt inicial não encontrado. Procurado em: {paths}") from None


def _schema(
    properties: Json,
    *,
    required: list[str] | None = None,
    description: str | None = None,
) -> Json:
    schema: Json = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    if description:
        schema["description"] = description
    return schema


def _str(description: str, *, default: str | None = None, enum: list[str] | None = None) -> Json:
    schema: Json = {"type": "string", "description": description}
    if default is not None:
        schema["default"] = default
    if enum:
        schema["enum"] = enum
    return schema


def _int(description: str, *, default: int | None = None) -> Json:
    schema: Json = {"type": "integer", "description": description}
    if default is not None:
        schema["default"] = default
    return schema


def _bool(description: str, *, default: bool = False) -> Json:
    return {"type": "boolean", "description": description, "default": default}


def _array(description: str) -> Json:
    return {"type": "array", "description": description, "items": {"type": "string"}}


def _common_format() -> Json:
    return _str("Formato de saída.", default="toon", enum=["toon", "json", "text"])


def _append_common(args: Json, command: list[str]) -> None:
    if args.get("format"):
        command.extend(["--format", str(args["format"])])
    if args.get("max_results") is not None:
        command.extend(["--max-results", str(args["max_results"])])
    if args.get("summary_only"):
        command.append("--summary-only")
    if args.get("include_all"):
        command.append("--include-all")


def _run_script(script: str, args: Json, extra: list[str]) -> str:
    script_path = TOOLS_ROOT / script
    if script_path.exists():
        command = [PYTHON, str(script_path), *extra]
    else:
        module = script.removesuffix(".py").replace("/", ".")
        command = [PYTHON, "-P", "-m", module, *extra]
    _append_common(args, command)
    env = os.environ.copy()
    env[VIA_MCP_ENV] = "1"  # o comando sabe que veio do MCP (só restringe)
    env["PYTHONSAFEPATH"] = "1"  # com cwd no projeto, `python -m` nunca importa módulo plantado na raiz do projeto
    if _SESSION_LOCAL_ONLY:
        env[MODE_ENV] = "1"
    result = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=int(args.get("timeout") or 180),
    )
    output = result.stdout.strip()
    if result.stderr.strip():
        output = f"{output}\n[stderr]\n{result.stderr.strip()}".strip()
    if result.returncode != 0:
        raise RuntimeError(output or f"Comando falhou com exit code {result.returncode}: {' '.join(command)}")
    return output


def _flag(command: list[str], flag: str, enabled: bool | None) -> None:
    if enabled:
        command.append(flag)


def _positional(value: Any, name: str) -> str:
    """Valor posicional vindo do agente nunca vira opção da CLI (ex.: '--root=...', '--output=...')."""
    text = str(value)
    if text.startswith("-"):
        raise RuntimeError(f"{name} inválido: valor iniciado por '-' seria lido como opção; para arquivo use ./{text}.")
    return text


def _opt(command: list[str], flag: str, value: Any) -> None:
    if value is not None and value != "":
        command.extend([flag, str(value)])


def _repeat(command: list[str], flag: str, values: list[str] | None) -> None:
    for value in values or []:
        command.extend([flag, str(value)])


def _allow_cloud(command: list[str], args: Json) -> None:
    if args.get("allow_cloud"):
        command.append("--allow-cloud")


@dataclass(slots=True)
class ToolDef:
    name: str
    description: str
    input_schema: Json
    handler: Callable[[Json], str]

    def as_mcp(self) -> Json:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


def _local_list(args: Json) -> str:
    cmd: list[str] = []
    _opt(cmd, "--name", args.get("name"))
    _opt(cmd, "--folder", args.get("folder"))
    _opt(cmd, "--sort-by", args.get("sort_by"))
    _flag(cmd, "--with-credentials", args.get("with_credentials"))
    return _run_script("n8n_local/list.py", args, cmd)


def _local_index(args: Json) -> str:
    cmd = [_positional(args["workflow"], "workflow")]
    _flag(cmd, "--no-routing", args.get("no_routing"))
    _flag(cmd, "--no-sticky", args.get("no_sticky"))
    _flag(cmd, "--only-ai", args.get("only_ai"))
    _opt(cmd, "--by", args.get("by"))
    return _run_script("n8n_local/index.py", args, cmd)


def _local_get_node(args: Json) -> str:
    cmd = [_positional(args["workflow"], "workflow")]
    if args.get("id"):
        cmd.extend(["--id", str(args["id"])])
    else:
        cmd.extend(["--name", str(args["name"])])
    _flag(cmd, "--params-only", args.get("params_only"))
    _flag(cmd, "--connections-only", args.get("connections_only"))
    _flag(cmd, "--raw-json", args.get("raw_json"))
    return _run_script("n8n_local/get_node.py", args, cmd)


def _local_get_connections(args: Json) -> str:
    cmd = [_positional(args["workflow"], "workflow")]
    _opt(cmd, "--from", args.get("from_node"))
    _opt(cmd, "--to", args.get("to_node"))
    _opt(cmd, "--kind", args.get("kind"))
    _flag(cmd, "--as-tree", args.get("as_tree"))
    return _run_script("n8n_local/get_connections.py", args, cmd)


def _local_search(args: Json) -> str:
    cmd: list[str] = []
    _opt(cmd, "--type", args.get("node_type"))
    _opt(cmd, "--name-regex", args.get("name_regex"))
    _opt(cmd, "--param-regex", args.get("param_regex"))
    _opt(cmd, "--credential", args.get("credential"))
    _opt(cmd, "--folder", args.get("folder"))
    _flag(cmd, "--has-expression", args.get("has_expression"))
    return _run_script("n8n_local/search.py", args, cmd)


def _local_diff(args: Json) -> str:
    cmd = [_positional(args["workflow"], "workflow"), "--against", str(args.get("against") or "git")]
    _opt(cmd, "--node", args.get("node"))
    return _run_script("n8n_local/diff.py", args, cmd)


def _local_edit_node(args: Json) -> str:
    cmd = [_positional(args["workflow"], "workflow")]
    if args.get("id"):
        cmd.extend(["--id", str(args["id"])])
    elif args.get("name"):
        cmd.extend(["--name", str(args["name"])])
    _repeat(cmd, "--set", args.get("set_values"))
    _repeat(cmd, "--set-json", args.get("set_json_values"))
    _repeat(cmd, "--rename-node", args.get("rename_node"))
    _repeat(cmd, "--set-credential", args.get("set_credential"))
    _opt(cmd, "--patch-file", args.get("patch_file"))
    _flag(cmd, "--enable", args.get("enable"))
    _flag(cmd, "--disable", args.get("disable"))
    _flag(cmd, "--apply", args.get("apply"))
    return _run_script("n8n_local/edit_node.py", args, cmd)


def _local_validate(args: Json) -> str:
    cmd: list[str] = []
    if args.get("workflow"):
        cmd.append(_positional(args["workflow"], "workflow"))
    _flag(cmd, "--all", args.get("all"))
    _opt(cmd, "--folder", args.get("folder"))
    return _run_script("n8n_local/validate.py", args, cmd)


def _remote_options(cmd: list[str], args: Json) -> None:
    for name in ("remote_project_id", "remote_folder_id", "archived"):
        if args.get(name) is not None:
            cmd.append("--" + name.replace("_", "-") + "=" + str(args[name]))
    if "recursive" in args:
        cmd.append("--recursive" if args["recursive"] else "--no-recursive")


def _cloud_organization(args: Json, family: str) -> str:
    actions = {"projects": {"list", "capabilities", "create", "rename"},
               "folders": {"list", "tree", "create", "rename", "move", "delete"},
               "workflow": {"rename", "move", "archive", "unarchive", "duplicate", "transfer"}}
    action = str(args.get("action") or "list")
    if action not in actions[family]:
        raise RuntimeError("Ação de organização inválida.")
    cmd = [action]
    if args.get("resource_id") is not None:
        from n8n_cloud.organization import resource_id
        cmd.append(resource_id(args["resource_id"]))
    if family == "workflow":
        _remote_options(cmd, args)
    for name in ("profile", "name", "project_id", "parent_folder_id", "folder_id", "delete_policy", "transfer_to", "max_pages"):
        if args.get(name) is not None:
            cmd.append("--" + name.replace("_", "-") + "=" + str(args[name]))
    _flag(cmd, "--to-root", args.get("to_root"))
    _flag(cmd, "--write", args.get("write"))
    _flag(cmd, "--refresh-discovery", args.get("refresh_discovery"))
    _allow_cloud(cmd, args)
    return _run_script(f"n8n_cloud/{family}.py", args, cmd)


def _cloud_sync(args: Json) -> str:
    action = str(args.get("action") or "plan")
    if action not in {"plan", "pull", "rebind", "rebaseline"}:
        raise RuntimeError("Ação de sync inválida.")
    cmd = [action]
    _remote_options(cmd, args)
    for name in ("profile",):
        if args.get(name) is not None:
            cmd.append("--" + name.replace("_", "-") + "=" + str(args[name]))
    _flag(cmd, "--write", args.get("write"))
    _flag(cmd, "--force", args.get("force"))
    _flag(cmd, "--allow-all-scope", args.get("allow_all_scope"))
    # Forma --flag=valor: um valor como "--write" nunca vira opção.
    if args.get("from_namespace"):
        cmd.append("--from-namespace=" + str(args["from_namespace"]))
    for workflow_id in args.get("workflow_ids") or []:
        cmd.append("--id=" + str(workflow_id))
    _flag(cmd, "--adopt-other-identity", args.get("adopt_other_identity"))
    _allow_cloud(cmd, args)
    return _run_script("n8n_cloud/remote_sync.py", args, cmd)


def _cloud_list(args: Json) -> str:
    cmd: list[str] = []
    _remote_options(cmd, args)
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    _flag(cmd, "--scope", args.get("scope"))
    _opt(cmd, "--name-regex", args.get("name_regex"))
    _flag(cmd, "--active", args.get("active"))
    _opt(cmd, "--tag", args.get("tag"))
    return _run_script("n8n_cloud/list.py", args, cmd)


def _cloud_data_tables(args: Json) -> str:
    from n8n_cloud.data_tables import ACTIONS
    action = str(args.get("action") or "list")
    if action not in ACTIONS:
        raise RuntimeError("Ação de Data Tables inválida.")
    cmd = [action]
    for key, flag in (("table_id", "--table-id"), ("column_id", "--column-id"), ("name", "--name"), ("column_type", "--type"), ("index", "--index"), ("project_id", "--project-id"), ("schema_file", "--schema-file"), ("data_file", "--data-file"), ("data_env", "--data-env"), ("search", "--search"), ("sort_by", "--sort-by"), ("limit", "--limit"), ("cursor", "--cursor"), ("max_pages", "--max-pages"), ("return_type", "--return-type"), ("profile", "--profile")):
        if args.get(key) is not None:
            cmd.append(flag + "=" + str(args[key]))
    if args.get("columns") is not None:
        cmd.append("--columns-json=" + json.dumps(args["columns"], ensure_ascii=False))
    if args.get("filter") is not None:
        cmd.append("--filter-json=" + json.dumps(args["filter"], ensure_ascii=False))
    for key, flag in (("write", "--write"), ("confirm_destructive", "--confirm-destructive"), ("dry_run", "--dry-run"), ("preview", "--preview"), ("include_data", "--include-data")):
        _flag(cmd, flag, args.get(key))
    _allow_cloud(cmd, args)
    return _run_script("n8n_cloud/data_tables.py", args, cmd)


def _cloud_credentials(args: Json) -> str:
    action = args.get("action", "schema")
    if action not in {"schema", "create", "rename", "update", "delete"}:
        raise RuntimeError("Ação de credencial inválida.")
    cmd: list[str] = [action]
    if action == "schema":
        if not args.get("credential_type"):
            raise RuntimeError("Informe credential_type.")
        # --type form is mapped to positional by the CLI schema contract below.
        credential_type = str(args["credential_type"])
        if credential_type.startswith("-"):
            raise RuntimeError("Tipo inválido.")
        cmd.append(credential_type)
    elif action != "create":
        credential_id = str(args.get("credential_id") or "")
        if not credential_id or credential_id.startswith("-"):
            raise RuntimeError("Informe credential_id válido.")
        cmd.append(credential_id)
    for key, flag in (("name", "--name"), ("profile", "--profile"), ("project_id", "--project-id"), ("community_package", "--community-package"), ("data_file", "--data-file"), ("data_env", "--data-env")):
        if args.get(key) is not None:
            cmd.append(flag + "=" + str(args[key]))
    if action != "schema" and args.get("credential_type"):
        cmd.append("--type=" + str(args["credential_type"]))
    for value in args.get("secret_refs") or []:
        cmd.append("--secret-ref=" + str(value))
    _flag(cmd, "--change-type", args.get("change_type"))
    _flag(cmd, "--allow-sensitive", args.get("allow_sensitive"))
    _flag(cmd, "--write", args.get("write"))
    _allow_cloud(cmd, args)
    return _run_script("n8n_cloud/credentials.py", args, cmd)


def _cloud_tags(args: Json) -> str:
    cmd: list[str] = []
    _remote_options(cmd, args)
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    action = args.get("action", "list")
    if action == "list":
        cmd.append("--list")
    elif action == "create":
        if not isinstance(args.get("name"), str):
            raise RuntimeError("Informe name para criar uma tag.")
        cmd.append("--create=" + args["name"])
    elif action in {"apply", "clear"}:
        if not args.get("workflow_id") or str(args["workflow_id"]).startswith("-"):
            raise RuntimeError("Informe workflow_id válido.")
        cmd.extend(["--" + action, _positional(args["workflow_id"], "workflow_id")])
        if action == "apply":
            names = args.get("names")
            if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
                raise RuntimeError("Informe names com ao menos uma tag; use action=clear para limpar.")
            cmd.extend("--tag-name=" + name for name in names)
    else:
        raise RuntimeError("Ação de tags inválida.")
    return _run_script("n8n_cloud/tags.py", args, cmd)


def _cloud_status(args: Json) -> str:
    cmd: list[str] = []
    _remote_options(cmd, args)
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    _flag(cmd, "--scope", args.get("scope"))
    _opt(cmd, "--filter", args.get("filter"))
    return _run_script("n8n_cloud/status.py", args, cmd)


def _cloud_diff(args: Json) -> str:
    cmd: list[str] = []
    _remote_options(cmd, args)
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    if args.get("scope"):
        cmd.append("--scope")
    else:
        if not args.get("workflow_id"):
            raise RuntimeError("Informe workflow_id ou scope=true.")
        cmd.append(_positional(args["workflow_id"], "workflow_id"))
    _opt(cmd, "--against", args.get("against"))
    _opt(cmd, "--node", args.get("node"))
    return _run_script("n8n_cloud/diff.py", args, cmd)


def _cloud_pull(args: Json) -> str:
    cmd: list[str] = []
    _remote_options(cmd, args)
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    if args.get("scope"):
        cmd.append("--scope")
    else:
        if not args.get("workflow_id"):
            raise RuntimeError("Informe workflow_id ou scope=true.")
        cmd.append(_positional(args["workflow_id"], "workflow_id"))
        _opt(cmd, "--path", args.get("path"))
    if not args.get("write"):
        cmd.append("--dry-run")
    _flag(cmd, "--keep-meta", args.get("keep_meta"))
    _flag(cmd, "--include-operational-data", args.get("include_operational_data"))
    _flag(cmd, "--allow-all-scope", args.get("allow_all_scope"))
    return _run_script("n8n_cloud/pull.py", args, cmd)


def _cloud_write(args: Json, operation: str) -> str:
    cmd: list[str] = []
    if operation == "publish":
        _remote_options(cmd, args)
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    if operation in {"push", "create"}:
        cmd.append(_positional(args["workflow"], "workflow"))
        if operation == "create":
            for key in ("project_id", "parent_folder_id"):
                if args.get(key) is not None:
                    cmd.append("--" + key.replace("_", "-") + "=" + str(args[key]))
        if operation == "push":
            _opt(cmd, "--id", args.get("workflow_id"))
            _flag(cmd, "--force", args.get("force"))
        _flag(cmd, "--no-validate", args.get("no_validate"))
        _flag(cmd, "--activate-after", args.get("activate_after"))
    else:
        cmd.append(_positional(args["workflow_id"], "workflow_id"))
        _opt(cmd, "--version-id", args.get("version_id"))
        _flag(cmd, "--unpublish", args.get("unpublish"))
    return _run_script(f"n8n_cloud/{operation}.py", args, cmd)


def _cloud_api(args: Json) -> str:
    cmd: list[str] = [_positional(args.get("method") or "GET", "method"), _positional(args["endpoint"], "endpoint")]
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    _repeat(cmd, "--param", args.get("params"))
    _opt(cmd, "--body-json", args.get("body_json"))
    _flag(cmd, "--write", args.get("write"))
    _flag(cmd, "--allow-sensitive", args.get("allow_sensitive"))
    _flag(cmd, "--paginate", args.get("paginate"))
    _opt(cmd, "--body-file", args.get("body_file"))
    _opt(cmd, "--pagination-mode", args.get("pagination_mode"))
    _opt(cmd, "--max-pages", args.get("max_pages"))
    _flag(cmd, "--validate-schema", args.get("validate_schema"))
    _flag(cmd, "--refresh-discovery", args.get("refresh_discovery"))
    return _run_script("n8n_cloud/api.py", args, cmd)


def _cloud_discover(args: Json) -> str:
    cmd: list[str] = []
    _allow_cloud(cmd, args)
    _opt(cmd, "--profile", args.get("profile"))
    _flag(cmd, "--refresh", args.get("refresh"))
    _opt(cmd, "--cache-ttl", args.get("cache_ttl"))
    return _run_script("n8n_cloud/discover.py", args, cmd)


def _cloud_lifecycle(args: Json) -> str:
    from n8n_cloud.lifecycle import ACTIONS
    action = str(args.get("action") or "history")
    if action not in ACTIONS:
        raise RuntimeError("Ação de ciclo de vida inválida.")
    cmd = [action]
    for key, flag in (("profile", "--profile"), ("workflow_id", "--workflow-id"), ("execution_id", "--execution-id"), ("version_id", "--version-id"), ("expected_version_id", "--expected-version-id"), ("destination_node", "--destination-node"), ("mode", "--mode"), ("run_data_file", "--run-data-file"), ("run_data_env", "--run-data-env"), ("wait_timeout", "--wait-timeout"), ("poll_interval", "--poll-interval"), ("limit", "--limit"), ("cursor", "--cursor"), ("max_pages", "--max-pages")):
        if args.get(key) is not None:
            cmd.append(flag + "=" + str(args[key]))
    _repeat(cmd, "--dirty-node", args.get("dirty_node_names"))
    for key, flag in (("write", "--write"), ("dry_run", "--dry-run"), ("wait", "--wait"), ("include_data", "--include-data")):
        _flag(cmd, flag, args.get(key))
    _allow_cloud(cmd, args)
    # Give bounded observation time to the CLI, which returns the execution ID on local timeout.
    subprocess_args = dict(args)
    subprocess_args["timeout"] = max(180, float(args.get("wait_timeout") or 60) + 90)
    return _run_script("n8n_cloud/lifecycle.py", subprocess_args, cmd)


def _cloud_executions(args: Json) -> str:
    cmd: list[str] = []
    _allow_cloud(cmd, args)
    for key, flag in (("profile", "--profile"), ("workflow_id", "--workflow-id"), ("status", "--status"), ("limit", "--limit"), ("detail", "--detail"), ("cursor", "--cursor"), ("max_pages", "--max-pages")):
        _opt(cmd, flag, args.get(key))
    _flag(cmd, "--include-data", args.get("include_data"))
    return _run_script("n8n_cloud/executions.py", args, cmd)


def _results_read(args: Json) -> str:
    file_name = str(args.get("file") or "README.md")
    path = (TOOLS_ROOT / "results" / file_name).resolve()
    results_root = (TOOLS_ROOT / "results").resolve()
    if results_root not in path.parents and path != results_root:
        raise RuntimeError("Arquivo fora de tools/results não permitido.")
    if not path.exists():
        raise RuntimeError(f"Arquivo não encontrado: {display_path(path)}")
    return path.read_text(encoding="utf-8", errors="ignore")


def _mode_payload() -> Json:
    project_mode = read_mode(PROJECT_ROOT)
    env_local_only = str(os.environ.get(MODE_ENV) or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
        "local",
        "local-only",
    }
    return {
        "session_local_only": _SESSION_LOCAL_ONLY,
        "session_reason": _SESSION_LOCAL_ONLY_REASON or None,
        "project_local_only": bool(project_mode.get("localOnly")),
        "project_mode": project_mode,
        "env_local_only": env_local_only,
        "effective_local_only": bool(_SESSION_LOCAL_ONLY or is_local_only(PROJECT_ROOT)),
        "mode_file": mode_path(PROJECT_ROOT),
    }


def _project_mode_read(args: Json) -> str:
    return dump_toon({"root": PROJECT_ROOT, "mode": _mode_payload()})


def _project_mode_set(args: Json) -> str:
    global _SESSION_LOCAL_ONLY, _SESSION_LOCAL_ONLY_REASON
    mode = str(args.get("mode") or "local-only")
    scope = str(args.get("scope") or "session")
    reason = str(args.get("reason") or "").strip()
    if mode not in {"local-only", "cloud-ok"}:
        raise RuntimeError("mode deve ser local-only ou cloud-ok.")
    if scope not in {"session", "project"}:
        raise RuntimeError("scope deve ser session ou project.")
    local_only = mode == "local-only"
    if scope == "session":
        _SESSION_LOCAL_ONLY = local_only
        _SESSION_LOCAL_ONLY_REASON = reason if local_only else ""
    else:
        if local_only:
            write_mode(PROJECT_ROOT, local_only=True, reason=reason or None)
        else:
            clear_mode(PROJECT_ROOT)
    return dump_toon({"root": PROJECT_ROOT, "changed": {"scope": scope, "mode": mode}, "mode": _mode_payload()})


def _project_instructions_read(args: Json) -> str:
    mode = str(args.get("mode") or "summary")
    project_summary = _project_config_read({"with_credentials_status": True})
    if mode == "full":
        return f"{_read_initial_prompt()}\n\n<project_runtime>\n{project_summary}\n</project_runtime>"
    return f"{SERVER_INSTRUCTIONS}\n\nProjeto resolvido:\n{project_summary}"


def _project_config_read(args: Json) -> str:
    config = load_project_config(PROJECT_ROOT)
    profile = str(args.get("profile") or config.get("activeProfile") or "default")
    payload: Json = {
        "root": PROJECT_ROOT,
        "project_id": config.get("id"),
        "name": config.get("name"),
        "active_profile": profile,
        "mode": _mode_payload(),
        "config": redact({key: value for key, value in config.items() if not key.startswith("_")}),
    }
    if args.get("with_credentials_status"):
        # Presença, origem e bloqueio, sem valores e sem executar comandos de segredo.
        payload["credentials"] = credential_status(resolve_project_credentials(PROJECT_ROOT, profile=profile))
    return dump_toon(payload)


def _project_scope_read(args: Json) -> str:
    return _run_script("n8n_project/scope.py", args, ["show"])


def _examples_ingest(args: Json) -> str:
    cmd: list[str] = []
    for workflow in args.get("workflows") or []:
        cmd.append(_positional(workflow, "workflows"))
    _flag(cmd, "--all", args.get("all"))
    _opt(cmd, "--folder", args.get("folder"))
    _opt(cmd, "--out", args.get("out"))
    _opt(cmd, "--type", args.get("node_type"))
    _opt(cmd, "--name-regex", args.get("name_regex"))
    _flag(cmd, "--keep-credential-names", args.get("keep_credential_names"))
    return _run_script("n8n_examples/ingest.py", args, cmd)


def _examples_search(args: Json) -> str:
    cmd: list[str] = []
    _opt(cmd, "--out", args.get("out"))
    _opt(cmd, "--type", args.get("node_type"))
    _opt(cmd, "--full-type", args.get("full_type"))
    _opt(cmd, "--credential", args.get("credential"))
    _opt(cmd, "--query", args.get("query"))
    _flag(cmd, "--with-content", args.get("with_content"))
    return _run_script("n8n_examples/search.py", args, cmd)


def _examples_read(args: Json) -> str:
    cmd = [_positional(args["ref"], "ref")]
    _opt(cmd, "--out", args.get("out"))
    return _run_script("n8n_examples/read.py", args, cmd)


def _project_register(args: Json) -> str:
    from n8n_project.registration import register_client
    result = register_client(
        str(args["client"]), str(args.get("scope", "project")), PROJECT_ROOT,
        components=str(args.get("components", "both")), apply=bool(args.get("apply", False)),
        replace=bool(args.get("replace", False)),
    )
    return json.dumps(result, ensure_ascii=False)


def _project_setup(args: Json) -> str:
    from n8n_project.setup import require_saved_host, run_setup
    # The session guard in _invoke_tool propagates local-only to this direct handler.
    if any(key in args for key in ("api_key", "native_token")):
        raise ValueError("Setup MCP usa segredos do ambiente/store pessoal; não envie tokens em argumentos da ferramenta.")
    if any(args.get(key) for key in ("rotated_key", "discard_uncertain")):
        raise ValueError("Confirmar rotação de chave (--rotated-key) e descartar criação incerta (--discard-uncertain ETAPA) são decisões do usuário: "
                         "rode n8n-agent project setup no terminal. Nenhuma ação executada.")
    allowed = set(TOOLS["project_setup"].input_schema.get("properties", {}))
    options = {**{key: value for key, value in args.items() if key in allowed}, "root": str(PROJECT_ROOT)}  # só o schema chega ao motor
    options["_via_mcp"] = True  # host e native_url vêm do agente: nunca contam como escolha do usuário
    with _env_flag(VIA_MCP_ENV):
        require_saved_host(options)  # o agente não escolhe o host (REST ou MCP nativo) para onde vai a chave: só confirma o já salvo
        result = run_setup(options, interactive=False, display=lambda _: None)
    return json.dumps(result, ensure_ascii=False, default=str)


def _project_doctor(args: Json) -> str:
    from n8n_project.doctor import diagnose
    result = diagnose(PROJECT_ROOT, profile=args.get("profile"), online=bool(args.get("online", False)),
                      native=bool(args.get("native", False)), allow_cloud=bool(args.get("allow_cloud", False)),
                      timeout=float(args.get("timeout", 10)), expected_project_id=args.get("project_id"))
    return json.dumps(result, ensure_ascii=False)


def _project_migrate_check(args: Json) -> str:
    from common.cli import json_ready
    from n8n_project.migrate import check_project
    # Somente leitura: aplicar exige o usuário rodar n8n-agent project migrate --apply; argumentos extras são ignorados.
    payload = check_project(PROJECT_ROOT, include_personal_store=bool(args.get("include_personal_store", False)))
    return json.dumps(payload, ensure_ascii=False) if args.get("format") == "json" else dump_toon(json_ready(payload))


def _nodes_command(operation: str, args: Json) -> str:
    from n8n_nodes.cli import build_parser, collect_payload
    command=[operation]
    if args.get("target"): command.append(_positional(args["target"], "target"))
    command.extend(["--root", str(PROJECT_ROOT)])
    for key in ("query", "workflow", "catalog_file", "profile", "timeout", "ttl", "version", "resource", "mode", "name", "position", "property", "credential_type", "credential_id", "filter", "pagination_token", "max_results"):
        if args.get(key) is not None: command.extend(["--"+key.replace("_","-"),str(args[key])])
    if args.get("operation"): command.extend(["--operation",str(args["operation"])])
    for key in ("native", "allow_cloud", "refresh", "apply", "dry_run", "validate_native", "cross_connection_ids"):
        if args.get(key): command.append("--"+key.replace("_","-"))
    for key,value in (args.get("parameters") or {}).items(): command.extend(["--param",str(key)+"="+json.dumps(value)])
    for kind,ref in (args.get("credentials") or {}).items():
        if not isinstance(ref,dict) or set(ref)-{"id","name"}: raise ValueError("Somente referências de credenciais {id,name} são aceitas.")
        command.extend(["--credential-ref",str(kind)+"="+str(ref["id"])+":"+str(ref["name"])])
    try:
        payload=collect_payload(build_parser().parse_args(command))
    except SystemExit:
        raise ValueError("Operação nodes recusada; confira argumentos, root e bloqueio local-only.") from None
    return json.dumps(payload,ensure_ascii=False,default=str)


def _local_add_node(args: Json) -> str:
    cmd=[_positional(args["workflow"], "workflow"),"--name",str(args["name"]),"--type",str(args["type"]),"--typeVersion",str(args["typeVersion"])]
    _opt(cmd,"--position",args.get("position"));_opt(cmd,"--params-file",args.get("params_file"))
    _flag(cmd,"--apply",args.get("apply"))
    return _run_script("n8n_local/add_node.py",args,cmd)


def _local_remove_node(args: Json) -> str:
    cmd=[_positional(args["workflow"], "workflow")]
    _opt(cmd,"--name",args.get("name"));_opt(cmd,"--id",args.get("id"))
    _flag(cmd,"--force",args.get("force"));_flag(cmd,"--apply",args.get("apply"))
    return _run_script("n8n_local/remove_node.py",args,cmd)


def _local_connect(args: Json) -> str:
    cmd=[_positional(args["workflow"], "workflow")]
    for key in ("from","to","from_index","to_index","kind"):_opt(cmd,"--"+key.replace("_","-"),args.get(key))
    _flag(cmd,"--remove",args.get("remove"));_flag(cmd,"--apply",args.get("apply"))
    return _run_script("n8n_local/connect.py",args,cmd)


def _local_format(args: Json) -> str:
    cmd=[_positional(args["workflow"], "workflow")]
    _flag(cmd,"--apply",args.get("apply"))
    return _run_script("n8n_local/format.py",args,cmd)


_NODE_PROPERTIES = {
    "target": _str("Tipo de node para describe/scaffold/options ou termo de search."),
    "query": _str("Termo da busca; resultados nativos são parciais."),
    "workflow": _str("Workflow local para scaffold."),
    "catalog_file": _str("Snapshot de catálogo autorizado com proveniência."),
    "native": _bool("Consulta MCP nativo explicitamente; token separado."),
    "profile": _str("Profile isolado da conexão."),
    "allow_cloud": _bool("Exceção local-only somente com autorização explícita."),
    "refresh": _bool("Atualiza cache; use após mudança de pacote."),
    "ttl": _int("TTL de observações/snapshot.",default=300),
    "timeout": _int("Prazo por chamada nativa.",default=15),
    "version": {"type":"number","description":"Versão numérica do node, não do servidor."},
    "resource": _str("Discriminator resource."), "operation": _str("Discriminator operation."), "mode": _str("Discriminator mode."),
    "parameters": {"type":"object","description":"Parâmetros explícitos; campos obrigatórios ausentes permanecem pendentes."},
    "credentials": {"type":"object","description":"Somente referências por tipo: {id,name}; sem data/segredos."},
    "name": _str("Nome base; colisões recebem sufixo."), "position": _str("Posição x,y."),
    "apply": _bool("Grava alteração somente local."), "dry_run": _bool("Não grava, mesmo se apply=true."),
    "validate_native": _bool("Valida parâmetros nativamente após confirmar existência/carregamento."),
    "property": _str("Propriedade com annotation de método dinâmico."), "credential_type": _str("Tipo da credencial nativa."),
    "credential_id": _str("Referência obtida por list_credentials na conexão nativa."),
    "filter": _str("Filtro de opções dinâmicas."), "pagination_token": _str("Próxima página de opções."),
    "cross_connection_ids": _bool("Exige identidade verificada ao reutilizar referência de outra conexão."),
    "max_results": _int("Limite de apresentação, sem afirmar completude.",default=10),
}


TOOLS: dict[str, ToolDef] = {
    **{f"n8n_nodes_{operation}": ToolDef(f"n8n_nodes_{operation}","Catálogo por instância e edição local via scaffold; origem/completude e pendências explícitas.",_schema(_NODE_PROPERTIES),lambda args, operation=operation: _nodes_command(operation,args)) for operation in ("list","search","describe","scaffold","options")},
    "n8n_local_add_node": ToolDef("n8n_local_add_node","Adiciona node explícito local com UUID; dry-run/diff por padrão.",_schema({"workflow":_str("Workflow local."),"name":_str("Nome único."),"type":_str("Tipo completo."),"typeVersion":{"type":"number"},"position":_str("x,y."),"params_file":_str("Parâmetros locais."),"apply":_bool("Aplica localmente."),"format":_common_format()},required=["workflow","name","type","typeVersion"]),_local_add_node),
    "n8n_local_remove_node": ToolDef("n8n_local_remove_node","Remove node/conexões locais; protege único trigger.",_schema({"workflow":_str("Workflow local."),"name":_str("Nome."),"id":_str("ID."),"force":_bool("Permite remover único trigger."),"apply":_bool("Aplica localmente."),"format":_common_format()},required=["workflow"]),_local_remove_node),
    "n8n_local_connect": ToolDef("n8n_local_connect","Conecta/remove conexão local, incluindo kind AI; dry-run/diff.",_schema({"workflow":_str("Workflow local."),"from":_str("Origem."),"to":_str("Destino."),"from_index":_int("Índice de saída."),"to_index":_int("Índice de entrada."),"kind":_str("Tipo, default main."),"remove":_bool("Remove conexão."),"apply":_bool("Aplica localmente."),"format":_common_format()},required=["workflow","from","to"]),_local_connect),
    "n8n_local_format": ToolDef("n8n_local_format","Formata um workflow local com diff; apply explícito.",_schema({"workflow":_str("Workflow local."),"apply":_bool("Aplica localmente."),"format":_common_format()},required=["workflow"]),_local_format),
    "project_setup": ToolDef(
        "project_setup", "Prepara projeto com journal e merge seguro; escolha local_only explicitamente. Segredos somente env/store; host só confirma o já salvo; dry_run não escreve nem acessa rede. Rotação de chave e descarte de criação incerta só pela CLI.",
        _schema({
            "profile": _str("Profile isolado."), "name": _str("Nome local."), "workflows_dir": _str("Diretório relativo."),
            "local_only": _bool("Bloqueia rede; false não remove bloqueio imposto por ambiente/sessão/projeto."),
            "host": _str("Só confirma o host já salvo do profile (config, store pessoal, instância ou N8N_HOST do servidor); host novo só pela CLI do usuário, que pede a chave oculta."),
            "instance": _str("Instância global do store pessoal (nome): existente é só vinculada, nunca alterada; criar pelo MCP exige N8N_HOST e N8N_API_KEY no ambiente do servidor (ou a CLI)."),
            "bootstrap": _str("Conteúdo inicial.", enum=["empty", "pull"]),
            "remote_project_id": _str("ID real remoto; personal é alias somente de pastas."),
            "remote_folder_id": _str("ID de pasta ou 0 para raiz."),
            "new_project": _str("Criação explícita de projeto por capacidade."), "new_folder": _str("Criação explícita de pasta."),
            "parent_folder_id": _str("Pai da pasta nova."),
            "tags": {"type": "array", "items": {"type": "string"}}, "workflow_ids": {"type": "array", "items": {"type": "string"}},
            "name_regex": _str("Filtro explícito."), "allow_all_scope": _bool("Autoriza escopo total explicitamente."),
            "apply_remote": _bool("Autoriza somente as ações remotas escolhidas; sem isso retorna plano."),
            "clients": {"type": "array", "items": {"type": "string", "enum": ["codex", "claude", "gemini", "copilot"]}},
            "indices": _bool("Gera índices de metadados selecionados."), "examples": _bool("Referências de tipos sem valores de parâmetros."),
            "native": _bool("Doctor do MCP nativo opcional com URL/token próprios no store/env."),
            "native_url": _str("Server URL nativo do Connect; sem token inline."),
            "dry_run": _bool("Plano local sem escrita/cache/rede."), "timeout": _int("Prazo por probe.", default=15),
        }), _project_setup,
    ),
    "project_doctor": ToolDef(
        "project_doctor", "Diagnóstico offline read-only de instalação/root/skill/MCP; online/native exigem flags explícitas.",
        _schema({
            "profile": _str("Profile da conexão."),
            "online": _bool("Consulta REST explicitamente."),
            "native": _bool("Consulta MCP nativo com autenticação própria."),
            "allow_cloud": _bool("Exceção local-only somente com autorização explícita."),
            "timeout": _int("Prazo por handshake/chamada.", default=10),
            "project_id": _str("ID esperado do projeto."),
        }), _project_doctor,
    ),
    "project_migrate_check": ToolDef(
        "project_migrate_check",
        "Verificação somente leitura de migração deste projeto (formato de versões anteriores, segredos no config versionado, .gitignore, estado de sync, registros de clientes, store pessoal e caches), sem rede e sem valores de segredos. Nunca grava: aplicar exige o usuário rodar n8n-agent project migrate --apply no terminal.",
        _schema({
            "include_personal_store": _bool("Mostra como migrate os itens do store pessoal que --apply --include-personal-store corrigiria; continua somente leitura."),
            "format": _str("Formato de saída.", default="toon", enum=["toon", "json"]),
        }), _project_migrate_check,
    ),
    "project_register": ToolDef(
        "project_register",
        "Planeja registro de skill/MCP no cliente. apply=true grava; padrão somente plano.",
        _schema({
            "client": _str("Cliente CLI.", enum=["codex", "claude", "gemini", "copilot"]),
            "scope": _str("Escopo.", default="project", enum=["project", "user"]),
            "components": _str("Componentes.", default="both", enum=["both", "skill", "mcp"]),
            "apply": _bool("Aplica o registro explicitamente."),
            "replace": _bool("Substitui somente entradas conflitantes n8n-agent."),
        }, required=["client"]),
        _project_register,
    ),
    "n8n_local_list": ToolDef(
        "n8n_local_list",
        "Lista workflows JSON locais com metadata leve. Use antes de escolher arquivos.",
        _schema(
            {
                "name": _str("Regex opcional no nome do workflow."),
                "folder": _str("Subpasta opcional dentro de n8n-workflows."),
                "with_credentials": _bool("Filtra workflows com credenciais."),
                "sort_by": _str("Ordenação.", default="name", enum=["lines", "nodes", "name"]),
                "max_results": _int("Máximo de resultados.", default=10),
                "summary_only": _bool("Mostra só resumo."),
                "format": _common_format(),
            }
        ),
        _local_list,
    ),
    "n8n_local_index": ToolDef(
        "n8n_local_index",
        "Gera workflow-map compacto com nodes, tipos, linhas e roteamento.",
        _schema(
            {
                "workflow": _str("Arquivo, ID, nome ou trecho do workflow."),
                "no_routing": _bool("Oculta roteamento."),
                "no_sticky": _bool("Oculta sticky notes."),
                "only_ai": _bool("Mostra só nodes AI."),
                "by": _str("Ordenação dos nodes.", default="order", enum=["order", "name", "id"]),
                "format": _common_format(),
            },
            required=["workflow"],
        ),
        _local_index,
    ),
    "n8n_local_get_node": ToolDef(
        "n8n_local_get_node",
        "Extrai um node por nome ou ID, com parâmetros, conexões e linhas.",
        _schema(
            {
                "workflow": _str("Workflow alvo."),
                "name": _str("Nome ou trecho do node."),
                "id": _str("ID do node."),
                "params_only": _bool("Retorna só parâmetros."),
                "connections_only": _bool("Retorna só conexões."),
                "raw_json": _bool("Retorna trecho cru do JSON do node."),
                "format": _common_format(),
            },
            required=["workflow"],
        ),
        _local_get_node,
    ),
    "n8n_local_get_connections": ToolDef(
        "n8n_local_get_connections",
        "Lista conexões do workflow, com filtros por origem, destino e kind.",
        _schema(
            {
                "workflow": _str("Workflow alvo."),
                "from_node": _str("Filtra origem."),
                "to_node": _str("Filtra destino."),
                "kind": _str("Tipo de conexão, ex: main, ai_tool."),
                "as_tree": _bool("Mostra árvore de roteamento."),
                "format": _common_format(),
            },
            required=["workflow"],
        ),
        _local_get_connections,
    ),
    "n8n_local_search": ToolDef(
        "n8n_local_search",
        "Busca em massa por tipo, nome, regex em parâmetros, credencial ou expressão.",
        _schema(
            {
                "node_type": _str("Tipo curto ou completo do node, ex: httpRequest."),
                "name_regex": _str("Regex no nome do node. Se inválida, vira busca literal automaticamente."),
                "param_regex": _str("Regex em strings de parameters. Se inválida, vira busca literal automaticamente."),
                "credential": _str("Tipo de credencial usada."),
                "has_expression": _bool("Filtra nodes com expressões."),
                "folder": _str("Subpasta dentro de n8n-workflows."),
                "include_all": _bool("Inclui pastas normalmente excluídas."),
                "max_results": _int("Máximo de hits.", default=10),
                "format": _common_format(),
            }
        ),
        _local_search,
    ),
    "n8n_local_diff": ToolDef(
        "n8n_local_diff",
        "Diff estrutural local contra git ou outro JSON, com lados explícitos e linhas.",
        _schema(
            {
                "workflow": _str("Workflow local."),
                "against": _str("git ou caminho de outro JSON.", default="git"),
                "node": _str("Foca em node específico."),
                "format": _common_format(),
            },
            required=["workflow"],
        ),
        _local_diff,
    ),
    "n8n_local_edit_node": ToolDef(
        "n8n_local_edit_node",
        "Edita node local. Dry-run por padrão; use apply=true para gravar.",
        _schema(
            {
                "workflow": _str("Workflow local."),
                "name": _str("Nome ou trecho do node."),
                "id": _str("ID do node."),
                "set_values": _array("Lista de dotted-path=value como strings."),
                "set_json_values": _array("Lista de dotted-path=<json> como strings."),
                "rename_node": _array("Lista Old=New."),
                "set_credential": _array("Lista credType=id:name."),
                "patch_file": _str("Arquivo JSON merge patch para parameters."),
                "enable": _bool("Remove disabled."),
                "disable": _bool("Marca disabled."),
                "apply": _bool("Grava no arquivo. Default false."),
                "format": _common_format(),
            },
            required=["workflow"],
        ),
        _local_edit_node,
    ),
    "n8n_local_validate": ToolDef(
        "n8n_local_validate",
        "Valida um workflow local ou todos com all=true.",
        _schema(
            {
                "workflow": _str("Workflow local. Opcional quando all=true."),
                "all": _bool("Valida todos."),
                "folder": _str("Subpasta dentro de n8n-workflows."),
                "format": _common_format(),
            }
        ),
        _local_validate,
    ),
    "n8n_cloud_list": ToolDef(
        "n8n_cloud_list",
        "Lista workflows remotos da API pública n8n.",
        _schema(
            {
                "remote_project_id": _str("ID do projeto remoto, separado do projeto local."),
                "remote_folder_id": _str("ID remoto da pasta ou 0 para raiz."),
                "recursive": {"type": "boolean", "description": "Inclui subpastas; omissão preserva profile."},
                "archived": _str("Política de arquivados.", enum=["exclude", "include", "only"]),
                "profile": _str("Perfil do n8n-agent.json / credentials store."),
                "name_regex": _str("Regex no nome remoto. Se inválida, vira busca literal automaticamente."),
                "active": _bool("Filtra ativos."),
                "tag": _str("Filtra por tag."),
                "scope": _bool("Limita ao cloudScope do projeto."),
                "allow_cloud": _bool("Override local-only para esta chamada. Use só com pedido explícito do usuário."),
                "max_results": _int("Máximo de resultados.", default=10),
                "summary_only": _bool("Mostra só resumo."),
                "format": _common_format(),
            }
        ),
        _cloud_list,
    ),
    "n8n_cloud_data_tables": ToolDef(
        "n8n_cloud_data_tables",
        "CRUD público de Data Tables/colunas/linhas; update/upsert/delete-rows usam preview remoto por padrão; dry_run é local sem rede.",
        _schema(
            {
                "action": _str("Operação explícita.", default="list", enum=["list", "get", "create", "rename", "delete", "columns", "column-create", "column-update", "column-delete", "rows", "rows-insert", "rows-update", "rows-upsert", "rows-delete", "rows-clear", "dependencies", "schema-export"]),
                "table_id": _str("ID da tabela; necessário exceto list/create."),
                "column_id": _str("ID para column-update/column-delete."),
                "name": _str("Nome de tabela/coluna."),
                "column_type": _str("Somente criação de coluna.", enum=["string", "number", "boolean", "date"]),
                "index": _int("Posição da coluna, não negativa."),
                "columns": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "type": {"type": "string", "enum": ["string", "number", "boolean", "date"]}}, "required": ["name", "type"], "additionalProperties": False}, "description": "Schema de colunas para create."},
                "project_id": _str("Projeto de destino em create."),
                "schema_file": _str("Schema name/columns dentro do projeto, sem dados operacionais."),
                "data_file": _str("JSON explícito de seed/dados dentro do projeto."),
                "data_env": _str("Nome de variável contendo JSON de dados, nunca o valor inline."),
                "filter": {"type": "object", "description": "Filtro público estruturado; obrigatório e não vazio em mutações de linhas."},
                "search": _str("Busca textual de rows."),
                "sort_by": _str("columnName:asc/desc; list aceita name/createdAt/updatedAt/size."),
                "limit": _int("Itens por página, 1 a 250.", default=100),
                "cursor": _str("Inicia coleta nesse cursor."),
                "max_pages": _int("Limite de páginas; incompletude é explícita.", default=1000),
                "return_type": _str("Insert count/id/all.", default="count", enum=["count", "id", "all"]),
                "include_data": _bool("Permite mostrar valores operacionais solicitados explicitamente."),
                "write": _bool("Persiste a mutação selecionada."),
                "confirm_destructive": _bool("Confirma remoção persistente de tabela/coluna/linhas."),
                "dry_run": _bool("Valida localmente, sem rede e sem escrita."),
                "preview": _bool("Consulta preview remoto em update/upsert/delete-rows; sem persistência."),
                "profile": _str("Profile REST selecionado."),
                "allow_cloud": _bool("Override local-only somente a pedido explícito."),
                "max_results": _int("Limite de apresentação, separado da coleta.", default=10),
                "format": _common_format(),
            },
        ),
        _cloud_data_tables,
    ),
    "n8n_cloud_credentials": ToolDef(
        "n8n_cloud_credentials",
        "Schema e mutações de credenciais remotas de nodes. Nunca recebe valores secretos inline; use referências env ou arquivo protegido externo ao projeto.",
        _schema(
            {
                "action": _str("Operação explícita.", default="schema", enum=["schema", "create", "rename", "update", "delete"]),
                "credential_type": _str("Tipo disponível na instância; necessário em schema/create/update."),
                "credential_id": _str("ID remoto para rename/update/delete."),
                "name": _str("Nome público para create/rename."),
                "project_id": _str("Projeto de destino para create."),
                "community_package": _str("Pacote community cuja disponibilidade precisa ser confirmada."),
                "data_env": _str("Nome da variável de ambiente contendo JSON; nunca o conteúdo."),
                "data_file": _str("Arquivo JSON protegido do usuário, fora do projeto."),
                "secret_refs": _array("Referências FIELD=ENV_NAME; nunca valores inline."),
                "change_type": _bool("Troca explícita de tipo em update, com dados completos."),
                "write": _bool("Autoriza create/rename/update/delete."),
                "allow_sensitive": _bool("Autoriza acesso explícito a credenciais remotas."),
                "profile": _str("Profile REST, separado do token MCP nativo."),
                "allow_cloud": _bool("Override local-only apenas a pedido explícito."),
                "format": _common_format(),
            },
        ),
        _cloud_credentials,
    ),
    "n8n_cloud_tags": ToolDef(
        "n8n_cloud_tags",
        "Lista/cria tags; apply substitui todas as associações e clear remove as associações do workflow.",
        _schema(
            {
                "action": _str("Operação explícita.", default="list", enum=["list", "create", "apply", "clear"]),
                "name": _str("Nome para criação, até 24 caracteres no contrato conservador."),
                "names": _array("Nomes para associação; substitui todas as tags do workflow."),
                "workflow_id": _str("ID remoto para apply/clear."),
                "remote_project_id": _str("ID remoto do projeto de origem para apply/clear."),
                "remote_folder_id": _str("ID da pasta de origem; 0 raiz."),
                "recursive": {"type": "boolean", "description": "Inclui subpastas; omissão preserva profile."},
                "archived": _str("Política de arquivados de origem.", enum=["exclude", "include", "only"]),
                "profile": _str("Perfil do projeto."),
                "allow_cloud": _bool("Override local-only somente a pedido explícito."),
                "max_results": _int("Máximo exibido; coleta percorre todas as páginas.", default=10),
                "summary_only": _bool("Mostra só resumo."),
                "format": _common_format(),
            },
        ),
        _cloud_tags,
    ),
    "n8n_cloud_status": ToolDef(
        "n8n_cloud_status",
        "Classifica local vs remoto em massa; detecta id_mismatch.",
        _schema(
            {
                "remote_project_id": _str("ID do projeto remoto, separado do projeto local."),
                "remote_folder_id": _str("ID remoto da pasta ou 0 para raiz."),
                "recursive": {"type": "boolean", "description": "Inclui subpastas; omissão preserva profile."},
                "archived": _str("Política de arquivados.", enum=["exclude", "include", "only"]),
                "profile": _str("Perfil do n8n-agent.json / credentials store."),
                "scope": _bool("Limita ao cloudScope do projeto."),
                "filter": _str("Filtra status.", enum=["in-sync", "local-newer", "remote-newer", "local-only", "remote-only"]),
                "allow_cloud": _bool("Override local-only para esta chamada. Use só com pedido explícito do usuário."),
                "max_results": _int("Máximo de resultados.", default=10),
                "summary_only": _bool("Mostra só resumo."),
                "format": _common_format(),
            }
        ),
        _cloud_status,
    ),
    "n8n_cloud_diff": ToolDef(
        "n8n_cloud_diff",
        "Compara workflow remoto vs arquivo local sem tocar no disco.",
        _schema(
            {
                "remote_project_id": _str("ID do projeto remoto, separado do projeto local."),
                "remote_folder_id": _str("ID remoto da pasta ou 0 para raiz."),
                "recursive": {"type": "boolean", "description": "Inclui subpastas; omissão preserva profile."},
                "archived": _str("Política de arquivados.", enum=["exclude", "include", "only"]),
                "profile": _str("Perfil do n8n-agent.json / credentials store."),
                "workflow_id": _str("ID remoto do workflow."),
                "scope": _bool("Compara todos os workflows do cloudScope do projeto."),
                "against": _str("Arquivo local para comparar."),
                "node": _str("Foca em node específico."),
                "allow_cloud": _bool("Override local-only para esta chamada. Use só com pedido explícito do usuário."),
                "format": _common_format(),
            },
        ),
        _cloud_diff,
    ),
    "n8n_cloud_pull": ToolDef(
        "n8n_cloud_pull",
        "Baixa remoto. Dry-run por padrão; use write=true para escrever.",
        _schema(
            {
                "remote_project_id": _str("ID do projeto remoto, separado do projeto local."),
                "remote_folder_id": _str("ID remoto da pasta ou 0 para raiz."),
                "recursive": {"type": "boolean", "description": "Inclui subpastas; omissão preserva profile."},
                "archived": _str("Política de arquivados.", enum=["exclude", "include", "only"]),
                "profile": _str("Perfil do n8n-agent.json / credentials store."),
                "workflow_id": _str("ID remoto do workflow."),
                "scope": _bool("Baixa todos os workflows do cloudScope do projeto."),
                "path": _str("Arquivo local destino."),
                "write": _bool("Escreve no disco. Default false."),
                "keep_meta": _bool("Mantém campos read-only."),
                "include_operational_data": _bool("Inclui pinData/staticData explicitamente; revise antes de versionar."),
                "allow_all_scope": _bool("Permite scope mode=all para pull em massa."),
                "allow_cloud": _bool("Override local-only para esta chamada. Use só com pedido explícito do usuário."),
                "format": _common_format(),
            },
        ),
        _cloud_pull,
    ),
    "n8n_cloud_push": ToolDef(
        "n8n_cloud_push", "Salva rascunho remoto explicitamente, com comparação da base e reconciliação; não publica por padrão.",
        _schema({"workflow": _str("Arquivo local."), "workflow_id": _str("Override do ID remoto."),
                 "profile": _str("Perfil da conexão."), "force": _bool("Sobrescreve divergência após decisão explícita."),
                 "no_validate": _bool("Pula validação local explicitamente."), "activate_after": _bool("Depreciado: publicação explícita após save."),
                 "allow_cloud": _bool("Override local-only somente por pedido explícito."), "format": _common_format()}, required=["workflow"]),
        lambda args: _cloud_write(args, "push"),
    ),
    "n8n_cloud_create": ToolDef(
        "n8n_cloud_create", "Cria workflow remoto explicitamente como rascunho; falha ambígua nunca é repetida automaticamente.",
        _schema({"project_id": _str("ID remoto do projeto de destino."), "parent_folder_id": _str("ID da pasta remota de destino."),
                 "workflow": _str("Arquivo local sem ID."), "profile": _str("Perfil da conexão."),
                 "no_validate": _bool("Pula validação local explicitamente."), "activate_after": _bool("Depreciado: publicação explícita após save."),
                 "allow_cloud": _bool("Override local-only somente por pedido explícito."), "format": _common_format()}, required=["workflow"]),
        lambda args: _cloud_write(args, "create"),
    ),
    "n8n_cloud_publish": ToolDef(
        "n8n_cloud_publish", "Publica versão deliberadamente ou despublica com unpublish=true; não executa webhook para testar prontidão.",
        _schema({"workflow_id": _str("ID remoto."), "profile": _str("Perfil da conexão."), "version_id": _str("Versão selecionada quando suportada."),
                 "remote_project_id": _str("ID remoto do projeto de origem."), "remote_folder_id": _str("ID da pasta de origem; 0 raiz."),
                 "recursive": {"type": "boolean", "description": "Inclui subpastas; omissão preserva profile."},
                 "archived": _str("Política de arquivados de origem.", enum=["exclude", "include", "only"]),
                 "unpublish": _bool("Despublica explicitamente."), "allow_cloud": _bool("Override local-only somente por pedido explícito."),
                 "format": _common_format()}, required=["workflow_id"]),
        lambda args: _cloud_write(args, "publish"),
    ),
    "n8n_cloud_projects": ToolDef(
        "n8n_cloud_projects", "Lista/capacidades/criação/rename de projetos públicos; 403 oferece alias pessoal sem inferir licença.",
        _schema({"action": _str("Operação.", enum=["list", "capabilities", "create", "rename"]),
                 "resource_id": _str("ID explícito para rename."), "name": _str("Nome novo."),
                 "profile": _str("Perfil."), "write": _bool("Aplica mutação; padrão só plano remoto."),
                 "refresh_discovery": _bool("Atualiza capacidades."), "max_pages": _int("Limite de páginas.", default=1000),
                 "max_results": _int("Limite de apresentação.", default=10),
                 "allow_cloud": _bool("Override local-only explícito."), "format": _common_format()}, required=["action"]),
        lambda args: _cloud_organization(args, "projects"),
    ),
    "n8n_cloud_folders": ToolDef(
        "n8n_cloud_folders", "Lista/árvore/criação/rename/move/delete de pastas por IDs; delete exige política explícita.",
        _schema({"action": _str("Operação.", enum=["list", "tree", "create", "rename", "move", "delete"]),
                 "resource_id": _str("ID explícito da pasta."), "project_id": _str("Projeto remoto; personal aceito.", default="personal"),
                 "name": _str("Nome novo."), "parent_folder_id": _str("Pai; 0 para raiz."),
                 "delete_policy": _str("Efeito destrutivo deliberado.", enum=["transfer", "archive"]), "transfer_to": _str("Pasta destino para transfer."),
                 "profile": _str("Perfil."), "write": _bool("Aplica mutação; padrão só plano remoto."),
                 "refresh_discovery": _bool("Atualiza capacidades."), "max_pages": _int("Limite de páginas.", default=1000),
                 "max_results": _int("Limite de apresentação.", default=10),
                 "allow_cloud": _bool("Override local-only explícito."), "format": _common_format()}, required=["action"]),
        lambda args: _cloud_organization(args, "folders"),
    ),
    "n8n_cloud_workflow": ToolDef(
        "n8n_cloud_workflow", "Organiza workflow por ID sem republicação implícita; cópia cria rascunho sem dados operacionais.",
        _schema({"action": _str("Operação.", enum=["rename", "move", "archive", "unarchive", "duplicate", "transfer"]),
                 "resource_id": _str("ID explícito do workflow."), "name": _str("Novo nome (rename/duplicate)."),
                 "remote_project_id": _str("Projeto remoto de origem; omissão preserva profile."),
                 "remote_folder_id": _str("Pasta remota de origem; 0 para raiz."),
                 "recursive": {"type": "boolean", "description": "Origem inclui subpastas; omissão preserva profile."},
                 "archived": _str("Política da origem.", enum=["exclude", "include", "only"]),
                 "project_id": _str("Projeto de destino (duplicate/transfer)."), "folder_id": _str("Pasta destino."), "to_root": _bool("Mover à raiz com null."),
                 "profile": _str("Perfil."), "write": _bool("Aplica mutação; padrão só plano remoto."),
                 "refresh_discovery": _bool("Atualiza capacidades."),
                 "allow_cloud": _bool("Override local-only explícito."), "format": _common_format()}, required=["action", "resource_id"]),
        lambda args: _cloud_organization(args, "workflow"),
    ),
    "n8n_cloud_sync": ToolDef(
        "n8n_cloud_sync", "Planeja/aplica árvore remota ao disco por IDs; preserva saída de escopo sem excluir e não altera o remoto. rebind reassocia o namespace após troca de chave/pasta do repo; rebaseline registra bases de projetos antigos; com write=true também remove dos arquivos os pinData/staticData vazios que a versão anterior gravava (listados em strip_operational no plano), sem tocar edições locais. Snapshots operacionais não vazios só saem pela CLI (--strip-operational).",
        _schema({"action": _str("Operação.", default="plan", enum=["plan", "pull", "rebind", "rebaseline"]),
                 "remote_project_id": _str("ID remoto do projeto."), "remote_folder_id": _str("ID da pasta; 0 raiz."),
                 "recursive": {"type": "boolean", "description": "Inclui subpastas; omissão preserva profile."},
                 "archived": _str("Arquivados.", enum=["exclude", "include", "only"]),
                 "max_results": _int("Limite de ações apresentadas; coleta e aplicação continuam completas.", default=10),
                 "profile": _str("Perfil."), "write": _bool("pull: aplica arquivos ao disco."),
                 "force": _bool("Sobrescreve alterações locais gerenciadas explicitamente."), "allow_all_scope": _bool("Autoriza scope mode=all."),
                 "from_namespace": _str("rebind: chave do namespace de origem (exigida sem host salvo ou com vários candidatos)."),
                 "workflow_ids": _array("rebaseline: só estes workflows rastreados."),
                 "adopt_other_identity": _bool("rebaseline: inclui registros legados de outra identidade (chave girada ou pasta movida)."),
                 "allow_cloud": _bool("Override local-only explícito."), "format": _common_format()}),
        _cloud_sync,
    ),
    "n8n_cloud_discover": ToolDef(
        "n8n_cloud_discover",
        "Descobre capacidades públicas por conexão; scopes não comprovam licença ou acesso ao projeto.",
        _schema({
            "profile": _str("Perfil da conexão."),
            "refresh": _bool("Força atualização do cache isolado por conexão."),
            "cache_ttl": _int("Validade em segundos; 0 desabilita cache.", default=300),
            "allow_cloud": _bool("Override local-only somente com pedido explícito."),
            "format": _common_format(),
        }),
        _cloud_discover,
    ),
    "n8n_cloud_api": ToolDef(
        "n8n_cloud_api",
        "Chamada controlada à API pública n8n usando credenciais do projeto, sem expor API key.",
        _schema(
            {
                "profile": _str("Perfil do n8n-agent.json / credentials store."),
                "method": _str("Método HTTP.", default="GET", enum=["GET", "POST", "PUT", "PATCH", "DELETE"]),
                "endpoint": _str("Endpoint relativo, ex: /workflows/<id>."),
                "params": _array("Query params no formato key=value."),
                "body_json": _str("JSON do corpo para POST/PUT/PATCH."),
                "write": _bool("Confirma métodos mutáveis POST/PUT/PATCH/DELETE."),
                "allow_sensitive": _bool("Permite endpoints sensíveis como /credentials. Use só com pedido explícito."),
                "paginate": _bool("Coleta páginas de listas GET, com completude explícita."),
                "body_file": _str("Arquivo JSON dentro da raiz do projeto."),
                "pagination_mode": _str("auto usa offset em pastas e cursor nas demais listas.", enum=["auto", "cursor", "offset"]),
                "max_pages": _int("Limite de páginas coletadas.", default=1000),
                "validate_schema": _bool("Exige validação do corpo pelo requestSchema do discovery."),
                "refresh_discovery": _bool("Atualiza o cache de schema antes de validar."),
                "allow_cloud": _bool("Override local-only para esta chamada. Use só com pedido explícito do usuário."),
                "max_results": _int("Máximo de itens retornados em listas.", default=10),
                "summary_only": _bool("Mostra só resumo."),
                "format": _common_format(),
            },
            required=["endpoint"],
        ),
        _cloud_api,
    ),
    "n8n_cloud_lifecycle": ToolDef(
        "n8n_cloud_lifecycle",
        "Execução manual explícita por capacidade, acompanhamento local, histórico, versões, dependências e rollback para rascunho. run/rollback exigem write=true; nunca publica. Executar pode produzir efeitos em serviços conectados.",
        _schema({
            "action": _str("Operação.", enum=["run", "watch", "history", "version", "dependencies", "rollback"]),
            "profile": _str("Perfil da conexão REST."),
            "workflow_id": _str("Workflow remoto; obrigatório exceto watch."),
            "execution_id": _str("Execução para watch."),
            "version_id": _str("Versão histórica selecionada."),
            "expected_version_id": _str("Versão editada atual observada; obrigatória para rollback."),
            "destination_node": _str("Nome do node até onde executar."),
            "mode": _str("Destino inclusive/exclusive.", default="inclusive", enum=["inclusive", "exclusive"]),
            "run_data_file": _str("Arquivo JSON explícito com runData operacional; valores não entram na chamada MCP."),
            "run_data_env": _str("Nome de variável com runData JSON, sem valores inline."),
            "dirty_node_names": _array("Nodes alterados cujos resultados não devem ser reutilizados."),
            "wait": _bool("Aguardar após run; cancelar/timeout interrompe somente observação local."),
            "wait_timeout": {"type": "number", "exclusiveMinimum": 0, "default": 60},
            "poll_interval": {"type": "number", "minimum": 0, "default": 1},
            "limit": _int("Itens por página (1..250).", default=100),
            "cursor": _str("Cursor inicial; cobertura explicitada."),
            "max_pages": _int("Máximo de páginas.", default=1000),
            "max_results": _int("Limite de apresentação, separado da coleta.", default=10),
            "write": _bool("Intenção explícita de executar ou salvar rascunho selecionado."),
            "dry_run": _bool("Plano somente local, sem rede/escrita."),
            "include_data": _bool("Opt-in para conteúdo histórico/dados operacionais de execução."),
            "allow_cloud": _bool("Override local-only somente mediante pedido explícito."),
            "format": _common_format(),
        }, required=["action"]),
        _cloud_lifecycle,
    ),
    "n8n_cloud_executions": ToolDef(
        "n8n_cloud_executions",
        "Lista execuções remotas ou detalha uma execução.",
        _schema(
            {
                "profile": _str("Perfil do n8n-agent.json / credentials store."),
                "workflow_id": _str("ID remoto do workflow."),
                "status": _str("Status aceito pelo contrato remoto; inclui estados novos sem enum local."),
                "limit": _int("Limite.", default=10),
                "detail": _str("ID de execução para metadata por padrão."),
                "cursor": _str("Cursor inicial."),
                "max_pages": _int("Máximo de páginas.", default=1000),
                "max_results": _int("Limite de apresentação.", default=10),
                "include_data": _bool("Opt-in explícito para dados operacionais do detalhe."),
                "allow_cloud": _bool("Override local-only para esta chamada. Use só com pedido explícito do usuário."),
                "format": _common_format(),
            }
        ),
        _cloud_executions,
    ),
    "tools_results_read": ToolDef(
        "tools_results_read",
        "Lê outputs salvos em tools/results para exemplos de uso das tools.",
        _schema({"file": _str("Arquivo dentro de tools/results.", default="README.md")}),
        _results_read,
    ),
    "project_instructions_read": ToolDef(
        "project_instructions_read",
        "Retorna o protocolo de uso das tools; use mode=full para o prompt completo.",
        _schema({"mode": _str("summary ou full.", default="summary", enum=["summary", "full"])}),
        _project_instructions_read,
    ),
    "project_config_read": ToolDef(
        "project_config_read",
        "Mostra config n8n-agent resolvida sem revelar segredos.",
        _schema(
            {
                "profile": _str("Perfil opcional."),
                "with_credentials_status": _bool("Inclui status host/api_key/segredos sem valores."),
            }
        ),
        _project_config_read,
    ),
    "project_scope_read": ToolDef(
        "project_scope_read",
        "Mostra o cloudScope resolvido do projeto sem consultar a API n8n.",
        _schema({"format": _common_format()}),
        _project_scope_read,
    ),
    "project_mode_read": ToolDef(
        "project_mode_read",
        "Mostra modo local-only/cloud-ok efetivo da sessão MCP e do projeto.",
        _schema({}),
        _project_mode_read,
    ),
    "project_mode_set": ToolDef(
        "project_mode_set",
        "Ativa/desativa local-only. Use scope=session para este chat MCP; scope=project grava .n8n-agent/mode.json.",
        _schema(
            {
                "mode": _str("Modo desejado.", default="local-only", enum=["local-only", "cloud-ok"]),
                "scope": _str("Escopo do modo.", default="session", enum=["session", "project"]),
                "reason": _str("Motivo opcional."),
            },
            required=["mode"],
        ),
        _project_mode_set,
    ),
    "n8n_examples_ingest": ToolDef(
        "n8n_examples_ingest",
        "Extrai nodes de workflows e grava exemplos sanitizados em TOON na biblioteca do projeto.",
        _schema(
            {
                "workflows": _array("Workflow(s) alvo. Opcional quando all=true."),
                "all": _bool("Varrer todos workflows locais."),
                "folder": _str("Subpasta dentro de workflowsDir/n8n-workflows."),
                "out": _str("Diretório de exemplos. Default vem do n8n-agent.json."),
                "node_type": _str("Filtra por tipo curto ou full type."),
                "name_regex": _str("Regex no nome do node."),
                "keep_credential_names": _bool("Mantém nomes reais de credenciais. IDs sempre viram placeholder."),
                "max_results": _int("Máximo de exemplos na resposta.", default=10),
                "format": _common_format(),
            }
        ),
        _examples_ingest,
    ),
    "n8n_examples_search": ToolDef(
        "n8n_examples_search",
        "Busca exemplos de nodes salvos para orientar criação/edição de nodes desconhecidos.",
        _schema(
            {
                "out": _str("Diretório de exemplos. Default vem do n8n-agent.json."),
                "node_type": _str("Tipo curto ou full type."),
                "full_type": _str("Trecho do full type, útil para community nodes."),
                "credential": _str("Tipo de credential usado no node."),
                "query": _str("Texto livre buscado nos metadados e conteúdo."),
                "with_content": _bool("Inclui TOON completo dos exemplos encontrados."),
                "max_results": _int("Máximo de hits.", default=10),
                "summary_only": _bool("Mostra só resumo."),
                "format": _common_format(),
            }
        ),
        _examples_search,
    ),
    "n8n_examples_read": ToolDef(
        "n8n_examples_read",
        "Lê um exemplo de node por ID ou caminho dentro da biblioteca.",
        _schema(
            {
                "ref": _str("ID ou caminho do exemplo."),
                "out": _str("Diretório de exemplos. Default vem do n8n-agent.json."),
            },
            required=["ref"],
        ),
        _examples_read,
    ),
}


def _prompts_list() -> Json:
    return {
        "prompts": [
            {
                "name": "n8n_agent_context",
                "description": "Prompt completo para agentes que editam workflows n8n deste projeto sem carregar JSONs inteiros.",
                "arguments": [
                    {
                        "name": "mode",
                        "description": "Use full para o prompt completo ou summary para o protocolo curto.",
                        "required": False,
                    }
                ],
            }
        ]
    }


def _prompts_get(params: Json) -> Json:
    name = params.get("name")
    if name != "n8n_agent_context":
        raise RuntimeError(f"Prompt desconhecido: {name}")
    arguments = params.get("arguments") or {}
    mode = str(arguments.get("mode") or "full")
    text = _project_instructions_read({"mode": mode})
    return {
        "description": "Contexto operacional para agents n8n do projeto atual.",
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }


def _resources_list() -> Json:
    return {
        "resources": [
            {
                "uri": PROMPT_RESOURCE_URI,
                "name": "n8n_agent_context",
                "description": "Prompt inicial completo usado pelos agentes n8n do projeto.",
                "mimeType": "text/markdown",
            }
        ]
    }


def _resources_read(params: Json) -> Json:
    uri = params.get("uri")
    if uri != PROMPT_RESOURCE_URI:
        raise RuntimeError(f"Resource desconhecido: {uri}")
    return {
        "contents": [
            {
                "uri": PROMPT_RESOURCE_URI,
                "mimeType": "text/markdown",
                "text": _project_instructions_read({"mode": "full"}),
            }
        ]
    }


def _response(message_id: Any, result: Any) -> Json:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _error(message_id: Any, code: int, message: str, data: Any = None) -> Json:
    error: Json = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": error}


@contextlib.contextmanager
def _env_flag(name: str, enabled: bool = True):
    """Variável "1" durante a chamada (despacho síncrono), restaurada depois."""
    previous = os.environ.get(name)
    if enabled:
        os.environ[name] = "1"
    try:
        yield
    finally:
        if enabled:
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous


def _invoke_tool(tool: ToolDef, arguments: Json) -> str:
    # Direct Python handlers need the same session guard as subprocess wrappers.
    # Dispatch is synchronous; restore the process environment after every call.
    enforce = _SESSION_LOCAL_ONLY and tool.name not in {"project_mode_set", "project_mode_read"}
    # Handlers diretos também sabem que a chamada veio do MCP (VIA_MCP_ENV só restringe: sem vínculo de chave no primeiro uso).
    with _env_flag(MODE_ENV, enforce), _env_flag(VIA_MCP_ENV):
        return tool.handler(arguments)


def _handle(message: Json) -> Json | None:
    message_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    if method == "initialize":
        protocol_version = params.get("protocolVersion") or "2025-03-26"
        return _response(
            message_id,
            {
                "protocolVersion": protocol_version,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                    "resources": {"listChanged": False},
                },
                "serverInfo": {"name": "n8n-agent-mcp", "version": "0.1.0"},
                "instructions": SERVER_INSTRUCTIONS,
            },
        )
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return _response(message_id, {})
    if method == "tools/list":
        return _response(message_id, {"tools": [tool.as_mcp() for tool in TOOLS.values()]})
    if method == "prompts/list":
        return _response(message_id, _prompts_list())
    if method == "prompts/get":
        try:
            return _response(message_id, _prompts_get(params))
        except Exception as exc:
            return _error(message_id, -32602, str(exc))
    if method == "resources/list":
        return _response(message_id, _resources_list())
    if method == "resources/read":
        try:
            return _response(message_id, _resources_read(params))
        except Exception as exc:
            return _error(message_id, -32602, str(exc))
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name not in TOOLS:
            return _error(message_id, -32602, f"Tool desconhecida: {name}")
        try:
            text = _invoke_tool(TOOLS[name], arguments)
            return _response(
                message_id,
                {"content": [{"type": "text", "text": text}], "isError": False},
            )
        except (Exception, SystemExit) as exc:
            return _response(
                message_id,
                {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            )
    if message_id is None:
        return None
    return _error(message_id, -32601, f"Método não suportado: {method}")


def _write(message: Json) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            _write(_error(None, -32700, "JSON inválido", str(exc)))
            continue
        if isinstance(message, list):
            responses = []
            for item in message:
                response = _handle(item)
                if response is not None:
                    responses.append(response)
            if responses:
                _write(responses)  # type: ignore[arg-type]
            continue
        response = _handle(message)
        if response is not None:
            _write(response)


if __name__ == "__main__":
    main()
