from __future__ import annotations

import copy
import hashlib
import json
import os
import re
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
) -> Path:
    """Grava no store pessoal, nunca no repositório, a conexão do profile ou da instância global.

    credential_ref/instance trocam a conexão direta do profile pela instância: host, chave e comando próprios
    saem (outcome["direct_connection_replaced"]), segredos extras ficam. A chave fica vinculada ao host do
    mesmo registro; trocar esse host exige reinformar a chave. api_key_command guarda o comando, não a chave.
    """
    if api_key and api_key_command:
        raise ValueError("Informe a chave (--api-key/--api-key-stdin) ou --api-key-command, não os dois.")
    if credential_ref and instance and credential_ref != instance:
        raise ValueError("--credential-ref e --instance apontam instâncias diferentes; use só um deles.")
    if credential_ref and not instance and (host or api_key or api_key_command):
        raise ValueError(f"--credential-ref só vincula o profile à instância {credential_ref!r}; para alterar host ou chave dela use --instance {credential_ref} --host URL --api-key-stdin (vale para todos os repositórios vinculados).")
    config = load_project_config(root)
    project_id = str(config.get("id") or project_fingerprint(root))
    # O store é compartilhado por todos os repositórios: relê e grava sob o lock, alterando só as chaves deste profile/instância.
    with secret_store_lock(path):
        store = load_secret_store(path)
        instances = store.setdefault("instances", {})
        if credential_ref and not instance and not isinstance(instances.get(credential_ref), dict):
            raise ValueError(f"Instância global {credential_ref!r} inexistente no store pessoal: confira os nomes com `n8n-agent project credentials list --instances` ou crie-a com `n8n-agent project credentials set --instance {credential_ref} --host URL --api-key-stdin`. Nada foi gravado.")
        project = store.setdefault("projects", {}).setdefault(project_id, {})
        project.setdefault("root", root.resolve().as_posix())
        profile_data = project.setdefault("profiles", {}).setdefault(profile, {})
        removed = []
        if credential_ref or instance:
            # Host/chave próprios prevaleceriam sobre a instância e a rotação dela não chegaria a este profile.
            removed = [name for name in _DIRECT_FIELDS if profile_data.pop(name, None) is not None]
            profile_data["credentialRef"] = credential_ref or instance
        target = instances.setdefault(instance, {}) if instance else profile_data
        if host:
            current = _first(target, HOST_FIELDS)
            if _record_key(target)[0] and current and host_identity(current) != host_identity(host) and not (api_key or api_key_command):
                raise ValueError("A chave salva fica vinculada ao host do próprio registro: para trocar o host, reinforme a chave na mesma chamada (--api-key-stdin ou --api-key-command). Nada foi gravado.")
            for name in HOST_FIELDS:
                target.pop(name, None)
            target["host"] = host.rstrip("/")
        if api_key or api_key_command:
            for name in KEY_FIELDS + (KEY_COMMAND,):
                target.pop(name, None)
            if api_key:
                target["api_key"] = api_key
            else:
                target[KEY_COMMAND] = list(api_key_command or [])
        if secrets:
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
    config = load_project_config(root)
    project_id = str(config.get("id") or project_fingerprint(root))
    with secret_store_lock(path):
        store = load_secret_store(path)
        before = copy.deepcopy(store)
        instances = store.setdefault("instances", {})
        if instance not in instances:
            if not host or not api_key:
                raise ValueError("Instância global ausente exige host e api_key para ser criada.")
            instances[instance] = {"host": host.rstrip("/"), "api_key": api_key}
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


def host_identity(value: Any) -> str:
    """Forma normalizada para comparar hosts: esquema e nome em minúsculas, sem porta padrão, credenciais,
    query, barra final, /api/v1 ou /settings/api."""
    text = str(value or "").strip()
    try:
        parsed = urlsplit(text)
        name, port = (parsed.hostname or "").lower(), parsed.port
    except ValueError:
        return text.lower().rstrip("/")
    scheme = parsed.scheme.lower()
    name = f"[{name}]" if ":" in name else name
    if port and (scheme, port) not in {("http", 80), ("https", 443)}:
        name += f":{port}"
    path = parsed.path.rstrip("/")
    for suffix in ("/api/v1", "/settings/api"):
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    return urlunsplit((scheme, name, path, "", ""))


