"""Verificação e migração de projetos gravados por versões anteriores do n8n-agent.

Nunca acessa rede. Sem --apply nada é gravado. --apply executa só migrações locais seguras: backup em
.n8n-agent/state/backups/<timestamp UTC>/ e gravação atômica sob o lock do root; o store pessoal só muda
com --include-personal-store, sob o lock dele e com backup ao lado dele (fora do repositório). Saídas e
backups nunca contêm valores de segredos.
"""
from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tomllib
from typing import Any, Callable

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from common.cli import add_common_output_args, emit_result
from common.export_safety import ExportSafetyError, _literal_secret, assert_versionable_export
from common.file_lock import FileLockError, atomic_write_text, root_lock
from common.project_config import (CONFIG_FILENAMES, examples_dir, find_local_config, find_project_config, load_project_config,
                                   load_secret_store, save_secret_store, secret_store_lock, secret_store_path, workflows_dir)
from common.runtime import resolve_root
from common.sync_state import state_dir, state_path
from n8n_examples._shared import SENSITIVE_KEY_RE
from n8n_nodes.catalog import SCHEMA_CACHE_FORMAT
from n8n_project.init import GITIGNORE_DEFAULTS
from n8n_project.registration import CLIENTS, NAME, _locations, register_client
from n8n_project.setup import SetupError, _created, normalize_host

FORMAT = 2  # 1 = projetos sem carimbo, gravados pela versão anterior
CACHE_FORMAT = 1
STAMP_FILE = "format.json"
STATUSES = ("ok", "migrate", "manual", "blocked")
SCAN_SKIP = frozenset({".git", "node_modules", ".venv", "venv", "dist", "build"})
IGNORE_ENTRIES = (".n8n-agent/state/", ".n8n-agent/tmp/", ".n8n-agent/mode.json", "n8n-agent.local.json", ".env")
TRACKED_LOCAL = (".n8n-agent/state", ".n8n-agent/tmp", ".n8n-agent/mode.json", "n8n-agent.local.json", ".n8n-agent.local.json", ".env")
_KEY_FIELDS = ("api_key", "apiKey", "N8N_API_KEY")
_HOST_FIELDS = ("host", "N8N_HOST")
_REF_FIELDS = ("credentialRef", "credential_ref")
_PLACEHOLDER = "<movido para o store pessoal>"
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

    def backup_store(self) -> None:
        """Uma cópia por execução, privada e ao lado do store: nunca dentro de um repositório."""
        path = secret_store_path()
        if self.store_backup is None and path.exists():
            target = _unique_dir(path.parent / "backups", self.stamp, private=True) / path.name
            atomic_write_text(target, path.read_text(encoding="utf-8"), private=True)
            self.store_backup = target


@dataclass
class Project:
    root: Path
    run: Run
    backup_dir: Path | None = None
    applied: list[str] = field(default_factory=list)
    failed: bool = False

    def backup(self, path: Path, text: str | None = None) -> None:
        """Cópia de um arquivo do root antes de alterá-lo; text substitui o conteúdo (p. ex. sem segredos)."""
        if self.backup_dir is None:
            self.backup_dir = _unique_dir(state_dir(self.root) / "backups", self.run.stamp)
        target = self.backup_dir / path.resolve().relative_to(self.root)
        target.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            shutil.copy2(path, target)
        else:
            atomic_write_text(target, text)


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
    try:
        return normalize_host(str(value)) if value else None
    except SetupError:
        return None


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
        run.backup_store()
        save_secret_store(store)
        return True


def _git(root: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str] | None:
    if not shutil.which("git"):
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"  # somente leitura: nem o índice é atualizado
    try:
        return subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def _git_toplevel(root: Path) -> Path | None:
    result = _git(root, "rev-parse", "--show-toplevel")
    return Path(result.stdout.strip()).resolve() if result and result.returncode == 0 and result.stdout.strip() else None


def _inside_git(root: Path) -> bool:
    return _git_toplevel(root) is not None


# --- verificações do projeto -------------------------------------------------------------------------------------


def _check_config(root: Path) -> Check:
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
    effective = str(load_project_config(project.root)["id"])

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


def _secret_fields(profile: dict[str, Any]) -> list[str]:
    return [name for name in (*_KEY_FIELDS, "secrets") if profile.get(name)]


