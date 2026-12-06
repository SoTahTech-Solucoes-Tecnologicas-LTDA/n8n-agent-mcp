from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
KIT_ROOT = PROJECT_ROOT
TOOLS_ROOT = PROJECT_ROOT / "tools"
ARTIFACTS_ROOT = TOOLS_ROOT / "artifacts"
KIT_NAME = KIT_ROOT.name


def default_scan_root() -> Path:
    env_root = os.environ.get("N8N_AGENT_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path.cwd().resolve()


def resolve_root(value: str | Path | None) -> Path:
    if value is None:
        return default_scan_root()
    path = Path(value)
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def display_path(value: str | Path) -> str:
    path = Path(value)
    if not path.is_absolute():
        return path.as_posix() or "."

    resolved = path.resolve()
    bases = [
        (ARTIFACTS_ROOT.resolve(), Path("tools/artifacts")),
        (TOOLS_ROOT.resolve(), Path("tools")),
        (PROJECT_ROOT.resolve(), Path(".")),
    ]
    if KIT_ROOT.resolve() != PROJECT_ROOT.resolve():
        bases.insert(2, (KIT_ROOT.resolve(), Path(KIT_NAME)))
    for base, label in bases:
        try:
            relative = resolved.relative_to(base)
        except ValueError:
            continue
        if label == Path("."):
            return relative.as_posix() or "."
        return (label / relative).as_posix() if relative != Path(".") else label.as_posix()
    return resolved.as_posix()


def display_string(value: str) -> str:
    text = str(value)
    candidate = text.strip()
    if not candidate or "://" in candidate or not candidate.startswith("/"):
        return text
    try:
        return display_path(candidate)
    except Exception:
        return text


def normalize_text_paths(content: str) -> str:
    bases = [
        (ARTIFACTS_ROOT.resolve(), "tools/artifacts"),
        (TOOLS_ROOT.resolve(), "tools"),
        (PROJECT_ROOT.resolve(), "."),
    ]
    if KIT_ROOT.resolve() != PROJECT_ROOT.resolve():
        bases.insert(2, (KIT_ROOT.resolve(), KIT_NAME))
    normalized = content
    for base, label in bases:
        base_text = base.as_posix()
        replacement_prefix = "" if label == "." else f"{label}/"
        normalized = normalized.replace(f"{base_text}/", replacement_prefix)
        normalized = normalized.replace(base_text, label)
    return normalized


def resolve_project_path(value: str | Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    direct = (Path.cwd() / path).resolve()
    if direct.exists():
        return direct
    return (PROJECT_ROOT / path).resolve()


def load_env(root: Path | None = None) -> Mapping[str, str]:
    base = root.resolve() if root else KIT_ROOT
    candidates = [base / ".env", base / "tools" / ".env", TOOLS_ROOT / ".env"]
    env_path = next((path for path in candidates if path.exists()), None)
    values: dict[str, str] = {}
    if env_path is None:
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


def _find_credentials_pair(value: object) -> tuple[str | None, str | None]:
    if isinstance(value, dict):
        hosts = value.get("hosts")
        if isinstance(hosts, dict):
            for host, api_key in hosts.items():
                if isinstance(host, str) and isinstance(api_key, str):
                    return host.removesuffix("/api/v1"), api_key
        host = (
            value.get("host")
            or value.get("url")
            or value.get("baseUrl")
            or value.get("N8N_HOST")
            or value.get("N8N_API_URL")
        )
        api_key = (
            value.get("apiKey")
            or value.get("api_key")
            or value.get("key")
            or value.get("N8N_API_KEY")
        )
        if isinstance(host, str) and isinstance(api_key, str):
            host = host.removesuffix("/api/v1")
            return host, api_key
        for item in value.values():
            found_host, found_key = _find_credentials_pair(item)
            if found_host and found_key:
                return found_host, found_key
    if isinstance(value, list):
        for item in value:
            found_host, found_key = _find_credentials_pair(item)
            if found_host and found_key:
                return found_host, found_key
    return None, None


def get_n8n_credentials(root: Path | None = None) -> tuple[str, str]:
    # Host e chave vêm juntos da mesma fonte (ambiente do processo ou o mesmo .env): nunca a chave de uma com o host de outra.
    for source in (os.environ, load_env(root)):
        host = source.get("N8N_HOST") or source.get("N8N_API_URL")
        api_key = source.get("N8N_API_KEY")
        if host and api_key:
            return host.removesuffix("/api/v1").rstrip("/"), api_key

    from common.project_config import CredentialSecurityError, connection_credentials
    from common.secret_refs import SecretCommandError

    try:
        resolved = connection_credentials(root or KIT_ROOT)
        host = resolved.get("host")
        api_key = resolved.get("api_key")
        if host and api_key:
            return str(host).removesuffix("/api/v1").rstrip("/"), str(api_key)
    except (CredentialSecurityError, SecretCommandError):
        raise  # recusa de segurança nunca cai em outra credencial
    except Exception:
        pass

    credentials_path = Path.home() / ".config" / "n8nac-nodejs" / "credentials.json"
    if credentials_path.exists():
        try:
            found_host, found_key = _find_credentials_pair(
                json.loads(credentials_path.read_text(encoding="utf-8"))
            )
        except Exception:
            found_host, found_key = None, None
        if found_host and found_key:
            return found_host.rstrip("/"), found_key

    raise RuntimeError(
        "Credenciais n8n não encontradas. Use `n8n-agent project credentials set` "
        "ou defina N8N_HOST e N8N_API_KEY no ambiente."
    )
