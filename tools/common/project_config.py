from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from common.file_lock import FileLockError, atomic_write_text, exclusive_lock
from common.secret_refs import run_secret_command, secret_command


CONFIG_FILENAMES = (
    "n8n-agent.json",
    "n8n-agent.config.json",
    ".n8n-agent.json",
)
LOCAL_CONFIG_FILENAMES = (
    "n8n-agent.local.json",
    ".n8n-agent.local.json",
)

SECRET_FIELD_HINTS = (
    "api_key",
    "apikey",
    "authorization",
    "client_secret",
    "password",
    "private_key",
    "refresh_token",
    "secret",
    "token",
)

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "activeProfile": "default",
    "workflowsDir": "n8n-workflows",
    "prompts": {
        "master": "prompts/PROMPT_INICIAL_N8N_AGENTE.md",
        "contextFiles": ["context/n8n-agent/*.md", "context/*.md"],
    },
    "examples": {
        "dir": ".n8n-agent/examples",
    },
    "sync": {
        "layout": "flat",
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
        "default": {},
    },
}


class ProjectRootError(RuntimeError):
    pass


class CredentialSecurityError(RuntimeError):
    """Uso de credencial recusado por segurança, antes de qualquer rede: mensagem acionável, sem valores."""


# Campos de conexão; em config de repositório, chave, comando e valores de `secrets` são segredos.
HOST_FIELDS = ("host", "N8N_HOST")
KEY_FIELDS = ("api_key", "apiKey", "N8N_API_KEY")
KEY_COMMAND = "api_key_command"
_DIRECT_FIELDS = HOST_FIELDS + KEY_FIELDS + (KEY_COMMAND,)
_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
MIGRATE_HINT = "`n8n-agent project migrate --apply --include-personal-store`"
INVALID_HOST = ("Host exige URL HTTP(S) sem usuário, senha, query ou fragmento, e sem barra invertida, espaços ou caracteres de controle "
                "(ex.: https://n8n.exemplo.com); chaves e tokens ficam no store pessoal (`n8n-agent project credentials set`).")
STORE_INSIDE_ROOT = ("O store pessoal de credenciais ($XDG_CONFIG_HOME/n8n-agent ou ~/.config/n8n-agent) fica dentro deste repositório, onde a "
                     "chave iria para o Git: ajuste XDG_CONFIG_HOME (ou HOME) para uma pasta fora do repositório e execute de novo. Nada foi gravado.")


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_private(path: Path, payload: dict[str, Any]) -> None:
    # Temporário único criado já 0600 e trocado por os.replace: sem janela com permissão padrão.
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", private=True)