def _local_secret_notes(root: Path) -> list[str]:
    path = find_local_config(root)
    if path is None:
        return []
    raw = _load(path)
    names = sorted(str(name) for name, data in _dict(raw.get("profiles")).items() if isinstance(data, dict) and _secret_fields(data))
    if _secret_fields(raw):
        names.append("(fora de profiles)")
    if not names:
        return []
    return [f"{path.name} (ignorado pelo Git) guarda chave ou segredos em {', '.join(names)}: fora do GitHub, mas legível por agentes "
            "com acesso à pasta; prefira o store pessoal e n8n-agent project register --protect-secrets."]


def _secret_plan(name: str, data: dict[str, Any], merged: dict[str, Any], local: dict[str, Any], stored: dict[str, Any],
                 instances: dict[str, Any], at: str) -> tuple[str | None, dict[str, Any] | None]:
    """Plano de um profile ou o motivo (sem valores) que exige decisão manual."""
    keys = {str(data[name]) for name in _KEY_FIELDS if data.get(name)}
    secrets = data.get("secrets") or {}
    if not isinstance(secrets, dict):
        return "secrets precisa ser objeto", None
    if len(keys) > 1:
        return "api_key/apiKey/N8N_API_KEY com valores diferentes", None
    if keys and any(local.get(name) for name in _KEY_FIELDS):
        return "n8n-agent.local.json também define chave para este profile", None
    for label, source in (("n8n-agent.local.json", local.get("secrets")), ("o store pessoal", stored.get("secrets"))):
        if source is not None and not isinstance(source, dict):
            return f"secrets em {label} fora do formato", None
        if any(key in _dict(source) and source[key] != value for key, value in secrets.items()):
            return f"{label} já tem segredo de mesmo nome com outro valor", None
    key, host = next(iter(keys), None), None
    if key:
        if _field(stored, _KEY_FIELDS) not in (None, key):
            return "o store pessoal já tem outra chave para este profile", None
        ref = _field(merged, _REF_FIELDS) or _field(stored, _REF_FIELDS)
        raw_host = _field(merged, _HOST_FIELDS) or _field(stored, _HOST_FIELDS) or _field(instances.get(ref) if ref else None, _HOST_FIELDS)
        if not raw_host:
            return f"nenhum host conhecido (config, store pessoal ou instância): a chave ficaria sem vínculo; informe-o com n8n-agent project credentials set {at} --profile {shlex.quote(name)} --host URL", None
        host = _normalized(raw_host)
        if host is None:
            return "host do profile inválido", None
        if _field(stored, _HOST_FIELDS) and _normalized(_field(stored, _HOST_FIELDS)) != host:
            return "o host salvo no store pessoal difere do host efetivo do profile", None
    return None, {"profile": name, "key": key, "host": host, "secrets": dict(secrets)}


def _check_versioned_secrets(project: Project) -> Check:
    root, run = project.root, project.run
    path = find_project_config(root)
    raw = _load(path)
    notes = _local_secret_notes(root)
    loose = _secret_fields(raw)
    profiles = {str(name): data for name, data in _dict(raw.get("profiles")).items() if isinstance(data, dict) and _secret_fields(data)}
    if not loose and not profiles:
        return Check("segredos_config_versionado", "ok", f"{path.name} (versionado) sem chaves nem segredos.", notes)
    if loose:
        return Check("segredos_config_versionado", "manual", f"{path.name} (versionado) tem campos de segredo fora de profiles ({', '.join(loose)}), que não são usados em tempo de execução.",
                     notes, "Remova-os do arquivo. " + _ROTATE)
    summary = f"{path.name} (versionado) guarda chave ou segredos em {len(profiles)} profile(s)."
    details = [f"profile {name}: {', '.join(_secret_fields(data))}" for name, data in sorted(profiles.items())]
    if run.store_inside_project():
        return Check("segredos_config_versionado", "manual", summary, [*details, "store pessoal dentro de um projeto"],
                     "Ajuste XDG_CONFIG_HOME para uma pasta fora dos repositórios e rode de novo. " + _ROTATE)
    config = load_project_config(root)
    local_path = find_local_config(root)
    local = _dict(_load(local_path).get("profiles")) if local_path else {}
    store = load_secret_store()
    stored = _stored_profiles(store, str(config["id"]))
    plans, problems = [], []
    for name, data in sorted(profiles.items()):
        reason, plan = _secret_plan(name, data, _dict(_dict(config.get("profiles")).get(name)), _dict(local.get(name)),
                                    _dict(stored.get(name)), _dict(store.get("instances")), _at(root))
        if reason:
            problems.append(f"profile {name}: {reason}")
        else:
            plans.append(plan)
    if problems:
        return Check("segredos_config_versionado", "manual", summary, details + problems + notes,
                     "Resolva os itens (uma chave por profile, host conhecido e nenhum valor diferente no store pessoal) e rode de novo com --apply --include-personal-store. " + _ROTATE)
    if not run.include_personal_store:
        return Check("segredos_config_versionado", "manual", summary, details + notes,
                     "Rode novamente com --apply --include-personal-store para movê-los ao store pessoal (a chave fica vinculada ao host do profile) e removê-los do arquivo. " + _ROTATE)
    return Check("segredos_config_versionado", "migrate", summary, details + notes,
                 "--apply move os valores para o store pessoal, vinculando a chave ao host do profile, e os remove do arquivo; o backup do arquivo não guarda os valores. " + _ROTATE,
                 lambda: _move_versioned_secrets(project, path, plans))


