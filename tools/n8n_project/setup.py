"""Guided, resumable project bootstrap. Secrets never enter the setup journal."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import getpass
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.cloud_scope import load_cloud_scope, write_cloud_scope
from common.file_lock import FileLockError, atomic_write_text, exclusive_lock, require_support, root_lock
from common.project_config import CredentialSecurityError, active_profile, connection_credentials, ensure_inside_root, find_project_config, link_instance, load_project_config, load_secret_store, resolve_project_credentials, same_host, secret_store_lock, secret_store_path, set_project_credentials, via_mcp
from common.project_mode import is_local_only, write_mode
from common.runtime import resolve_root
from common.secret_refs import SecretCommandError, run_secret_command, secret_command
from n8n_cloud._shared import add_cloud_args, build_client
from n8n_project import init as project_init
from n8n_project.doctor import diagnose
from n8n_project.registration import CLIENTS, register_client
from n8n_project.setup_ui import (
    bootstrap_menu_options,
    client_menu_options,
    folder_menu_options,
    format_terminal_event,
    instance_menu_options,
    known_profiles,
    mode_menu_options,
    native_auth_menu_options,
    order_folders,
    personal_404_menu_options,
    profile_menu_options,
    project_menu_options,
    resolve_bootstrap_answer,
    resolve_clients_answer,
    resolve_folder_answer,
    resolve_instance_answer,
    resolve_mode_answer,
    resolve_profile_answer,
    resolve_project_answer,
    scope_menu_options,
)
from n8n_project.tty_menu import MenuOption, can_use_tty_menu, tty_select


class SetupError(ValueError):
    """Actionable, sanitized setup failure."""


def normalize_host(value: str) -> str:
    parsed = urlsplit(str(value).strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise SetupError("Host exige URL HTTP(S) sem usuário, senha, query ou fragmento.")
    path = parsed.path.rstrip("/")
    for suffix in ("/settings/api", "/api/v1"):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
            break
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, "", ""))


def detect_root(value: str | Path | None) -> Path:
    root = resolve_root(value)
    if value is not None:
        return root
    for candidate in (root, *root.parents):
        if ".n8n-agent" in candidate.parts:
            continue
        if find_project_config(candidate):
            return candidate
        # Never climb into an unrelated outer Git repo when initializing a new subfolder.
        if (candidate / ".git").exists():
            break
    return root


def _save(path: Path, data: dict[str, Any]) -> None:
    # Temporário único + os.replace: execuções simultâneas não colidem nem deixam arquivo parcial.
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


@contextmanager
def _journal(root: Path, profile: str):
    try:
        require_support()  # plataforma sem lock: recusa antes de qualquer gravação
        # Ignore state before writing it, even if initialization is interrupted.
        root.mkdir(parents=True, exist_ok=True)
        project_init._ensure_gitignore(root, written=[], skipped=[])
        directory = root / ".n8n-agent" / "state" / "setup"
        directory.mkdir(parents=True, exist_ok=True)
        stem = hashlib.sha256(profile.encode()).hexdigest()[:20]
        # Mesmo root/profile: recusa imediata (não reentrante), mantida durante toda a execução.
        with exclusive_lock(directory / (stem + ".lock"), busy="Outro setup está executando neste root/profile; aguarde sua conclusão e retome.", timeout=0, reentrant=False):
            path = directory / (stem + ".json")
            try:
                state = json.loads(path.read_text()) if path.exists() else {"version": 1, "profile": profile, "steps": {}}
                if not isinstance(state.get("steps"), dict):
                    raise ValueError
                state.setdefault("profile", profile)  # dicas de descarte apontam root e profile exatos
            except (ValueError, OSError, AttributeError):
                raise SetupError("Journal inválido; inspecione .n8n-agent/state/setup antes de retomar.") from None
            yield path, state
    except FileLockError as exc:
        raise SetupError(str(exc)) from None


def _step(path: Path, state: dict[str, Any], name: str, status: str, **data: Any) -> None:
    state["steps"][name] = {"status": status, **data}
    _save(path, state)


def _ask(prompt: Callable[[str], str], label: str, default: str = "") -> str:
    answer = prompt(f"{label}" + (f" [{default}]" if default else "") + ": ").strip()
    return answer or default


def _yes(prompt: Callable[[str], str], label: str) -> bool:
    return _ask(prompt, label + " (sim/não)", "não").lower() in {"sim", "s", "yes", "y"}


def _path_relative(root: Path, value: str) -> str:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path == Path("."):
        raise SetupError("workflows-dir exige subdiretório relativo dentro do root.")
    ensure_inside_root(root, root / path, label="workflows-dir")
    return path.as_posix()


_HOST_FIELDS = ("host", "N8N_HOST")
_KEY_FIELDS = ("api_key", "apiKey", "N8N_API_KEY")
_REF_FIELDS = ("credentialRef", "credential_ref")


def _field(data: Any, fields: tuple[str, ...]) -> str | None:
    return next((str(data[name]) for name in fields if isinstance(data, dict) and data.get(name)), None)


def _same_host(value: str, host: str) -> bool:
    """O valor salvo, como a execução o usa (resolve_project_credentials só remove /api/v1 e a barra final),
    aponta para o mesmo host normalizado que o setup valida."""
    try:
        parsed = urlsplit(str(value).strip().removesuffix("/api/v1").rstrip("/"))
        return normalize_host(str(value)) == host and urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, parsed.query, parsed.fragment)) == host
    except SetupError:
        return False


def _instance_name(value: Any) -> str:
    name = str(value).strip()
    if not name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise SetupError("Nome de instância inválido; use um nome sem caracteres de controle.")
    if name.casefold() == "direta":
        raise SetupError("'direta' é reservado para a conexão direta do repositório; escolha outro nome de instância.")
    return name


def _explicit_connection(repo: dict[str, Any], options: dict[str, Any]) -> tuple[str | None, str | None]:
    """Host/chave desta execução. Opção e ambiente precisam concordar: o ambiente prevalece em tempo de execução."""
    key_env = _field(repo, ("apiKeyEnv", "api_key_env"))
    hosts = {normalize_host(str(value)) for value in (options.get("host"), os.environ.get("N8N_HOST"), os.environ.get("N8N_API_URL")) if value}
    keys = {str(value) for value in (options.get("api_key"), os.environ.get("N8N_API_KEY"), os.environ.get(key_env) if key_env else None) if value}
    if len(hosts) > 1 or len(keys) > 1:
        raise SetupError("Host/chave desta execução divergem entre opção e ambiente (N8N_HOST/N8N_API_URL/N8N_API_KEY ou apiKeyEnv); o ambiente prevaleceria em tempo de execução. Alinhe os valores ou remova as variáveis do ambiente. Nenhuma credencial foi gravada.")
    return next(iter(hosts), None), next(iter(keys), None)


def _via_mcp(options: dict[str, Any]) -> bool:
    """Execução pela ferramenta MCP: host e native_url vêm do agente e nunca contam como escolha do usuário."""
    return bool(options.get("_via_mcp")) or via_mcp()


def _env_host() -> bool:
    return bool(os.environ.get("N8N_HOST") or os.environ.get("N8N_API_URL"))


def _env_key_drop(repo: dict[str, Any]) -> tuple[str, str]:
    """(nome da variável da chave do ambiente, como deixar de usá-la)."""
    key_env = _field(repo, ("apiKeyEnv", "api_key_env"))
    name = "N8N_API_KEY" if os.environ.get("N8N_API_KEY") or not key_env else str(key_env)
    return name, ("remova N8N_API_KEY do ambiente" if name == "N8N_API_KEY" else f"remova apiKeyEnv ({name}) do profile no config")


def _discard_command(path: Path, state: dict[str, Any], step: str) -> str:
    """Comando de descarte com root e profile exatos (o journal fica em <root>/.n8n-agent/state/setup)."""
    profile = state.get("profile")
    target = f" --profile {shlex.quote(str(profile))}" if profile else ""
    return f"`n8n-agent project setup --root {shlex.quote(str(path.parents[3]))}{target} --discard-uncertain {step}`"


_UNREADABLE_STORE = "Store pessoal de credenciais ilegível; confira o JSON fora do repositório. Conteúdo omitido."


def _connection_sources(root: Path, profile: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Somente leitura: profile no config do repositório, profile deste repositório no store pessoal e instâncias globais."""
    config = load_project_config(root)
    profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    try:
        store = load_secret_store()
        stored = store["projects"].get(str(config.get("id")), {}).get("profiles", {}).get(profile, {})
    except (ValueError, OSError, AttributeError):
        raise SetupError(_UNREADABLE_STORE) from None
    repo = profiles.get(profile)
    return repo if isinstance(repo, dict) else {}, stored if isinstance(stored, dict) else {}, store["instances"]


def _credentials(root: Path, profile: str) -> dict[str, Any]:
    """Conexão como a execução a resolve (sem rede e sem executar comandos); store ilegível vira erro acionável."""
    try:
        return resolve_project_credentials(root, profile=profile)
    except CredentialSecurityError as exc:
        raise SetupError(str(exc)) from None
    except (ValueError, OSError, AttributeError):
        raise SetupError(_UNREADABLE_STORE) from None


def _refuse_versioned_secret(root: Path, profile: str) -> None:
    """Segredo no config versionado bloqueia o profile em tempo de execução: o setup conectado para antes de gravar."""
    resolved = _credentials(root, profile)
    if resolved.get("blocked_reason") == "versioned_secret":
        raise SetupError(str(resolved["blocked"]))


def _complete(record: Any) -> bool:
    # Chave em texto ou por comando (gerenciador de segredos) no mesmo registro do host.
    return isinstance(record, dict) and bool(_field(record, _HOST_FIELDS) and (_field(record, _KEY_FIELDS) or secret_command(record.get("api_key_command"))))


def _selected_instance(repo: dict[str, Any], stored: dict[str, Any], instances: dict[str, Any], options: dict[str, Any], explicit: dict[str, Any]) -> str | None:
    """--instance desta execução > conexão direta, como em tempo de execução (chave própria no config do repositório
    ou host/chave próprios no store) > credentialRef do profile (config do repositório, depois store) > journal.

    Sem --instance, só uma instância existente com host e chave define a conexão: referência pendente ou
    instância só de segredos extras (p. ex. MCP nativo compartilhado) mantém a conexão direta."""
    if explicit.get("instance"):
        return explicit["instance"]
    if _field(repo, _KEY_FIELDS) or _field(stored, _HOST_FIELDS + _KEY_FIELDS) or secret_command(stored.get("api_key_command")):
        return None
    name = _field(repo, _REF_FIELDS) or _field(stored, _REF_FIELDS) or options.get("instance")
    return name if name and _complete(instances.get(name)) else None


def _instance_plan(root: Path, profile: str, options: dict[str, Any], explicit: dict[str, Any], *, obtain_key: bool = False) -> dict[str, Any] | None:
    """Instância global selecionada e validada sem gravar nada; None mantém a conexão direta do repositório.

    Existente nunca é alterada; ausente só é criada com host e chave desta execução (opção, ambiente ou pergunta).
    Valores que prevalecem sobre a instância em tempo de execução (ambiente, config do repositório, store) não
    podem divergir dela, e o host validado é exatamente o que a execução usará.
    """
    repo, stored, instances = _connection_sources(root, profile)
    name = _selected_instance(repo, stored, instances, options, explicit)
    if not name:
        return None
    host, key = _explicit_connection(repo, options)
    record = instances.get(name)
    if record is None and _via_mcp(options) and not (_env_host() and key):
        # O argumento host vem do agente: a chave do ambiente do servidor não vai para um host que ele escolheu.
        raise SetupError(f"Pelo MCP, a instância global {name!r} só é criada com host e chave do ambiente do servidor MCP (N8N_HOST/N8N_API_URL e N8N_API_KEY); "
                         f"o argumento host vem do agente e não escolhe para onde vai a chave. Crie-a no terminal com `n8n-agent project credentials set --instance {shlex.quote(name)} "
                         "--host URL --api-key-stdin --no-link` e retome. Nenhuma requisição foi feita e nada foi gravado.")
    if record is None and not (host and key):
        name_env = _env_key_drop(repo)[0]
        raise SetupError(f"Instância global {name!r} inexistente no store pessoal: para criá-la informe --host e a chave por --api-key-stdin, N8N_API_KEY"
                         + (f" ou {name_env} (apiKeyEnv)" if name_env != "N8N_API_KEY" else "") + "; ou escolha uma existente (n8n-agent project credentials list --instances). Nenhuma credencial foi gravada.")
    if record is not None:
        raw_host, known_key = _field(record, _HOST_FIELDS), _field(record, _KEY_FIELDS)
        command = secret_command(record.get("api_key_command"))
        try:
            known_host = normalize_host(raw_host) if raw_host and (known_key or command) else None
        except SetupError:
            known_host = None
        if not known_host:
            raise SetupError(f"Instância global {name!r} incompleta ou com host inválido; corrija-a conscientemente com n8n-agent project credentials set --instance {name} --host URL --api-key-stdin e retome. Nenhuma credencial foi gravada.")
        if not _same_host(raw_host, known_host):
            raise SetupError(f"Instância global {name!r} guarda o host num formato que a execução usaria sem normalizar (por exemplo, a URL da tela Settings/API); o setup validaria outra URL. Corrija-a conscientemente com n8n-agent project credentials set --instance {name} --host URL-base --api-key-stdin e retome. Nenhuma credencial foi gravada.")
        if command and key:
            raise SetupError(f"A instância global {name!r} obtém a chave por comando (gerenciador de segredos); não informe chave nesta execução (opção ou N8N_API_KEY): ela não seria usada nem comparada. Nenhuma credencial foi gravada.")
        if (host and host != known_host) or (key and key != known_key):
            raise SetupError(f"Host/chave informados (opção ou ambiente) divergem da instância global {name!r}, que pode servir a outros repositórios; o setup não a altera. Se os valores novos são os corretos, atualize-a conscientemente (afeta todos os repositórios vinculados) com n8n-agent project credentials set --instance {name} --host URL --api-key-stdin. Para outra conexão, remova N8N_HOST/N8N_API_KEY do ambiente ou escolha outra instância/profile. Nenhuma credencial foi gravada.")
        host, key = known_host, known_key
    else:
        command = None
    if _field(repo, _REF_FIELDS) not in {None, name}:
        raise SetupError("O config do repositório vincula este profile a outra instância (credentialRef), que prevalece em tempo de execução; ajuste o config ou use outro profile. Nenhuma credencial foi gravada.")
    if _field(repo, _HOST_FIELDS) and not _same_host(_field(repo, _HOST_FIELDS), host):
        raise SetupError(f"O config do repositório define para este profile um host diferente da instância {name!r}, e ele prevalece em tempo de execução; ajuste o config ou use outro profile. Nenhuma credencial foi gravada.")
    if _field(repo, _KEY_FIELDS):
        raise SetupError(f"O config do repositório (n8n-agent.json/n8n-agent.local.json) define a chave deste profile, que prevalece sobre a instância {name!r}: uma rotação da instância não chegaria a este repositório. Remova a chave do config ou use outro profile. Nenhuma credencial foi gravada.")
    own_command = secret_command(stored.get("api_key_command"))
    if (_field(stored, _HOST_FIELDS) and not _same_host(_field(stored, _HOST_FIELDS), host)) or _field(stored, _KEY_FIELDS) not in {None, key} \
            or (own_command and own_command != command):
        # Comando de segredo próprio do profile é outra chave: vincular a instância o apagaria do store.
        raise SetupError(f"O profile já tem host/chave próprios (ou comando de segredo próprio) no store pessoal, diferentes da instância {name!r}, e eles prevalecem sobre ela; use outro profile para esta conexão. Nenhuma credencial foi gravada.")
    if command and obtain_key:
        # Só depois de todas as recusas e só para abrir a conexão: o gerenciador não pede aprovação para um setup que seria recusado.
        try:
            key = run_secret_command(command, label=f"API key da instância {name}")
        except SecretCommandError as exc:
            raise SetupError(str(exc)) from None
    return {"instance": name, "host": host, "api_key": str(key) if key else None, "command": command, "created": record is None}