def _deep_merge(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(left)
    for key, value in right.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _xdg_config_home() -> Path:
    value = os.environ.get("XDG_CONFIG_HOME")
    return Path(value).expanduser() if value else Path.home() / ".config"


def secret_store_path() -> Path:
    return _xdg_config_home() / "n8n-agent" / "credentials.json"


STORE_BUSY = "Outra execução do n8n-agent está gravando o store pessoal de credenciais; aguarde sua conclusão e execute novamente. O store não foi alterado por esta operação."


def secret_store_lock(path: Path | None = None, *, timeout: float | None = None):
    """Lock do store pessoal (compartilhado por todos os repositórios), ao lado do arquivo e fora do repo.

    Todo gravador do store, inclusive de instâncias globais, relê e grava dentro desta seção. O diretório
    do store nasce 0700; timeout 0 recusa na hora quando outra execução detém o lock.
    """
    store_path = (path or secret_store_path()).resolve()
    store_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return exclusive_lock(store_path.with_name(store_path.name + ".lock"), busy=STORE_BUSY, timeout=timeout, private=True)


def find_project_config(root: Path) -> Path | None:
    root = root.resolve()
    for name in CONFIG_FILENAMES:
        path = root / name
        if path.exists():
            return path
    return None


def require_project_root(root: Path, *, operation: str = "operação") -> Path:
    root = root.resolve()
    if os.environ.get("N8N_AGENT_ALLOW_UNINITIALIZED") in {"1", "true", "yes", "on"}:
        return root
    if find_project_config(root):
        return root
    raise ProjectRootError(
        f"Root inválido para {operation}: {root}. "
        "Esta pasta não tem n8n-agent.json. Rode `n8n-agent project init --root <pasta>` "
        "ou defina N8N_AGENT_ROOT para o projeto correto. "
        "Para compatibilidade temporária, defina N8N_AGENT_ALLOW_UNINITIALIZED=1."
    )


def ensure_inside_root(root: Path, path: Path, *, label: str = "path") -> Path:
    root = root.resolve()
    resolved = path.resolve()
    if resolved == root or root in resolved.parents:
        return resolved
    raise ProjectRootError(
        f"{label} fora do projeto: {resolved}. Root: {root}. "
        "Use uma pasta dentro do projeto ou uma flag explícita de escape quando o comando oferecer."
    )


def is_inside_root(root: Path, path: Path) -> bool:
    try:
        ensure_inside_root(root, path)
        return True
    except ProjectRootError:
        return False


def find_local_config(root: Path) -> Path | None:
    root = root.resolve()
    for name in LOCAL_CONFIG_FILENAMES:
        path = root / name
        if path.exists():
            return path
    return None


def project_fingerprint(root: Path) -> str:
    root = root.resolve()
    digest = hashlib.sha1(root.as_posix().encode("utf-8")).hexdigest()[:10]
    safe_name = "".join(char.lower() if char.isalnum() else "-" for char in root.name).strip("-")
    safe_name = "-".join(part for part in safe_name.split("-") if part) or "project"
    return f"{safe_name}-{digest}"


def load_project_config(root: Path) -> dict[str, Any]:
    root = root.resolve()
    config = copy.deepcopy(DEFAULT_CONFIG)
    config_path = find_project_config(root)
    local_path = find_local_config(root)
    if config_path:
        config = _deep_merge(config, _read_json(config_path))
        config["_configFile"] = config_path
    if local_path:
        config = _deep_merge(config, _read_json(local_path))
        config["_localConfigFile"] = local_path
    config.setdefault("id", project_fingerprint(root))
    config.setdefault("name", root.name)
    config["_root"] = root
    return config


def active_profile(config: dict[str, Any], profile: str | None = None) -> str:
    return (
        profile
        or os.environ.get("N8N_AGENT_PROFILE")
        or str(config.get("activeProfile") or "default")
    )


def workflows_dir(root: Path, config: dict[str, Any] | None = None) -> Path:
    data = config or load_project_config(root)
    value = Path(str(data.get("workflowsDir") or "n8n-workflows"))
    return value if value.is_absolute() else (root / value).resolve()


def _first_tag(workflow: dict[str, Any]) -> str | None:
    tags = workflow.get("tags")
    if not isinstance(tags, list):
        return None
    for tag in tags:
        if isinstance(tag, dict):
            value = tag.get("name") or tag.get("id")
        else:
            value = tag
        if value:
            return str(value)
    return None


def workflow_slug(workflow: dict[str, Any]) -> str:
    from common.text import slugify

    value = str(workflow.get("name") or workflow.get("id") or "workflow")
    return slugify(value)


def workflow_relative_path(root: Path, workflow: dict[str, Any], config: dict[str, Any] | None = None, *, profile: str | None = None) -> Path:
    from common.text import slugify

    data = config or load_project_config(root)
    sync = data.get("sync") if isinstance(data.get("sync"), dict) else {}
    name = str(workflow.get("name") or "")
    tags = [str(item.get("name") or item.get("id")) if isinstance(item, dict) else str(item) for item in (workflow.get("tags") or [])]

    for rule in sync.get("pathRules") or []:
        if not isinstance(rule, dict):
            continue
        pattern = rule.get("match") or rule.get("nameRegex")
        target = rule.get("path")
        if not pattern or not target:
            continue
        try:
            matched = re.search(str(pattern), name, re.I)
        except re.error:
            matched = str(pattern).lower() in name.lower()
        if matched:
            return Path(str(target)) / f"{workflow_slug(workflow)}.json"

    layout = str(sync.get("layout") or "flat")
    if layout == "by_tag":
        tag = _first_tag(workflow)
        if tag:
            return Path(slugify(tag)) / f"{workflow_slug(workflow)}.json"
    if layout == "by_profile":
        profile = active_profile(data, profile)
        return Path(slugify(profile)) / f"{workflow_slug(workflow)}.json"
    if layout == "by_tag_or_flat":
        tag = _first_tag(workflow)
        if tag:
            return Path(slugify(tag)) / f"{workflow_slug(workflow)}.json"
    return Path(f"{workflow_slug(workflow)}.json")


def examples_dir(root: Path, config: dict[str, Any] | None = None) -> Path:
    data = config or load_project_config(root)
    examples = data.get("examples") if isinstance(data.get("examples"), dict) else {}
    value = Path(str(examples.get("dir") or ".n8n-agent/examples"))
    return value if value.is_absolute() else (root / value).resolve()


def master_prompt_path(root: Path, config: dict[str, Any] | None = None) -> Path:
    data = config or load_project_config(root)
    prompts = data.get("prompts") if isinstance(data.get("prompts"), dict) else {}
    value = Path(str(prompts.get("master") or "prompts/PROMPT_INICIAL_N8N_AGENTE.md"))
    return value if value.is_absolute() else (root / value).resolve()


def load_secret_store(path: Path | None = None) -> dict[str, Any]:
    store_path = path or secret_store_path()
    if not store_path.exists():
        return {"version": 1, "projects": {}, "instances": {}}
    data = _read_json(store_path)
    if not isinstance(data.get("projects"), dict):
        data["projects"] = {}
    if not isinstance(data.get("instances"), dict):
        data["instances"] = {}
    return data


def save_secret_store(payload: dict[str, Any], path: Path | None = None) -> Path:
    store_path = path or secret_store_path()
    payload.setdefault("version", 1)
    payload.setdefault("projects", {})
    payload.setdefault("instances", {})
    with secret_store_lock(store_path):
        _write_json_private(store_path, payload)
    return store_path


def set_project_credentials(
    root: Path,
    *,
    profile: str = "default",
    host: str | None = None,
    api_key: str | None = None,
    secrets: dict[str, Any] | None = None,
    credential_ref: str | None = None,
    instance: str | None = None,
    path: Path | None = None,
    api_key_command: list[str] | None = None,
    outcome: dict[str, Any] | None = None,
    link: bool = True,
    native_token_policy: str = "require",
) -> Path:
    """Grava no store pessoal, nunca no repositório, a conexão do profile ou da instância global.

    credential_ref/instance trocam a conexão direta do profile pela instância: host, chave e comando próprios
    saem (outcome["direct_connection_replaced"]), segredos extras ficam. link=False (só com instance) altera só a
    instância, sem tocar no profile deste repositório. A chave fica vinculada ao host do mesmo registro; trocar
    esse host exige reinformar a chave. O mesmo vale para o token do MCP nativo e a nativeMcpUrl do registro
    (native_token_policy="drop" remove o token antigo em vez de recusar). api_key_command guarda o comando, não a
    chave. O host passa pela validação estrita, e um store dentro do repositório é recusado.
    """
    if api_key and api_key_command:
        raise ValueError("Informe a chave (--api-key/--api-key-stdin) ou --api-key-command, não os dois.")
    if credential_ref and instance and credential_ref != instance:
        raise ValueError("--credential-ref e --instance apontam instâncias diferentes; use só um deles.")
    if not link and (credential_ref or not instance):
        raise ValueError("--no-link só vale com --instance NOME: atualiza a instância global sem vincular nem alterar o profile deste repositório.")
    cli = credentials_cli(root)
    if credential_ref and not instance and (host or api_key or api_key_command):
        raise ValueError(f"--credential-ref só vincula o profile à instância {credential_ref!r}; para alterar host ou chave dela use `{cli} set --instance {shlex.quote(credential_ref)} --host URL --api-key-stdin --no-link` (vale para todos os repositórios vinculados).")
    host = public_host(host) if host else None
    if is_inside_root(root, path or secret_store_path()):
        raise ValueError(STORE_INSIDE_ROOT)
    config = load_project_config(root)
    project_id = str(config.get("id") or project_fingerprint(root))
    # O store é compartilhado por todos os repositórios: relê e grava sob o lock, alterando só as chaves deste profile/instância.
    with secret_store_lock(path):
        store = load_secret_store(path)
        instances = store.setdefault("instances", {})
        if credential_ref and not instance and not isinstance(instances.get(credential_ref), dict):
            raise ValueError(f"Instância global {credential_ref!r} inexistente no store pessoal: confira os nomes com `n8n-agent project credentials list --instances` ou crie-a com `{cli} set --instance {shlex.quote(credential_ref)} --host URL --api-key-stdin`. Nada foi gravado.")
        removed, profile_data = [], {}
        if link:
            project = store.setdefault("projects", {}).setdefault(project_id, {})
            project.setdefault("root", root.resolve().as_posix())
            profile_data = project.setdefault("profiles", {}).setdefault(profile, {})
        if link and (credential_ref or instance):
            # Host/chave próprios prevaleceriam sobre a instância e a rotação dela não chegaria a este profile.
            removed = [name for name in _DIRECT_FIELDS if profile_data.pop(name, None) is not None]
            profile_data["credentialRef"] = credential_ref or instance
        target = instances.setdefault(instance, {}) if instance else profile_data
        if host:
            current = _first(target, HOST_FIELDS)
            if _record_key(target)[0] and current and not same_host(current, host) and not (api_key or api_key_command):
                raise ValueError("A chave salva fica vinculada ao host do próprio registro: para trocar o host, reinforme a chave na mesma chamada (--api-key-stdin ou --api-key-command). Nada foi gravado.")
            for name in HOST_FIELDS:
                target.pop(name, None)
            target["host"] = host
        if api_key or api_key_command:
            for name in KEY_FIELDS + (KEY_COMMAND,):
                target.pop(name, None)
            if api_key:
                target["api_key"] = api_key
            else:
                target[KEY_COMMAND] = list(api_key_command or [])
        if secrets:
            current = target.get("secrets") if isinstance(target.get("secrets"), dict) else {}
            # Token salvo sem URL (receita "token primeiro") ainda não tem vínculo: a primeira URL informada o vincula.
            if "nativeMcpUrl" in secrets and "nativeMcpToken" not in secrets and current.get("nativeMcpToken") and current.get("nativeMcpUrl") \
                    and not same_host(current.get("nativeMcpUrl"), secrets["nativeMcpUrl"]):
                # Como a chave REST, o token do MCP nativo fica preso à URL do mesmo registro.
                if native_token_policy != "drop":
                    raise ValueError("O token do MCP nativo salvo fica vinculado à nativeMcpUrl do mesmo registro: para trocar a URL, reinforme o token na mesma chamada "
                                     "(--native-token-command \"COMANDO\" ou --secret nativeMcpToken=...). Nada foi gravado.")
                current.pop("nativeMcpToken")
                if outcome is not None:
                    outcome["native_token_removed"] = True
            target.setdefault("secrets", {}).update(secrets)
        if outcome is not None:
            outcome["direct_connection_replaced"] = bool(removed)
        return save_secret_store(store, path)


def link_instance(
    root: Path,
    *,
    profile: str,
    instance: str,
    host: str | None = None,
    api_key: str | None = None,
    path: Path | None = None,
) -> Path:
    """Vincula o profile deste repositório à instância global: credentialRef no store pessoal, nunca no repo.

    A instância só é criada quando ausente (exige host e api_key); uma existente nunca é alterada. Host, chave
    e comando próprios do profile no store saem, pois prevaleceriam sobre a instância; segredos extras permanecem.
    """
    if is_inside_root(root, path or secret_store_path()):
        raise ValueError(STORE_INSIDE_ROOT)
    config = load_project_config(root)
    project_id = str(config.get("id") or project_fingerprint(root))
    with secret_store_lock(path):
        store = load_secret_store(path)
        before = copy.deepcopy(store)
        instances = store.setdefault("instances", {})
        if instance not in instances:
            if not host or not api_key:
                raise ValueError("Instância global ausente exige host e api_key para ser criada.")
            instances[instance] = {"host": public_host(host), "api_key": api_key}
        project = store.setdefault("projects", {}).setdefault(project_id, {})
        project.setdefault("root", root.resolve().as_posix())
        profile_data = project.setdefault("profiles", {}).setdefault(profile, {})
        for key in _DIRECT_FIELDS:
            profile_data.pop(key, None)
        profile_data["credentialRef"] = instance
        return save_secret_store(store, path) if store != before else (path or secret_store_path())


def _first(data: Any, fields: tuple[str, ...]) -> Any:
    return next((data[name] for name in fields if isinstance(data, dict) and data.get(name)), None)


def _record_key(record: Any) -> tuple[str | None, Any]:
    """('command', argumentos) ou ('plain', chave) de um registro do store; o comando prevalece."""
    command = secret_command(record.get(KEY_COMMAND)) if isinstance(record, dict) else None
    if command:
        return "command", command
    key = _first(record, KEY_FIELDS)
    return ("plain", key) if key else (None, None)


def _host_parts(value: Any) -> Any:
    """Componentes do host pela validação estrita, ou None: só HTTP(S), sem usuário, senha, query, fragmento, barra
    invertida, espaço ou caractere de controle. Assim o parser da comparação (urlsplit) e o da conexão
    (requests/urllib3) enxergam o mesmo servidor: 'https://outro\\@legitimo' não passa por 'legitimo'."""
    text = str(value or "").strip()
    if not text or "?" in text or "#" in text or any(char == "\\" or char.isspace() or not char.isprintable() for char in text):
        return None
    try:
        parsed = urlsplit(text)
        parsed.port  # noqa: B018 - porta inválida levanta ValueError
    except ValueError:
        return None
    return parsed if parsed.scheme.lower() in {"http", "https"} and parsed.hostname and "@" not in parsed.netloc else None


def host_identity(value: Any) -> str | None:
    """Forma normalizada para comparar hosts: esquema e nome em minúsculas, sem porta padrão, barra final, /api/v1 ou
    /settings/api. None quando o host não passa na validação estrita: nunca equivale a outro (use same_host)."""
    parsed = _host_parts(value)
    if parsed is None:
        return None
    scheme, name, port = parsed.scheme.lower(), parsed.hostname, parsed.port
    name = f"[{name}]" if ":" in name else name
    if port and (scheme, port) not in {("http", 80), ("https", 443)}:
        name += f":{port}"
    path = parsed.path.rstrip("/")
    for suffix in ("/api/v1", "/settings/api"):
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    return urlunsplit((scheme, name, path, "", ""))


def same_host(left: Any, right: Any) -> bool:
    """Mesmo servidor e caminho na forma normalizada; host inválido nunca é igual a nada."""
    identity = host_identity(left)
    return identity is not None and identity == host_identity(right)


def public_host(value: str) -> str:
    """Host que pode ir para arquivo do repositório ou para o store: o valor sem barra final, se passar na validação
    estrita (ValueError acionável, sem ecoar o valor, se não passar)."""
    if _host_parts(value) is None:
        raise ValueError(INVALID_HOST)
    return str(value).strip().rstrip("/")


def connection_url(value: Any) -> str:
    """URL base da conexão montada dos componentes do host validado (esquema://nome[:porta]/caminho), nunca da
    string recebida; host fora da validação estrita é recusado antes de qualquer rede."""
    parsed = _host_parts(value)
    if parsed is None:
        raise CredentialSecurityError("Host da conexão REST recusado. " + INVALID_HOST + " Nenhuma requisição foi feita.")
    name = parsed.hostname
    netloc = (f"[{name}]" if ":" in name else name) + (f":{parsed.port}" if parsed.port else "")
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path.rstrip("/"), "", ""))