def _move_versioned_secrets(project: Project, path: Path, plans: list[dict[str, Any]]) -> list[str]:
    project_id = str(load_project_config(project.root)["id"])

    def mutate(store: dict[str, Any]) -> None:
        record = store["projects"].setdefault(project_id, {})
        if not isinstance(record, dict) or not isinstance(record.setdefault("profiles", {}), dict):
            raise _Conflict("registro do projeto no store pessoal fora do formato; nada foi movido")
        record.setdefault("root", project.root.as_posix())
        for plan in plans:
            stored = record["profiles"].setdefault(plan["profile"], {})
            stored_host = _field(stored, _HOST_FIELDS)
            changed_key = _field(stored, _KEY_FIELDS) not in (None, plan["key"])
            if plan["key"] and (changed_key or (stored_host and _normalized(stored_host) != plan["host"])):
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
    redacted = copy.deepcopy(current)
    for plan in plans:
        profile = _dict(current.get("profiles")).get(plan["profile"])
        if (not isinstance(profile, dict) or {str(profile[name]) for name in _KEY_FIELDS if profile.get(name)} != ({plan["key"]} if plan["key"] else set())
                or (profile.get("secrets") or {}) != plan["secrets"]):
            raise _Conflict(f"{path.name} mudou durante a migração; os valores já estão no store pessoal e nada foi removido do arquivo. Rode de novo.")
        hidden = redacted["profiles"][plan["profile"]]
        for name in (*_KEY_FIELDS, "secrets"):
            profile.pop(name, None)
            if name in hidden:
                hidden[name] = {key: _PLACEHOLDER for key in hidden[name]} if isinstance(hidden[name], dict) else _PLACEHOLDER
    project.backup(path, _dump(redacted))
    atomic_write_text(path, _dump(current))
    return [f"chave/segredos de {len(plans)} profile(s) movidos para o store pessoal e removidos de {path.name}"]


def _line_covered(lines: set[str], entry: str) -> bool:
    bare = entry.strip("/")
    candidates = {entry, bare, "/" + entry, "/" + bare, "**/" + entry, "**/" + bare}
    if entry.startswith(".n8n-agent/"):
        candidates |= {".n8n-agent", ".n8n-agent/", "/.n8n-agent", "/.n8n-agent/", ".n8n-agent/*", "/.n8n-agent/*"}
    if entry.endswith(".local.json"):
        candidates |= {"*.local.json", "**/*.local.json"}
    if entry == ".env":
        candidates |= {".env*", "**/.env*"}
    return bool(lines & candidates)