def public_host(value: str) -> str:
    """Host que pode ir para arquivo do repositório: URL HTTP(S) sem usuário, senha, query ou fragmento."""
    text = str(value).strip()
    try:
        parsed = urlsplit(text)
        parsed.port  # noqa: B018 - porta inválida levanta ValueError
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not (parsed.username or parsed.password or parsed.query or parsed.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Host do config do repositório exige URL HTTP(S) sem usuário, senha, query ou fragmento; chaves e tokens ficam no store pessoal (`n8n-agent project credentials set`).")
    return text.rstrip("/")


def _literal_secret(value: Any) -> bool:
    """Valor ou comando gravado no próprio arquivo; {"env": NOME} e NOME_DE_VARIAVEL são referências, não segredos."""
    if isinstance(value, dict):
        return bool(value.get("value") or value.get("command"))
    if isinstance(value, str):
        return bool(value) and not _ENV_NAME.fullmatch(value)
    return bool(value)


def profile_secret_fields(profile: Any) -> list[str]:
    """Nomes dos campos de segredo de um profile de config do repositório; nunca os valores."""
    if not isinstance(profile, dict):
        return []
    fields = [name for name in KEY_FIELDS + (KEY_COMMAND,) if profile.get(name)]
    secrets = profile.get("secrets")
    if isinstance(secrets, dict):
        fields += [f"secrets.{name}" for name, value in secrets.items() if _literal_secret(value)]
    return fields


def _config_file(path: Any) -> dict[str, Any]:
    try:
        data = _read_json(Path(path)) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def config_secret_fields(path: Any) -> dict[str, list[str]]:
    """profile → campos de segredo de um arquivo de config do repositório (versionado ou local)."""
    profiles = _config_file(path).get("profiles")
    found = {str(name): profile_secret_fields(item) for name, item in profiles.items()} if isinstance(profiles, dict) else {}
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
    "store": "host próprio do profile no store pessoal",
    "instance": "host da instância global",
}


def _binding_message(record: tuple[str, ...], selected: str, host_source: str | None) -> str:
    label, fix = (f"da instância {record[1]!r}", f"`n8n-agent project credentials set --instance {record[1]} --host URL --api-key-stdin` (vale para todos os repositórios vinculados)") \
        if record[0] == "instance" else (f"do profile {selected!r}", f"`n8n-agent project credentials set --profile {selected} --host URL --api-key-stdin`")
    origin = _HOST_ORIGINS.get(host_source or "", "outra fonte").replace("<profile>", selected)
    return (f"A chave {label} no store pessoal está vinculada ao host salvo nesse registro, mas o host efetivo vem de {origin} e é outro: "
            f"a chave não é enviada a outro host. Remova o host divergente ou, se a troca é intencional, atualize o registro com {fix}. Nenhuma requisição foi feita.")