def _normalized(value: Any) -> str | None:
    try:
        return normalize_host(str(value)) if value else None
    except SetupError:
        return None


def require_saved_host(options: dict[str, Any]) -> None:
    """Ferramenta MCP: o argumento host vem do agente, então só confirma um host já salvo para o profile (o que a
    execução resolve: N8N_HOST do servidor, config do repositório, store pessoal ou instância; ou o da instância
    existente escolhida). Host novo só pela CLI do usuário: o agente não escolhe para onde vai a chave. native_url,
    do mesmo modo, só confirma a URL do MCP nativo que a execução já usaria (N8N_MCP_URL ou nativeMcpUrl salva)."""
    if not (options.get("host") or options.get("native_url")) or options.get("local_only") is True:
        return
    root = detect_root(options.get("root"))
    if is_local_only(root):
        return  # bloqueio local-only imposto: o setup não conecta nem grava credenciais
    profile = active_profile(load_project_config(root), options.get("profile"))
    if options.get("native_url"):
        from common.native_mcp import _secret
        # A URL que a execução usaria (como native_connection): N8N_MCP_URL do servidor, senão a nativeMcpUrl salva do profile ou da instância.
        repo, stored, instances = _connection_sources(root, profile)
        ref = _field(repo, _REF_FIELDS) or _field(stored, _REF_FIELDS)
        records = [(instances.get(ref) if ref else None) or {}, stored]
        secrets = {name: value for record in records if isinstance(record, dict) and isinstance(record.get("secrets"), dict) for name, value in record["secrets"].items()}
        saved = os.environ.get("N8N_MCP_URL") or _secret(secrets.get("nativeMcpUrl"))
        if not (saved and same_host(saved, options["native_url"])):
            raise SetupError(f"Pelo MCP, native_url só confirma a URL do MCP nativo já salva do profile {profile!r} (store pessoal ou N8N_MCP_URL do ambiente do servidor MCP): "
                             "o agente não escolhe para onde vai o token do MCP nativo. Omita native_url para usar a salva; para outra URL, o usuário roda no terminal "
                             f"`n8n-agent project setup --root {shlex.quote(str(root))} --profile {shlex.quote(profile)} --native --native-url URL --native-token-stdin` ou "
                             f"`n8n-agent project credentials --root {shlex.quote(str(root))} set --profile {shlex.quote(profile)} --secret nativeMcpUrl=URL "
                             '--native-token-command "COMANDO"`. Nenhuma requisição foi feita e nada foi gravado.')
    if not options.get("host"):
        return
    known = [_credentials(root, profile).get("host")]
    if options.get("instance"):
        instances = _connection_sources(root, profile)[2]
        name = _instance_name(options["instance"])
        if name not in instances and normalize_host(str(options["host"])) != _normalized(os.environ.get("N8N_HOST") or os.environ.get("N8N_API_URL")):
            raise SetupError(f"Pelo MCP, host só confirma o host já salvo, e a instância global {name!r} ainda não existe: pelo MCP ela só é criada com host e chave do "
                             f"ambiente do servidor MCP (N8N_HOST/N8N_API_URL e N8N_API_KEY). Crie-a no terminal com `n8n-agent project credentials set --instance {shlex.quote(name)} "
                             f"--host URL --api-key-stdin --no-link` ou `n8n-agent project setup --root {shlex.quote(str(root))} --profile {shlex.quote(profile)} --instance {shlex.quote(name)} "
                             "--host URL --api-key-stdin`. Nenhuma requisição foi feita e nada foi gravado.")
        known.append(_field(instances.get(name), _HOST_FIELDS))
    if normalize_host(str(options["host"])) not in {_normalized(value) for value in known if value}:
        raise SetupError(f"Pelo MCP, host só confirma o host já salvo do profile {profile!r} (config do repositório, store pessoal, instância global ou N8N_HOST "
                         "do ambiente do servidor MCP): o agente não escolhe para onde vai a chave. Omita host para usar o salvo; para conectar outro host, "
                         f"o usuário roda no terminal `n8n-agent project setup --root {shlex.quote(str(root))} --profile {shlex.quote(profile)} --host URL` "
                         f"(a chave desse host é pedida oculta) ou `n8n-agent project credentials --root {shlex.quote(str(root))} set --profile {shlex.quote(profile)} "
                         '--host URL --api-key-command "COMANDO"`. Nenhuma requisição foi feita e nada foi gravado.')


def _runtime_host(credentials: dict[str, Any], host: str) -> bool:
    """A execução envia a chave salva (em texto ou por comando) só ao host que resolve para ela: o do próprio registro
    ou, num registro sem host (vínculo pendente), o host salvo ou do ambiente que ela vincula no primeiro uso (TOFU)."""
    return bool(credentials.get("host")) and _same_host(str(credentials["host"]), host)


def _unbound_key(root: Path, profile: str, credentials: dict[str, Any], *, by_command: bool) -> str:
    """Chave salva sem host em nenhuma fonte: o host desta execução não ficaria salvo com ela. Dica de vínculo."""
    record = tuple(credentials.get("key_record") or ())
    instance = record[1] if record[:1] == ("instance",) else None
    target = f"--instance {shlex.quote(instance)}" if instance else f"--profile {shlex.quote(profile)}"
    hint = f"`n8n-agent project credentials --root {shlex.quote(str(root))} set {target} --host URL" + (' --api-key-command "COMANDO"`' if by_command else "`")
    hint += " (vale para todos os repositórios vinculados à instância)" if instance else ""
    typed = "" if instance else " (ou rode o setup no terminal com --host URL, que vincula o mesmo registro)"
    if by_command:
        return ("A chave deste profile vem de um comando de segredo salvo sem host, e nenhum host foi decidido por você nesta execução: o setup "
                f"não executa o comando nem envia a chave. Vincule o host ao comando no mesmo registro com {hint}, que mantém no store só o comando{typed}, "
                "e execute o setup de novo. Nenhuma requisição foi feita.")
    return ("A chave salva deste profile está sem host vinculado, e nenhum host foi decidido por você nesta execução: o setup não a envia. "
            f"Vincule-a com {hint}, que mantém a chave salva{typed}, ou informe a chave deste host por --api-key-stdin ou N8N_API_KEY. Nenhuma requisição foi feita.")