def _missing_ignores(root: Path) -> list[str]:
    """Pelo Git quando há repositório (padrões, negações e .gitignore de pastas acima); senão, por linhas conhecidas.

    Só conta regra de .gitignore do próprio repositório: exclusões pessoais não valem para quem clona o projeto.
    core.excludesFile é desligado na consulta; quando .git/info/exclude (pessoal) responde, valem as linhas do .gitignore.
    """
    path = root / ".gitignore"
    lines = {line.strip() for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()} if path.exists() else set()
    top = _git_toplevel(root)
    if top is not None:
        probes = {entry: entry + "migrate-probe" if entry.endswith("/") else entry for entry in IGNORE_ENTRIES}
        result = _git(root, "-c", f"core.excludesFile={os.devnull}", "check-ignore", "--no-index", "--stdin", "-z", "-v",
                      stdin="\0".join(probes.values()) + "\0")
        if result is not None and result.returncode in (0, 1):
            fields = result.stdout.split("\0")
            matches = {probe: (source, pattern) for source, _, pattern, probe in zip(*[iter(fields)] * 4)}
            missing = []
            for entry, probe in probes.items():
                source, pattern = matches.get(probe, ("", ""))
                if Path(source).name == ".gitignore" and (root / source).resolve().is_relative_to(top):
                    covered = not pattern.startswith("!")
                else:
                    covered = bool(source) and _line_covered(lines, entry)
                if not covered:
                    missing.append(entry)
            return missing
    return [entry for entry in IGNORE_ENTRIES if not _line_covered(lines, entry)]


def _check_gitignore(project: Project) -> Check:
    missing = _missing_ignores(project.root)
    if not missing:
        return Check("gitignore", "ok", "Arquivos locais do n8n-agent ignorados pelo Git.")
    prefix = ".gitignore não ignora" if (project.root / ".gitignore").exists() else "Projeto sem .gitignore: não ignora"
    return Check("gitignore", "migrate", f"{prefix} {len(missing)} entrada(s) local(is) do n8n-agent.", missing,
                 "--apply acrescenta as entradas ao .gitignore (com backup); arquivos já rastreados aparecem em arquivos_rastreados.",
                 lambda: _append_ignores(project))


def _append_ignores(project: Project) -> list[str]:
    path = project.root / ".gitignore"
    missing = _missing_ignores(project.root)
    if not missing:
        return []
    if not path.exists():
        atomic_write_text(path, GITIGNORE_DEFAULTS)
        return [".gitignore criado com as entradas padrão do n8n-agent"]
    current = path.read_text(encoding="utf-8")
    project.backup(path)
    separator = "\n\n" if current.strip() else ""
    atomic_write_text(path, current.rstrip("\n") + separator + "# n8n-agent: arquivos locais (project migrate)\n" + "\n".join(missing) + "\n")
    return [f".gitignore: {len(missing)} entrada(s) acrescentada(s)"]


def _check_tracked(project: Project) -> Check:
    root = project.root
    if not _inside_git(root):
        return Check("arquivos_rastreados", "ok", "Sem repositório Git: nada rastreado a conferir.")
    result = _git(root, "ls-files", "-z", "--", *TRACKED_LOCAL)
    if result is None or result.returncode != 0:
        return Check("arquivos_rastreados", "blocked", "git ls-files falhou; arquivos rastreados não conferidos.",
                     hint="Confira o repositório (por exemplo, safe.directory) e rode de novo.")
    tracked = sorted(item for item in result.stdout.split("\0") if item)
    if not tracked:
        return Check("arquivos_rastreados", "ok", "Nenhum arquivo local do n8n-agent rastreado pelo Git.")
    specs = [spec for spec in TRACKED_LOCAL if any(item == spec or item.startswith(spec + "/") for item in tracked)]
    command = "git rm --cached -r -- " + " ".join(shlex.quote(spec) for spec in specs)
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
    if not counts:
        return Check("estado_sync_identidade", "ok", "Registros de sync com identidade de conexão e hash remoto.")
    commands = "; ".join(f"n8n-agent cloud sync rebaseline --write {_at(root)} --profile {shlex.quote(name)}" for name in sorted(counts))
    return Check("estado_sync_identidade", "manual",
                 f"{sum(counts.values())} registro(s) de sync sem identidade de conexão ou hash remoto (versão anterior): push recusa e status/diff tratam esses arquivos como sem base.",
                 [f"profile {name}: {count} registro(s)" for name, count in sorted(counts.items())],
                 f"Rode {commands}. O rebaseline refaz a base a partir do remoto sem sobrescrever edições locais.")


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