def _host_secret(value: Any) -> bool:
    """Host que pode carregar senha ou token: usuário/senha na autoridade, query ou fragmento."""
    text = str(value or "")
    authority = re.split(r"[/?#]", text.split("://", 1)[-1], maxsplit=1)[0]
    return "@" in authority or "?" in text or "#" in text


def shown_host(value: Any) -> str | None:
    """Host para exibição: o próprio quando passa na validação estrita; senão '<redacted>' (nunca senha ou token)."""
    if not value:
        return None
    return str(value).strip().rstrip("/") if _host_parts(value) is not None else "<redacted>"


def _literal_secret(value: Any) -> bool:
    """Valor ou comando gravado no próprio arquivo; {"env": NOME} e NOME_DE_VARIAVEL são referências, não segredos."""
    if isinstance(value, dict):
        return bool(value.get("value") or value.get("command"))
    if isinstance(value, str):
        return bool(value) and not _ENV_NAME.fullmatch(value)
    return bool(value)


def profile_secret_fields(profile: Any) -> list[str]:
    """Nomes dos campos de segredo de um profile (ou do nível raiz) de config do repositório; nunca os valores.

    Contam chave, comando, valores literais de `secrets` e host com usuário, senha, query ou fragmento (pode levar
    senha ou token; corrigir é deixar só esquema://servidor[:porta]/caminho)."""
    if not isinstance(profile, dict):
        return []
    fields = [name for name in KEY_FIELDS + (KEY_COMMAND,) if profile.get(name)]
    secrets = profile.get("secrets")
    if isinstance(secrets, dict):
        fields += [f"secrets.{name}" for name, value in secrets.items() if _literal_secret(value)]
    return fields + [name for name in HOST_FIELDS if isinstance(profile.get(name), str) and _host_secret(profile[name])]


