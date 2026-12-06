"""Verificação e migração de projetos gravados por versões anteriores do n8n-agent.

Nunca acessa rede nem executa comandos de segredo. Sem --apply nada é gravado. --apply executa só migrações locais
seguras: backup em .n8n-agent/state/backups/<timestamp UTC>/ e gravação atômica sob o lock do root; o store pessoal só
muda com --include-personal-store, sob o lock dele e com backup ao lado dele (fora do repositório). Saídas e backups
nunca contêm valores de segredos: o backup de um config sai sem os campos de segredo; o do store e os de configs de
clientes trazem <redigido> no lugar dos valores.
"""
from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import sys
import tomllib
from typing import Any, Callable

import tomlkit

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.export_safety import ExportSafetyError, _literal_secret, assert_versionable_export
from common.file_lock import FileLockError, atomic_write_text, root_lock
from common.gitignore_check import IGNORED, MISSING, OVERRIDDEN, git as _git, git_toplevel, ignore_status
from common.project_config import (CONFIG_FILENAMES, HOST_FIELDS, KEY_COMMAND, KEY_FIELDS, LOCAL_CONFIG_FILENAMES, active_profile,
                                   api_key_present, examples_dir, find_local_config, find_project_config, host_identity,
                                   load_project_config, load_secret_store, profile_secret_fields, project_fingerprint,
                                   resolve_project_credentials, save_secret_store, secret_store_lock, secret_store_path, tracked_by_git, workflows_dir)
from common.runtime import resolve_root
from common.sync_state import file_index, state_dir, state_path
from n8n_examples._shared import SECRET_VALUE_RE, SENSITIVE_KEY_RE
from n8n_nodes.catalog import SCHEMA_CACHE_FORMAT
from n8n_project.init import GITIGNORE_DEFAULTS
from n8n_project.registration import CLIENTS, NAME, _locations, register_client
from n8n_project.setup import SetupError, _created, normalize_host

FORMAT = 2  # 1 = projetos sem carimbo, gravados pela versão anterior
CACHE_FORMAT = 1
STAMP_FILE = ".format.json"  # oculto: nunca colide com o estado <profile>.json da versão anterior (profile "format")
LEGACY_STAMP_FILE = "format.json"  # carimbo gravado pela fase anterior deste comando
CACHE_STAMP_FILE = "format.json"
STORE_BACKUP = "credentials.redigido.json"  # nunca credentials.json: copiá-lo sobre o store apagaria as chaves
REDACTED = "<redigido>"
STATUSES = ("ok", "migrate", "manual", "blocked")
SCAN_SKIP = frozenset({".git", ".n8n-agent", "node_modules", ".venv", "venv", "dist", "build"})
IGNORE_ENTRIES = (".n8n-agent/state/", ".n8n-agent/tmp/", ".n8n-agent/mode.json", "n8n-agent.local.json", ".n8n-agent.local.json", ".env")
LEGACY_ENV_FILES = (".env", "tools/.env")  # lidos pela versão 227cd92 quando o profile não tinha host e chave
TRACKED_LOCAL = (".n8n-agent/state", ".n8n-agent/tmp", ".n8n-agent/mode.json", "n8n-agent.local.json", ".n8n-agent.local.json", *LEGACY_ENV_FILES)
N8NAC_CREDENTIALS = ".config/n8nac-nodejs/credentials.json"  # sob o HOME, como a versão 227cd92 lia
# sha256 das SKILL.md empacotadas (anteriores e a atual): uma cópia idêntica é atualizada sem --replace. Toda mudança
# na skill acrescenta aqui o hash novo (o teste test_packaged_skill_hash_is_registered_for_future_upgrades cobra).
KNOWN_SKILL_SHA256 = frozenset({
    "19212499e67ce6dd008993baede9172f96592d80133d5b80fd697476d7999e2c",  # 227cd92
    "f04f3cc8a2fa6684c90f70f49dadb3fba9ec351f46d5517391a5bc92e3d4787c",
    "0d23617100ce4277f06c6a87995b0e04e0d61f32b85ef122577589bab460bbc5",
})
LEGACY_MCP_ENTRY = {"command": "n8n-agent", "args": ["mcp"], "env": {"N8N_AGENT_ROOT": "."}}  # project init --with-mcp da 227cd92
_KEY_FIELDS, _HOST_FIELDS = KEY_FIELDS, HOST_FIELDS
_REF_FIELDS = ("credentialRef", "credential_ref")
_ENV_REF_FIELDS = ("apiKeyEnv", "api_key_env")
_SERVER_FIELDS = ("command", "args", "url", "httpUrl", "serverUrl")  # texto ou lista num deles: entrada de servidor MCP em config de cliente
_SECRETS = "secrets."
_KIND_LABELS = {"key": "chave", "secret": "segredo", "command": "comando do repositório", "url": "URL do MCP nativo", "other": "formato inesperado"}
_ROTATE = "Se o arquivo já foi versionado, os valores continuam no histórico do Git: gere novas chaves no n8n e atualize-as com n8n-agent project credentials set."
_FLAG_HINT = "Rode novamente com --apply --include-personal-store para corrigir os itens automáticos (o store é compartilhado entre repositórios e é alterado sob o lock dele, com backup ao lado dele)."
_STORE_INSIDE = "Mova o store para fora dos repositórios (ajuste XDG_CONFIG_HOME), confira se ele não foi versionado e rode de novo."


class _Conflict(ValueError):
    """Mudança concorrente ou pré-condição desfeita: mensagem pública, sem valores."""


class UsageError(ValueError):
    """Alvo inválido (sem projeto, pasta inexistente): código de saída 2, nunca confundido com pendência (1)."""


@dataclass
class Check:
    id: str
    status: str
    summary: str
    details: list[str] = field(default_factory=list)
    hint: str | None = None
    apply: Callable[[], list[str]] | None = None  # parte automática; devolve as ações executadas

    def public(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "status": self.status, "summary": self.summary}
        if self.details:
            data["details"] = self.details
        if self.hint:
            data["hint"] = self.hint
        if self.apply is not None:
            data["applicable"] = True
        return data


@dataclass
class Run:
    apply: bool
    include_personal_store: bool
    roots: list[Path] = field(default_factory=list)
    stamp: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    store_backup: Path | None = None

    def store_inside_project(self) -> bool:
        """Store dentro de um projeto (XDG_CONFIG_HOME mal configurado): gravações e backup iriam para o repositório."""
        store = secret_store_path().resolve()
        return any(store.is_relative_to(root) for root in self.roots)

    def backup_store(self, store: dict[str, Any]) -> None:
        """Uma cópia redigida por execução (registros e hosts, sem valores), privada e ao lado do store: nunca num repositório."""
        path = secret_store_path()
        if self.store_backup is None and path.exists():
            target = _unique_dir(path.parent / "backups", self.stamp, private=True) / STORE_BACKUP
            atomic_write_text(target, _dump(_store_redacted(store)), private=True)
            self.store_backup = target


@dataclass
class Project:
    root: Path
    run: Run
    backup_dir: Path | None = None
    applied: list[str] = field(default_factory=list)
    failed: bool = False
    pending: bool = False  # alguma verificação anterior ao carimbo não está ok
    saved: set[Path] = field(default_factory=set)
    copies: list[Path] = field(default_factory=list)  # outras pastas com o mesmo id: o registro do store é compartilhado com elas
    flagged: set[str] = field(default_factory=set)  # profiles cujo vínculo chave/host store_pessoal_projeto já apontou

    def backup(self, path: Path, redact: Callable[[Path], str] | None = None) -> None:
        """Guarda o arquivo antes da primeira alteração nesta execução (o original); config do projeto sai sem segredos."""
        source = path.resolve()
        if source in self.saved:
            return
        if redact is None and source.parent == self.root and source.name in (*CONFIG_FILENAMES, *LOCAL_CONFIG_FILENAMES):
            redact = _config_backup
        text = redact(source) if redact else None
        if self.backup_dir is None:
            self.backup_dir = _unique_dir(state_dir(self.root) / "backups", self.run.stamp)
        target = self.backup_dir / source.relative_to(self.root)
        target.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            shutil.copy2(source, target)
        else:
            atomic_write_text(target, text)
        self.saved.add(source)


def _unique_dir(base: Path, stamp: str, *, private: bool = False) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    for index in range(1, 100):
        candidate = base / (stamp if index == 1 else f"{stamp}-{index}")
        try:
            candidate.mkdir(mode=0o700 if private else 0o777)
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError("Não foi possível criar pasta de backup exclusiva.")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _package_version() -> str:
    try:
        return metadata.version("n8n-agent-mcp")
    except metadata.PackageNotFoundError:
        return "desconhecida"


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JSON precisa ser objeto.")
    return data


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _field(data: Any, names: tuple[str, ...]) -> str | None:
    return next((str(data[name]) for name in names if isinstance(data, dict) and data.get(name)), None)


def _normalized(value: Any) -> str | None:
    """Host HTTP(S) normalizado, ou None: também recusa barra invertida, espaço e controle, que os parsers leem diferente."""
    text = str(value or "").strip()
    if not text or "\\" in text or any(char.isspace() or not char.isprintable() for char in text):
        return None
    try:
        return normalize_host(text)
    except (SetupError, ValueError):
        return None


def _shown(value: Any) -> str:
    """Host para mensagens: normalizado, nunca com usuário, senha, query ou fragmento."""
    return _normalized(value) or "<host inválido (conteúdo omitido)>"


def _keyed(record: Any) -> bool:
    """Registro do store com chave em texto ou por comando."""
    return isinstance(record, dict) and bool(_field(record, _KEY_FIELDS) or record.get(KEY_COMMAND))


def _effective_id(root: Path) -> str:
    """Id que o projeto usa; vazio ou ausente vale o derivado do caminho (o mesmo de project credentials set)."""
    value = load_project_config(root).get("id")
    if isinstance(value, str) and value.strip():
        return value
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else project_fingerprint(root)


def _file_profiles(path: Any) -> dict[str, Any]:
    try:
        return _dict(_load(Path(path)).get("profiles")) if path else {}
    except (OSError, ValueError):
        return {}


# --- redação: backups nunca guardam valores de segredo -------------------------------------------------------------


def _drop_fields(data: dict[str, Any], fields: list[str]) -> None:
    """Remove os campos apontados por profile_secret_fields ("secrets.NOME" remove só esse segredo)."""
    for name in fields:
        if not name.startswith(_SECRETS):
            data.pop(name, None)
            continue
        secrets = data.get("secrets")
        if isinstance(secrets, dict):
            secrets.pop(name[len(_SECRETS):], None)
            if not secrets:
                data.pop("secrets")


def _without_secrets(data: dict[str, Any]) -> dict[str, Any]:
    """Config sem campos de segredo (definição única: profile_secret_fields), na raiz e em cada profile."""
    clean = copy.deepcopy(data)
    _drop_fields(clean, profile_secret_fields(clean))
    for profile in _dict(clean.get("profiles")).values():
        if isinstance(profile, dict):
            _drop_fields(profile, profile_secret_fields(profile))
    return clean


def _config_backup(path: Path) -> str:
    return _dump(_without_secrets(_load(path)))  # JSON inválido levanta erro: nunca copia o arquivo sem redação


def _store_redacted(store: dict[str, Any]) -> dict[str, Any]:
    """Store com registros e hosts, mas <redigido> no lugar de chaves, comandos e valores de segredos."""
    clean = copy.deepcopy(store)
    records = list(_dict(clean.get("instances")).values())
    records += [profile for item in _dict(clean.get("projects")).values() for profile in _dict(_dict(item).get("profiles")).values()]
    for record in records:
        if isinstance(record, dict):
            record.update({name: REDACTED for name in (*_KEY_FIELDS, KEY_COMMAND) if record.get(name)})
            if isinstance(record.get("secrets"), dict):
                record["secrets"] = {name: REDACTED for name in record["secrets"]}
    return clean