def _direct_connection(root: Path, profile: str, options: dict[str, Any], credentials: dict[str, Any], *, interactive: bool,
                       prompt: Callable[[str], str], hidden: Callable[[str], str]) -> tuple[str, str]:
    """Host/chave da conexão direta, coerentes com o que a execução usará; nada é gravado aqui.

    Opção e ambiente desta execução precisam concordar. Uma chave salva, em texto ou por comando, só segue para o host
    que a execução usa com ela (_runtime_host): para outro host, o assistente pede a chave de novo (oculta), o modo não
    interativo recusa e o comando de segredo não roda. Registro sem host em nenhuma fonte não recebe o host desta
    execução. Ambiente e config do repositório prevalecem em tempo de execução, então não podem definir outro host ou
    outra chave.
    """
    repo, stored, _ = _connection_sources(root, profile)
    if credentials.get("blocked") and credentials.get("blocked_reason") != "host_binding":
        raise SetupError(str(credentials["blocked"]))  # a execução recusaria este profile (mensagem dela, já sem valores)
    host, key = _explicit_connection(repo, options)
    saved = not key
    legacy = saved and credentials.get("legacy_unbound")  # chave salva sem host (formato anterior): vínculo só por decisão do usuário
    # Chave do ambiente (N8N_API_KEY ou a variável de apiKeyEnv), não informada nesta execução: segue com o host do ambiente,
    # com --host digitado no terminal ou com um host que um registro pessoal já vincula a ela; nunca com o host do config,
    # do store ou da instância, nem com o argumento host do MCP (que vem do agente).
    env_key = bool(key) and not options.get("api_key")
    env_name, env_drop = _env_key_drop(repo)
    user_host = bool(options.get("host")) and not _via_mcp(options)
    # Substituir a conexão salva do profile (chave, comando, host próprio ou instância referenciada) pela do ambiente é decisão
    # do usuário no terminal: --host, --rotated-key (outra chave no mesmo host do journal) ou "sim" no assistente.
    decided = user_host  # --rotated-key conta só para o mesmo host registrado no journal (conferido abaixo, com o host final)
    stored_command = secret_command(stored.get("api_key_command"))
    host = host or (normalize_host(str(credentials["host"])) if credentials.get("host") else None)
    key = key or credentials.get("api_key")
    # Chave salva por comando (gerenciador de segredos): a execução a obtém ao conectar; aqui ela nunca é gravada.
    by_command = saved and credentials.get("api_key_source") == "command"
    other_host = saved and credentials.get("blocked_reason") == "host_binding"
    if interactive:
        answer = _ask(prompt, "Host REST (aceita URL Settings/API)", host or "")
        typed = normalize_host(answer) if answer else None
        other_host = other_host or bool(saved and credentials.get("api_key_source") and typed and host and not _same_host(host, typed))
        host = typed
    label = "API key REST (oculta): "
    if host and env_key and not _env_host() and not user_host and not (
            credentials.get("api_key_source") == "env" and credentials.get("host_binding") == "bound" and credentials.get("host") and _same_host(str(credentials["host"]), host)):
        if not interactive:
            raise SetupError(f"A chave do ambiente ({env_name}) só segue com o host do ambiente (N8N_HOST/N8N_API_URL), com --host digitado no terminal ou com um host que um "
                             "registro pessoal já vincula a ela, mas o host desta execução vem do config do repositório, do store pessoal ou da instância"
                             + (" (pelo MCP, o argumento host só confirma o salvo e não conta como escolha)" if options.get("host") else "")
                             + f": a chave não é enviada. Defina N8N_HOST com o host desta chave, informe --host no terminal, ou {env_drop} para usar a chave salva. "
                             "Nenhuma requisição foi feita e nada foi gravado.")
        replacing = (" Isso substitui o comando de segredo salvo deste profile, e a chave do ambiente fica em texto no store pessoal." if stored_command
                     else " Isso substitui a chave salva deste profile." if _field(stored, _KEY_FIELDS) not in {None, str(key)} else "")
        if not _yes(prompt, f"A API key vem do ambiente ({env_name}). Enviá-la a {host} e salvá-la vinculada a esse host?{replacing}"):
            # Outra chave digitada aqui perderia para a do ambiente em tempo de execução.
            raise SetupError(f"Setup interrompido por decisão sua: a chave do ambiente ({env_name}) prevaleceria sobre outra chave em tempo de execução. "
                             f"Para usar outra chave, {env_drop} e execute de novo; para usar esta, defina N8N_HOST com o host dela. Nenhuma requisição foi feita e nada foi gravado.")
        user_host = decided = True  # confirmado por resposta do usuário no assistente
    if host:
        _explicit_connection(repo, {"host": host})  # o ambiente prevaleceria sobre o host respondido
        if _field(repo, _HOST_FIELDS) and not _same_host(_field(repo, _HOST_FIELDS), host):
            raise SetupError("O config do repositório (n8n-agent.json/n8n-agent.local.json) define para este profile outro host (ou o mesmo fora da forma base, como a URL da tela Settings/API), que prevalece em tempo de execução: a chave validada aqui seria enviada a ele. Ajuste ou remova o host do config, ou use outro profile. Nenhuma credencial foi gravada.")
        if saved and credentials.get("key_record") and (legacy or not credentials.get("host")):
            # Chave (ou comando) salva sem host: o host informado nesta execução no terminal (--host ou N8N_HOST) ou confirmado no
            # assistente a vincula, com o mesmo efeito de `credentials set --host`. Pelo MCP, sem host explícito ou numa instância
            # compartilhada, recusa com o comando de vínculo.
            record = tuple(credentials["key_record"])
            explicit_host = bool(options.get("host") or _env_host()) and not _via_mcp(options)
            if record[:1] == ("instance",) or (credentials.get("host") and not _same_host(str(credentials["host"]), host)) or not (
                    explicit_host or (interactive and _yes(prompt, f"A chave salva deste profile não tem host vinculado. Vinculá-la a {host}?"))):
                raise SetupError(str(credentials["blocked"]) if legacy else _unbound_key(root, profile, credentials, by_command=by_command))
            set_project_credentials(root, profile=profile, host=host)
            credentials = _credentials(root, profile)
            key, other_host = credentials.get("api_key"), False
            by_command = credentials.get("api_key_source") == "command"
        if other_host or (saved and (key or by_command) and not _runtime_host(credentials, host)):
            if not credentials.get("host") and (by_command or not interactive):
                # Perguntar a chave aqui trocaria o comando por chave em texto no store: recusa com a dica de vínculo.
                raise SetupError(_unbound_key(root, profile, credentials, by_command=by_command))
            if not interactive:
                raise SetupError("A chave salva deste profile pertence a outro host (o salvo no mesmo registro: store pessoal, instância global ou config do repositório; ou o mesmo fora da forma base, como a URL da tela Settings/API) e não é enviada ao host desta conexão. Informe a chave deste host por --api-key-stdin ou N8N_API_KEY, ou use o host da chave salva (revise --host, N8N_HOST/N8N_API_URL e o host do config do repositório). Nenhuma requisição foi feita e nenhuma credencial foi gravada"
                                 + ("; o comando de segredo não foi executado." if by_command else "."))
            key, by_command, label = None, False, ("API key REST deste host (oculta; o comando de segredo salvo é de outro host e esta chave fica em texto no store pessoal): "
                                                    if by_command else "API key REST deste host (oculta; a chave salva pertence a outro host): ")
        elif by_command:
            try:
                resolved = connection_credentials(root, profile=profile)
            except RuntimeError as exc:  # SecretCommandError ou CredentialSecurityError: mensagens já sem valores
                raise SetupError(str(exc)) from None
            if not _runtime_host(resolved, host):  # o store mudou desde a conferência: a chave obtida não segue para outro host
                raise SetupError("O registro da chave mudou durante o setup (outra execução alterou o store pessoal); nenhuma requisição foi feita e nada foi gravado. Confira com n8n-agent project credentials list e execute de novo.")
            key = resolved.get("api_key")
    if not host and saved and credentials.get("key_record") and not credentials.get("host"):
        raise SetupError(_unbound_key(root, profile, credentials, by_command=by_command))  # chave salva sem host e nenhum host nesta execução
    if interactive and not key:
        key, by_command = hidden(label).strip(), False
    if not host or not key:
        raise SetupError("Conexão REST incompleta: informe --instance NOME (instância global), --host e --api-key-stdin, N8N_HOST/N8N_API_KEY ou configure o store pessoal.")
    _explicit_connection(repo, {"host": host, "api_key": key})  # chave do ambiente prevaleceria
    rotation = bool(options.get("rotated_key")) and not _via_mcp(options) and bool(options.get("_journal_host")) \
        and options["_journal_host"] == hashlib.sha256(json.dumps(["host", host]).encode()).hexdigest()
    ref = _field(stored, _REF_FIELDS) or _field(repo, _REF_FIELDS)
    instances = _connection_sources(root, profile)[2]
    existing = [label for label, present in (
        ("chave", _field(stored, _KEY_FIELDS) not in {None, str(key)}), ("comando de segredo", bool(stored_command)),
        ("host próprio", bool(_field(stored, _HOST_FIELDS) and not _same_host(_field(stored, _HOST_FIELDS), host))),
        # Instância só conta quando ela é a conexão REST de fato: completa e sem chave própria do profile na frente dela.
        (f"instância global {ref!r}", bool(ref and _complete(instances.get(ref)) and not (_field(stored, _KEY_FIELDS) or stored_command)))) if present]
    if env_key and not (decided or rotation) and existing:
        # Trocar a conexão salva do profile pela do ambiente é decisão do usuário no terminal, nunca efeito do ambiente ou do MCP.
        raise SetupError(f"O profile já guarda outra conexão ({', '.join(existing)}), e a chave do ambiente ({env_name}) "
                         f"não a substitui sem decisão sua. Para trocar a conexão salva por esta, informe --host no terminal (ou a nova chave por --api-key-stdin); "
                         f"para usar a salva, {env_drop}; para outra conexão, use outro profile. Nenhuma requisição foi feita e nada foi gravado.")
    options["_replaced_command"] = bool(env_key and stored_command)  # aviso no pendente: a referência por comando vira chave em texto
    if _field(repo, _KEY_FIELDS) not in {None, str(key)}:
        raise SetupError("O config do repositório (n8n-agent.json/n8n-agent.local.json) define outra chave para este profile, que prevalece em tempo de execução sobre a validada aqui. Remova a chave do config e guarde-a só no store pessoal, ou use outro profile. Nenhuma credencial foi gravada.")
    options["_key_by_command"] = by_command  # só em memória: a chave obtida por comando não vai para o store
    return host, str(key)


def _ask_instance(prompt: Callable[[str], str], hidden: Callable[[str], str], display: Callable[[str], None], root: Path, profile: str,
                  options: dict[str, Any], explicit: dict[str, Any], *, select: Callable[..., list[str]] | None = None) -> bool:
    """Assistente conectado: instância global (lista só nome e host, nunca chaves) ou conexão direta; True = direta."""
    from common.native_mcp import safe_url
    repo, stored, instances = _connection_sources(root, profile)
    listing = [{"name": name, "host": safe_url(_field(record, _HOST_FIELDS))} for name, record in sorted(instances.items()) if isinstance(record, dict)]
    default_selected = _selected_instance(repo, stored, instances, options, explicit)
    if select is not None:
        menu_opts, default_idx = instance_menu_options(listing, default_selected)
        picked = select(
            "Conexão REST com o n8n",
            menu_opts,
            default_index=default_idx,
            note="Onde gerar a API key no n8n: Settings → n8n API → Create an API key.",
        )[0]
        raw_answer = _ask(prompt, "Nome da nova instância global") if picked == "__new_instance__" else picked
    else:
        display(json.dumps({"instances": listing}, ensure_ascii=False))
        raw_answer = _ask(prompt, "Conexão: instância global (nome existente ou novo) ou direta", default_selected or "direta")
    try:
        answer = resolve_instance_answer(raw_answer, listing)
    except ValueError as exc:
        raise SetupError(str(exc)) from None
    if answer.casefold() == "direta":
        return True
    explicit["instance"] = options["instance"] = _instance_name(answer)
    if options["instance"] not in instances:  # nova instância: host e chave desta execução; chave oculta
        default = options.get("host") or os.environ.get("N8N_HOST") or os.environ.get("N8N_API_URL")
        options["host"] = _ask(prompt, f"Host REST da nova instância {options['instance']}", normalize_host(str(default)) if default else "")
        if not options.get("api_key"):
            # Sempre perguntada; vazio usa a chave do ambiente (N8N_API_KEY ou a variável de apiKeyEnv) só quando ela existe, conferida depois.
            env_name = _env_key_drop(repo)[0]
            env_hint = f"; vazio usa {env_name} do ambiente" if os.environ.get(env_name) else ""
            options["api_key"] = hidden(f"API key REST da nova instância (oculta{env_hint}): ").strip() or None
    return False


def _public_plan(options: dict[str, Any], root: Path, profile: str, local: bool) -> dict[str, Any]:
    # Projeto ainda a criar aparece como destino; nunca um ID anterior.
    target = {"project_id": None, "new_project": options["new_project"]} if options.get("new_project") and not options.get("remote_project_id") else {"project_id": options.get("remote_project_id")}
    return {"root": str(root), "profile": profile, "local_only": local,
            **({"instance": options["instance"]} if options.get("instance") and not local else {}),
            "local": ["Preparar arquivos ausentes sem substituir existentes", "Salvar credenciais fornecidas apenas no store pessoal", "Registrar clientes com merge seguro"],
            "remote": [] if local else [
                *([{"action": "create_project", "name": options["new_project"]}] if options.get("new_project") and not options.get("remote_project_id") else []),
                *([{"action": "create_folder", "name": options["new_folder"], **target, "parent_id": options.get("parent_folder_id") or "0"}] if options.get("new_folder") and not options.get("remote_folder_id") else []),
                *([{"action": "pull", **target, "folder_id": options.get("remote_folder_id"), "all_scope": bool(options.get("allow_all_scope"))}] if options.get("bootstrap") == "pull" else [])],
            "clients": list(options.get("clients") or []), "bootstrap": options.get("bootstrap", "empty")}


_PROJECT_KEYS = ("remote_project_id", "new_project")
_FOLDER_KEYS = ("remote_folder_id", "new_folder", "parent_folder_id")
_ROOT_CHOICES = ("name", "workflows_dir")  # valem no config do root; o journal só os guarda até a inicialização
_UNCERTAIN = {"intent", "unknown", "partial"}
_RESOLVED = "resolved_by_user"  # criação incerta resolvida pelo ID existente que o usuário informou
_SETTLED = {"done", _RESOLVED}


def _records(state: dict[str, Any], step: str) -> list[dict[str, Any]]:
    """Registro atual e criações confirmadas (ou resolvidas) substituídas por intenção explícita posterior."""
    return [state.get("steps", {}).get(step, {}), *state.get("confirmed", {}).get(step, [])]


def _norm(value: Any) -> Any:
    # Mesma normalização do POST (resource_name faz strip): 'New team ' é a mesma intenção que 'New team'.
    return value.strip() if isinstance(value, str) else value


def _created(state: dict[str, Any], step: str, intent: dict[str, Any], *, strict: bool = False, statuses: set[str] = _SETTLED) -> dict[str, Any] | None:
    """Resultado de criação confirmada, ou resolvida pelo ID informado, com a mesma intenção; strict recusa projeto pessoal não comprovado.
    statuses={"done"} considera só criações feitas pelo próprio setup (p. ex. para reaproveitar a autorização da intenção)."""
    for record in _records(state, step):
        old, result = record.get("intent") or {}, record.get("result") or {}
        if record.get("status") not in statuses or _norm(old.get("name")) != _norm(intent.get("name")) or old.get("parent_id") != intent.get("parent_id"):
            continue
        # Pasta criada pelo alias personal também corresponde ao ID real resolvido.
        project = result.get("resolved_project_id") or old.get("project_id")
        if step == "create_project" or intent.get("project_id") in {old.get("project_id"), project}:
            return result
        if strict and "personal" in {project, intent.get("project_id")}:
            raise SetupError(f"{step}: pasta de mesmo nome já confirmada sem ID real do projeto pessoal; informe --remote-folder-id existente ou --remote-project-id real. POST não será repetido.")
    return None


def _same_project(before: Any, after: Any) -> bool:
    # O alias personal pode ser qualquer ID real; só escolhas distintas provam outro projeto.
    return before == after or (isinstance(before, str) and isinstance(after, str) and "personal" in {before, after})


def _resolving_uncertain_project(state: dict[str, Any], explicit: dict[str, Any]) -> bool:
    """--remote-project-id informado para a criação de projeto incerta do journal, como a mensagem orienta:
    é o mesmo destino (já conferido no n8n pelo usuário), então a pasta pendente continua no plano."""
    choice, pending = state.get("choices", {}), state.get("steps", {}).get("create_project", {})
    return bool(explicit.get("remote_project_id") and not explicit.get("new_project")
                and choice.get("new_project") and not choice.get("remote_project_id")
                and pending.get("status") in _UNCERTAIN
                and _norm((pending.get("intent") or {}).get("name")) == _norm(choice["new_project"]))


def _personal_id(state: dict[str, Any]) -> str | None:
    """ID real do alias personal comprovado por criação confirmada pelo alias neste journal."""
    found = {(record.get("result") or {}).get("resolved_project_id") for record in _records(state, "create_folder")
             if record.get("status") == "done" and (record.get("intent") or {}).get("project_id") == "personal"} - {None, "personal"}
    return found.pop() if len(found) == 1 else None


def _origin(state: dict[str, Any], explicit: dict[str, Any]) -> Any:
    """Projeto ao qual pertencem as pastas restauradas, quando esta execução troca o projeto explicitamente.

    Só depois de resolver o alias personal dá para saber se a troca mantém o mesmo projeto; None = sem troca."""
    choice = state.get("choices", {})
    if not any(key in explicit and explicit[key] != choice.get(key) for key in _PROJECT_KEYS) or _resolving_uncertain_project(state, explicit):
        return None
    if choice.get("new_project") and not choice.get("remote_project_id"):
        return (_created(state, "create_project", {"name": choice["new_project"]}) or {}).get("project_id") or ("new", _norm(choice["new_project"]))
    project = choice.get("remote_project_id")
    return (_personal_id(state) or project) if project == "personal" else project