def _config_file(path: Any) -> dict[str, Any]:
    try:
        data = _read_json(Path(path)) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def config_secret_fields(path: Any) -> dict[str, list[str]]:
    """profile → campos de segredo de um arquivo de config do repositório (versionado ou local); "" = nível raiz,
    que nenhuma conexão usa, mas continua sendo segredo no arquivo."""
    data = _config_file(path)
    profiles = data.get("profiles")
    found = {str(name): profile_secret_fields(item) for name, item in profiles.items()} if isinstance(profiles, dict) else {}
    found[""] = profile_secret_fields({key: value for key, value in data.items() if key != "profiles"})
    return {name: fields for name, fields in found.items() if fields}


def _file_profile(path: Any, profile: str) -> dict[str, Any]:
    profiles = _config_file(path).get("profiles")
    data = profiles.get(profile) if isinstance(profiles, dict) else None
    return data if isinstance(data, dict) else {}


def _stored_profile(store: dict[str, Any], project_id: str, profile: str) -> dict[str, Any]:
    project = store["projects"].get(project_id)
    profiles = project.get("profiles") if isinstance(project, dict) else None
    data = profiles.get(profile) if isinstance(profiles, dict) else None
    return data if isinstance(data, dict) else {}


def _env_value(*names: str | None) -> str | None:
    for name in names:
        if name and os.environ.get(name):
            return os.environ[name]
    return None


