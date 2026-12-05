from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from common.file_lock import atomic_write_text, exclusive_lock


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


def secret_store_lock(path: Path | None = None):
    """Lock do store pessoal (compartilhado por todos os repositórios), ao lado do arquivo e fora do repo.

    Todo gravador do store, inclusive de instâncias globais, relê e grava dentro desta seção.
    """
    store_path = (path or secret_store_path()).resolve()
    return exclusive_lock(store_path.with_name(store_path.name + ".lock"), busy=STORE_BUSY, private=True)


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
    secrets: dict[str, str] | None = None,
    credential_ref: str | None = None,
    instance: str | None = None,
    path: Path | None = None,
) -> Path:
    config = load_project_config(root)
    project_id = str(config.get("id") or project_fingerprint(root))
    # O store é compartilhado por todos os repositórios: relê e grava sob o lock, alterando só as chaves deste profile/instância.
    with secret_store_lock(path):
        store = load_secret_store(path)
        project = store.setdefault("projects", {}).setdefault(project_id, {})
        project.setdefault("root", root.resolve().as_posix())
        project_profiles = project.setdefault("profiles", {})
        profile_data = project_profiles.setdefault(profile, {})
        ref = credential_ref or instance
        if ref:
            profile_data["credentialRef"] = ref
        if instance:
            instance_data = store.setdefault("instances", {}).setdefault(instance, {})
            if host:
                instance_data["host"] = host.rstrip("/")
            if api_key:
                instance_data["api_key"] = api_key
            if secrets:
                instance_data.setdefault("secrets", {}).update(secrets)
        elif host:
            profile_data["host"] = host.rstrip("/")
        if api_key and not instance:
            profile_data["api_key"] = api_key
        if secrets and not instance:
            profile_data.setdefault("secrets", {}).update(secrets)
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

    A instância só é criada quando ausente (exige host e api_key); uma existente nunca é alterada. Host/chave
    próprios do profile no store saem, pois prevaleceriam sobre a instância; segredos extras permanecem.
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
        for key in ("host", "N8N_HOST", "api_key", "apiKey", "N8N_API_KEY"):
            profile_data.pop(key, None)
        profile_data["credentialRef"] = instance
        return save_secret_store(store, path) if store != before else (path or secret_store_path())


def _profile_from_store(config: dict[str, Any], profile: str) -> dict[str, Any]:
    store = load_secret_store()
    project_id = str(config.get("id") or "")
    project = (store.get("projects") or {}).get(project_id) or {}
    profiles = project.get("profiles") if isinstance(project.get("profiles"), dict) else {}
    data = profiles.get(profile) if isinstance(profiles, dict) else {}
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


def resolve_project_credentials(root: Path, *, profile: str | None = None) -> dict[str, Any]:
    config = load_project_config(root)
    selected = active_profile(config, profile)
    profiles = config.get("profiles") if isinstance(config.get("profiles"), dict) else {}
    profile_data = profiles.get(selected) if isinstance(profiles, dict) else {}
    profile_data = profile_data if isinstance(profile_data, dict) else {}
    stored = _profile_from_store(config, selected)
    store = load_secret_store()
    credential_ref = (
        profile_data.get("credentialRef")
        or profile_data.get("credential_ref")
        or stored.get("credentialRef")
        or stored.get("credential_ref")
    )
    instance_data = {}
    if credential_ref:
        instance_candidate = (store.get("instances") or {}).get(str(credential_ref))
        if isinstance(instance_candidate, dict):
            instance_data = instance_candidate

    api_key_env = profile_data.get("apiKeyEnv") or profile_data.get("api_key_env")
    host = (
        _env_value("N8N_HOST", "N8N_API_URL")
        or profile_data.get("host")
        or profile_data.get("N8N_HOST")
        or stored.get("host")
        or stored.get("N8N_HOST")
        or instance_data.get("host")
        or instance_data.get("N8N_HOST")
    )
    api_key = (
        _env_value("N8N_API_KEY", str(api_key_env) if api_key_env else None)
        or profile_data.get("api_key")
        or profile_data.get("apiKey")
        or profile_data.get("N8N_API_KEY")
        or stored.get("api_key")
        or stored.get("apiKey")
        or stored.get("N8N_API_KEY")
        or instance_data.get("api_key")
        or instance_data.get("apiKey")
        or instance_data.get("N8N_API_KEY")
    )

    secrets: dict[str, str] = {}
    for source in (instance_data.get("secrets"), profile_data.get("secrets"), stored.get("secrets")):
        if not isinstance(source, dict):
            continue
        for key, value in source.items():
            resolved = _resolve_secret_value(value)
            if resolved:
                secrets[str(key)] = str(resolved)

    return {
        "project_id": config.get("id"),
        "profile": selected,
        "credential_ref": str(credential_ref) if credential_ref else None,
        "host": str(host).removesuffix("/api/v1").rstrip("/") if host else None,
        "api_key": str(api_key) if api_key else None,
        "secrets": secrets,
    }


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