def _destination(state: dict[str, Any], explicit: dict[str, Any]) -> dict[str, Any]:
    """Destino projeto/pasta: escolhas explícitas substituem as restauradas; IDs obsoletos não voltam."""
    chosen = {key: value for key, value in state.get("choices", {}).items() if key in _PROJECT_KEYS + _FOLDER_KEYS}
    def project_of(choice: dict[str, Any]) -> Any:
        if choice.get("new_project") and not choice.get("remote_project_id"):
            return (_created(state, "create_project", {"name": choice["new_project"]}) or {}).get("project_id") or ("new", choice["new_project"])
        return choice.get("remote_project_id")
    if explicit.keys() & set(_PROJECT_KEYS):
        before = None if _resolving_uncertain_project(state, explicit) else project_of(chosen)
        chosen = {key: value for key, value in chosen.items() if key not in _PROJECT_KEYS}
        chosen.update({key: explicit[key] for key in _PROJECT_KEYS if key in explicit})
        if before is not None and not _same_project(before, project_of(chosen)):
            # Pastas restauradas do projeto anterior não acompanham outro projeto.
            chosen = {key: value for key, value in chosen.items() if key not in _FOLDER_KEYS}
    if chosen.get("new_project") and not chosen.get("remote_project_id") and isinstance(project := project_of(chosen), str):
        chosen["remote_project_id"] = project  # mesma criação confirmada: retoma sem POST
    if "remote_folder_id" in explicit:
        chosen = {key: value for key, value in chosen.items() if key not in _FOLDER_KEYS}
    elif explicit.keys() & {"new_folder", "parent_folder_id"}:
        if explicit.get("new_folder", chosen.get("new_folder")) != chosen.get("new_folder"):
            chosen.pop("parent_folder_id", None)  # o pai pertence à intenção de pasta substituída
        if chosen.get("new_folder") or explicit.get("new_folder"):
            chosen.pop("remote_folder_id", None)
    chosen.update({key: explicit[key] for key in _FOLDER_KEYS if key in explicit})
    if chosen.get("new_folder") and not chosen.get("remote_folder_id") and chosen.get("remote_project_id"):
        folder = _created(state, "create_folder", {"project_id": chosen["remote_project_id"], "name": chosen["new_folder"], "parent_id": chosen.get("parent_folder_id") or "0"})
        if folder:
            chosen["remote_folder_id"] = folder.get("folder_id")
    return chosen


def _require_folder_in_new_project(options: dict[str, Any]) -> None:
    if options.get("new_project") and not options.get("remote_project_id") and "0" != (options.get("remote_folder_id") or "0"):
        raise SetupError("Projeto a criar ainda não tem pastas: use --new-folder NOME ou --remote-folder-id 0, ou informe --remote-project-id de um projeto existente para cancelar a criação pendente; nenhuma mutação remota executada.")
    if options.get("new_project") and not options.get("remote_project_id") and options.get("new_folder") and "0" != (options.get("parent_folder_id") or "0"):
        raise SetupError("Projeto a criar ainda não tem pastas: a nova pasta só pode ficar na raiz (--parent-folder-id 0 ou omitido); nenhuma mutação remota executada.")


def _restored(state: dict[str, Any], explicit: dict[str, Any]) -> dict[str, Any]:
    """Escolhas do journal ainda válidas nesta execução, já com a precedência explícita. Nome e workflowsDir
    ficam de fora: valem os do config atual (_root_defaults)."""
    return {**{key: value for key, value in state.get("choices", {}).items() if key not in _PROJECT_KEYS + _FOLDER_KEYS + _ROOT_CHOICES}, **_destination(state, explicit)}


def _root_defaults(root: Path, config: dict[str, Any], choices: dict[str, Any]) -> dict[str, str]:
    """Nome/workflowsDir quando não informados nesta execução: os do config; sem config, os da inicialização pendente no journal."""
    source = {"name": config.get("name"), "workflows_dir": config.get("workflowsDir")} if config.get("_configFile") else choices
    return {"name": str(source.get("name") or root.name), "workflows_dir": str(source.get("workflows_dir") or "n8n-workflows")}


_DISCARDABLE = ("create_project", "create_folder")
_STEP_WORDS = {"create_project": ("o projeto informado", "--remote-project-id do projeto"), "create_folder": ("a pasta informada", "--remote-folder-id da pasta")}


def _resolve_uncertain(path: Path, state: dict[str, Any], step: str, result: dict[str, Any], pending: list[str], *, same: bool) -> None:
    """ID existente informado pelo usuário para a criação incerta. Só o recurso com o nome da intenção (e, na pasta, o
    mesmo projeto e pai) a resolve, por decisão dele: o POST nunca é repetido, a mesma intenção passa a usar esse ID, a
    intenção fica para auditoria e novas criações voltam a ser permitidas. Outro recurso vale só como seleção."""
    previous = state["steps"][step]
    name = (previous.get("intent") or {}).get("name")
    given, option = _STEP_WORDS[step]
    if not same:
        pending.append(f"{step}: {given} não é o recurso {name!r} da criação incerta (mesmo nome{', projeto e pai' if step == 'create_folder' else ''} na listagem); "
                       f"vale só como seleção e a incerteza continua bloqueando novas criações desta etapa. Confira no n8n: se {name!r} existe, informe {option} "
                       f"com esse nome; se não foi criado, descarte a incerteza com {_discard_command(path, state, step)} no terminal.")
        return
    _step(path, state, step, _RESOLVED, intent=previous.get("intent"), result=result, uncertain_status=previous.get("status"))
    pending.append(f"{step}: criação incerta de {name!r} resolvida por decisão sua com {given}, de mesmo nome; a mesma intenção passa a usar esse ID, sem POST.")


def _discard_uncertain(state: dict[str, Any], steps: list[str]) -> list[str]:
    """--discard-uncertain: criação incerta que o usuário conferiu no n8n e não aconteceu. A etapa sai do journal (um novo
    POST volta a ser permitido, ainda com autorização do plano) e o registro fica em `discarded`, para auditoria."""
    notes = []
    for step in steps:
        record = state.setdefault("steps", {}).get(step) or {}
        if record.get("status") not in _UNCERTAIN:
            notes.append(f"{step}: nenhuma criação incerta para descartar; nada mudou.")
            continue
        state.setdefault("discarded", {}).setdefault(step, []).append(state["steps"].pop(step))
        notes.append(f"{step}: criação incerta de {(record.get('intent') or {}).get('name')!r} descartada por decisão sua (não criada no n8n); "
                     "o registro fica no journal para auditoria e uma nova criação volta a ser permitida.")
    return notes


def _apply_project_choice(state: dict[str, Any], explicit: dict[str, Any], options: dict[str, Any],
                          choice: dict[str, Any], *, origin: Any, resolving: bool, changed: bool) -> tuple[dict[str, Any], Any, bool]:
    """Update explicit project selection and recompute folder compatibility against journal origin."""
    if changed:
        if origin is None:
            origin = _origin(state, {**explicit, **choice})
        resolving = resolving or _resolving_uncertain_project(state, {**explicit, **choice})
    explicit.update(choice)
    updated = {**{key: value for key, value in options.items() if key not in _PROJECT_KEYS + _FOLDER_KEYS}, **_destination(state, explicit)}
    return updated, origin, resolving


def _folder_answer(options: dict[str, Any], selection: str, explicit: dict[str, Any]) -> dict[str, Any]:
    """Resposta de pasta no assistente: nova:NOME substitui a criação pendente; ID, 0 ou todas a cancelam."""
    from n8n_cloud.organization import resource_id
    if selection.startswith("nova:") and not selection[5:].strip():
        raise SetupError("Informe o nome da pasta após nova:; nenhuma mutação remota executada.")
    if selection.startswith("nova:"):
        if selection[5:].strip() != _norm(options.get("new_folder")) and "parent_folder_id" not in explicit:
            options.pop("parent_folder_id", None)  # o pai pertence à intenção de pasta substituída
        return {**options, "new_folder": selection[5:].strip(), "remote_folder_id": None}
    options = {key: value for key, value in options.items() if key not in {"new_folder", "parent_folder_id"}}
    return {**options, "remote_folder_id": None if selection == "todas" else resource_id(selection, label="folderId")}