def _check_clients(project: Project) -> Check:
    root = project.root
    pending, conflicts, broken = [], [], []
    for client in CLIENTS:
        config_path, skill_path = _locations(client, "project", root, Path.home())
        has_mcp, has_skill = _registration_state(client, config_path, skill_path)
        if not (has_mcp or has_skill):
            continue
        components = "both" if has_mcp else "skill"  # só completa o que já foi registrado; nunca adiciona MCP
        try:
            plan = register_client(client, "project", root, components=components)
        except (ValueError, OSError):
            broken.append(f"{client}: configuração ilegível ou projeto sem n8n-agent.json com id; arquivo preservado")
            continue
        if plan["conflicts"]:
            conflicts.append((client, components, [_rel(root, Path(item)) for item in plan["conflicts"]]))
        else:
            changes = [f"{item['action']} {_rel(root, Path(item['path']))}" for item in plan["entries"] if item["action"] in {"create", "update"}]
            if changes:
                pending.append((client, components, changes))
    details = [f"{client}: {', '.join(changes)}" for client, _, changes in pending]
    details += [f"{client}: {', '.join(paths)} diverge do registro desta versão (comando antigo sem --project-id, raiz por N8N_AGENT_ROOT ou skill alterada)" for client, _, paths in conflicts]
    details += broken
    if not details:
        return Check("registro_clientes", "ok", "Registros de clientes do projeto atualizados (ou nenhum cliente registrado).")
    hints = []
    if pending:
        hints.append("--apply completa os registros sem substituir entradas existentes.")
    if conflicts:
        reviews = "; ".join(f"n8n-agent project register {_at(root)} --client {client} --scope project --components {components}" for client, components, _ in conflicts)
        hints.append(f"Revise o plano com {reviews} e, se estiver correto, repita com --replace --apply (substitui só a entrada n8n-agent e a skill).")
    if broken:
        hints.append("Corrija a configuração ilegível do cliente; ela nunca é sobrescrita automaticamente.")
    return Check("registro_clientes", "manual" if conflicts or broken else "migrate", "Registro de MCP/skill nos clientes diverge do que esta versão gera.",
                 details, " ".join(hints), (lambda: _apply_clients(project, pending)) if pending else None)


def _apply_clients(project: Project, pending: list[tuple[str, str, list[str]]]) -> list[str]:
    actions = []
    for client, components, _ in pending:
        plan = register_client(client, "project", project.root, components=components)
        if plan["conflicts"]:
            raise _Conflict(f"registro de {client} mudou durante a migração; rode de novo")
        for item in plan["entries"]:
            if item["action"] == "update":
                project.backup(Path(item["path"]))
        result = register_client(client, "project", project.root, components=components, apply=True, replace=False)
        if not result.get("applied"):
            raise _Conflict(f"registro de {client} incompleto; confira os arquivos e rode de novo")
        actions.append(f"{client}: {len(result['written'])} arquivo(s) gravado(s)")
    return actions