def _blank(value: Any) -> Any:
    if isinstance(value, dict):
        return {name: _blank(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_blank(item) for item in value]
    return REDACTED if isinstance(value, str) else value


def _redact_client(value: Any, key: str = "") -> Any:
    """Config de cliente: na entrada de outro servidor MCP só command e type ficam (args, env, headers e URLs levam senhas e tokens
    em qualquer formato, como postgresql://usuário:senha@host); fora delas, nomes sensíveis e valores com cara de token viram <redigido>."""
    if key == NAME:
        return value  # entrada do próprio n8n-agent: sem segredos, preservada para desfazer
    if key and SENSITIVE_KEY_RE.search(key):
        return REDACTED
    if isinstance(value, dict):
        if key and any(isinstance(value.get(name), (str, list)) for name in _SERVER_FIELDS):
            return {name: item if name in ("command", "type") else _blank(item) for name, item in value.items()}
        return {name: _redact_client(item, str(name)) for name, item in value.items()}
    if isinstance(value, list):
        return [_redact_client(item) for item in value]
    return REDACTED if isinstance(value, str) and SECRET_VALUE_RE.search(value.strip()) else value


def _client_backup(path: Path) -> str:
    raw = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        return tomlkit.dumps(_redact_client(tomllib.loads(raw)))
    return _dump(_redact_client(json.loads(raw) if raw.strip() else {}))


def _rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.name


def _at(root: Path) -> str:
    """--root explícito: as dicas funcionam de qualquer pasta, inclusive após --scan."""
    return f"--root {shlex.quote(str(root))}"


def _safe(profile: str) -> str:
    # Mesmo nome sanitizado de common.sync_state; o legado não tinha o digest do profile.
    return "".join(char.lower() if char.isalnum() else "-" for char in profile).strip("-") or "default"


def _stored_profiles(store: dict[str, Any], project_id: str) -> dict[str, Any]:
    return _dict(_dict(_dict(store.get("projects")).get(project_id)).get("profiles"))


def _update_store(run: Run, mutate: Callable[[dict[str, Any]], None]) -> bool:
    """Relê e grava o store pessoal sob o lock dele; o backup acontece só quando há mudança."""
    with secret_store_lock():
        store = load_secret_store()
        before = copy.deepcopy(store)
        mutate(store)
        if store == before:
            return False
        run.backup_store(before)
        save_secret_store(store)
        return True


def _inside_git(root: Path) -> bool:
    return git_toplevel(root) is not None


def _store_copy(root: Path) -> list[Path]:
    """Outra pasta que criou o registro deste id no store pessoal e ainda usa o mesmo id (cópia de template): registro compartilhado."""
    try:
        project_id = _effective_id(root)
        recorded = _dict(_dict(load_secret_store().get("projects")).get(project_id)).get("root")
        other = Path(recorded).resolve() if isinstance(recorded, str) and recorded else None
        shared = other is not None and other != root and ".n8n-agent" not in other.parts and find_project_config(other) and _effective_id(other) == project_id
        return [other] if shared else []
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def _shared_note(project: Project) -> str:
    """Motivo de não gravar no registro do store de um id compartilhado: o vínculo da chave valeria para todas as cópias."""
    copies = ", ".join(str(path) for path in project.copies[:3]) + (" e outras" if len(project.copies) > 3 else "")
    return (f"o id {_effective_id(project.root)} também é usado por {copies}, e o registro dele no store pessoal é um só: nada é gravado nele até cada cópia "
            "ter id único (troque o id no n8n-agent.json de uma delas e salve a chave dela com "
            "`n8n-agent project credentials --root PASTA set --profile P --host URL --api-key-stdin`)")


# --- verificações do projeto -------------------------------------------------------------------------------------


def _check_config(root: Path) -> Check:
    if ".n8n-agent" in root.parts:
        return Check("config", "blocked", "Pasta interna do n8n-agent (estado ou backup da migração), não um projeto; nada foi verificado.",
                     hint="Informe --root com a raiz do projeto, acima de .n8n-agent.")
    path = find_project_config(root)
    if path is None:
        return Check("config", "blocked", "Pasta sem n8n-agent.json (ou n8n-agent.config.json/.n8n-agent.json); nada a migrar aqui.",
                     hint="Informe --root com a pasta do projeto ou use --scan DIR.")
    invalid = []
    for candidate in (path, find_local_config(root)):
        if candidate is None:
            continue
        try:
            if not isinstance(_load(candidate).get("profiles", {}), dict):
                raise ValueError
        except (OSError, ValueError):
            invalid.append(f"{candidate.name}: JSON inválido ou fora do formato (conteúdo omitido)")
    if invalid:
        return Check("config", "blocked", "Config do projeto ilegível; as demais verificações foram suspensas.", invalid, "Corrija o arquivo e rode de novo.")
    return Check("config", "ok", f"{path.name} legível.")


def _check_project_id(project: Project) -> Check:
    path = find_project_config(project.root)
    raw = _load(path)
    if isinstance(raw.get("id"), str) and raw["id"].strip():
        return Check("id_projeto", "ok", f"{path.name} define o id do projeto.")
    effective = _effective_id(project.root)

    def apply() -> list[str]:
        current = _load(path)
        if isinstance(current.get("id"), str) and current["id"].strip():
            return []
        project.backup(path)
        head = {key: current[key] for key in ("version", "name") if key in current}
        atomic_write_text(path, _dump({**head, "id": effective, **{k: v for k, v in current.items() if k not in {*head, "id"}}}))
        return [f"id {effective} gravado em {path.name}"]

    return Check("id_projeto", "migrate", f"{path.name} sem id: o projeto usa um id derivado do caminho, que muda se a pasta for movida ou clonada.",
                 [f"id atual: {effective}"], "--apply grava esse id; o vínculo com o store pessoal é mantido e o registro MCP passa a ser isolado por ele.", apply)


def _kind(data: dict[str, Any], name: str) -> str:
    """Natureza de um campo apontado por profile_secret_fields, sem expor o valor."""
    if name in _KEY_FIELDS:
        return "key" if isinstance(data.get(name), str) else "other"
    if name == KEY_COMMAND:
        return "command"
    if not name.startswith(_SECRETS):
        return "other"
    secret = name[len(_SECRETS):]
    value = _dict(data.get("secrets")).get(secret)
    if isinstance(value, dict) and value.get("command"):
        return "command"  # do repositório: nunca executado nem copiado para o store
    return "url" if secret == "nativeMcpUrl" else "secret"  # a URL decide para onde vai o token: nunca vem do repositório


def _local_secret_notes(root: Path) -> list[str]:
    path = find_local_config(root)
    if path is None:
        return []
    raw = _load(path)
    names = sorted(str(name) for name, data in _dict(raw.get("profiles")).items() if profile_secret_fields(data))
    if profile_secret_fields(raw):
        names.append("(fora de profiles)")
    if not names:
        return []
    if tracked_by_git(root, path):  # versionado: segredo nele nunca é usado (veja arquivos_rastreados)
        return [f"{path.name} (rastreado pelo Git, tratado como versionado) guarda chave ou segredos em {', '.join(names)}, que nunca são usados: tire-o do índice "
                f"(arquivos_rastreados), gere chaves novas no n8n e salve-as com `n8n-agent project credentials {_at(root)} set --profile P --host URL --api-key-stdin`."]
    where = "ignorado pelo Git" if ignore_status(root, [path.name])[path.name] == IGNORED else "não ignorado pelo Git: veja a verificação gitignore"
    return [f"{path.name} ({where}) guarda chave ou segredos em {', '.join(names)}: legível por agentes com acesso à pasta; prefira o store pessoal "
            f"e negue a leitura com `n8n-agent project register {_at(root)} --client claude --components none --protect-secrets` (revise e repita com --apply)."]


def _secret_plan(name: str, data: dict[str, Any], fields: list[str], merged: dict[str, Any], local: dict[str, Any], stored: dict[str, Any],
                 instances: dict[str, Any], at: str, compare: bool) -> tuple[str | None, dict[str, Any] | None]:
    """Plano de um profile (só valores literais de chave e segredo) ou o motivo, sem valores, que exige decisão manual.

    Só o --apply da CLI (compare) compara valores com o store e o n8n-agent.local.json; a verificação, inclusive a ferramenta MCP,
    responde igual para valor igual ou diferente: senão um palpite gravado no config viraria oráculo dos segredos salvos."""
    keys = {str(data[item]) for item in fields if item in _KEY_FIELDS}
    secrets = {item[len(_SECRETS):]: data["secrets"][item[len(_SECRETS):]] for item in fields if item.startswith(_SECRETS)}
    notes = []
    if len(keys) > 1:
        return "api_key/apiKey/N8N_API_KEY com valores diferentes", None
    if keys and any(local.get(item) for item in _KEY_FIELDS):
        return "n8n-agent.local.json também define chave para este profile", None
    for label, source in (("n8n-agent.local.json", local.get("secrets")), ("o store pessoal", stored.get("secrets"))):
        if source is not None and not isinstance(source, dict):
            return f"secrets em {label} fora do formato", None
        if compare and any(key in _dict(source) and source[key] != value for key, value in secrets.items()):
            return f"{label} já tem segredo de mesmo nome com outro valor", None
        if not compare and any(key in _dict(source) for key in secrets):
            notes.append(f"{label} já tem segredo com o mesmo nome: o --apply --include-personal-store compara os valores e só move se forem iguais")
    key, host = next(iter(keys), None), None
    if key:
        if stored.get(KEY_COMMAND):
            return "o store pessoal já guarda um comando para a chave deste profile: confirme que é a mesma chave e só então remova-a do arquivo (se for outra, gere uma nova no n8n)", None
        if compare and _field(stored, _KEY_FIELDS) not in (None, key):
            return "o store pessoal já tem outra chave para este profile", None
        if not compare and _field(stored, _KEY_FIELDS):
            notes.append("o store pessoal já tem chave para este profile: o --apply --include-personal-store compara e só move se for a mesma")
        ref = _field(merged, _REF_FIELDS) or _field(stored, _REF_FIELDS)
        if ref and _keyed(instances.get(ref)):
            return (f"o profile usa a instância {ref!r} do store pessoal, e a chave do config passaria na frente da dela: remova a chave do arquivo "
                    "(se é a mesma da instância, nada muda) ou desvincule o profile da instância"), None
        raw_host = _field(merged, _HOST_FIELDS) or _field(stored, _HOST_FIELDS) or _field(instances.get(ref) if ref else None, _HOST_FIELDS)
        if not raw_host:
            return f"nenhum host conhecido (config, store pessoal ou instância): a chave ficaria sem vínculo; informe-o com `n8n-agent project credentials {at} set --profile {shlex.quote(name)} --host URL`", None
        host = _normalized(raw_host)
        if host is None:
            return "host do profile inválido", None
        stored_host = _field(stored, _HOST_FIELDS)
        if stored_host and (_normalized(stored_host) is None or host_identity(stored_host) != host_identity(host)):
            return "o host salvo no store pessoal difere do host efetivo do profile", None
    return None, {"profile": name, "key": key, "host": host, "secrets": secrets, "fields": list(fields), "notes": notes}


def _check_versioned_secrets(project: Project) -> Check:
    """Segredo no config versionado pela definição única (profile_secret_fields): chave e segredo literais vão para o store
    (com --include-personal-store); comando e URL do MCP nativo saem do arquivo e nunca vão para o store."""
    root, run = project.root, project.run
    path = find_project_config(root)
    raw = _load(path)
    notes = _local_secret_notes(root)
    loose = profile_secret_fields(raw)
    found = {str(name): (data, fields) for name, data in _dict(raw.get("profiles")).items() if (fields := profile_secret_fields(data))}
    if not loose and not found:
        return Check("segredos_config_versionado", "ok", f"{path.name} (versionado) sem chaves, segredos nem comandos (referências a variáveis de ambiente não contam).", notes)
    details, problems, removals, movable = [], [], [], {}
    if loose:
        problems.append(f"fora de profiles: {', '.join(loose)}; não são usados em tempo de execução: remova-os do arquivo")
    for name, (data, fields) in sorted(found.items()):
        kinds = {item: _kind(data, item) for item in fields}
        details.append(f"profile {name}: " + ", ".join(f"{item} ({_KIND_LABELS[kind]})" for item, kind in kinds.items()))
        removals += [(name, item) for item, kind in kinds.items() if kind in {"command", "url"}]
        problems += [f"profile {name}: {item} em formato inesperado; remova-o do arquivo" for item, kind in kinds.items() if kind == "other"]
        if moving := [item for item, kind in kinds.items() if kind in {"key", "secret"}]:
            movable[name] = (data, moving)
    plans = []
    if movable and run.store_inside_project():
        problems.append("store pessoal dentro de um projeto: ajuste XDG_CONFIG_HOME para uma pasta fora dos repositórios")
    elif movable and project.copies:
        problems.append(_shared_note(project))
    elif movable:
        config = load_project_config(root)
        local_path = find_local_config(root)
        local = _dict(_load(local_path).get("profiles")) if local_path else {}
        store = load_secret_store()
        stored = _stored_profiles(store, _effective_id(root))
        for name, (data, fields) in sorted(movable.items()):
            reason, plan = _secret_plan(name, data, fields, _dict(_dict(config.get("profiles")).get(name)), _dict(local.get(name)),
                                        _dict(stored.get(name)), _dict(store.get("instances")), _at(root), run.apply)
            if reason:
                problems.append(f"profile {name}: {reason}")
            else:
                plans.append(plan)
                details += [f"profile {name}: a chave fica vinculada a {plan['host']}"] if plan["host"] else []
                details += [f"profile {name}: {note}" for note in plan["notes"]]
    hints = []
    if removals:
        hints.append("--apply remove do arquivo os comandos e a URL do MCP nativo vindos do repositório, sem executá-los nem copiá-los para o store; "
                     f"se eram seus, recrie-os no store pessoal (`n8n-agent project credentials {_at(root)} set --profile P --host URL --api-key-command \"...\"`; para o MCP nativo, "
                     "`--secret nativeMcpUrl=URL --native-token-command \"...\"` na mesma chamada).")
    if problems:
        hints.append("Resolva os itens (uma chave por profile, host conhecido e nenhum valor diferente no store pessoal) e rode de novo com --apply --include-personal-store.")
    elif movable and not run.include_personal_store:
        hints.append("Rode novamente com --apply --include-personal-store para mover chave e segredos ao store pessoal (a chave fica vinculada ao host mostrado) e removê-los do arquivo.")
    elif movable:
        hints.append("--apply move os valores para o store pessoal, vinculando a chave ao host mostrado, e os remove do arquivo; o backup do arquivo sai sem esses campos.")
    if movable or any(_kind(raw, item) != "command" for item in loose):
        hints.append(_ROTATE)
    ready = plans if movable and not problems and run.include_personal_store else []
    summary = (f"{path.name} (versionado) tem campos de segredo fora de profiles ({', '.join(loose)}), que não são usados em tempo de execução." if loose
               else f"{path.name} (versionado) guarda chave, segredo ou comando em {len(found)} profile(s).")
    return Check("segredos_config_versionado", "manual" if problems or (movable and not ready) else "migrate", summary, details + problems + notes,
                 " ".join(hints), (lambda: _clean_versioned_config(project, path, ready, removals)) if ready or removals else None)


def _clean_versioned_config(project: Project, path: Path, plans: list[dict[str, Any]], removals: list[tuple[str, str]]) -> list[str]:
    if plans:
        project_id = _effective_id(project.root)

        def mutate(store: dict[str, Any]) -> None:
            record = store["projects"].setdefault(project_id, {})
            if not isinstance(record, dict) or not isinstance(record.setdefault("profiles", {}), dict):
                raise _Conflict("registro do projeto no store pessoal fora do formato; nada foi movido")
            record.setdefault("root", project.root.as_posix())
            for plan in plans:
                stored = record["profiles"].setdefault(plan["profile"], {})
                stored_host = _field(stored, _HOST_FIELDS)
                changed_key = stored.get(KEY_COMMAND) or _field(stored, _KEY_FIELDS) not in (None, plan["key"])
                if plan["key"] and (changed_key or (stored_host and host_identity(stored_host) != host_identity(plan["host"]))):
                    raise _Conflict("o store pessoal mudou durante a migração; nada foi movido")
                if plan["key"] and not stored_host:
                    stored["host"] = plan["host"]  # regra de vínculo: a chave vale para o host do mesmo registro
                if plan["key"] and not _field(stored, _KEY_FIELDS):
                    stored["api_key"] = plan["key"]
                if plan["secrets"]:
                    target = stored.setdefault("secrets", {})
                    if not isinstance(target, dict) or any(key in target and target[key] != value for key, value in plan["secrets"].items()):
                        raise _Conflict("o store pessoal mudou durante a migração; nada foi movido")
                    target.update(plan["secrets"])

        # Store antes do config: uma falha no meio deixa o valor nos dois lugares, nunca em nenhum.
        _update_store(project.run, mutate)
    current = _load(path)
    profiles = _dict(current.get("profiles"))
    for plan in plans:
        profile = profiles.get(plan["profile"])
        if (not isinstance(profile, dict) or {str(profile[item]) for item in _KEY_FIELDS if profile.get(item)} != ({plan["key"]} if plan["key"] else set())
                or any(_dict(profile.get("secrets")).get(key) != value for key, value in plan["secrets"].items())):
            raise _Conflict(f"{path.name} mudou durante a migração; os valores já estão no store pessoal e nada foi removido do arquivo. Rode de novo.")
        _drop_fields(profile, plan["fields"])
    removed = 0
    for name, item in removals:
        profile = profiles.get(name)
        if isinstance(profile, dict) and item in profile_secret_fields(profile) and _kind(profile, item) in {"command", "url"}:
            _drop_fields(profile, [item])
            removed += 1
    if not plans and not removed:
        return []
    project.backup(path)  # o original, sem os campos de segredo
    atomic_write_text(path, _dump(current))
    actions = [f"chave/segredos de {len(plans)} profile(s) movidos para o store pessoal e removidos de {path.name}"] if plans else []
    if removed:
        actions.append(f"{removed} comando(s)/URL do repositório removidos de {path.name} sem executar; se eram seus, recrie-os no store pessoal com n8n-agent project credentials set")
    return actions


def _ignore_entries(root: Path) -> tuple[str, ...]:
    """Entradas exigidas; tools/.env (lido pela versão 227cd92, com a chave) só quando existe."""
    return IGNORE_ENTRIES + tuple(name for name in LEGACY_ENV_FILES if name not in IGNORE_ENTRIES and (root / name).is_file())


def _check_gitignore(project: Project) -> Check:
    status = ignore_status(project.root, _ignore_entries(project.root))
    missing = [entry for entry, state in status.items() if state == MISSING]
    overridden = [entry for entry, state in status.items() if state == OVERRIDDEN]
    if not missing and not overridden:
        return Check("gitignore", "ok", "Arquivos locais do n8n-agent ignorados pelo Git.")
    prefix = ".gitignore não ignora" if (project.root / ".gitignore").exists() else "Projeto sem .gitignore: não ignora"
    details = missing + [f"{entry}: a regra existe, mas uma negação (!) depois dela ou num .gitignore mais fundo a anula" for entry in overridden]
    hints = ["--apply acrescenta as entradas que faltam ao .gitignore (com backup); arquivos já rastreados aparecem em arquivos_rastreados."] if missing else []
    if overridden:
        hints.append("Ajuste a regra que anula cada entrada anulada; acrescentá-la de novo não adianta, e nada disso é alterado automaticamente.")
    return Check("gitignore", "manual" if overridden else "migrate", f"{prefix} {len(details)} entrada(s) local(is) do n8n-agent.", details, " ".join(hints),
                 (lambda: _append_ignores(project)) if missing else None)


def _append_ignores(project: Project) -> list[str]:
    path = project.root / ".gitignore"
    missing = [entry for entry, state in ignore_status(project.root, _ignore_entries(project.root)).items() if state == MISSING]
    if not missing:
        return []
    if not path.exists():
        atomic_write_text(path, GITIGNORE_DEFAULTS)  # inclui tools/.env
        return [".gitignore criado com as entradas padrão do n8n-agent"]
    current = path.read_text(encoding="utf-8")
    project.backup(path)
    separator = "\n\n" if current.strip() else ""
    atomic_write_text(path, current.rstrip("\n") + separator + "# n8n-agent: arquivos locais (project migrate)\n" + "\n".join(missing) + "\n")
    return [f".gitignore: {len(missing)} entrada(s) acrescentada(s)"]


def _check_tracked(project: Project) -> Check:
    root = project.root
    if not _inside_git(root):
        if any((folder / ".git").exists() for folder in (root, *root.parents)):  # há repositório, mas o git não respondeu
            return Check("arquivos_rastreados", "blocked", "O git não respondeu neste repositório; arquivos rastreados não conferidos.",
                         hint="Confira o git (por exemplo, safe.directory ou dono da pasta) e rode de novo.")
        return Check("arquivos_rastreados", "ok", "Sem repositório Git: nada rastreado a conferir.")
    result = _git(root, "ls-files", "-z", "--", *(f":(icase){spec}" for spec in TRACKED_LOCAL))  # macOS/Windows: N8N-Agent.Local.json
    if result is None or result.returncode != 0:
        return Check("arquivos_rastreados", "blocked", "git ls-files falhou; arquivos rastreados não conferidos.",
                     hint="Confira o repositório (por exemplo, safe.directory) e rode de novo.")
    tracked = sorted(item for item in result.stdout.split("\0") if item)
    if not tracked:
        return Check("arquivos_rastreados", "ok", "Nenhum arquivo local do n8n-agent rastreado pelo Git.")
    names = []  # o nome como está no índice (a consulta não distingue maiúsculas)
    for spec in TRACKED_LOCAL:
        found = [item for item in tracked if item.casefold() == spec.casefold() or item.casefold().startswith(spec.casefold() + "/")]
        if found:
            names.append(spec if any(item == spec or item.startswith(spec + "/") for item in found) else found[0].split("/")[0] if "/" in spec else found[0])
    command = f"git -C {shlex.quote(str(root))} rm --cached -r -- " + " ".join(shlex.quote(name) for name in dict.fromkeys(names))
    return Check("arquivos_rastreados", "manual", f"{len(tracked)} arquivo(s) local(is) do n8n-agent rastreado(s) pelo Git; o .gitignore não tira do índice o que já está nele.",
                 tracked[:20], f"Revise, rode `{command}` e faça commit; nada é removido automaticamente. Se algum continha chave, ela segue no histórico do Git: gere uma nova no n8n.")


def _state_files(root: Path) -> list[tuple[Path, dict[str, Any] | None]]:
    """Estados de sync (JSON com workflows) em .n8n-agent/state; None = ilegível."""
    directory = state_dir(root)
    found: list[tuple[Path, dict[str, Any] | None]] = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        if path.name == STAMP_FILE:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found.append((path, None))
            continue
        if isinstance(data, dict) and "workflows" in data:
            found.append((path, data))
    return found


def _check_legacy_state(project: Project) -> Check:
    root = project.root
    renames: list[tuple[Path, Path]] = []
    archives: list[Path] = []
    problems: list[str] = []
    for path, data in _state_files(root):
        if data is None:
            problems.append(f"{path.name}: JSON ilegível (conteúdo omitido); status/diff recusam verificar a posse dos arquivos")
            continue
        profile = data.get("profile")
        if not isinstance(profile, str) or not profile:
            problems.append(f"{path.name}: sem profile registrado")
            continue
        current = state_path(root, profile)
        if path.name == current.name:
            continue
        if path.name != f"{_safe(profile)}.json":
            problems.append(f"{path.name}: nome não corresponde ao profile registrado no arquivo")
        elif not current.exists():
            renames.append((path, current))
        else:
            try:
                newer = json.loads(current.read_text(encoding="utf-8")).get("workflows")
            except (OSError, ValueError, AttributeError):
                newer = None
            if isinstance(newer, dict) and set(_dict(data.get("workflows"))) <= set(newer):
                archives.append(path)
            else:
                problems.append(f"{path.name}: o estado atual do profile já existe e o arquivo legado tem registros que ele não tem")
    details = [f"{legacy.name} → {current.name}" for legacy, current in renames]
    details += [f"{legacy.name}: obsoleto (registros já no estado atual); vai para o backup" for legacy in archives] + problems
    if not details:
        return Check("estado_sync_nome_legado", "ok", "Estado de sync com nomes atuais (profile + digest).")
    apply = (lambda: _rename_states(project, renames, archives)) if renames or archives else None
    hint = "--apply renomeia (com backup) só os arquivos cujo profile registrado corresponde exatamente ao nome."
    if problems:
        hint += " Revise os demais em .n8n-agent/state/ manualmente; nada neles é alterado."
    return Check("estado_sync_nome_legado", "manual" if problems else "migrate",
                 "Estado de sync com nome da versão anterior (sem digest do profile).", details, hint, apply)


def _rename_states(project: Project, renames: list[tuple[Path, Path]], archives: list[Path]) -> list[str]:
    actions = []
    for legacy, current in renames:
        if current.exists() or not legacy.exists():
            raise _Conflict("estado de sync mudou durante a migração; rode de novo")
        project.backup(legacy)
        os.replace(legacy, current)
        actions.append(f"{legacy.name} → {current.name}")
    for legacy in archives:
        project.backup(legacy)
        legacy.unlink()
        actions.append(f"{legacy.name} obsoleto movido para o backup")
    return actions


def _check_state_identity(project: Project) -> Check:
    root = project.root
    files = _state_files(root)
    names = {path.name for path, _ in files}
    counts: dict[str, int] = {}
    shared: list[str] = []
    for path, data in files:
        profile = (data or {}).get("profile")
        if not isinstance(profile, str) or not profile:
            continue
        current = state_path(root, profile).name
        if path.name != current and current in names:
            continue  # legado obsoleto: vale o estado atual
        groups = [(_dict(data.get("workflows")), None)]
        groups += [(_dict(item.get("workflows")), item.get("connection_identity")) for item in _dict(data.get("tree_namespaces")).values() if isinstance(item, dict)]
        missing = sum(1 for records, identity in groups for record in records.values()
                      if isinstance(record, dict) and (not (record.get("connection_identity") or identity) or not record.get("remote_hash")))
        if missing:
            counts[profile] = counts.get(profile, 0) + missing
        # A 227cd92 gravava no mesmo arquivo workflows cujo nome vira o mesmo slug (acentos, mesmo nome em dois projetos).
        for file, entries in sorted(file_index(root, data or {}).items()):
            ids = sorted({wid for wid, _ in entries})
            if len(ids) > 1:
                shared.append(f"profile {profile}: {_rel(root, Path(file))} é o arquivo de {len(ids)} workflows ({', '.join(ids)}); o conteúdo é de um só deles")
                counts.setdefault(profile, 0)
    if not counts:
        return Check("estado_sync_identidade", "ok", "Registros de sync com identidade de conexão e hash remoto.")
    commands = "; ".join(f"n8n-agent cloud sync rebaseline --write {_at(root)} --profile {shlex.quote(name)}" for name in sorted(counts))
    total = sum(counts.values())
    summary = (f"{total} registro(s) de sync sem identidade de conexão ou hash remoto (versão anterior): push recusa e status/diff tratam esses arquivos como sem base."
               if total else "Registros de sync com identidade de conexão e hash remoto.")
    return Check("estado_sync_identidade", "manual",
                 summary + (f" {len(shared)} arquivo(s) compartilhado(s) por mais de um workflow." if shared else ""),
                 [f"profile {name}: {count} registro(s)" for name, count in sorted(counts.items()) if count] + shared,
                 f"Rode {commands}. O rebaseline refaz a base a partir do remoto sem sobrescrever edições locais; ele conecta ao n8n, então resolva antes "
                 "as pendências de credenciais (store_pessoal_projeto, credenciais_legadas, vinculo_chave_host)."
                 + (" Arquivo compartilhado não ganha base: o rebaseline o marca como shared_file e mostra, para cada ID, o `n8n-agent cloud pull ID --path ARQUIVO--ID.json` "
                    "que separa os workflows; confira com `n8n-agent local diff` qual conteúdo fica. Até lá, push e pull recusam esse arquivo sem --force." if shared else ""))


def _registration_state(client: str, config_path: Path, skill_path: Path) -> tuple[bool, bool]:
    has_mcp = False
    if config_path.is_file():
        raw = config_path.read_text(encoding="utf-8", errors="ignore")
        try:
            document = tomllib.loads(raw) if client == "codex" else json.loads(raw) if raw.strip() else {}
            servers = document.get("mcp_servers" if client == "codex" else "mcpServers")
            if servers is None and client == "copilot":
                servers = document  # formato sem mcpServers aceito pelo Copilot no projeto
            has_mcp = isinstance(servers, dict) and NAME in servers
        except (ValueError, AttributeError):
            has_mcp = NAME in raw  # inválido: só interessa se menciona o servidor
    return has_mcp, skill_path.is_file()


def _mcp_entry(client: str, path: Path) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
        document = tomllib.loads(raw) if client == "codex" else json.loads(raw) if raw.strip() else {}
        servers = document.get("mcp_servers" if client == "codex" else "mcpServers")
        servers = document if servers is None and client == "copilot" else servers
        return servers.get(NAME) if isinstance(servers, dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def _managed(client: str, component: str, path: Path) -> bool:
    """Conteúdo gerado por uma versão do n8n-agent e nunca editado: atualizá-lo não perde nada do usuário."""
    if component == "skill":
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest() in KNOWN_SKILL_SHA256
        except OSError:
            return False
    entry = _mcp_entry(client, path)
    args = entry.get("args") if isinstance(entry, dict) else None
    generated = {"command": "n8n-agent", "args": args, **({"type": "local", "tools": ["*"]} if client == "copilot" else {})}
    # A da 227cd92, ou a desta versão com outro --project-id (cópia de template), que o servidor recusaria.
    return entry == LEGACY_MCP_ENTRY or (isinstance(args, list) and len(args) == 3 and args[:2] == ["mcp", "--project-id"] and isinstance(args[2], str) and entry == generated)


def _check_clients(project: Project) -> Check:
    root = project.root
    config = find_project_config(root)
    raw_id = _load(config).get("id")
    pending, conflicts, broken, waiting = [], [], [], []
    for client in CLIENTS:
        config_path, skill_path = _locations(client, "project", root, Path.home())
        has_mcp, has_skill = _registration_state(client, config_path, skill_path)
        if not (has_mcp or has_skill):
            continue
        if config.name != "n8n-agent.json":
            broken.append(f"{client}: o registro e o servidor MCP exigem o config com o nome n8n-agent.json, e este projeto usa {config.name}; "
                          f"renomeie-o (por exemplo, `git mv {config.name} n8n-agent.json`) e rode de novo")
            continue
        if not (isinstance(raw_id, str) and raw_id.strip()):
            waiting.append(f"{client}: conferido depois que o --apply gravar o id do projeto (id_projeto), na mesma execução")
            continue
        components = "both" if has_mcp else "skill"  # só completa o que já foi registrado; nunca adiciona MCP
        try:
            plan = register_client(client, "project", root, components=components)
        except (ValueError, OSError):
            broken.append(f"{client}: configuração ilegível ou n8n-agent.json sem id; arquivo preservado")
            continue
        edited = []
        for item in plan["entries"]:
            path = Path(item["path"])
            component = "skill" if path == skill_path else "mcp"
            if item["action"] in {"create", "update"}:
                pending.append((client, component, False, f"{item['action']} {_rel(root, path)}"))
            elif item["action"] == "conflict" and _managed(client, component, path):
                pending.append((client, component, True, f"update {_rel(root, path)} (gerado por versão anterior, sem edição)"))
            elif item["action"] == "conflict":
                edited.append(_rel(root, path))
        if edited:
            conflicts.append((client, components, edited))
    details = [f"{client}: {label}" for client, _, _, label in pending]
    details += [f"{client}: {', '.join(paths)} diverge do registro desta versão e foi editado (comando, raiz ou skill alterados à mão)" for client, _, paths in conflicts]
    details += broken + waiting
    if not details:
        return Check("registro_clientes", "ok", "Registros de clientes do projeto atualizados (ou nenhum cliente registrado).")
    hints = ["O registro é isolado pelo id do projeto: o --apply grava o id antes e confere o registro em seguida."] if waiting else []
    if pending:
        hints.append("--apply completa os registros e atualiza os gerados por versões anteriores (conteúdo conhecido), com backup; edições suas não são tocadas.")
    if conflicts:
        reviews = "; ".join(f"`n8n-agent project register {_at(root)} --client {client} --scope project --components {components}`" for client, components, _ in conflicts)
        hints.append(f"Revise o plano com {reviews} e, se estiver correto, repita com --replace --apply (substitui só a entrada n8n-agent e a skill).")
    if broken:
        hints.append("Corrija o que está indicado em cada cliente; a configuração dele nunca é sobrescrita automaticamente.")
    return Check("registro_clientes", "manual" if conflicts or broken else "migrate", "Registro de MCP/skill nos clientes diverge do que esta versão gera.",
                 details, " ".join(hints), (lambda: _apply_clients(project, pending)) if pending else None)


def _apply_clients(project: Project, pending: list[tuple[str, str, bool, str]]) -> list[str]:
    actions = []
    for client, component, replace, _ in pending:
        config_path, skill_path = _locations(client, "project", project.root, Path.home())
        if replace and not _managed(client, component, skill_path if component == "skill" else config_path):
            raise _Conflict(f"registro de {client} mudou durante a migração; rode de novo")
        plan = register_client(client, "project", project.root, components=component, replace=replace)
        if plan["conflicts"] and not replace:
            raise _Conflict(f"registro de {client} mudou durante a migração; rode de novo")
        for item in plan["entries"]:
            if item["action"] == "update":
                path = Path(item["path"])
                project.backup(path, None if path == skill_path else _client_backup)
        result = register_client(client, "project", project.root, components=component, apply=True, replace=replace)
        if not result.get("applied"):
            raise _Conflict(f"registro de {client} incompleto; confira os arquivos e rode de novo")
        actions.append(f"{client} ({component}): {len(result['written'])} arquivo(s) gravado(s)")
    return actions


def _check_project_store(project: Project) -> Check:
    root, run = project.root, project.run
    project.flagged = set()
    if not secret_store_path().exists():
        return Check("store_pessoal_projeto", "ok", "Sem store pessoal nesta máquina.")
    if run.store_inside_project():
        return Check("store_pessoal_projeto", "manual", "Store pessoal dentro de um projeto: nenhuma alteração automática nele.", hint=_STORE_INSIDE)
    try:
        store = load_secret_store()
    except (OSError, ValueError):
        return Check("store_pessoal_projeto", "blocked", "Store pessoal ilegível; conteúdo omitido.", hint="Confira o JSON do store pessoal (fora do repositório) e rode de novo.")
    config = load_project_config(root)
    project_id, at = _effective_id(root), _at(root)
    stored_profiles, config_profiles, instances = _stored_profiles(store, project_id), _dict(config.get("profiles")), _dict(store.get("instances"))
    versioned, local = _file_profiles(config.get("_configFile")), _file_profiles(config.get("_localConfigFile"))
    fixes: list[tuple[str, str, Any, str]] = []
    details, manual = [], []
    for name in sorted({*stored_profiles, *config_profiles}, key=str):
        stored, merged, quoted = _dict(stored_profiles.get(name)), _dict(config_profiles.get(name)), shlex.quote(str(name))
        ref = _field(merged, _REF_FIELDS) or _field(stored, _REF_FIELDS)
        instance = instances.get(ref) if ref else None
        if ref and not isinstance(instance, dict):
            manual.append(f"profile {name}: credentialRef {ref!r} aponta para instância ausente do store pessoal; crie-a com "
                          f"`n8n-agent project credentials {at} set --instance {shlex.quote(ref)} --host URL --api-key-stdin --no-link` ou remova a referência")
        instance = _dict(instance)
        files = (_dict(local.get(name)), _dict(versioned.get(name)))  # mesma precedência da execução: o local antes do versionado
        file_host = _field(files[0], _HOST_FIELDS) or _field(files[1], _HOST_FIELDS)
        host_field = next((item for item in _HOST_FIELDS if stored.get(item)), None)
        if host_field:
            normalized = _normalized(stored[host_field])
            if normalized is None:
                manual.append(f"profile {name}: host salvo no store pessoal inválido")
                project.flagged.add(str(name))
            elif normalized != stored[host_field]:
                fixes.append((str(name), host_field, stored[host_field], normalized))
                details.append(f"profile {name}: host do store pessoal não normalizado (por exemplo, URL de Settings/API); passa a {normalized}")
        elif _keyed(stored):
            project.flagged.add(str(name))  # chave sem host (recusada em tempo de execução): tratada aqui, não repete em vinculo_chave_host
            target = _normalized(file_host or _field(instance, _HOST_FIELDS))
            if target and project.copies:  # vincular pela ordem da varredura mandaria a chave de uma cópia ao host de outra
                manual.append(f"profile {name}: chave no store pessoal sem host; não é vinculada a {target} porque {_shared_note(project)}")
            elif target:
                fixes.append((str(name), "host", None, target))
                details.append(f"profile {name}: chave no store pessoal sem host; será vinculada a {target} (host efetivo do profile)")
            else:
                manual.append(f"profile {name}: chave no store pessoal sem host conhecido; informe-o com `n8n-agent project credentials {at} set --profile {quoted} --host URL`")
        # Vínculo da execução: a chave do store (do profile, senão da instância) só vai ao host do mesmo registro.
        record = stored if _keyed(stored) else instance if _keyed(instance) else None
        bound = _field(record, _HOST_FIELDS)
        if bound and file_host and not any(_keyed(item) for item in files) and host_identity(bound) != host_identity(file_host):
            project.flagged.add(str(name))
            if record is stored:
                manual.append(f"profile {name}: a chave do store pessoal está vinculada a {_shown(bound)}, mas o config do repositório define {_shown(file_host)}, "
                              f"e esta versão recusa a conexão; se o host do config está certo, reinforme a chave com "
                              f"`n8n-agent project credentials {at} set --profile {quoted} --host URL --api-key-stdin` (ou --api-key-command); senão alinhe ou remova o host do config")
            else:
                manual.append(f"profile {name}: a chave da instância {ref!r} está vinculada a {_shown(bound)}, mas o config do repositório define {_shown(file_host)}, "
                              "e a chave da instância seria enviada a ele; remova o host do config ou alinhe-o à instância")
    if not fixes and not manual:
        return Check("store_pessoal_projeto", "ok", "Registros deste projeto no store pessoal coerentes (chave vinculada ao host do config, referências válidas).")
    status = "manual" if manual or not run.include_personal_store else "migrate"
    hint = _FLAG_HINT if fixes and not run.include_personal_store else "--apply grava o host nos registros listados, sob o lock do store." if fixes else None
    if manual:
        hint = ((hint + " ") if hint else "") + "Os demais itens exigem decisão sua: siga a orientação de cada um."
    apply = (lambda: _apply_project_store(project, project_id, fixes)) if fixes and run.include_personal_store else None
    return Check("store_pessoal_projeto", status, "Registros deste projeto no store pessoal precisam de ajuste.", details + manual, hint, apply)


def _apply_project_store(project: Project, project_id: str, fixes: list[tuple[str, str, Any, str]]) -> list[str]:
    def mutate(store: dict[str, Any]) -> None:
        profiles = _stored_profiles(store, project_id)
        for name, host_field, before, value in fixes:
            stored = profiles.get(name)
            if not isinstance(stored, dict) or stored.get(host_field) != before or (before is None and _field(stored, _HOST_FIELDS)):
                raise _Conflict("o store pessoal mudou durante a migração; rode de novo")
            stored[host_field] = value

    _update_store(project.run, mutate)
    return [f"host vinculado/normalizado em {len(fixes)} profile(s) do store pessoal"]


def _env_file(path: Path) -> dict[str, str]:
    """Variáveis de um .env, com o mesmo parser simples da versão 227cd92."""
    values = {}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _dotenv(root: Path) -> tuple[str, dict[str, str]] | None:
    """Primeiro .env que a versão 227cd92 lia (raiz, depois tools/.env)."""
    return next(((name, _env_file(root / name)) for name in LEGACY_ENV_FILES if (root / name).is_file()), None)


def _credentials_pair(value: Any) -> tuple[str, str] | None:
    """Primeiro par host/chave de credentials.json do n8nac, na ordem de busca da versão 227cd92."""
    if isinstance(value, dict):
        for host, key in _dict(value.get("hosts")).items():
            if isinstance(host, str) and isinstance(key, str):
                return host.removesuffix("/api/v1"), key
        host = next((value[name] for name in ("host", "url", "baseUrl", "N8N_HOST", "N8N_API_URL") if value.get(name)), None)
        key = next((value[name] for name in ("apiKey", "api_key", "key", "N8N_API_KEY") if value.get(name)), None)
        if isinstance(host, str) and isinstance(key, str):
            return host.removesuffix("/api/v1"), key
        value = list(value.values())
    return next((pair for pair in map(_credentials_pair, value) if pair), None) if isinstance(value, list) else None


def _check_legacy_credentials(project: Project) -> Check:
    """A 227cd92 completava o profile sem host e chave com .env (ou tools/.env) e com o n8nac; esta versão só lê o profile. N8N_API_KEY
    em texto num .env do projeto fica pendente (manual) enquanto estiver no arquivo, mesmo depois de copiada para o store."""
    root, run = project.root, project.run
    at = _at(root)
    dotenv = _dotenv(root)
    env_host = _normalized((dotenv[1].get("N8N_HOST") or dotenv[1].get("N8N_API_URL")) if dotenv else None)
    pair = (dotenv[0], env_host, dotenv[1]["N8N_API_KEY"]) if dotenv and env_host and dotenv[1].get("N8N_API_KEY") else None
    try:
        nac = None if pair else _credentials_pair(json.loads((Path.home() / N8NAC_CREDENTIALS).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        nac = None
    exposed = [f"{name} guarda N8N_API_KEY em texto, legível por agentes e ferramentas com acesso à pasta, e esta versão não o lê: quando a chave estiver no store "
               f"pessoal (confira com `n8n-agent project credentials {at} list`), apague N8N_API_KEY e N8N_HOST de {name}; se outra ferramenta precisa deles, "
               "guarde-os fora da pasta do projeto" for name in LEGACY_ENV_FILES if (root / name).is_file() and _env_file(root / name).get("N8N_API_KEY")]
    if pair is None and nac is None:
        if not exposed:
            return Check("credenciais_legadas", "ok", "Sem .env com N8N_HOST/N8N_API_KEY nem credenciais do n8nac (fontes que a versão 227cd92 também lia).")
        return Check("credenciais_legadas", "manual", "Chave da API do n8n em texto num .env do projeto.", exposed, "Apague a linha do arquivo; nada é alterado automaticamente.")
    config = load_project_config(root)
    active = active_profile(config)
    label, host = (pair[0], pair[1]) if pair else (f"~/{N8NAC_CREDENTIALS}", _normalized(nac[0]))
    details, manual, plans = [], [], []
    declared = {*_file_profiles(config.get("_configFile")), *_file_profiles(config.get("_localConfigFile"))}  # sem o "default" implícito
    for name in sorted({*declared, active}, key=str):
        resolved = resolve_project_credentials(root, profile=name)
        effective, quoted = resolved.get("host"), shlex.quote(str(name))
        if resolved.get("blocked"):
            continue
        if api_key_present(resolved):
            if pair and name == active and effective and host_identity(effective) != host_identity(pair[1]):
                target = shlex.quote(pair[1])
                manual.append(f"profile {name}: a versão anterior, sem --profile, usava N8N_HOST/N8N_API_KEY de {label} ({pair[1]}) antes do profile; esta usa só o profile "
                              f"({_shown(effective)}). Confirme o host certo: se for o do profile, nada muda; se for o de {label}, grave-o no profile com "
                              f"`n8n-agent project profile {at} set-active {quoted} --host {target}` e salve a chave dele com "
                              f"`n8n-agent project credentials {at} set --profile {quoted} --host {target} --api-key-stdin`")
            continue
        if host is None:
            manual.append(f"profile {name}: sem chave nesta versão; o host de {label} é inválido (conteúdo omitido)")
            continue
        prefix = f"profile {name}: sem chave nesta versão; a anterior usava a de {label} (host {host})"
        command = f"`n8n-agent project credentials {at} set --profile {quoted} --host {shlex.quote(host)} --api-key-stdin`"
        if effective and host_identity(effective) != host_identity(host):
            manual.append(f"{prefix}, mas o host efetivo do profile é {_shown(effective)}: confirme qual vale e salve a chave dele com {command}")
        elif pair and name == active and project.copies:
            manual.append(f"{prefix}; não é copiada para o store pessoal porque {_shared_note(project)}")
        elif pair and name == active and not run.store_inside_project():
            plans.append((str(name), host, pair[2]))
            details.append(f"{prefix}; será copiada para o store pessoal, vinculada a esse host")
        else:
            manual.append(f"{prefix}; salve-a no store pessoal com {command}")
    manual += exposed
    if not details and not manual:
        return Check("credenciais_legadas", "ok", f"Profiles com chave própria nesta versão; {label} não é mais lido.")
    hints = []
    if plans:
        hints.append(_FLAG_HINT if not run.include_personal_store else f"--apply copia a chave para o store pessoal, vinculada ao host mostrado; depois apague-a de {label}.")
    if manual:
        hints.append("Os demais itens exigem decisão sua: siga a orientação de cada um.")
    return Check("credenciais_legadas", "manual" if manual or not run.include_personal_store else "migrate",
                 "Esta versão não lê .env nem as credenciais do n8nac: o profile precisa da própria chave.", details + manual, " ".join(hints),
                 (lambda: _import_legacy_keys(project, plans, label)) if plans and run.include_personal_store else None)


def _save_bound_keys(project: Project, plans: list[tuple[str, str, str]]) -> None:
    """Grava (profile, host, chave) no registro deste projeto no store pessoal, com o host no mesmo registro (regra de vínculo);
    recusa registro que, desde a verificação, ganhou chave, comando ou outro host."""
    project_id = _effective_id(project.root)

    def mutate(store: dict[str, Any]) -> None:
        record = store["projects"].setdefault(project_id, {})
        if not isinstance(record, dict) or not isinstance(record.setdefault("profiles", {}), dict):
            raise _Conflict("registro do projeto no store pessoal fora do formato; nada foi gravado")
        record.setdefault("root", project.root.as_posix())
        for name, host, key in plans:
            stored = record["profiles"].setdefault(name, {})
            bound = _field(stored, _HOST_FIELDS)
            if not isinstance(stored, dict) or _keyed(stored) or (bound and host_identity(bound) != host_identity(host)):
                raise _Conflict("o store pessoal mudou durante a migração; nada foi gravado")
            stored.update({} if bound else {"host": host}, api_key=key)

    _update_store(project.run, mutate)


def _import_legacy_keys(project: Project, plans: list[tuple[str, str, str]], label: str) -> list[str]:
    _save_bound_keys(project, plans)
    return [f"chave de {label} copiada para o store pessoal em {len(plans)} profile(s), vinculada ao host; apague N8N_API_KEY de {label} "
            "(credenciais_legadas fica manual enquanto ela estiver no arquivo)"]


def _check_connections(project: Project) -> Check:
    """Conexão que a versão anterior aceitava e esta recusa (resolve_project_credentials): chave do n8n-agent.local.json sem host no
    mesmo arquivo, chave do ambiente (N8N_API_KEY, apiKeyEnv) com o host do config, host recusado. Segredo versionado e vínculos
    do store já apontados por outras verificações não se repetem aqui."""
    root, run, at = project.root, project.run, _at(project.root)
    config = load_project_config(root)
    local, merged = _file_profiles(config.get("_localConfigFile")), _dict(config.get("profiles"))
    details, manual, plans = [], [], []
    for name in sorted({*_file_profiles(config.get("_configFile")), *local, active_profile(config)} - project.flagged, key=str):
        resolved = resolve_project_credentials(root, profile=name)
        reason, source, origin, host = (resolved.get(item) for item in ("blocked_reason", "api_key_source", "host_source", "host"))
        mine, quoted, variable = _dict(local.get(name)), shlex.quote(str(name)), _field(merged.get(name), _ENV_REF_FIELDS)
        save = f"`n8n-agent project credentials {at} set --profile {quoted} --host {shlex.quote(str(host or 'URL'))} --api-key-stdin`"
        # apiKeyEnv sem a variável nesta execução: quando ela existir, a chave só segue com o host do ambiente ou com apiKeyEnv e host no local.
        unset_ref = (variable and not os.environ.get(variable) and not os.environ.get("N8N_API_KEY") and host and origin != "env"
                     and resolved.get("host_binding") != "bound"
                     and not (_field(mine, _ENV_REF_FIELDS) == variable and host_identity(_field(mine, _HOST_FIELDS)) == host_identity(host)))
        if reason == "host_binding" and source == "local_config" and origin != "env":
            prefix = f"profile {name}: a chave do n8n-agent.local.json não tem host no mesmo arquivo; a versão anterior a enviava a {_shown(host)}, e esta recusa a conexão"
            keys = {mine[item] for item in _KEY_FIELDS if isinstance(mine.get(item), str) and mine[item]}
            stored = _dict(_stored_profiles(load_secret_store(), _effective_id(root)).get(name))
            bound = _field(stored, _HOST_FIELDS)
            blocker = ("o store pessoal já tem chave ou comando para este profile, que vale quando a do arquivo sai: confira qual é a certa" if _keyed(stored)
                       else "o host salvo no store pessoal para este profile é outro" if bound and host_identity(bound) != host_identity(host)
                       else "o arquivo não tem exatamente uma chave em texto para o profile" if len(keys) != 1
                       else _shared_note(project) if project.copies
                       else "o store pessoal fica dentro de um projeto" if run.store_inside_project() else None)
            if blocker:
                manual.append(f"{prefix}. Defina profiles.{name}.host no n8n-agent.local.json com o host desta chave, ou mova-a para o store pessoal com {save} "
                              f"e apague-a do arquivo ({blocker})")
            else:
                plans.append((str(name), str(host), next(iter(keys))))
                details.append(f"{prefix}; será movida para o store pessoal, vinculada a esse host, e apagada do arquivo")
        elif reason == "host_binding" and source == "env" and os.environ.get("N8N_API_KEY"):
            manual.append(f"profile {name}: N8N_API_KEY está no ambiente desta execução sem N8N_HOST do mesmo servidor; esta versão só envia a chave do ambiente ao host "
                          f"do ambiente e recusa a conexão com {_shown(host)}, em todos os projetos. Remova N8N_API_KEY do ambiente (shell, arquivo de inicialização "
                          "do shell e configuração do cliente MCP) para usar a chave salva do profile, ou defina N8N_HOST junto")
        elif (reason == "host_binding" and source == "env") or (reason is None and unset_ref):
            when = "" if reason else f" ({variable} não está definida nesta execução; vale quando estiver)"
            manual.append(f"profile {name}: a chave vem de apiKeyEnv ({variable}){when}; a versão anterior a enviava a {_shown(host)}, e esta só envia a chave do ambiente "
                          f"ao host do ambiente ou a um host vinculado a ela. Grave o host junto do apiKeyEnv no n8n-agent.local.json "
                          f"(profiles.{name}: host {_shown(host)} e apiKeyEnv {variable}), defina N8N_HOST, ou salve a chave no store pessoal com {save}")
        elif reason and reason != "versioned_secret":  # segredo versionado: segredos_config_versionado
            manual.append(f"profile {name}: esta versão recusa a conexão. " + str(resolved["blocked"]).removesuffix(" Nenhuma requisição foi feita."))
    if not details and not manual:
        return Check("vinculo_chave_host", "ok", "Conexões dos profiles aceitas pelo vínculo chave/host desta versão (as recusas ligadas ao store aparecem em store_pessoal_projeto).")
    hints = []
    if plans:
        hints.append(_FLAG_HINT if not run.include_personal_store else "--apply move a chave do n8n-agent.local.json para o store pessoal, vinculada ao host mostrado, "
                     "e a apaga do arquivo (o backup do arquivo sai sem ela).")
    if manual:
        hints.append("Os demais itens exigem decisão sua: siga a orientação de cada um; até lá, esta versão não conecta com esses profiles.")
    return Check("vinculo_chave_host", "manual" if manual or not run.include_personal_store else "migrate",
                 "Profile que a versão anterior conectava e esta recusa: a chave só vai ao host vinculado a ela.", details + manual, " ".join(hints),
                 (lambda: _move_local_keys(project, plans)) if plans and run.include_personal_store else None)


def _move_local_keys(project: Project, plans: list[tuple[str, str, str]]) -> list[str]:
    path = find_local_config(project.root)
    if path is None:
        raise _Conflict("n8n-agent.local.json sumiu durante a migração; nada foi movido")
    _save_bound_keys(project, plans)  # store antes do arquivo: uma falha no meio deixa a chave nos dois lugares, nunca em nenhum
    current = _load(path)
    profiles = _dict(current.get("profiles"))
    for name, _, key in plans:
        profile = profiles.get(name)
        if not isinstance(profile, dict) or {str(profile[item]) for item in _KEY_FIELDS if profile.get(item)} != {key}:
            raise _Conflict(f"{path.name} mudou durante a migração; a chave já está no store pessoal e nada foi apagado do arquivo. Rode de novo.")
        _drop_fields(profile, list(_KEY_FIELDS))
    project.backup(path)  # o original, sem os campos de segredo
    atomic_write_text(path, _dump(current))
    return [f"chave de {len(plans)} profile(s) movida de {path.name} para o store pessoal, vinculada ao host, e apagada do arquivo"]


def _check_backups(project: Project) -> Check:
    """Backups de config gravados por execução anterior do migrate sem redação (a cópia ficava com a chave)."""
    directory = state_dir(project.root) / "backups"
    leaked = []
    for path in sorted(directory.glob("*/*")) if directory.is_dir() else []:
        if path.name in (*CONFIG_FILENAMES, *LOCAL_CONFIG_FILENAMES) and path.is_file():
            try:
                data = _load(path)
            except (OSError, ValueError):
                continue
            if _without_secrets(data) != data:
                leaked.append(path)
    if not leaked:
        return Check("backups_redacao", "ok", "Backups da migração sem valores de segredos (ou nenhum backup).")
    return Check("backups_redacao", "migrate", f"{len(leaked)} backup(s) de config com chave ou segredo, gravados por execução anterior do migrate.",
                 [_rel(project.root, path) for path in leaked], "--apply tira desses backups os campos de segredo (sem nova cópia); o resto do arquivo fica igual.",
                 lambda: _redact_backups(leaked))


def _redact_backups(paths: list[Path]) -> list[str]:
    for path in paths:
        atomic_write_text(path, _config_backup(path))
    return [f"{len(paths)} backup(s) de config sem os valores de segredo"]


def _check_journals(project: Project) -> Check:
    directory = state_dir(project.root) / "setup"
    details = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            data = _load(path)
            choices = _dict(data.get("choices"))
            kinds = []
            if choices.get("new_project") and choices.get("remote_project_id"):
                if (_created(data, "create_project", {"name": choices["new_project"]}) or {}).get("project_id") != choices["remote_project_id"]:
                    kinds.append("projeto")
            if choices.get("new_folder") and choices.get("remote_folder_id"):
                project_id = choices.get("remote_project_id") or (_created(data, "create_project", {"name": choices.get("new_project")}) or {}).get("project_id")
                intent = {"project_id": project_id, "name": choices["new_folder"], "parent_id": choices.get("parent_folder_id") or "0"}
                if (_created(data, "create_folder", intent) or {}).get("folder_id") != choices["remote_folder_id"]:
                    kinds.append("pasta")
        except (OSError, ValueError, AttributeError, TypeError):
            details.append(f"{_rel(project.root, path)}: journal ilegível; o setup recusa retomar")
            continue
        if kinds:
            details.append(f"profile {data.get('profile') or path.stem}: {', '.join(kinds)}")
    if not details:
        return Check("journal_setup", "ok", "Journals de setup coerentes (ou nenhum).")
    return Check("journal_setup", "manual", "Journal de setup gravado por versão anterior com escolhas contraditórias: criação pendente junto com o ID de outro recurso; uma retomada sem flags reutilizaria o ID antigo.",
                 details, "Retome o setup informando a escolha explicitamente (--remote-project-id ID ou --new-project NOME; --remote-folder-id ID ou --new-folder NOME). "
                          "Se o setup já terminou, remova o journal em .n8n-agent/state/setup/. Nada é alterado automaticamente.")


def _walk_files(directory: Path, suffix: str):
    for current, dirs, files in os.walk(directory):
        dirs[:] = sorted(name for name in dirs if name not in SCAN_SKIP)
        for name in sorted(files):
            if name.endswith(suffix):
                yield Path(current) / name


def _check_workflow_secrets(project: Project) -> Check:
    root = project.root
    directory = workflows_dir(root, load_project_config(root))
    flagged = []
    for path in _walk_files(directory, ".json") if directory.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("nodes"), list):
            try:
                assert_versionable_export(data)
            except ExportSafetyError as exc:
                flagged.append(f"{_rel(root, path)}: {', '.join(exc.paths[:3])}")
    if not flagged:
        return Check("segredos_em_workflows", "ok", "Workflows locais sem segredos literais reconhecidos.")
    return Check("segredos_em_workflows", "manual", f"{len(flagged)} workflow(s) local(is) com segredo literal (exportados sem a proteção atual de pull).",
                 flagged[:20], "Troque os valores por credenciais do n8n ou expressões com variável de ambiente e revise antes do commit; os caminhos indicam onde, sem mostrar valores. " + _ROTATE)


_INLINE_PAIR = re.compile(r"(?:^|; )(?:name|key): (?P<name>.*?); (?:value|values): (?P<value>.*?)(?=; [\w$\[\].-]+: |$)")
_BLOCK_KEY = re.compile(r"^ *(?P<key>name|key|value|values):(?: (?P<value>.*))?$")


def _sensitive_literal(name: str, value: str | None) -> bool:
    value = (value or "").strip()
    if len(value) > 1 and value[0] in "'\"" and value[-1] == value[0]:
        value = value[1:-1]
    return bool(SENSITIVE_KEY_RE.search(name)) and value not in {"<redacted>", "|", ""} and _literal_secret(value)


def _unredacted_pair(text: str) -> bool:
    """Par nome/valor de header/parâmetro sensível com valor literal num exemplo TOON (linha ou bloco)."""
    pending: dict[int, str] = {}
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        pending = {level: name for level, name in pending.items() if level <= indent}
        if stripped.startswith("- ") and "; " in stripped:
            if any(_sensitive_literal(match["name"], match["value"]) for match in _INLINE_PAIR.finditer(stripped[2:])):
                return True
            pending.pop(indent, None)
            continue
        match = _BLOCK_KEY.match(line)
        if match and match["key"] in {"name", "key"}:
            pending[indent] = match["value"] or ""
        elif match and indent in pending:
            if _sensitive_literal(pending.pop(indent), match["value"]):
                return True
        else:
            pending.pop(indent, None)
    return False


def _check_examples(project: Project) -> Check:
    root = project.root
    directory = examples_dir(root, load_project_config(root))
    flagged = []
    for path in sorted(directory.rglob("*.toon")) if directory.is_dir() else []:
        try:
            if _unredacted_pair(path.read_text(encoding="utf-8")):
                flagged.append(_rel(root, path))
        except (OSError, ValueError):
            continue
    if not flagged:
        return Check("exemplos_redacao", "ok", "Exemplos TOON sem valor sensível exposto em pares nome/valor.")
    return Check("exemplos_redacao", "manual", f"{len(flagged)} exemplo(s) TOON com valor de header/parâmetro sensível sem redação (gerados por versão anterior).",
                 flagged[:20], f"Remova esses arquivos e suas entradas no manifest.json e rode n8n-agent examples ingest {_at(root)} --all para regenerá-los com a redação atual. " + _ROTATE)


def _stamp_state(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        data = _load(path)
    except (OSError, ValueError):
        return "invalid", {}
    value = data.get("format")
    if not isinstance(value, int) or isinstance(value, bool):
        return "invalid", data
    return ("newer" if value > FORMAT else "current" if value == FORMAT else "older"), data


def _legacy_stamp(root: Path) -> Path | None:
    """format.json gravado como carimbo pela fase anterior; com workflows ou profile, é o estado do profile 'format'."""
    path = state_dir(root) / LEGACY_STAMP_FILE
    try:
        data = _load(path) if path.is_file() else {}
    except (OSError, ValueError):
        return None
    return path if isinstance(data.get("format"), int) and "workflows" not in data and "profile" not in data else None


def _stamp(root: Path) -> tuple[str, dict[str, Any], bool]:
    """(estado, dados, carimbo no nome anterior). O carimbo é local (.n8n-agent/state, fora do Git)."""
    path = state_dir(root) / STAMP_FILE
    if path.exists():
        return (*_stamp_state(path), False)
    legacy = _legacy_stamp(root)
    return (*_stamp_state(legacy), True) if legacy else ("absent", {}, False)


def _check_stamp(project: Project) -> Check:
    state, data, legacy = _stamp(project.root)
    if state == "newer":
        return Check("carimbo_formato", "blocked", f"Projeto marcado com formato {data['format']}, mais novo que o desta versão ({FORMAT}); nenhuma migração foi aplicada.",
                     hint="Atualize o n8n-agent (por exemplo, uv tool upgrade n8n-agent-mcp) antes de usar este projeto.")
    if state == "current" and not legacy:
        return Check("carimbo_formato", "ok", f"Formato {FORMAT} (versão {data.get('package_version') or 'desconhecida'}, migrado em {data.get('migrated_at') or 'data desconhecida'}).")
    summary = {"absent": "Projeto sem carimbo local de formato", "invalid": "Carimbo de formato ilegível",
               "older": f"Projeto marcado com formato antigo ({data.get('format')})", "current": f"Carimbo de formato no nome anterior ({LEGACY_STAMP_FILE})"}[state]
    if project.failed:
        return Check("carimbo_formato", "migrate", summary + ".", ["não gravado: outra migração deste projeto falhou nesta execução"])
    hint = f"--apply grava .n8n-agent/state/{STAMP_FILE} (local, fora do Git) com o formato {FORMAT}, a versão do pacote e a data."
    # Sem nada pendente, a falta do carimbo não é migração: clone limpo ou projeto criado por esta versão (CI passa).
    if not project.pending:
        return Check("carimbo_formato", "ok", summary + ": nada a migrar (clone novo ou projeto criado por esta versão).", hint=hint, apply=lambda: _write_stamp(project))
    return Check("carimbo_formato", "migrate", summary + " (criado ou usado por versão anterior).", hint=hint, apply=lambda: _write_stamp(project))


def _write_stamp(project: Project) -> list[str]:
    path = state_dir(project.root) / STAMP_FILE
    if path.exists():
        project.backup(path)
    atomic_write_text(path, _dump({"format": FORMAT, "package_version": _package_version(), "migrated_at": _now()}))
    legacy = _legacy_stamp(project.root)
    if legacy is not None:
        project.backup(legacy)
        legacy.unlink()
    return [f"carimbo do formato {FORMAT} gravado em .n8n-agent/state/{STAMP_FILE}"]


# Ordem importa no --apply: o id vem antes dos registros de clientes, e o carimbo por último.
PROJECT_CHECKS: tuple[tuple[str, Callable[[Project], Check]], ...] = (
    ("id_projeto", _check_project_id), ("segredos_config_versionado", _check_versioned_secrets), ("gitignore", _check_gitignore),
    ("arquivos_rastreados", _check_tracked), ("estado_sync_nome_legado", _check_legacy_state), ("estado_sync_identidade", _check_state_identity),
    ("registro_clientes", _check_clients), ("store_pessoal_projeto", _check_project_store), ("credenciais_legadas", _check_legacy_credentials),
    ("vinculo_chave_host", _check_connections), ("journal_setup", _check_journals), ("segredos_em_workflows", _check_workflow_secrets), ("exemplos_redacao", _check_examples),
    ("backups_redacao", _check_backups), ("carimbo_formato", _check_stamp),
)


# --- verificações globais (por usuário, não por projeto) ---------------------------------------------------------


def _store_backups(path: Path) -> tuple[list[Path], list[Path]]:
    """Cópias do store gravadas em texto por execução anterior do migrate: (com chave ou segredo, ilegíveis)."""
    leaked, unreadable = [], []
    for item in sorted((path.parent / "backups").glob(f"*/{path.name}")):
        try:
            data = _load(item)
        except (OSError, ValueError):
            unreadable.append(item)
            continue
        if _store_redacted(data) != data:
            leaked.append(item)
    return leaked, unreadable


def _check_store(run: Run) -> Check:
    path = secret_store_path()
    if not path.exists() and not (path.parent / "backups").is_dir():
        return Check("store_pessoal", "ok", "Sem store pessoal nesta máquina.")
    if run.store_inside_project():
        return Check("store_pessoal", "manual", "Store pessoal dentro de um projeto: nenhuma alteração automática nele.", hint=_STORE_INSIDE)
    leaked, unreadable = _store_backups(path)
    details = [f"{len(leaked)} backup(s) do store de execução anterior com chave ou segredo em texto ({', '.join(item.parent.name for item in leaked)})"] if leaked else []
    manual = [f"backup ilegível em backups/{item.parent.name}/ (conteúdo omitido): confira e apague-o" for item in unreadable]
    fixes, chmod = [], False
    if path.exists():
        try:
            store = load_secret_store()
        except (OSError, ValueError):
            return Check("store_pessoal", "blocked", "Store pessoal ilegível; conteúdo omitido.", hint="Confira o JSON do store pessoal e rode de novo.")
        mode, folder = stat.S_IMODE(path.stat().st_mode), stat.S_IMODE(path.parent.stat().st_mode)
        chmod = os.name != "nt" and (mode != 0o600 or bool(folder & 0o022))  # mesmo critério do doctor para a pasta
        if os.name != "nt" and mode != 0o600:
            details.append(f"permissão {mode:04o}; esperado 0600")
        if os.name != "nt" and folder & 0o022:
            details.append(f"diretório do store com permissão {folder:04o} (grupo ou outros podem gravar); esperado 0700")
        for name, instance in sorted(_dict(store.get("instances")).items(), key=lambda item: str(item[0])):
            if not isinstance(instance, dict):
                manual.append(f"instância {name!r}: registro fora do formato")
                continue
            host_field = next((item for item in _HOST_FIELDS if instance.get(item)), None)
            if host_field:
                normalized = _normalized(instance[host_field])
                if normalized is None:
                    manual.append(f"instância {name!r}: host inválido")
                elif normalized != instance[host_field]:
                    fixes.append((name, host_field, instance[host_field], normalized))
                    details.append(f"instância {name!r}: host não normalizado (por exemplo, URL de Settings/API); a correção vale para todos os repositórios vinculados a ela")
            elif _keyed(instance):
                manual.append(f"instância {name!r}: chave sem host; o vínculo exige um host conhecido. Defina-o conscientemente (vale para todos os repositórios vinculados), "
                              f"sem mexer no profile de nenhum repositório, de qualquer pasta: `n8n-agent project credentials set --instance {shlex.quote(str(name))} --host URL --no-link`")
    if not details and not manual:
        return Check("store_pessoal", "ok", "Store pessoal com permissão 0600 e instâncias com host normalizado." if path.exists() else "Sem store pessoal nesta máquina.")
    automatic = bool(fixes or chmod or leaked)
    status = "manual" if manual or not run.include_personal_store else "migrate"
    hint = (_FLAG_HINT if not run.include_personal_store else "--apply normaliza os hosts e a permissão listados e redige os backups antigos do store "
            f"({STORE_BACKUP}, sem valores de segredo).") if automatic else None
    if manual:
        hint = ((hint + " ") if hint else "") + "Os demais itens exigem decisão sua: siga a orientação de cada um."
    apply = (lambda: _apply_store(run, fixes, leaked)) if automatic and run.include_personal_store else None
    return Check("store_pessoal", status, "Store pessoal precisa de ajuste.", details + manual, hint, apply)


def _apply_store(run: Run, fixes: list[tuple[str, str, Any, str]], leaked: list[Path]) -> list[str]:
    actions = []
    if fixes:
        def mutate(store: dict[str, Any]) -> None:
            for name, host_field, before, value in fixes:
                instance = _dict(store.get("instances")).get(name)
                if not isinstance(instance, dict) or instance.get(host_field) != before:
                    raise _Conflict("o store pessoal mudou durante a migração; rode de novo")
                instance[host_field] = value

        if _update_store(run, mutate):
            actions.append(f"host normalizado em {len(fixes)} instância(s)")
    path = secret_store_path()
    if os.name != "nt" and path.exists() and stat.S_IMODE(path.stat().st_mode) != 0o600:
        with secret_store_lock():
            os.chmod(path, 0o600)
        actions.append("permissão do store pessoal ajustada para 0600")
    if os.name != "nt" and path.exists() and stat.S_IMODE(path.parent.stat().st_mode) & 0o022:
        os.chmod(path.parent, 0o700)
        actions.append("permissão do diretório do store ajustada para 0700")
    for item in leaked:
        atomic_write_text(item.with_name(STORE_BACKUP), _dump(_store_redacted(_load(item))), private=True)
        item.unlink()
    if leaked:
        actions.append(f"{len(leaked)} backup(s) antigo(s) do store redigido(s) ({STORE_BACKUP})")
    return actions


def _cache_base() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "n8n-agent"


def _cache_files(base: Path) -> list[Path]:
    files: set[Path] = set()
    for pattern in ("capabilities/*.json", "capabilities/.capabilities-*", "nodes/*/*.json", "nodes/*/.catalog-*"):
        files.update(path for path in base.glob(pattern) if path.is_file())
    return sorted(files)


def _check_caches(run: Run) -> Check:
    """Caches nunca deixam o run pendente: as chaves incluem formato e identidade, e há TTL; só a limpeza é oferecida."""
    base = _cache_base()
    files = _cache_files(base)
    if not files:
        return Check("caches", "ok", "Sem caches de catálogo ou capacidades.")
    try:
        marker = _load(base / CACHE_STAMP_FILE)
    except (OSError, ValueError):
        marker = {}
    formats = (marker.get("format"), marker.get("nodes_schema_format"))
    if formats == (CACHE_FORMAT, SCHEMA_CACHE_FORMAT):
        return Check("caches", "ok", "Caches com carimbo do formato atual.")
    if all(isinstance(value, int) and not isinstance(value, bool) for value in formats) and (formats[0] > CACHE_FORMAT or formats[1] > SCHEMA_CACHE_FORMAT):
        return Check("caches", "ok", "Caches marcados por uma versão mais nova do n8n-agent; nada alterado.")
    return Check("caches", "ok", f"{len(files)} arquivo(s) de cache de catálogo/capacidades sem carimbo do formato atual (de versão anterior, ou desta antes da "
                 "primeira limpeza); não são reaproveitados fora do formato e expiram sozinhos.",
                 hint="--apply apaga esses arquivos (são recriados sob demanda, sem backup) e grava o carimbo do cache; nada no projeto é alterado.",
                 apply=lambda: _clear_caches(base))


def _clear_caches(base: Path) -> list[str]:
    files = _cache_files(base)
    for path in files:
        path.unlink(missing_ok=True)
    atomic_write_text(base / CACHE_STAMP_FILE, _dump({"format": CACHE_FORMAT, "nodes_schema_format": SCHEMA_CACHE_FORMAT,
                                                      "package_version": _package_version(), "migrated_at": _now()}))
    return [f"{len(files)} arquivo(s) de cache apagado(s)"]


# --- execução ------------------------------------------------------------------------------------------------------


def _worst(checks: list[Check]) -> str:
    return max((check.status for check in checks), key=STATUSES.index, default="ok")


def _guarded(check_id: str, factory: Callable[[Any], Check], target: Any) -> Check:
    try:
        return factory(target)
    except FileLockError as exc:
        return Check(check_id, "blocked", str(exc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return Check(check_id, "blocked", f"Verificação interrompida ({type(exc).__name__}); conteúdo omitido.",
                     hint="Confira permissões e o formato dos arquivos e rode de novo.")


def _apply(check: Check, record: Callable[[list[str]], None]) -> Check | None:
    """Executa a parte automática; devolve um Check blocked em falha (mensagem pública, sem valores)."""
    try:
        record(check.apply())
    except (_Conflict, FileLockError) as exc:
        return Check(check.id, "blocked", str(exc), check.details)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return Check(check.id, "blocked", f"Migração interrompida ({type(exc).__name__}); conteúdo omitido.", check.details,
                     "Confira permissões e espaço em disco e rode de novo; o backup desta execução guarda os arquivos já alterados.")
    return None


def _evaluate(project: Project, *, apply: bool) -> list[Check]:
    config = _guarded("config", _check_config, project.root)
    if config.status != "ok":
        return [config]
    results = [config]
    for check_id, factory in PROJECT_CHECKS:
        if check_id == "carimbo_formato":
            project.pending = any(item.status != "ok" for item in results)
        check = _guarded(check_id, factory, project)
        if apply and check.apply is not None:
            failure = _apply(check, lambda actions: project.applied.extend(f"{check_id}: {action}" for action in actions))
            if failure is not None:
                project.failed = True
                results.append(failure)
                continue
            check = _guarded(check_id, factory, project)  # reavalia: o resultado final reflete o disco
        results.append(check)
    return results


def _project_result(root: Path, run: Run, duplicates: list[Path]) -> dict[str, Any]:
    # Cópias da varredura com o mesmo id, ou a pasta que criou o registro do store e usa o mesmo id: nada é gravado nesse registro.
    project = Project(root, run, copies=duplicates or _store_copy(root))
    checks = _evaluate(project, apply=False)
    blocked_for_apply = any(check.id in {"config", "carimbo_formato"} and check.status == "blocked" for check in checks)
    if run.apply and not blocked_for_apply and any(check.apply is not None for check in checks):
        try:
            # Arquivos compartilhados do root são relidos e gravados sob o lock dele; o store tem lock próprio.
            with root_lock(root):
                checks = _evaluate(project, apply=True)
        except FileLockError as exc:
            checks.append(Check("lock", "blocked", str(exc)))
        except OSError:  # p. ex. .n8n-agent sem permissão de escrita: só este projeto fica de fora
            checks.append(Check("lock", "blocked", "Não foi possível criar o lock em .n8n-agent/state/ (permissão ou disco); nada foi aplicado neste projeto.",
                                hint="Confira as permissões da pasta .n8n-agent e rode de novo."))
    if duplicates:
        checks.append(Check("id_duplicado", "manual", f"O id deste projeto se repete em {len(duplicates) + 1} projetos encontrados pela varredura.",
                            hint="Projetos com o mesmo id compartilham credenciais no store pessoal e o vínculo do registro MCP; até cada cópia ter id único, "
                                 "a migração não grava no registro compartilhado (vincular pela ordem da varredura mandaria a chave de uma cópia ao host de outra). "
                                 "Defina um id único em cada cópia (comum em projetos criados a partir de template) e salve as credenciais de novo com "
                                 f"`n8n-agent project credentials {_at(root)} set --profile P --host URL --api-key-stdin`."))
    return {"root": str(root), "status": _worst(checks), "checks": [check.public() for check in checks], "applied": project.applied,
            "backup_dir": str(project.backup_dir) if project.backup_dir else None}


def _global_result(run: Run) -> dict[str, Any]:
    checks, applied = [], []
    for check_id, factory in (("store_pessoal", _check_store), ("caches", _check_caches)):
        check = _guarded(check_id, factory, run)
        if run.apply and check.apply is not None:
            failure = _apply(check, lambda actions: applied.extend(f"{check_id}: {action}" for action in actions))
            check = failure or _guarded(check_id, factory, run)
        checks.append(check)
    return {"status": _worst(checks), "checks": [check.public() for check in checks], "applied": applied,
            "store_backup": str(run.store_backup) if run.store_backup else None}


def _duplicate_ids(roots: list[Path]) -> dict[Path, list[Path]]:
    """Projeto → outros projetos da varredura com o mesmo id."""
    groups: dict[str, list[Path]] = {}
    for root in roots:
        try:
            groups.setdefault(_effective_id(root), []).append(root)
        except (OSError, ValueError, TypeError, AttributeError):  # config fora do formato: a verificação config o aponta
            continue
    return {root: [other for other in group if other != root] for group in groups.values() if len(group) > 1 for root in group}


def _scan_tree(base: Path, max_depth: int) -> tuple[list[Path], list[Path]]:
    """(projetos, pastas no limite de profundidade com subpastas não exploradas fora dos projetos encontrados)."""
    base = Path(base).resolve()
    found, cut = [], []
    for current, dirs, files in os.walk(base):
        path = Path(current)
        if any(name in files for name in CONFIG_FILENAMES):
            found.append(path)
        dirs[:] = sorted(name for name in dirs if name not in SCAN_SKIP)
        if len(path.relative_to(base).parts) >= max_depth:
            if any(not name.startswith(".") for name in dirs) and not any(path.is_relative_to(root) for root in found):
                cut.append(path)
            dirs[:] = []
    return found, cut


def scan_projects(base: Path, *, max_depth: int = 4) -> list[Path]:
    """Pastas com config do n8n-agent até max_depth abaixo de base, sem seguir links nem entrar em pastas de dependências
    nem em .n8n-agent (estado e backups da migração, que guardam cópias do config)."""
    return _scan_tree(base, max_depth)[0]


def detect_project_root(value: str | Path | None) -> Path:
    if value:
        root = resolve_root(value)
        if not root.is_dir():
            raise UsageError("Pasta de --root inexistente; confira o caminho.")
        return root
    start = resolve_root(None)
    for candidate in (start, *start.parents):
        if ".n8n-agent" not in candidate.parts and find_project_config(candidate):  # backups guardam cópias do config
            return candidate
    raise UsageError("Nenhum n8n-agent.json encontrado a partir da pasta atual (nem acima dela); use --root PASTA ou --scan DIR.")


def migrate_projects(roots: list[Path], *, apply: bool = False, include_personal_store: bool = False) -> dict[str, Any]:
    roots = [Path(root).resolve() for root in roots]
    run = Run(apply=apply, include_personal_store=include_personal_store, roots=roots)
    duplicates = _duplicate_ids(roots)
    projects = [_project_result(root, run, duplicates.get(root, [])) for root in roots]
    global_result = _global_result(run)
    statuses = [project["status"] for project in projects] + [global_result["status"]]
    checks = [check["status"] for item in [*projects, global_result] for check in item["checks"]]
    next_steps = []
    if "migrate" in checks:
        next_steps.append("Revise e aplique com n8n-agent project migrate --apply nos mesmos alvos; itens do store pessoal exigem também --include-personal-store.")
    if "manual" in statuses:
        next_steps.append("Itens manual exigem ação sua: a dica de cada um indica o comando; nada disso é feito automaticamente.")
    if "blocked" in statuses:
        next_steps.append("Itens blocked não foram verificados ou aplicados: corrija a causa indicada e rode de novo.")
    return {"mode": "apply" if apply else "check", "include_personal_store": include_personal_store, "network": False,
            "projects": projects, "global": global_result,
            "summary": {"projects": len(projects), **{status: sum(item["status"] == status for item in projects) for status in STATUSES}},
            "pending": any(status != "ok" for status in statuses), "next_steps": next_steps}


def check_project(root: Path, *, include_personal_store: bool = False) -> dict[str, Any]:
    """Somente leitura (usado pela ferramenta MCP): nunca aplica migrações."""
    return migrate_projects([root], apply=False, include_personal_store=include_personal_store)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verifica e migra projetos gravados por versões anteriores do n8n-agent. Sem rede; sem --apply nada é gravado.")
    add_common_output_args(parser, include_max_results=False, include_max_depth=True)
    parser.add_argument("--scan", help="Procura projetos (n8n-agent.json, n8n-agent.config.json ou .n8n-agent.json) abaixo desta pasta, sem entrar em .n8n-agent, .git nem pastas de dependências; profundidade padrão 4 (--max-depth).")
    parser.add_argument("--apply", action="store_true", help="Executa as migrações locais seguras, com backup em .n8n-agent/state/backups/<timestamp UTC>/.")
    parser.add_argument("--include-personal-store", action="store_true", help="Permite alterar o store pessoal de credenciais (fora do repositório), sob o lock dele e com backup ao lado dele.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    cut: list[Path] = []
    if args.scan:
        depth = 4 if args.max_depth is None else args.max_depth
        base = resolve_root(args.scan)
        if depth < 0 or not base.is_dir():
            raise UsageError("--max-depth deve ser zero ou positivo." if depth < 0 else "Pasta de --scan inexistente; confira o caminho.")
        roots, cut = _scan_tree(base, depth)
    else:
        roots = [detect_project_root(args.root)]
    payload = migrate_projects(roots, apply=args.apply, include_personal_store=args.include_personal_store)
    if cut:  # sem isso, um projeto mais fundo ficaria de fora em silêncio
        payload["scan"] = {"max_depth": depth, "unexplored_total": len(cut), "unexplored": [str(path) for path in cut[:20]]}
        payload["next_steps"].append(f"{len(cut)} pasta(s) no limite de profundidade {depth}, fora dos projetos encontrados, têm subpastas não exploradas "
                                     f"(por exemplo, {', '.join(str(path) for path in cut[:3])}); projetos abaixo delas não foram verificados: "
                                     f"repita com --max-depth {depth + 2} (ou maior) ou com --scan numa delas.")
    return payload


def _render_checks(checks: list[dict[str, Any]]) -> list[str]:
    lines = []
    for check in checks:
        lines.append(f"  [{check['status']}] {check['id']}: {check['summary']}")
        lines.extend(f"      - {detail}" for detail in check.get("details", []))
        if check.get("hint") and check["status"] != "ok":
            lines.append(f"      → {check['hint']}")
    return lines


def render_text(payload: dict[str, Any]) -> str:
    lines = ["modo: " + ("aplicação" if payload["mode"] == "apply" else "verificação (nada foi gravado)") + "; rede: nenhuma"]
    for project in payload["projects"]:
        lines.append(f"\nprojeto {project['root']}: {project['status']}")
        lines.extend(_render_checks(project["checks"]))
        lines.extend(f"  aplicado: {action}" for action in project["applied"])
        if project["backup_dir"]:
            lines.append(f"  backup: {project['backup_dir']}")
    lines.append(f"\nglobal (store pessoal e caches): {payload['global']['status']}")
    lines.extend(_render_checks(payload["global"]["checks"]))
    lines.extend(f"  aplicado: {action}" for action in payload["global"]["applied"])
    if payload["global"]["store_backup"]:
        lines.append(f"  backup do store pessoal: {payload['global']['store_backup']}")
    summary = payload["summary"]
    lines.append(f"\nresumo: {summary['projects']} projeto(s); ok {summary['ok']}, migrate {summary['migrate']}, manual {summary['manual']}, blocked {summary['blocked']}")
    lines.extend(payload["next_steps"])
    return "\n".join(lines)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.root and args.scan:
        parser.error("--root e --scan são exclusivos: escolha um alvo.")
    try:
        payload = collect_payload(args)
    except UsageError as exc:
        parser.error(str(exc))  # código 2
    except FileLockError as exc:
        raise SystemExit(str(exc)) from None
    emit_result(args, payload, render_text)
    if payload["pending"]:
        raise SystemExit(1)  # útil em CI: há migração ou ação manual pendente


if __name__ == "__main__":
    main()