def resolve_project_credentials(root: Path, *, profile: str | None = None) -> dict[str, Any]:
    """Host, chave e segredos do profile, sem rede, sem executar comandos e sem gravar.

    Precedência por campo: ambiente → config do repositório (o local sobrepõe o versionado) → profile no store
    pessoal → instância global (credentialRef). Segredos em config versionado bloqueiam o profile; a chave do
    store só vale com o host do mesmo registro (registro legado sem host fica "pending" até o primeiro uso).
    Bloqueado ou por comando, `api_key` vem None; abrir conexão é com connection_credentials.
    """
    config = load_project_config(root)
    selected = active_profile(config, profile)
    profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    merged = profiles.get(selected) if isinstance(profiles.get(selected), dict) else {}
    versioned = _file_profile(config.get("_configFile"), selected)
    local = _file_profile(config.get("_localConfigFile"), selected)
    store = load_secret_store()
    project_id = str(config.get("id") or "")
    stored = _stored_profile(store, project_id, selected)
    credential_ref = _first(merged, ("credentialRef", "credential_ref")) or _first(stored, ("credentialRef", "credential_ref"))
    instance = store["instances"].get(str(credential_ref)) if credential_ref else None
    instance = instance if isinstance(instance, dict) else {}

    host_source, host = next(((source, value) for source, value in (
        ("env", _env_value("N8N_HOST", "N8N_API_URL")), ("local_config", _first(local, HOST_FIELDS)), ("config", _first(versioned, HOST_FIELDS)),
        ("store", _first(stored, HOST_FIELDS)), ("instance", _first(instance, HOST_FIELDS))) if value), (None, None))
    host = str(host).removesuffix("/api/v1").rstrip("/") if host else None

    leaked = profile_secret_fields(versioned)
    blocked = (f"O config versionado {Path(config['_configFile']).name} guarda segredo do profile {selected!r} ({', '.join(leaked)}), que nunca é usado. "
               f"Mova-o para o store pessoal com {MIGRATE_HINT} ou salve a chave com `n8n-agent project credentials set --profile {selected} --api-key-stdin` "
               "e remova o campo do arquivo; se ele já foi publicado no Git, gere outra chave no n8n. Nenhuma requisição foi feita.") if leaked else None
    key_env = _first(merged, ("apiKeyEnv", "api_key_env"))
    key_source, key, command, record, binding = None, None, None, None, None
    if (env_key := _env_value("N8N_API_KEY", str(key_env) if key_env else None)):
        key_source, key = "env", env_key  # explícita do processo: sem vínculo
    elif _first(local, KEY_FIELDS):
        key_source, key = "local_config", _first(local, KEY_FIELDS)
    elif _first(versioned, KEY_FIELDS):
        key_source = "versioned_config"  # bloqueada acima
    else:
        for kind, data, location in (("store", stored, ("profile", project_id, selected)), ("instance", instance, ("instance", str(credential_ref)))):
            mode, value = _record_key(data)
            if mode:
                key_source, record = ("command" if mode == "command" else kind), location
                key, command = (None, value) if mode == "command" else (value, None)
                bound = _first(data, HOST_FIELDS)
                if not bound:
                    binding = "pending" if host else None
                elif host and host_identity(bound) != host_identity(host):
                    blocked = blocked or _binding_message(location, selected, host_source)
                else:
                    binding = "bound"
                break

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
        # Motivo estável para quem precisa reagir ao bloqueio (setup, migrate): segredo versionado ou chave de outro host.
        "blocked_reason": ("versioned_secret" if leaked else "host_binding") if blocked else None,
        "key_record": record,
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


def _bind_legacy_host(record: tuple[str, ...], host: str, selected: str) -> None:
    """Vínculo no primeiro uso (TOFU): grava o host efetivo no mesmo registro; store ocupado → segue sem vincular."""
    try:
        with secret_store_lock(timeout=0):
            store = load_secret_store()
            data = _store_record(store, record)
            if data is None or _record_key(data)[0] is None:
                return
            bound = _first(data, HOST_FIELDS)
            if bound and host_identity(bound) != host_identity(host):
                raise CredentialSecurityError(_binding_message(record, selected, None))
            if not bound:
                data["host"] = host
                save_secret_store(store)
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
        _bind_legacy_host(tuple(record), str(resolved["host"]), str(resolved.get("profile")))
    key = resolved.get("api_key")
    if not key and resolved.get("api_key_source") == "command":
        key = run_secret_command(resolved.get("key_command") or [], label="API key REST")
    return {**resolved, "api_key": key}


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower().replace("-", "_")
            if any(hint in lowered for hint in SECRET_FIELD_HINTS):
                redacted[key] = "<redacted>"
            else:
                redacted[key] = redact(item)
        return redacted
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value