def _check_project_store(project: Project) -> Check:
    root, run = project.root, project.run
    if not secret_store_path().exists():
        return Check("store_pessoal_projeto", "ok", "Sem store pessoal nesta máquina.")
    if run.store_inside_project():
        return Check("store_pessoal_projeto", "manual", "Store pessoal dentro de um projeto: nenhuma alteração automática nele.", hint=_STORE_INSIDE)
    try:
        store = load_secret_store()
    except (OSError, ValueError):
        return Check("store_pessoal_projeto", "blocked", "Store pessoal ilegível; conteúdo omitido.", hint="Confira o JSON do store pessoal (fora do repositório) e rode de novo.")
    config = load_project_config(root)
    project_id = str(config["id"])
    stored_profiles, config_profiles, instances = _stored_profiles(store, project_id), _dict(config.get("profiles")), _dict(store.get("instances"))
    fixes: list[tuple[str, str, Any, str]] = []
    details, manual = [], []
    for name in sorted({*stored_profiles, *config_profiles}, key=str):
        stored, merged = _dict(stored_profiles.get(name)), _dict(config_profiles.get(name))
        ref = _field(merged, _REF_FIELDS) or _field(stored, _REF_FIELDS)
        instance = instances.get(ref) if ref else None
        if ref and not isinstance(instance, dict):
            manual.append(f"profile {name}: credentialRef {ref!r} aponta para instância ausente do store pessoal; crie-a com n8n-agent project credentials set {_at(root)} --profile {shlex.quote(str(name))} --instance {shlex.quote(ref)} --host URL --api-key-stdin ou remova a referência")
        host_field = next((item for item in _HOST_FIELDS if stored.get(item)), None)
        if host_field:
            normalized = _normalized(stored[host_field])
            if normalized is None:
                manual.append(f"profile {name}: host salvo no store pessoal inválido")
            elif normalized != stored[host_field]:
                fixes.append((str(name), host_field, stored[host_field], normalized))
                details.append(f"profile {name}: host do store pessoal não normalizado (por exemplo, URL de Settings/API)")
        elif _field(stored, _KEY_FIELDS):
            normalized = _normalized(_field(merged, _HOST_FIELDS) or _field(instance, _HOST_FIELDS))
            if normalized:
                fixes.append((str(name), "host", None, normalized))
                details.append(f"profile {name}: chave no store pessoal sem host; será vinculada ao host efetivo do profile")
            else:
                manual.append(f"profile {name}: chave no store pessoal sem host conhecido; informe-o com n8n-agent project credentials set {_at(root)} --profile {shlex.quote(str(name))} --host URL")
        config_host, instance_host = _field(merged, _HOST_FIELDS), _field(instance, _HOST_FIELDS)
        if (config_host and instance_host and not _field(merged, _KEY_FIELDS) and not _field(stored, _KEY_FIELDS)
                and _normalized(config_host) != _normalized(instance_host)):
            manual.append(f"profile {name}: o config do repositório define host diferente do da instância {ref!r}, e a chave da instância seria enviada a ele; remova o host do config ou alinhe-o à instância")
    if not fixes and not manual:
        return Check("store_pessoal_projeto", "ok", "Registros deste projeto no store pessoal coerentes (chave vinculada a host, referências válidas).")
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
        dirs[:] = sorted(name for name in dirs if name not in SCAN_SKIP and name != ".n8n-agent")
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
                 flagged[:20], "Remova esses arquivos e suas entradas no manifest.json e rode n8n-agent examples ingest --all para regenerá-los com a redação atual. " + _ROTATE)


def _stamp(root: Path) -> tuple[str, dict[str, Any]]:
    path = state_dir(root) / STAMP_FILE
    if not path.exists():
        return "absent", {}
    try:
        data = _load(path)
    except (OSError, ValueError):
        return "invalid", {}
    value = data.get("format")
    if not isinstance(value, int) or isinstance(value, bool):
        return "invalid", data
    return ("newer" if value > FORMAT else "current" if value == FORMAT else "older"), data


def _check_stamp(project: Project) -> Check:
    state, data = _stamp(project.root)
    if state == "newer":
        return Check("carimbo_formato", "blocked", f"Projeto marcado com formato {data['format']}, mais novo que o desta versão ({FORMAT}); nenhuma migração foi aplicada.",
                     hint="Atualize o n8n-agent (por exemplo, uv tool upgrade n8n-agent-mcp) antes de usar este projeto.")
    if state == "current":
        return Check("carimbo_formato", "ok", f"Formato {FORMAT} (versão {data.get('package_version') or 'desconhecida'}, migrado em {data.get('migrated_at') or 'data desconhecida'}).")
    summary = {"absent": "Projeto sem carimbo de formato (criado ou usado por versão anterior).", "invalid": "Carimbo de formato ilegível.",
               "older": f"Projeto marcado com formato antigo ({data.get('format')})."}[state]
    if project.failed:
        return Check("carimbo_formato", "migrate", summary, ["não gravado: outra migração deste projeto falhou nesta execução"])
    return Check("carimbo_formato", "migrate", summary, hint=f"--apply grava .n8n-agent/state/{STAMP_FILE} com o formato {FORMAT}, a versão do pacote e a data.",
                 apply=lambda: _write_stamp(project))


def _write_stamp(project: Project) -> list[str]:
    path = state_dir(project.root) / STAMP_FILE
    if path.exists():
        project.backup(path)
    atomic_write_text(path, _dump({"format": FORMAT, "package_version": _package_version(), "migrated_at": _now()}))
    return [f"carimbo do formato {FORMAT} gravado"]