def _resolve_secret_value(value: Any) -> str | None:
    if isinstance(value, str):
        return _env_value(value) if value.isupper() and value in os.environ else value
    if isinstance(value, dict):
        env_name = value.get("env") or value.get("envVar")
        return _env_value(str(env_name)) if env_name else value.get("value")
    return None


def _env_reference(value: Any) -> str | None:
    """Config versionado: só referência a variável de ambiente, nunca valor literal."""
    if isinstance(value, dict):
        name = value.get("env") or value.get("envVar")
        return _env_value(str(name)) if name else None
    return _env_value(value) if isinstance(value, str) and _ENV_NAME.fullmatch(value) else None


_HOST_ORIGINS = {
    "env": "N8N_HOST/N8N_API_URL do ambiente",
    "config": "profiles.<profile>.host do config versionado",
    "local_config": "profiles.<profile>.host do n8n-agent.local.json",
    "tracked_local": "profiles.<profile>.host do n8n-agent.local.json rastreado pelo Git (tratado como versionado)",
    "store": "host próprio do profile no store pessoal",
    "instance": "host da instância global",
}


def credentials_cli(root: Path) -> str:
    """Prefixo das dicas: em `project credentials` o --root vem antes do subcomando."""
    return f"n8n-agent project credentials --root {shlex.quote(str(Path(root).resolve()))}"


def _origin(host_source: str | None, selected: str) -> str:
    return _HOST_ORIGINS.get(host_source or "", "outra fonte").replace("<profile>", selected)


def _record_fix(record: tuple[str, ...], selected: str, root: Path) -> tuple[str, str]:
    """(rótulo, comando) do registro do store; --no-link altera a instância sem reapontar o profile deste repositório."""
    if record[0] == "instance":
        return f"da instância {record[1]!r}", f"`{credentials_cli(root)} set --instance {shlex.quote(record[1])} --host URL --api-key-stdin --no-link` (vale para todos os repositórios vinculados)"
    return f"do profile {selected!r}", f"`{credentials_cli(root)} set --profile {shlex.quote(selected)} --host URL --api-key-stdin`"


def _binding_message(record: tuple[str, ...], selected: str, host_source: str | None, root: Path) -> str:
    label, fix = _record_fix(record, selected, root)
    return (f"A chave {label} no store pessoal está vinculada ao host salvo nesse registro, mas o host efetivo vem de {_origin(host_source, selected)} e é outro: "
            f"a chave não é enviada a outro host. Remova o host divergente ou, se a troca é intencional, atualize o registro com {fix}. Nenhuma requisição foi feita.")


def _key_bound(key: Any, host: Any, records: tuple[Any, ...]) -> bool:
    """Algum registro pessoal guarda esta mesma chave junto deste host."""
    return any(_first(data, KEY_FIELDS) == key and same_host(_first(data, HOST_FIELDS), host) for data in records)


def _env_key_message(name: str, selected: str, host_source: str | None, root: Path) -> str:
    drop = "remova N8N_API_KEY do ambiente" if name == "N8N_API_KEY" else f"remova apiKeyEnv ({name}) do profile no config"
    return (f"A chave do ambiente ({name}) só é enviada ao host do ambiente (N8N_HOST/N8N_API_URL) ou a um host que um registro pessoal vincula a ela "
            f"(a mesma chave salva com o host no store pessoal ou no n8n-agent.local.json, ou apiKeyEnv junto do host no n8n-agent.local.json), "
            f"mas o host efetivo vem de {_origin(host_source, selected)}: a chave não é enviada. Defina também N8N_HOST com o host desta chave, "
            f"{drop} para usar a chave salva do profile, ou salve a chave junto do host com "
            f"`{credentials_cli(root)} set --profile {shlex.quote(selected)} --host URL --api-key-stdin`. Nenhuma requisição foi feita.")


VIA_MCP_ENV = "N8N_AGENT_VIA_MCP"  # marcado pelo servidor MCP nas ferramentas que ele executa; só restringe


def via_mcp() -> bool:
    """Execução disparada por ferramenta MCP (o agente escolhe os argumentos sem aprovação por comando)."""
    return os.environ.get(VIA_MCP_ENV) == "1"