def _checkpoint_mutation(path: Path, state: dict[str, Any], step: str, intent: dict[str, Any], action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    previous = state["steps"].get(step, {})
    if previous.get("status") in _UNCERTAIN:
        existing = "--remote-project-id do projeto" if step == "create_project" else "--remote-folder-id da pasta (no mesmo projeto e pai)"
        raise SetupError(f"{step}: resultado anterior incerto para {(previous.get('intent') or {}).get('name')!r}. Verifique no n8n: se foi criado, informe {existing} "
                         "com esse nome (o ID resolve a incerteza por decisão sua e libera novas criações); se não foi, descarte a incerteza com "
                         f"{_discard_command(path, state, step)} no terminal e retome. POST não será repetido.")
    confirmed = _created(state, step, intent, strict=True)
    if confirmed is not None:
        return confirmed
    if previous.get("status") in _SETTLED:
        # Nova intenção explícita: a criação confirmada (ou resolvida) segue reutilizável sem repetir o POST.
        state.setdefault("confirmed", {}).setdefault(step, []).append(previous)
    _step(path, state, step, "intent", intent=intent)
    try:
        result = action()
    except BaseException:
        _step(path, state, step, "unknown", intent=intent)
        raise
    safe = {key: result.get(key) for key in ("project_id", "folder_id", "resolved_project_id", "written", "partial", "state")}
    _step(path, state, step, "done" if result.get("written") and not result.get("partial") else "unknown", intent=intent, result=safe)
    if not result.get("written") or result.get("partial"):
        raise SetupError(f"{step}: resultado remoto incerto/parcial; verifique o recurso no n8n e retome com o ID dele (mesmo nome) ou, se ele não foi criado, "
                         f"com {_discard_command(path, state, step)} no terminal; a criação não é repetida automaticamente.")
    return safe


def _artifacts(root: Path, sync: dict[str, Any], *, indices: bool, examples: bool) -> dict[str, int]:
    """Only successful selected exports: compact metadata, no parameter values."""
    counts = {"indices": 0, "examples": 0, "preserved": 0}
    for item in sync.get("actions", []):
        if not item.get("written") or not item.get("to"):
            continue
        workflow = json.loads((root / item["to"]).read_text())
        safe = {"source": item["to"], "nodes": [{key: node[key] for key in ("name", "type", "typeVersion") if key in node} for node in workflow.get("nodes", [])]}
        identity = hashlib.sha256(item["to"].encode()).hexdigest()[:20]
        for kind, enabled in (("indices", indices), ("examples", examples)):
            if not enabled:
                continue
            target = root / ".n8n-agent" / kind / ("setup-" + identity + ".json")
            if target.exists():
                counts["preserved"] += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            _save(target, {**safe, "kind": "node_type_reference" if kind == "examples" else "workflow_index", "parameter_values": "omitted"})
            counts[kind] += 1
    return counts


def run_setup(options: dict[str, Any], *, interactive: bool = False, prompt: Callable[[str], str] = input,
              hidden: Callable[[str], str] = getpass.getpass, display: Callable[[str], None] = print,
              select: Callable[..., list[str]] | None = None) -> dict[str, Any]:
    """Shared CLI/MCP engine; dry-run performs no writes and no network requests."""
    options = dict(options)
    if float(options.get("timeout", 15)) <= 0:
        raise SetupError("timeout deve ser positivo.")
    for key in _PROJECT_KEYS + _FOLDER_KEYS:
        # Normalizado como no POST (strip); vazio (p. ex. cliente MCP) equivale a não informado.
        if isinstance(options.get(key), str):
            options[key] = options[key].strip()
            if not options[key]:
                options.pop(key)
    if isinstance(options.get("remote_project_id"), str) and options["remote_project_id"].casefold() in {"todos", "all"}:
        options["remote_project_id"] = "todos"
    discard = options.get("discard_uncertain") or []
    discard = [discard] if isinstance(discard, str) else discard
    if not isinstance(discard, list) or any(step not in _DISCARDABLE for step in discard):
        raise SetupError("--discard-uncertain aceita create_project ou create_folder (a etapa da criação incerta); nenhuma ação executada.")
    options["discard_uncertain"] = list(dict.fromkeys(discard))
    # Escolhas desta execução; journal/config só completam o que não foi informado.
    explicit = {key: value for key, value in options.items() if value is not None}
    for existing, new, label in (("remote_project_id", "new_project", "projeto"), ("remote_folder_id", "new_folder", "pasta")):
        if explicit.get(existing) and explicit.get(new):
            raise SetupError(f"Escolha --{existing.replace('_', '-')} ({label} existente) ou --{new.replace('_', '-')} (criação), não ambos; nenhuma ação executada.")
    if explicit.get("remote_project_id") == "todos" and (explicit.get("remote_folder_id") or explicit.get("new_folder")):
        raise SetupError("Filtro ou criação de pasta exige --remote-project-id específico (ID ou personal) ou --new-project; 'todos' opera em todos os projetos sem filtro de pasta.")
    if "instance" in explicit:
        explicit["instance"] = options["instance"] = _instance_name(explicit["instance"])
    root = detect_root(options.get("root"))
    if interactive:
        display(json.dumps({"root": str(root)}, ensure_ascii=False))
    config = load_project_config(root)
    profile = active_profile(config, options.get("profile"))
    if interactive:
        profile_items, global_instances = known_profiles(root, config, profile)
        if select is not None:
            opts, idx = profile_menu_options(profile_items, profile)
            note = "Perfis isolam conexões e escopo no mesmo projeto."
            if global_instances:
                note += f"\nInstâncias globais salvas no store: {', '.join(global_instances)} (usadas no passo de conexão)."
            picked = select("Profile deste repositório", opts, default_index=idx, note=note)[0]
            profile = _ask(prompt, "Nome do novo profile", profile) if picked == "__custom__" else picked
        else:
            display(json.dumps({"profiles": profile_items, "global_instances": global_instances}, ensure_ascii=False))
            profile = resolve_profile_answer(_ask(prompt, "Profile", profile), profile_items, profile)
    journal_file = root / ".n8n-agent" / "state" / "setup" / (hashlib.sha256(profile.encode()).hexdigest()[:20] + ".json")
    choices: dict[str, Any] = {}
    if journal_file.exists():
        try:
            # IDs confirmados retomam a mesma criação sem repetir; nova intenção explícita descarta IDs obsoletos.
            journal_state = json.loads(journal_file.read_text())
            _discard_uncertain(journal_state, options["discard_uncertain"])  # só em memória: a mesma visão que o journal terá sob o lock
            options = {**_restored(journal_state, explicit), **explicit}
            choices = dict(journal_state.get("choices", {}))
        except (ValueError, OSError, AttributeError, TypeError):
            raise SetupError("Journal inválido; inspecione .n8n-agent/state/setup antes de retomar.") from None
    _require_folder_in_new_project(options)
    if not profile or any(ord(c) < 32 for c in profile):
        raise SetupError("Profile inválido.")
    # Nome e workflowsDir são do config do root, compartilhado entre profiles: só mudam quando informados nesta
    # execução (ou respondidos com outro valor no assistente); o padrão é o config atual, relido sob o lock.
    defaults = _root_defaults(root, config, choices)
    if interactive:
        for key, label in (("name", "Nome do projeto"), ("workflows_dir", "Diretório de workflows")):
            shown = str(options.get(key) or defaults[key])
            answer = _ask(prompt, label, shown)
            if options.get(key) or answer != shown:
                options[key] = answer
        if options.get("local_only") is None:
            if select is not None:
                options["local_only"] = select("Modo de operação", mode_menu_options(), default_index=0)[0] != "conectado"
            else:
                options["local_only"] = resolve_mode_answer(_ask(prompt, "Modo (local-only/conectado)", "local-only")) != "conectado"
    if options.get("local_only") is None and not options.get("dry_run"):
        raise SetupError("Escolha --local-only ou --connected (ou local_only no config JSON).")
    imposed_local = is_local_only(root)
    local = imposed_local or bool(options.get("local_only"))
    _path_relative(root, str(options.get("workflows_dir") or defaults["workflows_dir"]))  # recusa antes de qualquer escrita
    if options.get("workflows_dir"):
        options["workflows_dir"] = _path_relative(root, str(options["workflows_dir"]))
    if options.get("api_key_inline"):
        raise SetupError("Não passe chaves na linha de comando. Use --api-key-stdin, N8N_API_KEY ou o store pessoal.")
    clients = options.get("clients") or []
    if isinstance(clients, str):
        clients = [part.strip() for part in clients.split(",") if part.strip()]
    options["clients"] = list(dict.fromkeys(clients))
    if any(client not in CLIENTS for client in options["clients"]):
        raise SetupError("Cliente inválido; escolha codex, claude, gemini ou copilot.")
    if not local:
        _refuse_versioned_secret(root, profile)
    if not local and not interactive:
        # Instância validada antes de qualquer escrita (também no dry-run); no assistente, depois da escolha.
        options["instance"] = (_instance_plan(root, profile, options, explicit) or {}).get("instance")
    if options.get("dry_run"):
        return {"status": "planned", "dry_run": True, "dry_run_kind": "local_read_only", "plan": _public_plan(options, root, profile, local), "ready": False, "pending": ["Aplicar setup e validar conexão/cliente."], "next_commands": ["n8n-agent project setup --help"]}
    result: dict[str, Any] = {"root": str(root), "profile": profile, "local_only": local, "status": "pending", "ready": False, "pending": [], "next_commands": []}
    if imposed_local and options.get("local_only") is False:
        result["pending"].append("Conexão bloqueada pelo modo local-only existente/ambiente/sessão; setup preservou o bloqueio.")
    with _journal(root, profile) as (journal_path, state):
        result["journal"] = str(journal_path)
        if options["discard_uncertain"]:  # decisão do usuário (CLI), antes de restaurar escolhas e planejar POSTs
            result["pending"] += _discard_uncertain(state, options["discard_uncertain"])
            _save(journal_path, state)
        # Persist only public choices. Keys/tokens/host never enter the journal.
        public_choices = {key: options[key] for key in ("name", "workflows_dir", "local_only", "bootstrap", "clients", "remote_project_id", "remote_folder_id", "new_project", "new_folder", "parent_folder_id", "tags", "workflow_ids", "name_regex", "allow_all_scope", "indices", "examples", "native") if key in options and options[key] is not None}
        # Projeto das pastas restauradas quando esta execução troca o projeto; conferido após resolver o alias personal.
        origin = _origin(state, explicit)
        resolving_project = _resolving_uncertain_project(state, explicit)  # conferido com a listagem: outro projeto é troca
        saved = _restored(state, explicit)
        options = {**saved, **options}
        try:
            # Arquivos do root são compartilhados entre profiles: relidos e gravados sob o lock do root, em
            # seções curtas sem rede nem prompts. Sem o lock, esta execução não grava nada, nem o journal.
            with root_lock(root):
                current = load_project_config(root)  # relido sob o lock: outro profile pode ter mudado nome/workflowsDir
                defaults = _root_defaults(root, current, state.get("choices", {}))
                state["choices"] = {**saved, **public_choices}
                if not current.get("_configFile"):  # inicialização pendente retoma com as mesmas escolhas
                    state["choices"].update({key: options.get(key) or defaults[key] for key in _ROOT_CHOICES})
                _save(journal_path, state)
                _step(journal_path, state, "prepare", "intent")
                workflows_dir = _path_relative(root, str(options.get("workflows_dir") or defaults["workflows_dir"]))
                if not current.get("_configFile"):
                    init_args = project_init.build_parser().parse_args(["--root", str(root), "--name", str(options.get("name") or defaults["name"]), "--profile", profile, "--workflows-dir", workflows_dir, "--with-context"])
                    project_init.collect_payload(init_args)
                elif workflows_dir != _path_relative(root, defaults["workflows_dir"]):
                    raise SetupError("Repo existente tem outro workflowsDir; altere project config explicitamente antes do setup.")
                # Recover initialization interrupted after config creation, preserving every existing file.
                (root / workflows_dir).mkdir(parents=True, exist_ok=True)
                project_init._install_context(root, force=False, written=[], skipped=[])
                project_init._write_text(root / "scripts" / "README.md", project_init._scripts_readme(), force=False, written=[], skipped=[])
                if not (root / ".n8n-agent" / "cloud-scope.json").exists():
                    write_cloud_scope(root, load_cloud_scope(root)["scope"])
                if local:
                    write_mode(root, local_only=True, reason="project setup local-only")
                _step(journal_path, state, "prepare", "done")
                path = find_project_config(root)
                raw = json.loads(path.read_text())
                previous_profiles = set(raw.get("profiles", {}))
                profile_data = raw.setdefault("profiles", {}).setdefault(profile, {})
                # Só um nome informado nesta execução muda o config; o de execuções antigas não volta.
                changed_name = bool(options.get("name")) and options["name"] != raw.get("name")
                if changed_name:
                    raw["name"] = options["name"]
                # Adding a profile does not activate it or replace another profile.
                if profile not in previous_profiles or changed_name:
                    _step(journal_path, state, "profile", "intent")
                    _save(path, raw)
                    _step(journal_path, state, "profile", "done")
            client = None
            report = None
            if not local:
                if secret_store_path().resolve().is_relative_to(root.resolve()):
                    raise SetupError("O store pessoal precisa ficar fora do root; ajuste XDG_CONFIG_HOME antes de conectar.")
                credentials = _credentials(root, profile)  # só o modo conectado usa o store pessoal
                direct = interactive and _ask_instance(prompt, hidden, display, root, profile, options, explicit, select=select)
                connection = None if direct else _instance_plan(root, profile, options, explicit, obtain_key=True)
                options["instance"] = connection and connection["instance"]
                if connection:
                    # Instância global: host/chave dela (ou desta execução, ao criar), nunca perguntados de novo.
                    host, key = connection["host"], connection["api_key"]
                else:
                    # Validada antes da rede e de gravar credenciais: chave salva só para o host do próprio registro.
                    options["_journal_host"] = state.get("remote_host")  # --rotated-key só decide no host registrado no journal
                    host, key = _direct_connection(root, profile, options, credentials, interactive=interactive, prompt=prompt, hidden=hidden)
                # Explicit host/key come from memory/store, never CLI output or journal.
                args = argparse.Namespace(root=str(root), profile=profile, host=host, api_key=str(key), timeout=options.get("timeout", 15), verbose=False, allow_cloud=False)
                client = build_client(args)
                try:
                    client.get("/workflows", params={"limit": 1, "excludePinnedData": "true"})
                except Exception:
                    raise SetupError("Teste REST falhou; confira host, API key e scopes. Conteúdo da resposta omitido.") from None
                identity = hashlib.sha256(json.dumps([host, str(key)]).encode()).hexdigest()
                host_fingerprint = hashlib.sha256(json.dumps(["host", host]).encode()).hexdigest()
                if state.get("remote_identity") not in {None, identity}:
                    # Rotação confirmada pelo usuário: outra chave no mesmo host registrado (fingerprint, nunca o host em texto).
                    if not options.get("rotated_key"):
                        # A dica repete as opções de conexão desta execução: sem elas, a chave antiga do store passaria no lugar da nova.
                        rerun = (f"n8n-agent project setup --root {shlex.quote(str(root))} --profile {shlex.quote(profile)}" + (f" --host {shlex.quote(host)}" if explicit.get("host") else "")
                                 + (" --api-key-stdin" if options.get("api_key") else "") + (" --non-interactive --connected" if not interactive else "") + " --rotated-key")
                        rerun = ("printf '%s' \"$CHAVE_N8N\" | " + rerun) if options.get("api_key") else rerun
                        raise SetupError("A conexão REST difere do journal; use outro profile para outro host/credencial. IDs e autorizações anteriores não serão reutilizados. "
                                         f"Se só a chave mudou (rotação no mesmo host e na mesma conta), confirme no terminal repetindo o mesmo comando com --rotated-key: `{rerun}`"
                                         + (" (com a chave nova em CHAVE_N8N)." if options.get("api_key") else "."))
                    if state.get("remote_host") != host_fingerprint:
                        raise SetupError("A conexão REST difere do journal e o host não é o registrado nele (ou o journal não registra o host): --rotated-key só vale para outra chave no mesmo host. "
                                         "Use outro profile para outro host; IDs e autorizações anteriores não serão reutilizados.")
                    result["pending"].append("Rotação de chave confirmada (--rotated-key): mesmo host do journal; IDs e autorizações anteriores seguem valendo para este profile.")
                elif options.get("rotated_key") and state.get("remote_identity") == identity:
                    result["pending"].append("--rotated-key informado, mas nada foi rotacionado: a conexão usada é a mesma do journal. Informe a chave nova nesta execução "
                                             "(--api-key-stdin, N8N_HOST+N8N_API_KEY ou a pergunta oculta do assistente) junto com --rotated-key.")
                _step(journal_path, state, "credentials", "intent")
                if connection:
                    with secret_store_lock():  # relê sob o lock: outra execução pode ter criado ou alterado a instância
                        try:
                            current = _instance_plan(root, profile, options, explicit)
                        except SetupError:
                            current = None
                        # Por comando compara a referência (sem executá-lo de novo); em texto compara a chave.
                        same = bool(current) and (current["instance"], current["host"], current.get("command")) == (connection["instance"], host, connection.get("command")) \
                            and (bool(connection.get("command")) or current["api_key"] == key)
                        if not same:
                            raise SetupError("A instância global mudou durante o setup (outra execução a criou ou alterou); nada foi vinculado e o store pessoal não foi alterado. Confira-a com n8n-agent project credentials list --instances e execute novamente.")
                        link_instance(root, profile=profile, instance=current["instance"], host=host, api_key=key)
                    # O journal guarda só o nome público da instância, já validada com esta identidade.
                    state["choices"]["instance"] = current["instance"]
                    result["instance"] = {"name": current["instance"], "created": current["created"]}
                else:
                    if not options.pop("_key_by_command", False):  # chave por comando nunca vira texto no store
                        set_project_credentials(root, profile=profile, host=host, api_key=str(key))
                        if options.get("_replaced_command"):
                            result["pending"].append("O comando de segredo salvo deste profile foi substituído pela chave do ambiente, agora em texto no store pessoal. Para voltar à "
                                                     f"referência por comando, use `n8n-agent project credentials --root {shlex.quote(str(root))} set --profile {shlex.quote(profile)} "
                                                     f"--host {shlex.quote(host)} --api-key-command \"COMANDO\"`.")
                    state["choices"].pop("instance", None)
                # Identidade só depois de salvar/vincular: uma recusa acima não prende o profile a uma conexão não usada.
                state["remote_identity"], state["remote_host"] = identity, host_fingerprint
                _step(journal_path, state, "credentials", "done")
                from common.capabilities import discover_capabilities
                from n8n_cloud.organization import list_projects, list_folders, resolve_personal_project_id, project_mutation, folder_mutation, resource_id
                report = discover_capabilities(client, root=root, profile=profile)
                result["rest"] = {"authenticated": True, "discovery_status": report.get("status")}
                projects = list_projects(client)
                result["projects"] = projects
                saved_remote = profile_data.get("remote") if isinstance(profile_data.get("remote"), dict) else {}
                saved_project = saved_remote.get("projectId") or ("todos" if "projectId" in saved_remote else None)
                if interactive:
                    if select is None:
                        display(json.dumps({"projects": projects}, ensure_ascii=False))
                    if not any(explicit.get(key) for key in _PROJECT_KEYS):
                        # A resposta é escolha desta execução: o padrão retoma, todos abre para todos os projetos, novo:NOME substitui.
                        current = options.get("remote_project_id") or ("novo:" + options["new_project"] if options.get("new_project") else saved_project or "todos")
                        if select is not None:
                            opts, idx = project_menu_options(projects, str(current) if not options.get("new_project") else None)
                            note = (
                                f"Listagem de projetos indisponível ({projects.get('status')}); 'todos' funciona sem restringir a 1 ID."
                                if projects.get("status") != "available"
                                else "Escolha um projeto, 'todos' para todos acessíveis, ou crie um novo."
                            )
                            picked = select("Projeto remoto no n8n", opts, default_index=idx, note=note)[0]
                            if picked == "__new_project__":
                                selected = "novo:" + _ask(prompt, "Nome do novo projeto")
                            elif picked == "__custom_id__":
                                display("Onde achar o ID real: URL .../projects/<ID>/workflows ou `n8n-agent cloud api GET /workflows --param limit=5` (shared[].projectId).")
                                selected = _ask(prompt, "ID real do projeto no n8n")
                            else:
                                selected = picked
                        else:
                            selected = resolve_project_answer(_ask(prompt, "Projeto: ID, personal, todos ou novo:NOME", str(current)), projects)
                        if selected.startswith("novo:") and not selected[5:].strip():
                            raise SetupError("Informe o nome do projeto após novo:; nenhuma mutação remota executada.")
                        choice = {"new_project": selected[5:].strip()} if selected.startswith("novo:") else {"remote_project_id": selected}
                        options, origin, resolving_project = _apply_project_choice(
                            state, explicit, options, choice, origin=origin, resolving=resolving_project, changed=selected != str(current)
                        )
                # A seleção do profile só vale como fallback sem criação de projeto pendente; sem seleção, usa 'todos'.
                project = options.get("remote_project_id") or (None if options.get("new_project") else saved_project or "todos")
                existing_remote = saved_remote
                if "remote_folder_id" not in options and not options.get("new_folder") and not options.get("new_project") and project == existing_remote.get("projectId"):
                    options["remote_folder_id"] = existing_remote.get("folderId")
                if options.get("new_project") and not project:
                    if interactive:
                        # Projeto a criar ainda não tem pastas: só uma pasta nova na raiz dele ou a própria raiz.
                        current = "nova:" + options["new_folder"] if options.get("new_folder") else options.get("remote_folder_id") or ""
                        selection = _ask(prompt, "Pasta no projeto novo: nova:NOME ou 0 (raiz)", current)
                        if selection != current:
                            options = _folder_answer(options, selection, explicit)
                    # All creates share the final explicit plan/authorization below.
                    _require_folder_in_new_project(options)
                elif project == "todos":
                    if options.get("remote_folder_id") or options.get("new_folder"):
                        raise SetupError("Filtro ou criação de pasta exige --remote-project-id específico (ID ou personal) ou --new-project; 'todos' opera em todos os projetos sem filtro de pasta.")
                    options["remote_project_id"] = "todos"
                if project and project != "todos":
                    project = chosen_project = resource_id(project, label="remote projectId")
                    folders = list_folders(client, project)
                    result["folders"] = folders
                    if not folders.get("complete"):
                        if interactive and project == "personal" and folders.get("status") == "not_found":
                            if select is not None:
                                picked = select(
                                    "Alias 'personal' retornou 404 na listagem de pastas",
                                    personal_404_menu_options(),
                                    note="Esta versão do n8n exige o ID real em GET /projects/{id}/folders.",
                                )[0]
                                if picked == "todos":
                                    replacement = "todos"
                                elif picked == "__custom_id__":
                                    display("Onde achar o ID real: URL .../projects/<ID>/workflows ou `n8n-agent cloud api GET /workflows --param limit=5` (shared[].projectId).")
                                    replacement = _ask(prompt, "ID real do projeto no n8n")
                                else:
                                    replacement = ""
                            else:
                                display(json.dumps({"folders": folders}, ensure_ascii=False))
                                replacement = _ask(prompt, "ID real do projeto (ou 'todos' para todos; vazio mantém personal sem pastas)")
                            if replacement.casefold() == "todos":
                                project = "todos"
                                options, origin, resolving_project = _apply_project_choice(
                                    state, explicit, options, {"remote_project_id": "todos"}, origin=origin, resolving=resolving_project, changed=True
                                )
                            elif replacement and replacement != "personal":
                                project = chosen_project = resource_id(replacement, label="remote projectId")
                                options, origin, resolving_project = _apply_project_choice(
                                    state, explicit, options, {"remote_project_id": project}, origin=origin, resolving=resolving_project, changed=True
                                )
                                folders = list_folders(client, project)
                                result["folders"] = folders
                    if project != "todos" and not folders.get("complete"):
                        can_skip_personal_folders = (
                            project == "personal"
                            and folders.get("status") == "not_found"
                            and not options.get("new_folder")
                            and options.get("remote_folder_id") in {None, "0"}
                            and (options.get("bootstrap") != "pull" or interactive)
                            and not (explicit.get("remote_folder_id") and state["steps"].get("create_folder", {}).get("status") in _UNCERTAIN)
                        )
                        if not can_skip_personal_folders:
                            diagnostic = folders.get("diagnostic")
                            if diagnostic:
                                raise SetupError(f"Catálogo de pastas incompleto ({folders.get('status')}); {diagnostic}")
                            raise SetupError("Catálogo de pastas incompleto; seleção não comprovada. Confira scopes/capacidades e retome.")
                        result["pending"].append(
                            "GET /projects/personal/folders retornou 404 nesta instância; "
                            "seleção/criação de pastas e pull exigem o ID real em --remote-project-id."
                        )
                    if project == "personal":
                        resolved = resolve_personal_project_id(folders)
                        if resolved:
                            project = resolved
                        elif options.get("bootstrap") == "pull" and not options.get("new_folder") and not interactive:
                            raise SetupError("Árvore personal vazia: informe ID real em --remote-project-id; ou solicite explicitamente --new-folder e revise sua criação. Nenhum recurso foi criado para obter identidade.")
                    options["remote_project_id"] = project
                    if project != "todos":
                        uncertain_step = state["steps"].get("create_project", {})
                        if explicit.get("remote_project_id") == chosen_project and uncertain_step.get("status") in _UNCERTAIN:
                            # ID informado nesta execução: só o projeto visível na listagem com o nome da intenção resolve a incerteza.
                            name = (uncertain_step.get("intent") or {}).get("name")
                            listed = next((item for item in projects.get("data", []) if str(item.get("id")) == chosen_project), {})
                            same = bool(listed and name) and _norm(listed.get("name")) == _norm(name)
                            _resolve_uncertain(journal_path, state, "create_project", {"project_id": chosen_project}, result["pending"], same=same)
                            if not same and resolving_project and not explicit.keys() & set(_FOLDER_KEYS) and any(options.get(key) for key in _FOLDER_KEYS):
                                # Outro projeto, não o da criação incerta: a pasta planejada para o projeto novo não vai para ele.
                                options = {key: value for key, value in options.items() if key not in _FOLDER_KEYS}
                                result["pending"].append("A troca de projeto descartou a pasta (seleção ou criação) do projeto anterior; informe --remote-folder-id ou --new-folder para usar uma pasta neste projeto.")
                        if origin is not None and origin != project and not explicit.keys() & set(_FOLDER_KEYS) and any(options.get(key) for key in _FOLDER_KEYS):
                            # Troca explícita (inclusive alias personal resolvido para outro ID): a pasta anterior não acompanha.
                            options = {key: value for key, value in options.items() if key not in _FOLDER_KEYS}
                            result["pending"].append("A troca de projeto descartou a pasta (seleção ou criação) do projeto anterior; informe --remote-folder-id ou --new-folder para usar uma pasta neste projeto.")
                        given_folder = explicit.get("remote_folder_id")  # ID de pasta informado nesta execução
                        if interactive and folders.get("complete"):
                            if select is not None:
                                folder_opts, folder_idx = folder_menu_options(folders["data"], options.get("remote_folder_id"))
                                picked = select("Pasta no projeto", folder_opts, default_index=folder_idx, note="Na UI do n8n, a pasta aparece em .../folders/<ID>.")[0]
                                selection = ("nova:" + _ask(prompt, "Nome da nova pasta")) if picked == "__new_folder__" else picked
                                current = options.get("remote_folder_id") or ("nova:" + options["new_folder"] if options.get("new_folder") else "todas")
                            else:
                                display(json.dumps({"folders": folders}, ensure_ascii=False))
                                ordered = order_folders(folders["data"])
                                current = options.get("remote_folder_id") or ("nova:" + options["new_folder"] if options.get("new_folder") else "todas")
                                selection = resolve_folder_answer(_ask(prompt, "Pasta: ID, 0 (raiz), todas ou nova:NOME", str(current)), ordered)
                            options = _folder_answer(options, selection, explicit)
                            if selection != str(current):
                                given_folder = options.get("remote_folder_id")
                        if options.get("new_folder") and not options.get("remote_folder_id") and (created := _created(state, "create_folder", {"project_id": project, "name": options["new_folder"], "parent_id": options.get("parent_folder_id") or "0"})):
                            options["remote_folder_id"] = created.get("folder_id")  # mesma pasta confirmada, p. ex. alias personal já resolvido
                        folder_id = options.get("remote_folder_id")
                        if folder_id and folder_id != "0" and not any(str(f["id"]) == str(folder_id) for f in folders["data"]):
                            raise SetupError("Pasta selecionada não pertence ao projeto; confira --remote-folder-id.")
                        uncertain_step = state["steps"].get("create_folder", {})
                        if given_folder and given_folder == folder_id and uncertain_step.get("status") in _UNCERTAIN:
                            # Pasta informada nesta execução: só a de mesmo nome e pai, no projeto da criação incerta, resolve a incerteza
                            # (criação pelo alias personal: também pelo ID real do projeto pessoal, comprovado pelo homeProject da pasta).
                            intent = uncertain_step.get("intent") or {}
                            item = next((f for f in folders["data"] if str(f["id"]) == str(folder_id)), {}) if folder_id != "0" else {}
                            home = item.get("homeProject") or {}
                            in_project = intent.get("project_id") in {chosen_project, project} or (intent.get("project_id") == "personal" and home.get("type") == "personal" and str(home.get("id")) == project)
                            parent = str(item.get("parentFolderId") or (item.get("parentFolder") or {}).get("id") or "0")
                            _resolve_uncertain(journal_path, state, "create_folder", {"folder_id": folder_id, **({"resolved_project_id": project} if intent.get("project_id") != project else {})},
                                               result["pending"], same=bool(item and intent.get("name")) and in_project and _norm(item.get("name")) == _norm(intent.get("name")) and parent == intent.get("parent_id", "0"))
                if interactive:
                    if select is not None:
                        boot_opts = bootstrap_menu_options(project == "todos")
                        boot_idx = 0 if (options.get("bootstrap") or "empty") == "empty" else 1
                        options["bootstrap"] = select("Conteúdo inicial dos workflows", boot_opts, default_index=boot_idx)[0]
                        if not any(options.get(k) for k in ("tags", "workflow_ids", "name_regex", "allow_all_scope")):
                            prior_scope = load_cloud_scope(root)["scope"]
                            scope_opts = scope_menu_options(prior_scope)
                            scope_choice = select(
                                "Escopo cloud (.n8n-agent/cloud-scope.json)",
                                scope_opts,
                                default_index=0,
                                note="Define quais workflows `cloud list/status/pull --scope` enxergam por padrão.",
                            )[0]
                            if scope_choice == "tags":
                                raw_tags = _ask(prompt, "Tags do escopo separadas por vírgula")
                                if raw_tags:
                                    options["tags"] = [t.strip() for t in raw_tags.split(",") if t.strip()]
                            elif scope_choice == "regex":
                                regex = _ask(prompt, "Regex no nome do workflow (ex.: ^\\[PROD\\]|cliente-)")
                                if regex:
                                    options["name_regex"] = regex
                            elif scope_choice == "ids":
                                raw_ids = _ask(prompt, "Workflow IDs separados por vírgula")
                                if raw_ids:
                                    options["workflow_ids"] = [i.strip() for i in raw_ids.split(",") if i.strip()]
                            elif scope_choice == "all":
                                options["allow_all_scope"] = True
                    else:
                        display(json.dumps({"bootstrap_options": ["empty", "pull"], "all_projects": project == "todos"}, ensure_ascii=False))
                        options["bootstrap"] = resolve_bootstrap_answer(_ask(prompt, "Conteúdo inicial (empty/pull)", options.get("bootstrap") or "empty"))
                        if options["bootstrap"] == "pull" and not any(options.get(k) for k in ("tags", "workflow_ids", "name_regex", "allow_all_scope")):
                            tags = _ask(prompt, "Tags do escopo separadas por vírgula (vazio preserva escopo atual)")
                            if tags:
                                options["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
                            else:
                                prior_scope = load_cloud_scope(root)["scope"]
                                has_manifest = prior_scope.get("mode") == "manifest" and any(prior_scope.get(k) for k in ("tags", "workflowIds", "nameRegex"))
                                if not has_manifest and _yes(prompt, "Nenhum filtro definido; puxar todos os workflows acessíveis (allow-all-scope)?"):
                                    options["allow_all_scope"] = True
                if interactive and project == "personal" and options.get("bootstrap") == "pull" and not options.get("new_folder"):
                    identity = _ask(prompt, "ID real pessoal para pull (árvore vazia não prova identidade; vazio adia pull)")
                    if identity:
                        project = resource_id(identity, label="remote projectId")
                        options["remote_project_id"] = project
                        folders = list_folders(client, project)
                        result["folders"] = folders
                        if not folders.get("complete"):
                            raise SetupError("ID informado não permitiu confirmar pastas; confira scopes e ID real.")
                if options.get("bootstrap") not in {None, "empty", "pull"}:
                    raise SetupError("bootstrap exige empty ou pull.")
                state["choices"].update({key: options[key] for key in ("bootstrap", "remote_project_id", "remote_folder_id", "new_project", "new_folder", "parent_folder_id", "tags", "workflow_ids", "name_regex", "allow_all_scope") if key in options and (options[key] is not None or key == "remote_folder_id")})
                for key in _PROJECT_KEYS + _FOLDER_KEYS:  # seleção substituída não volta na retomada
                    if options.get(key) is None and (key != "remote_folder_id" or key not in options):
                        state["choices"].pop(key, None)
                _save(journal_path, state)
                plan = _public_plan(options, root, profile, local)
                result["plan"] = plan
                display(json.dumps({"setup_plan": plan}, ensure_ascii=False))
                # Authorization survives cancellation only for the same concrete intent.
                authorized_intent = {key: options.get(key) for key in ("new_project", "new_folder", "parent_folder_id", "bootstrap", "tags", "workflow_ids", "name_regex", "allow_all_scope")}
                for field, step, identity, pending in (("remote_project_id", "create_project", "project_id", "new_project"), ("remote_folder_id", "create_folder", "folder_id", "new_folder")):
                    # Só o ID criado pelo setup para a MESMA intenção pendente equivale a ela (pendente → criado mantém a chave);
                    # outro recurso criado antes, ou o ID informado pelo usuário para uma criação incerta, entra pelo próprio ID
                    # e exige nova autorização.
                    intent = {"name": options.get(pending)} if step == "create_project" else {"project_id": options.get("remote_project_id"), "name": options.get(pending), "parent_id": options.get("parent_folder_id") or "0"}
                    same = options.get(pending) and (_created(state, step, intent, statuses={"done"}) or {}).get(identity)
                    authorized_intent[field] = "created:" + step if (options.get(field) and options.get(field) == same) or (not options.get(field) and options.get(pending)) else options.get(field)
                if not any(options.get(k) for k in ("tags", "workflow_ids", "name_regex", "allow_all_scope")):
                    authorized_intent["existing_scope"] = load_cloud_scope(root)["scope"]
                authorization_key = hashlib.sha256(json.dumps(authorized_intent, sort_keys=True).encode()).hexdigest()
                if authorization_key in state.get("authorized_plans", []) or bool(options.get("apply_remote")):
                    authorized = True
                elif interactive and bool(plan["remote"]):
                    if select is not None:
                        authorized = select(
                            "Autoriza as ações remotas deste plano?",
                            [MenuOption("sim", "sim — aplicar agora", "executa criações/pull listados"), MenuOption("nao", "não — pausar e revisar depois", "nenhuma mutação remota enviada")],
                            default_index=0,
                        )[0] == "sim"
                    else:
                        authorized = _yes(prompt, "Autoriza as ações remotas deste plano?")
                else:
                    authorized = False
                if authorized and authorization_key not in state.get("authorized_plans", []):
                    state.setdefault("authorized_plans", []).append(authorization_key)
                    _save(journal_path, state)
                if plan["remote"] and not authorized:
                    result["pending"].append("Plano remoto pendente de autorização: retome com --apply-remote após revisar.")
                    result["status"] = "awaiting_authorization"
                    result["doctor"] = diagnose(root, profile=profile, online=False, native=False, timeout=options.get("timeout", 15))
                    result["next_commands"] = [f"n8n-agent project setup --root {str(root)!r} --profile {profile!r} --non-interactive --apply-remote"]
                    return result
                if options.get("bootstrap") == "pull":
                    if project == "todos" and load_project_config(root).get("sync", {}).get("layout") == "remote_tree":
                        raise SetupError("Layout remote_tree exige projeto remoto específico (--remote-project-id ID ou personal com pastas); use layout 'flat' ou informe o ID do projeto.")
                    prior_scope = load_cloud_scope(root)["scope"]
                    selected_scope = any(options.get(k) for k in ("tags", "workflow_ids", "name_regex")) or (prior_scope.get("mode") == "manifest" and any(prior_scope.get(k) for k in ("tags", "workflowIds", "nameRegex")))
                    if not selected_scope and not options.get("allow_all_scope"):
                        raise SetupError("Pull exige escopo explícito (--tag/--workflow-id/--name-regex ou manifesto existente); usar todo o projeto exige --allow-all-scope. Nenhuma criação executada.")
                if options.get("new_project") and not project:
                    from n8n_cloud.organization import require_operation, resource_name
                    _require_folder_in_new_project(options)
                    try:
                        resource_name(options["new_project"])
                        require_operation(report, "POST", "/projects")
                        if options.get("new_folder") and not options.get("remote_folder_id"):
                            resource_name(options["new_folder"], folder=True)  # pasta do mesmo plano validada antes do primeiro POST
                    except ValueError:
                        raise SetupError("Criação de projeto/pasta não comprovada: confira nomes e capacidade POST /projects; nenhuma mutação enviada.") from None
                    if options.get("new_folder") and not options.get("remote_folder_id") and state["steps"].get("create_folder", {}).get("status") in _UNCERTAIN:
                        # Não aplicar o plano pela metade: a pasta seria bloqueada depois de o projeto já existir.
                        raise SetupError("create_folder: há criação de pasta anterior com resultado incerto neste profile, e o POST de pasta não será repetido. Verifique no n8n e resolva-a antes: se a pasta existe, execute com --remote-project-id do projeto dela e --remote-folder-id da pasta de mesmo nome (o ID resolve a incerteza por decisão sua); se não foi criada, descarte-a com " + _discard_command(journal_path, state, "create_folder") + " no terminal. Depois repita o projeto novo, ou use outro profile. Nenhuma mutação enviada; o projeto não foi criado.")
                    created = _checkpoint_mutation(journal_path, state, "create_project", {"name": options["new_project"]}, lambda: project_mutation(client, report, "create", name=options["new_project"], write=True))
                    project = created["project_id"]
                if options.get("new_folder") and not options.get("remote_folder_id"):
                    from n8n_cloud.organization import require_operation, resource_name
                    try:
                        resource_name(options["new_folder"], folder=True)
                        resource_id(options.get("parent_folder_id") or "0", label="parentFolderId")
                        require_operation(report, "POST", f"/projects/{project}/folders")
                    except ValueError:
                        raise SetupError("Criação de pasta não comprovada: confira nome, parentFolderId e capacidade pública; nenhuma mutação enviada.") from None
                    created = _checkpoint_mutation(journal_path, state, "create_folder", {"project_id": project, "name": options["new_folder"], "parent_id": options.get("parent_folder_id") or "0"}, lambda: folder_mutation(client, report, "create", project_id=project, name=options["new_folder"], parent_id=options.get("parent_folder_id"), write=True))
                    options["remote_folder_id"] = created["folder_id"]
                    if project == "personal":
                        project = created.get("resolved_project_id") or project
                persisted_project = None if project == "todos" else project
                result["resolved_project_id"] = persisted_project if persisted_project != "personal" else None
                if persisted_project == "personal":
                    result["pending"].append("ID real pessoal não comprovado; informe --remote-project-id antes de filtrar/puxar workflows.")
                elif persisted_project is None and not options.get("new_project"):
                    result["remote_scope_mode"] = "all_projects"
                prior_selectors = existing_remote if persisted_project == existing_remote.get("projectId") else {}
                selectors = {
                    "projectId": persisted_project,
                    "folderId": None if persisted_project is None else options.get("remote_folder_id"),
                    "recursive": options.get("recursive", prior_selectors.get("recursive", True)),
                    "archived": options.get("archived", prior_selectors.get("archived", "exclude")),
                }
                with root_lock(root):  # relê o config e altera só os seletores deste profile
                    raw = json.loads(path.read_text())
                    raw.setdefault("profiles", {}).setdefault(profile, {})["remote"] = selectors
                    _step(journal_path, state, "scope", "intent")
                    _save(path, raw)
                    scope = load_cloud_scope(root)["scope"]
                    explicit_scope = any(options.get(k) for k in ("tags", "workflow_ids", "name_regex", "allow_all_scope"))
                    if explicit_scope:
                        scope = {"mode": "all" if options.get("allow_all_scope") else "manifest", "tags": options.get("tags") or [], "workflowIds": options.get("workflow_ids") or [], "nameRegex": options.get("name_regex"), "includeInactive": True}
                        write_cloud_scope(root, scope)
                    _step(journal_path, state, "scope", "done")
                if options.get("bootstrap") == "pull" and persisted_project != "personal":
                    if persisted_project is None:
                        from common.export_safety import ExportSafetyError
                        from n8n_cloud.pull import pull_selected_scope
                        try:
                            sync_plan = pull_selected_scope(client, root, profile=profile, allow_all_scope=bool(options.get("allow_all_scope")), dry_run=True, max_results=10000)
                            result["sync_plan"] = json.loads(json.dumps(sync_plan, ensure_ascii=False, default=str))
                            display(json.dumps({"sync_plan": result["sync_plan"]}, ensure_ascii=False))
                            _step(journal_path, state, "pull", "intent")
                            pulled = pull_selected_scope(client, root, profile=profile, allow_all_scope=bool(options.get("allow_all_scope")), dry_run=False, max_results=10000)
                        except ExportSafetyError:
                            raise SetupError("Pull bloqueado por segurança: workflow contém possível segredo inline (use referências de credencial/env). Nenhum arquivo gravado.") from None
                        actions = [
                            {
                                "id": str((item.get("workflow") or {}).get("id") or ""),
                                "name": (item.get("workflow") or {}).get("name"),
                                "action": "pull" if item.get("written") else "plan",
                                "written": bool(item.get("written")),
                                "to": Path(item["path"]).relative_to(root).as_posix(),
                            }
                            for item in pulled["workflows"]
                        ]
                        sync = {"mode": "flat_scope", "total": pulled["total"], "written": pulled["written"], "complete": True, "partial": False, "blocked": 0, "actions": actions}
                    else:
                        from n8n_cloud.remote_sync import build_sync_plan, sync_remote_tree
                        kwargs = dict(profile=profile, selectors=selectors, scope=True, allow_all_scope=bool(options.get("allow_all_scope")), force=False)
                        result["sync_plan"] = build_sync_plan(root, client, **kwargs)
                        display(json.dumps({"sync_plan": result["sync_plan"]}, ensure_ascii=False))
                        _step(journal_path, state, "pull", "intent")
                        sync = sync_remote_tree(root, client, write=True, **kwargs)
                    result["sync"] = sync
                    _step(journal_path, state, "pull", "partial" if sync.get("partial") or sync.get("blocked") else "done")
                    if sync.get("partial") or sync.get("blocked") or not sync.get("complete"):
                        result["pending"].append("Pull incompleto/conflitos: arquivos existentes preservados; inspecione cloud sync plan.")
                    with root_lock(root):  # índices/exemplos do root são compartilhados entre profiles
                        result["artifacts"] = _artifacts(root, sync, indices=bool(options.get("indices")), examples=bool(options.get("examples")))
            else:
                result["rest"] = {"authenticated": False, "status": "blocked_local_only"}
                if options.get("bootstrap") == "pull" or options.get("new_project") or options.get("new_folder") or options.get("native"):
                    result["pending"].append("Ações remotas/native adiadas por local-only; nenhum acesso remoto executado.")
                if explicit.get("instance"):
                    result["pending"].append("Vínculo com a instância global adiado por local-only; o store pessoal não foi alterado.")
            if interactive and not options["clients"]:
                if select is not None:
                    options["clients"] = select(
                        "Clientes para registrar MCP + skill neste projeto",
                        client_menu_options(CLIENTS),
                        multi=True,
                        note="Espaço marca/desmarca • a marca todos • Enter confirma (nenhum = pular).",
                    )
                else:
                    display(json.dumps({"clients_menu": list(CLIENTS)}, ensure_ascii=False))
                    selected = _ask(prompt, "Clientes separados por vírgula (codex,claude,gemini,copilot; vazio adia)")
                    options["clients"] = resolve_clients_answer(selected, CLIENTS)
                    if any(client not in CLIENTS for client in options["clients"]):
                        raise SetupError("Cliente inválido; escolha codex, claude, gemini ou copilot (ou números 1..4).")
            state["choices"]["clients"] = options["clients"]
            _save(journal_path, state)
            result["registrations"] = []
            for client_name in options["clients"]:
                _step(journal_path, state, "register_" + client_name, "intent")
                try:
                    registration = register_client(client_name, "project", root, components="both", apply=True, replace=False)
                except (ValueError, OSError) as exc:  # config do cliente recusada (link para fora, JSON inválido): motivo sem conteúdo
                    raise SetupError(f"Registro do cliente {client_name} recusado: {exc} Corrija e retome o mesmo root/profile.") from None
                result["registrations"].append(registration)
                _step(journal_path, state, "register_" + client_name, "done" if registration.get("applied") else "partial")
                if not registration.get("applied"):
                    result["pending"].append(f"Registro {client_name} tem conflitos; revise project register sem --replace automático.")
            if not options["clients"]:
                result["pending"].append("Cliente ainda não escolhido; registre MCP/skill no cliente.")
            else:
                result["pending"].append("Recarregue/aprove MCP e confirme descoberta da skill no cliente; registro em disco não confirma ativação.")
            native = bool(options.get("native")) and not local
            if interactive and not local and not native:
                if select is not None:
                    native = select(
                        "Configurar MCP nativo opcional do n8n?",
                        [
                            MenuOption("no", "não (pular)", "a API REST já cobre criação, edição e sync"),
                            MenuOption("yes", "sim (conectar /mcp-server/http)", "adiciona busca nativa do catálogo n8n"),
                        ],
                        default_index=0,
                    )[0] == "yes"
                else:
                    display(json.dumps({"native_mcp_hint": True}, ensure_ascii=False))
                    native = _yes(prompt, "Configurar MCP nativo opcional?")
            if native:
                native_url = options.get("native_url")
                native_token = options.get("native_token")
                if native_url:
                    from common.native_mcp import NativeMCPClient
                    NativeMCPClient(native_url, native_token)  # Validate before any prompt can display it.
                display("Settings → Instance-level MCP → Connect: copie a Server URL. Access Token é diferente da API key REST; OAuth fica só no cliente oficial.")
                if interactive:
                    native_url = _ask(prompt, "Server URL nativo (vazio usa store/env)", native_url or "")
                    if native_url and not os.environ.get("N8N_MCP_TOKEN") and not native_token:
                        if select is not None:
                            auth_mode = select(
                                "Autenticação do MCP nativo (Settings → Instance-level MCP → Connect)",
                                native_auth_menu_options(),
                                default_index=0,
                            )[0]
                            native_token = hidden("Access Token do MCP nativo (oculto): ").strip() if auth_mode == "token" else ""
                        else:
                            native_token = hidden("Token MCP opcional (Access Token oculto; vazio se usar OAuth no cliente): ").strip()
                if native_url:
                    from common.native_mcp import NativeMCPClient
                    NativeMCPClient(native_url, native_token)  # URL validation only; no network.
                    saved_token = (_connection_sources(root, profile)[1].get("secrets") or {}).get("nativeMcpToken")
                    if not native_token and os.environ.get("N8N_MCP_TOKEN") and not os.environ.get("N8N_MCP_URL") and not _via_mcp(options) \
                            and (saved_token is None or saved_token == os.environ["N8N_MCP_TOKEN"]):  # nunca troca um token (ou comando) salvo
                        native_token = os.environ["N8N_MCP_TOKEN"]  # URL digitada no terminal com o token do ambiente: ficam salvos juntos
                    _step(journal_path, state, "native_credentials", "intent")
                    # O token salvo fica preso à URL do registro: URL nova sem token novo nesta execução remove o antigo (OAuth no cliente ou token depois).
                    native_outcome: dict[str, Any] = {}
                    set_project_credentials(root, profile=profile, secrets={"nativeMcpUrl": native_url, **({"nativeMcpToken": native_token} if native_token else {})},
                                            native_token_policy="drop", outcome=native_outcome)
                    if native_outcome.get("native_token_removed"):
                        result["pending"].append("O token do MCP nativo salvo pertencia a outra URL e saiu do profile: ele não é enviado à URL nova. Informe o token desta URL "
                                                 f"com `n8n-agent project credentials --root {shlex.quote(str(root))} set --profile {shlex.quote(profile)} --native-token-command \"COMANDO\"` "
                                                 "(ou --native-token-stdin no setup), ou conclua o OAuth no cliente oficial.")
                    _step(journal_path, state, "native_credentials", "done")
                from common.native_mcp import NativeMCPError, native_connection
                try:
                    native_blocked = native_connection(root, profile).blocked
                except NativeMCPError as exc:
                    native_blocked = str(exc)
                if native_blocked:  # p. ex. token da instância com outra URL no profile: explicado aqui, não só no doctor
                    result["pending"].append("MCP nativo: " + native_blocked)
            # Reaproveita o cliente validado: a chave por comando não é pedida de novo ao gerenciador.
            result["doctor"] = diagnose(root, profile=profile, online=not local, native=native, allow_cloud=False, timeout=options.get("timeout", 15),
                                        **({"client": client} if client is not None else {}))
            if local:
                result["pending"].append("REST e catálogo remoto não validados em local-only.")
            else:
                if result["doctor"].get("rest", {}).get("status") not in {"supported"}:
                    result["pending"].append("Discovery/catálogo REST ainda pendente; confira project doctor --online.")
                final_scope = load_cloud_scope(root)["scope"]
                if final_scope.get("mode") == "manifest" and not any(final_scope.get(k) for k in ("tags", "workflowIds", "nameRegex")):
                    result["pending"].append("Escopo cloud (.n8n-agent/cloud-scope.json) está vazio (matched=0); defina filtros ou mode=all com `n8n-agent project scope init --force`.")
            if native and result["doctor"].get("identity", {}).get("status") != "verified":
                result["pending"].append("Identidade REST/MCP não comprovada; IDs não foram cruzados entre conexões.")
            result["pending"].append("Catálogo de nodes e execução não validados; use nodes list e valide o workflow antes de executar.")
            result["readiness"] = {
                "rest_authentication": "validated" if result["rest"].get("authenticated") else "not_validated",
                "rest_discovery": result.get("rest", {}).get("discovery_status", "not_validated"),
                "client_registration": "complete" if result["registrations"] and all(r.get("applied") for r in result["registrations"]) else "pending",
                "client_activation": "confirmation_required", "node_catalog": "not_validated", "execution": "not_validated",
                "identity": result["doctor"].get("identity", {}).get("status", "unverified"),
            }
            result["status"] = "prepared"
            result["local_ready"] = result["doctor"].get("project", {}).get("status") == "ok" and result["doctor"].get("local_mcp", {}).get("status") == "ok"
            _step(journal_path, state, "finish", "done")
        except (KeyboardInterrupt, EOFError):
            state["cancelled"] = True
            _save(journal_path, state)
            result.update(status="cancelled", cancelled=True)
            result["pending"].append("Setup cancelado; retome o mesmo root/profile. Mutações incertas exigem verificação por ID.")
        except SetupError:
            raise
        except FileLockError as exc:  # lock do root/store ocupado além do limite: mensagem acionável
            raise SetupError(str(exc)) from None
        except (Exception, SystemExit):
            raise SetupError("Etapa pendente: confira opções, credenciais, capacidades e journal; detalhes brutos omitidos. Retome o mesmo root/profile.") from None
    result["next_commands"] = [f"n8n-agent project setup --root {str(root)!r} --profile {profile!r}", f"n8n-agent project doctor --root {str(root)!r} --profile {profile!r}" + (" --online" if not local else ""), "n8n-agent nodes list", "Recarregue o cliente e aprove o servidor MCP local; habilitar MCP no n8n requer também conexão no cliente."]
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Setup guiado, idempotente e retomável; project init permanece não interativo. Habilitar MCP no n8n também exige conectar/aprovar no cliente.")
    add_common_output_args(parser, include_max_results=False)
    add_cloud_args(parser)
    parser._option_string_actions["--host"].help = ("Host REST (aceita a URL da tela Settings/API). A chave salva, em texto ou por comando, só segue para o host do próprio registro "
                                                    "(ou o host salvo que a execução vincula no primeiro uso); para outro host, informe a chave por --api-key-stdin ou N8N_API_KEY.")
    parser._option_string_actions["--api-key"].help = "Recusado no setup; use --api-key-stdin, ambiente ou store pessoal."
    parser._option_string_actions["--allow-cloud"].help = "Setup preserva local-only; altere o modo explicitamente antes de conectar."
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--config", help="JSON de opções; prefira arquivo fora do repositório para segredos.")
    parser.add_argument("--stdin-config", action="store_true", help="Lê JSON de opções/segredos de stdin; não combina com --api-key-stdin.")
    parser.add_argument("--api-key-stdin", action="store_true")
    parser.add_argument("--instance", help="Instância global do store pessoal, reutilizável entre repositórios: vincula o profile; cria só se ausente (--host e chave por --api-key-stdin, N8N_API_KEY ou a variável de apiKeyEnv); nunca altera uma existente.")
    parser.add_argument("--native-token-stdin", action="store_true")
    parser.add_argument("--name")
    parser.add_argument("--workflows-dir")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local-only", action="store_true", default=None)
    mode.add_argument("--connected", dest="local_only", action="store_false", default=None)
    parser.add_argument("--bootstrap", choices=("empty", "pull"))
    parser.add_argument("--remote-project-id")
    parser.add_argument("--remote-folder-id")
    parser.add_argument("--new-project")
    parser.add_argument("--new-folder")
    parser.add_argument("--parent-folder-id")
    parser.add_argument("--tag", action="append", dest="tags")
    parser.add_argument("--workflow-id", action="append", dest="workflow_ids")
    parser.add_argument("--name-regex")
    parser.add_argument("--allow-all-scope", action="store_true", default=None)
    parser.add_argument("--apply-remote", action="store_true", default=None, help="Autoriza apenas criações/pull explicitamente escolhidos após revisão do plano.")
    parser.add_argument("--discard-uncertain", action="append", choices=_DISCARDABLE, help="Descarta a criação incerta da etapa quando você conferiu no n8n que o recurso não foi criado; "
                        "o registro fica no journal para auditoria e uma nova criação volta a ser permitida, ainda com autorização do plano.")
    parser.add_argument("--rotated-key", action="store_true", default=None, help="Confirma que só a chave mudou (rotação no mesmo host e na mesma conta): IDs e autorizações do "
                        "journal seguem valendo. Outro host continua exigindo outro profile.")
    parser.add_argument("--client", action="append", choices=CLIENTS, dest="clients")
    parser.add_argument("--indices", action="store_true", default=None)
    parser.add_argument("--examples", action="store_true", default=None)
    parser.add_argument("--native", action="store_true", default=None)
    parser.add_argument("--native-url")
    parser.add_argument("--dry-run", action="store_true", help="Plano local: nenhuma escrita, cache ou rede.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.api_key_stdin + args.stdin_config + args.native_token_stdin > 1:
        raise SetupError("Escolha uma única fonte stdin por execução.")
    data: dict[str, Any] = {}
    try:
        if args.config:
            config_file = Path(args.config).expanduser().resolve()
            data = json.loads(config_file.read_text())
            if isinstance(data, dict) and any(data.get(key) for key in ("api_key", "native_token")):
                root = detect_root(args.root or data.get("root"))
                if config_file.is_relative_to(root) or (os.name != "nt" and config_file.stat().st_mode & 0o077):
                    raise SetupError("Config com segredos exige arquivo pessoal fora do root e permissão 0600; prefira env/--stdin-config/--api-key-stdin.")
        if args.stdin_config:
            data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError
    except SetupError:
        raise
    except (OSError, ValueError):
        raise SetupError("Config de setup exige objeto JSON válido; conteúdo omitido.") from None
    options = {**data, **{k: v for k, v in vars(args).items() if v is not None and k not in {"api_key", "config"}}}
    # False argparse defaults must not override true JSON choices.
    for key in ("dry_run",):
        options[key] = bool(data.get(key) or getattr(args, key))
    if options.get("dry_run") and args.output:
        raise SetupError("--dry-run não escreve arquivos; remova --output para visualizar o plano.")
    if args.allow_cloud:
        raise SetupError("Setup preserva local-only mesmo com --allow-cloud; use project mode cloud-ok explicitamente quando autorizado.")
    options["api_key_inline"] = bool(args.api_key)
    if args.api_key_stdin:
        options["api_key"] = sys.stdin.read().strip()
    if args.native_token_stdin:
        options["native_token"] = sys.stdin.read().strip()
    try:
        interactive = not args.non_interactive and sys.stdin.isatty()
        display_fn = (lambda value: print(format_terminal_event(value), file=sys.stderr)) if interactive else (lambda value: print(value, file=sys.stderr))
        select_fn = tty_select if (interactive and can_use_tty_menu(sys.stderr)) else None
        return run_setup(options, interactive=interactive, display=display_fn, select=select_fn)
    except (KeyboardInterrupt, EOFError):
        return {"status": "cancelled", "cancelled": True, "ready": False, "pending": ["Setup cancelado antes da preparação; execute project setup novamente."], "next_commands": ["n8n-agent project setup"]}


def render_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def main() -> None:
    args = build_parser().parse_args()
    try:
        result = collect_payload(args)
    except SetupError as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, result, render_text)
    if result.get("status") in {"cancelled", "awaiting_authorization"}:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