# Ordem importa no --apply: o id vem antes dos registros de clientes, e o carimbo por último.
PROJECT_CHECKS: tuple[tuple[str, Callable[[Project], Check]], ...] = (
    ("id_projeto", _check_project_id), ("segredos_config_versionado", _check_versioned_secrets), ("gitignore", _check_gitignore),
    ("arquivos_rastreados", _check_tracked), ("estado_sync_nome_legado", _check_legacy_state), ("estado_sync_identidade", _check_state_identity),
    ("registro_clientes", _check_clients), ("store_pessoal_projeto", _check_project_store), ("journal_setup", _check_journals),
    ("segredos_em_workflows", _check_workflow_secrets), ("exemplos_redacao", _check_examples), ("carimbo_formato", _check_stamp),
)


# --- verificações globais (por usuário, não por projeto) ---------------------------------------------------------


def _check_store(run: Run) -> Check:
    path = secret_store_path()
    if not path.exists():
        return Check("store_pessoal", "ok", "Sem store pessoal nesta máquina.")
    if run.store_inside_project():
        return Check("store_pessoal", "manual", "Store pessoal dentro de um projeto: nenhuma alteração automática nele.", hint=_STORE_INSIDE)
    try:
        store = load_secret_store()
    except (OSError, ValueError):
        return Check("store_pessoal", "blocked", "Store pessoal ilegível; conteúdo omitido.", hint="Confira o JSON do store pessoal e rode de novo.")
    details, manual, fixes = [], [], []
    mode = stat.S_IMODE(path.stat().st_mode)
    chmod = os.name != "nt" and mode != 0o600
    if chmod:
        details.append(f"permissão {mode:04o}; esperado 0600")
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
        elif _field(instance, _KEY_FIELDS):
            manual.append(f"instância {name!r}: chave sem host; o vínculo exige um host conhecido. Defina-o conscientemente (vale para todos os repositórios vinculados), "
                          f"por exemplo com n8n-agent project credentials set --instance {name} --host URL --api-key-stdin")
    if not details and not manual:
        return Check("store_pessoal", "ok", "Store pessoal com permissão 0600 e instâncias com host normalizado.")
    automatic = bool(fixes or chmod)
    status = "manual" if manual or not run.include_personal_store else "migrate"
    hint = (_FLAG_HINT if not run.include_personal_store else "--apply normaliza os hosts e a permissão listados.") if automatic else None
    if manual:
        hint = ((hint + " ") if hint else "") + "Os demais itens exigem decisão sua: siga a orientação de cada um."
    apply = (lambda: _apply_store(run, fixes)) if automatic and run.include_personal_store else None
    return Check("store_pessoal", status, "Store pessoal precisa de ajuste.", details + manual, hint, apply)


def _apply_store(run: Run, fixes: list[tuple[str, str, Any, str]]) -> list[str]:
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
    return actions


def _cache_base() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "n8n-agent"


def _cache_files(base: Path) -> list[Path]:
    files: set[Path] = set()
    for pattern in ("capabilities/*.json", "capabilities/.capabilities-*", "nodes/*/*.json", "nodes/*/.catalog-*"):
        files.update(path for path in base.glob(pattern) if path.is_file())
    return sorted(files)


def _check_caches(run: Run) -> Check:
    base = _cache_base()
    files = _cache_files(base)
    if not files:
        return Check("caches", "ok", "Sem caches de catálogo ou capacidades.")
    try:
        marker = _load(base / STAMP_FILE)
    except (OSError, ValueError):
        marker = {}
    if marker.get("format") == CACHE_FORMAT and marker.get("nodes_schema_format") == SCHEMA_CACHE_FORMAT:
        return Check("caches", "ok", "Caches com carimbo do formato atual.")
    return Check("caches", "migrate", f"{len(files)} arquivo(s) de cache de catálogo/capacidades sem carimbo do formato atual (podem vir de versão anterior).",
                 hint="--apply apaga esses arquivos (são recriados sob demanda, sem backup) e grava o carimbo do cache; nada no projeto é alterado.",
                 apply=lambda: _clear_caches(base))