def tracked_index_name(root: Path, path: Any) -> str | None:
    """Nome com que o arquivo está no índice do Git (versionado mesmo que o .gitignore o liste), ou None.

    A entrada do índice precisa ser o mesmo arquivo lido: em macOS/Windows, N8N-Agent.Local.json rastreado é o
    n8n-agent.local.json do disco; no Linux são arquivos distintos. Falha fechado: dentro de uma work tree, um ls-files
    que falha conta como rastreado (devolve o próprio nome)."""
    if not path:
        return None
    from common.gitignore_check import git
    target = Path(path)
    inside = git(target.parent, "rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != "true":
        return None  # sem Git (ou fora de uma work tree): nada versionado
    result = git(target.parent, "ls-files", "-z", "--", f":(icase){target.name}")
    if result is None or result.returncode != 0:
        return target.name
    for item in (entry for entry in result.stdout.split("\0") if entry):
        if item == target.name:
            return item
        try:
            if (target.parent / item).exists() and os.path.samefile(target.parent / item, target):
                return item
        except OSError:
            continue
    return None


def tracked_by_git(root: Path, path: Any) -> bool:
    """O arquivo está no índice do Git (veja tracked_index_name)."""
    return tracked_index_name(root, path) is not None


def _legacy_message(record: tuple[str, ...], selected: str, why: str, root: Path) -> str:
    """Registro do store com chave e sem host (formato anterior): o vínculo no primeiro uso foi recusado."""
    label, _ = _record_fix(record, selected, root)
    target = f"--instance {shlex.quote(record[1])} --host URL --no-link" if record[0] == "instance" else f"--profile {shlex.quote(selected)} --host URL"
    reason = ("o host efetivo vem do ambiente (N8N_HOST/N8N_API_URL) e não é o host do config do repositório, então pode ser de outra instância"
              if why == "env" else "o host efetivo vem do config do repositório (o host dele, ou a instância que o credentialRef dele escolhe) ou do ambiente, que agentes podem alterar, e uma chave antiga só é vinculada a um host por decisão sua"
              + (", nunca pelo host de um repositório (a instância serve a vários)" if record[0] == "instance" else ""))
    at = shlex.quote(str(Path(root).resolve()))
    migrate = "" if record[0] == "instance" else (f"`n8n-agent project migrate --root {at} --apply --include-personal-store` (usa o host do config do repositório), "
                                                  f"`n8n-agent project setup --root {at} --profile {shlex.quote(selected)} --host URL`, ou ")
    return (f"A chave {label} no store pessoal ainda não tem host vinculado (registro sem host, como os gravados por versões anteriores) e {reason}: a chave não é enviada. "
            f"Vincule-a no terminal com {migrate}`{credentials_cli(root)} set {target}` (mantém a chave salva). Nenhuma requisição foi feita.")


def _local_key_message(selected: str, host_source: str | None, root: Path) -> str:
    problem = f"o host efetivo vem de {_origin(host_source, selected)} e é outro" if host_source else "o arquivo não define o host e nenhum registro do store pessoal guarda esta chave com o host efetivo"
    return (f"A chave do n8n-agent.local.json (profile {selected!r}) só é enviada ao host do mesmo arquivo, mas {problem}: a chave não é enviada. "
            f"Defina profiles.{selected}.host no n8n-agent.local.json com o host desta chave (e remova o divergente), ou mova a chave para o store pessoal com "
            f"`{credentials_cli(root)} set --profile {shlex.quote(selected)} --host URL --api-key-stdin`. Nenhuma requisição foi feita.")


def resolve_project_credentials(root: Path, *, profile: str | None = None) -> dict[str, Any]:
    """Host, chave e segredos do profile, sem rede, sem executar comandos e sem gravar.

    Precedência por campo: ambiente → config do repositório (o local sobrepõe o versionado) → profile no store
    pessoal → instância global (credentialRef). Segredos em config versionado bloqueiam o profile (um
    n8n-agent.local.json rastreado pelo Git conta como versionado); o host efetivo passa pela validação estrita.
    Vínculo da chave ao host: a do store só vale com o host do mesmo registro (registro legado sem host fica
    "pending" só com host do store pessoal; com host do repositório ou do ambiente é recusado, legacy_unbound,
    até o usuário vinculá-lo); a do n8n-agent.local.json, com o host do mesmo
    arquivo (sem host nele, com o host salvo junto da mesma chave no store); a do ambiente (N8N_API_KEY, apiKeyEnv),
    com o host do ambiente ou com um host que um registro pessoal vincula a ela (a mesma chave salva com o host, ou
    apiKeyEnv junto do host no n8n-agent.local.json). O host do config versionado nunca escolhe sozinho o destino de
    uma chave. Bloqueado ou por comando, `api_key` vem None; abrir conexão é com connection_credentials.
    blocked_reason: versioned_secret, invalid_host ou host_binding.
    """
    config = load_project_config(root)
    selected = active_profile(config, profile)
    profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    merged = profiles.get(selected) if isinstance(profiles.get(selected), dict) else {}
    versioned = _file_profile(config.get("_configFile"), selected)
    local_file = config.get("_localConfigFile")
    local = _file_profile(local_file, selected)
    # n8n-agent.local.json rastreado pelo Git é versionado: não é registro pessoal (não vincula chave a host) e segredo nele conta como publicado.
    tracked_name = tracked_index_name(root, local_file)
    tracked_local = tracked_name is not None
    local_leaked = profile_secret_fields(local) if tracked_local else []
    tracked_host = _first(local, HOST_FIELDS) if tracked_local else None
    if tracked_local:
        versioned, local = _deep_merge(versioned, local), {}
    store = load_secret_store()
    project_id = str(config.get("id") or "")
    stored = _stored_profile(store, project_id, selected)
    credential_ref = _first(merged, ("credentialRef", "credential_ref")) or _first(stored, ("credentialRef", "credential_ref"))
    instance = store["instances"].get(str(credential_ref)) if credential_ref else None
    instance = instance if isinstance(instance, dict) else {}

    host_source, host = next(((source, value) for source, value in (
        ("env", _env_value("N8N_HOST", "N8N_API_URL")), ("local_config", _first(local, HOST_FIELDS)), ("config", _first(versioned, HOST_FIELDS)),
        ("store", _first(stored, HOST_FIELDS)), ("instance", _first(instance, HOST_FIELDS))) if value), (None, None))
    if host_source == "config" and tracked_host and host == tracked_host:
        host_source = "tracked_local"  # mesma regra do versionado; a mensagem diz de onde veio
    host = str(host).strip().removesuffix("/api/v1").rstrip("/") if host else None

    leaked = profile_secret_fields(versioned)
    save = f"`{credentials_cli(root)} set --profile {shlex.quote(selected)} --host URL --api-key-stdin`"
    if local_leaked:  # o arquivo pessoal foi parar no índice: tirá-lo de lá devolve o tratamento de arquivo pessoal
        name = shlex.quote(tracked_name or Path(local_file).name)  # como está no índice
        blocked = (f"O {Path(local_file).name} está rastreado pelo Git (versionado mesmo listado no .gitignore) e guarda segredo do profile {selected!r} "
                   f"({', '.join(leaked)}), que nunca é usado. Tire-o do índice com `git -C {shlex.quote(str(Path(root).resolve()))} rm --cached -- {name}` e faça commit; "
                   f"depois disso ele volta a valer como arquivo pessoal. Como a chave foi para o Git, gere outra no n8n e salve-a com {save}, removendo-a do arquivo. "
                   "Nenhuma requisição foi feita.")
    else:
        blocked = (f"O config versionado {Path(config.get('_configFile') or 'n8n-agent.json').name} guarda segredo do profile {selected!r} ({', '.join(leaked)}), que nunca é usado. "
                   f"Mova chave e segredos para o store pessoal com {MIGRATE_HINT} ou salve a chave com {save} "
                   "e remova o campo do arquivo (num host, deixe só esquema://servidor[:porta]/caminho); se ele já foi publicado no Git, gere outra chave (ou senha) no serviço. "
                   "Nenhuma requisição foi feita.") if leaked else None
    reason = "versioned_secret" if leaked else None
    if host and host_identity(host) is None:  # nunca tenta outro host no lugar do recusado
        blocked = blocked or f"O host efetivo vem de {_origin(host_source, selected)} e foi recusado. {INVALID_HOST} Corrija o host nessa fonte. Nenhuma requisição foi feita."
        reason, host = reason or "invalid_host", None
    key_env = _first(merged, ("apiKeyEnv", "api_key_env"))
    key_source, key, command, record, binding, unbound, legacy = None, None, None, None, None, None, False
    if (env_key := _env_value("N8N_API_KEY", str(key_env) if key_env else None)):
        key_source, key = "env", env_key
        # Explícita do processo: segue com o host do ambiente ou com um host que um registro pessoal vincula a esta chave
        # (o mesmo valor salvo junto do host, ou apiKeyEnv com o host no n8n-agent.local.json).
        name = "N8N_API_KEY" if os.environ.get("N8N_API_KEY") else str(key_env)
        if host and host_source != "env":
            if _key_bound(env_key, host, (local, stored, instance)) or (_first(local, ("apiKeyEnv", "api_key_env")) == name and same_host(_first(local, HOST_FIELDS), host)):
                binding = "bound"
            else:
                unbound = _env_key_message(name, selected, host_source, root)
    elif _first(local, KEY_FIELDS):
        key_source, key = "local_config", _first(local, KEY_FIELDS)
        # Presa ao host do mesmo arquivo; sem host nele, só ao host salvo junto da mesma chave no store pessoal.
        local_host = _first(local, HOST_FIELDS)
        if host and (same_host(local_host, host) if local_host else _key_bound(key, host, (stored, instance))):
            binding = "bound"
        elif host:
            unbound = _local_key_message(selected, host_source if local_host else None, root)
    elif _first(versioned, KEY_FIELDS):
        key_source = "versioned_config"  # bloqueada acima
    else:
        for kind, data, location in (("store", stored, ("profile", project_id, selected)), ("instance", instance, ("instance", str(credential_ref)))):
            mode, value = _record_key(data)
            if mode:
                key_source, record = ("command" if mode == "command" else kind), location
                key, command = (None, value) if mode == "command" else (value, None)
                bound = _first(data, HOST_FIELDS)
                if not bound and host:
                    # Vínculo no primeiro uso (TOFU) só a um host do store pessoal. O do config do repositório (que agentes podem editar)
                    # ou do ambiente (que pode ser de outra instância) só vincula por decisão do usuário: setup com o host, credentials set
                    # --host ou project migrate --apply --include-personal-store; nunca como efeito de um comando cloud ou ferramenta MCP.
                    # Instância global (compartilhada) nunca é vinculada no primeiro uso; a chave do profile só pelo host da instância que o
                    # próprio store referencia (a escolhida pelo credentialRef do repositório, editável por agente, não conta).
                    repo_ref = bool(_first(merged, ("credentialRef", "credential_ref")))
                    if location[0] == "profile" and host_source == "instance" and not repo_ref:
                        binding = "pending"
                    else:
                        repo_host = _first(local, HOST_FIELDS) or _first(versioned, HOST_FIELDS)
                        why = "repo" if host_source != "env" or (repo_host and same_host(repo_host, host)) else "env"
                        unbound, legacy = _legacy_message(location, selected, why, root), True
                elif not bound:
                    binding = None
                elif host_identity(bound) is None:
                    label, fix = _record_fix(location, selected, root)
                    unbound = f"O host salvo no registro {label} no store pessoal foi recusado e a chave desse registro não é enviada. {INVALID_HOST} Corrija-o com {fix}. Nenhuma requisição foi feita."
                elif same_host(bound, host):
                    binding = "bound"
                elif host:
                    unbound = _binding_message(location, selected, host_source, root)
                break
    if unbound and not blocked:
        blocked, reason = unbound, "host_binding"

    secrets: dict[str, str] = {}
    commands: set[str] = set()
    for origin, source in (("instance", instance.get("secrets")), ("config", versioned.get("secrets")), ("local_config", local.get("secrets")), ("store", stored.get("secrets"))):
        for name, value in (source.items() if isinstance(source, dict) else ()):
            name = str(name)
            if origin in {"instance", "store"} and isinstance(value, dict) and secret_command(value.get("command")):
                secrets.pop(name, None)
                commands.add(name)  # obtido só ao conectar (MCP nativo)
                continue
            resolved = _env_reference(value) if origin == "config" else _resolve_secret_value(value)
            if resolved:
                secrets[name] = str(resolved)
                commands.discard(name)

    return {
        "project_id": config.get("id"),
        "profile": selected,
        "credential_ref": str(credential_ref) if credential_ref else None,
        "host": host,
        "api_key": None if blocked or not key else str(key),
        "api_key_source": key_source,
        "host_source": host_source,
        "host_binding": binding,
        "blocked": blocked,
        # Motivo estável para quem precisa reagir ao bloqueio (setup, migrate): segredo versionado, host recusado ou chave de outro host.
        "blocked_reason": reason if blocked else None,
        "key_record": record,
        # Registro de versão anterior (chave sem host) cujo vínculo no primeiro uso foi recusado; a mensagem diz como vinculá-lo.
        "legacy_unbound": bool(legacy and blocked and reason == "host_binding"),
        "local_config_tracked": tracked_local,
        "key_command": command,
        "secrets": secrets,
        "secret_commands": sorted(commands),
    }


def api_key_present(resolved: dict[str, Any]) -> bool:
    """Chave configurada (inclusive por comando ou bloqueada), sem executar nada."""
    return bool(resolved.get("api_key") or resolved.get("api_key_source"))


def credential_status(resolved: dict[str, Any]) -> dict[str, Any]:
    """Presença, origem e bloqueio da conexão para list/show/doctor: sem valores e sem executar comandos de segredo."""
    return {
        "host_set": bool(resolved.get("host")),
        "api_key_set": api_key_present(resolved),
        "api_key_source": resolved.get("api_key_source"),
        "host_binding": resolved.get("host_binding"),
        "blocked": bool(resolved.get("blocked")),
        **({"action": resolved["blocked"]} if resolved.get("blocked") else {}),
        "extra_secrets": sorted({*(resolved.get("secrets") or {}), *(resolved.get("secret_commands") or [])}),
    }


def _store_record(store: dict[str, Any], record: tuple[str, ...]) -> dict[str, Any] | None:
    data = store["instances"].get(record[1]) if record[0] == "instance" else _stored_profile(store, record[1], record[2])
    return data if isinstance(data, dict) and data else None


def _bind_legacy_host(record: tuple[str, ...], host: str, selected: str, root: Path) -> None:
    """Vínculo no primeiro uso (TOFU): grava o host efetivo, validado, no mesmo registro; store ocupado → segue sem vincular."""
    if host_identity(host) is None:
        raise CredentialSecurityError("Host recusado para o vínculo da chave. " + INVALID_HOST + " Nenhuma requisição foi feita.")
    try:
        with secret_store_lock(timeout=0):
            store = load_secret_store()
            data = _store_record(store, record)
            if data is None or _record_key(data)[0] is None:
                return
            bound = _first(data, HOST_FIELDS)
            if bound and not same_host(bound, host):
                raise CredentialSecurityError(_binding_message(record, selected, None, root))
            if not bound:
                data["host"] = host
                save_secret_store(store)
                label, _ = _record_fix(record, selected, root)
                sys.stderr.write(f"n8n-agent: a chave {label} no store pessoal (sem host, formato anterior) foi vinculada a {shown_host(host)} no primeiro uso; "
                                 "a partir de agora ela só vai para esse host.\n")
    except FileLockError:
        return


def connection_credentials(root: Path, *, profile: str | None = None) -> dict[str, Any]:
    """Host/chave para abrir uma conexão: recusa bloqueios, vincula registro legado e obtém a chave por comando.

    Único ponto que executa a referência por comando da API key; o valor obtido fica só em memória.
    """
    resolved = resolve_project_credentials(root, profile=profile)
    if resolved.get("blocked"):
        raise CredentialSecurityError(str(resolved["blocked"]))
    record = resolved.get("key_record")
    if record and resolved.get("host_binding") == "pending":
        _bind_legacy_host(tuple(record), str(resolved["host"]), str(resolved.get("profile")), root)
    key = resolved.get("api_key")
    if not key and resolved.get("api_key_source") == "command":
        key = run_secret_command(resolved.get("key_command") or [], label="API key REST")
    return {**resolved, "api_key": key}


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower().replace("-", "_")
            # Host com usuário/senha, query ou fragmento (gravado por versões antigas) também é segredo.
            if any(hint in lowered for hint in SECRET_FIELD_HINTS) or (key in HOST_FIELDS and isinstance(item, str) and _host_secret(item)):
                redacted[key] = "<redacted>"
            else:
                redacted[key] = redact(item)
        return redacted
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value