def _clear_caches(base: Path) -> list[str]:
    files = _cache_files(base)
    for path in files:
        path.unlink(missing_ok=True)
    atomic_write_text(base / STAMP_FILE, _dump({"format": CACHE_FORMAT, "nodes_schema_format": SCHEMA_CACHE_FORMAT,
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
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return Check(check.id, "blocked", f"Migração interrompida ({type(exc).__name__}); conteúdo omitido.", check.details,
                     "Confira permissões e espaço em disco e rode de novo; o backup desta execução guarda os arquivos já alterados.")
    return None


def _evaluate(project: Project, *, apply: bool) -> list[Check]:
    config = _check_config(project.root)
    if config.status != "ok":
        return [config]
    results = [config]
    for check_id, factory in PROJECT_CHECKS:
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


def _project_result(root: Path, run: Run, duplicates: int) -> dict[str, Any]:
    project = Project(root, run)
    checks = _evaluate(project, apply=False)
    blocked_for_apply = any(check.id in {"config", "carimbo_formato"} and check.status == "blocked" for check in checks)
    if run.apply and not blocked_for_apply and any(check.apply is not None for check in checks):
        try:
            # Arquivos compartilhados do root são relidos e gravados sob o lock dele; o store tem lock próprio.
            with root_lock(root):
                checks = _evaluate(project, apply=True)
        except FileLockError as exc:
            checks.append(Check("lock", "blocked", str(exc)))
    if duplicates > 1:
        checks.append(Check("id_duplicado", "manual", f"O id deste projeto se repete em {duplicates} projetos encontrados pela varredura.",
                            hint="Projetos com o mesmo id compartilham credenciais no store pessoal e o vínculo do registro MCP. Defina um id único em cada cópia "
                                 "(comum em projetos criados a partir de template) e salve as credenciais de novo com n8n-agent project credentials set."))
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


def _duplicate_ids(roots: list[Path]) -> dict[Path, int]:
    groups: dict[str, list[Path]] = {}
    for root in roots:
        try:
            groups.setdefault(str(load_project_config(root).get("id")), []).append(root)
        except (OSError, ValueError):
            continue
    return {root: len(group) for group in groups.values() if len(group) > 1 for root in group}


def scan_projects(base: Path, *, max_depth: int = 4) -> list[Path]:
    """Pastas com config do n8n-agent até max_depth abaixo de base, sem seguir links nem entrar em pastas de dependências."""
    base = Path(base).resolve()
    found = []
    for current, dirs, files in os.walk(base):
        path = Path(current)
        if any(name in files for name in CONFIG_FILENAMES):
            found.append(path)
        depth = len(path.relative_to(base).parts)
        dirs[:] = [] if depth >= max_depth else sorted(name for name in dirs if name not in SCAN_SKIP)
    return found


def detect_project_root(value: str | Path | None) -> Path:
    if value:
        root = resolve_root(value)
        if not root.is_dir():
            raise UsageError("Pasta de --root inexistente; confira o caminho.")
        return root
    start = resolve_root(None)
    for candidate in (start, *start.parents):
        if find_project_config(candidate):
            return candidate
    raise UsageError("Nenhum n8n-agent.json encontrado a partir da pasta atual (nem acima dela); use --root PASTA ou --scan DIR.")


def migrate_projects(roots: list[Path], *, apply: bool = False, include_personal_store: bool = False) -> dict[str, Any]:
    roots = [Path(root).resolve() for root in roots]
    run = Run(apply=apply, include_personal_store=include_personal_store, roots=roots)
    duplicates = _duplicate_ids(roots)
    projects = [_project_result(root, run, duplicates.get(root, 1)) for root in roots]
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
    parser.add_argument("--scan", help="Procura projetos (n8n-agent.json, n8n-agent.config.json ou .n8n-agent.json) abaixo desta pasta; profundidade padrão 4 (--max-depth).")
    parser.add_argument("--apply", action="store_true", help="Executa as migrações locais seguras, com backup em .n8n-agent/state/backups/<timestamp UTC>/.")
    parser.add_argument("--include-personal-store", action="store_true", help="Permite alterar o store pessoal de credenciais (fora do repositório), sob o lock dele e com backup ao lado dele.")
    return parser


def collect_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.scan:
        depth = 4 if args.max_depth is None else args.max_depth
        base = resolve_root(args.scan)
        if depth < 0 or not base.is_dir():
            raise UsageError("--max-depth deve ser zero ou positivo." if depth < 0 else "Pasta de --scan inexistente; confira o caminho.")
        roots = scan_projects(base, max_depth=depth)
    else:
        roots = [detect_project_root(args.root)]
    return migrate_projects(roots, apply=args.apply, include_personal_store=args.include_personal_store)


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
