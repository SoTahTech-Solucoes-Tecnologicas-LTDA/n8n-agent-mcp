from __future__ import annotations

import fnmatch
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from common.text import human_size


DEFAULT_EXCLUDES = (
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".turbo",
    ".cache",
    ".parcel-cache",
    "coverage",
    "playwright-report",
    "test-results",
    ".idea",
    ".vscode",
)

TEXT_EXTENSIONS = {
    ".css",
    ".csv",
    ".html",
    ".htm",
    ".js",
    ".json",
    ".jsx",
    ".mjs",
    ".md",
    ".svg",
    ".ts",
    ".tsx",
    ".txt",
    ".toml",
    ".xml",
    ".yaml",
    ".yml",
}


@dataclass(slots=True)
class FileRecord:
    path: Path
    relative: Path
    size_bytes: int

    @property
    def extension(self) -> str:
        return self.path.suffix.lower() or "[no-ext]"

    @property
    def size_human(self) -> str:
        return human_size(self.size_bytes)


def split_patterns(values: Iterable[str] | None) -> list[str]:
    patterns: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if part:
                patterns.append(part)
    return patterns


def _match_pattern(relative: Path, pattern: str) -> bool:
    rel_text = relative.as_posix()
    return (
        fnmatch.fnmatch(relative.name, pattern)
        or fnmatch.fnmatch(rel_text, pattern)
        or fnmatch.fnmatch(f"./{rel_text}", pattern)
    )


def is_excluded(
    relative: Path,
    exclude: Iterable[str] | None = None,
    *,
    use_default_excludes: bool = True,
) -> bool:
    if relative == Path("."):
        return False
    if use_default_excludes and any(part in DEFAULT_EXCLUDES for part in relative.parts):
        return True
    return any(_match_pattern(relative, pattern) for pattern in split_patterns(exclude))


def matches_include(relative: Path, include: Iterable[str] | None = None) -> bool:
    include_patterns = split_patterns(include)
    if not include_patterns:
        return True
    return any(_match_pattern(relative, pattern) for pattern in include_patterns)


def iter_files(
    root: Path,
    *,
    include: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    use_default_excludes: bool = True,
    excludes: Any | None = None,
    max_depth: int | None = None,
) -> Iterable[Path]:
    root = root.resolve()
    for current_root, dirs, files in os.walk(root):
        current_path = Path(current_root)
        rel_dir = current_path.relative_to(root)
        depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)

        dirs[:] = [
            name
            for name in sorted(dirs)
            if not (
                excludes.matches(rel_dir / name)
                if excludes is not None
                else is_excluded(
                    rel_dir / name,
                    exclude,
                    use_default_excludes=use_default_excludes,
                )
            )
            and (max_depth is None or depth < max_depth)
        ]

        for name in sorted(files):
            rel_file = rel_dir / name
            if max_depth is not None and len(rel_file.parts) > max_depth:
                continue
            excluded = (
                excludes.matches(rel_file)
                if excludes is not None
                else is_excluded(
                    rel_file,
                    exclude,
                    use_default_excludes=use_default_excludes,
                )
            )
            if excluded:
                continue
            if not matches_include(rel_file, include):
                continue
            yield root / rel_file


def iter_dirs(
    root: Path,
    *,
    exclude: Iterable[str] | None = None,
    use_default_excludes: bool = True,
    excludes: Any | None = None,
    max_depth: int | None = None,
) -> Iterable[Path]:
    root = root.resolve()
    for current_root, dirs, _ in os.walk(root):
        current_path = Path(current_root)
        rel_dir = current_path.relative_to(root)
        depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)

        dirs[:] = [
            name
            for name in sorted(dirs)
            if not (
                excludes.matches(rel_dir / name)
                if excludes is not None
                else is_excluded(
                    rel_dir / name,
                    exclude,
                    use_default_excludes=use_default_excludes,
                )
            )
            and (max_depth is None or depth < max_depth)
        ]

        if rel_dir == Path("."):
            continue
        if max_depth is not None and len(rel_dir.parts) > max_depth:
            continue
        excluded = (
            excludes.matches(rel_dir)
            if excludes is not None
            else is_excluded(rel_dir, exclude, use_default_excludes=use_default_excludes)
        )
        if excluded:
            continue
        yield current_path


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_canonical(path: Path, payload: Any, *, indent: int = 2) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=indent) + "\n",
        encoding="utf-8",
    )


def resolve_input_path(root: Path, value: str | Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    return (root / path).resolve()


def resolve_input_paths(root: Path, values: Iterable[str | Path]) -> list[Path]:
    return [resolve_input_path(root, value) for value in values]


# Área de segredos: nenhuma ferramenta local (nem o MCP, que roda fora do sandbox do agente) lê ou grava ali, mesmo
# dentro do root ou com --root apontando para ela.
SECRETS_HINT = "store pessoal de credenciais, *.local.json, .env ou .n8n-agent/state"


class ProtectedPathError(ValueError):
    """Caminho recusado (fora do projeto ou área de segredos); a mensagem cita o argumento, nunca o conteúdo."""


def _secret_name(path: Path) -> bool:
    parts = [part.lower() for part in path.parts]
    return bool(parts) and (parts[-1] == ".env" or parts[-1].endswith(".local.json")
                            or any(parts[index:index + 2] == [".n8n-agent", "state"] for index in range(len(parts) - 1)))


def path_refusal(root: Path) -> Callable[[Path], str | None]:
    """Verificador do root: "secret", "outside" ou None para um caminho absoluto, sem ler conteúdo.

    Links simbólicos são resolvidos antes da verificação; hardlinks de arquivos de segredo também são recusados.
    """
    from common.project_config import LOCAL_CONFIG_FILENAMES, secret_store_path  # tardio: project_config não usa fs

    root = Path(root).resolve()
    store = secret_store_path()
    # Pasta do store pessoal, store legado do n8nac (fallback de runtime.get_n8n_credentials) e estado de sync do root.
    secret_dirs = [path.resolve() for path in (store.parent, Path.home() / ".config" / "n8nac-nodejs", root / ".n8n-agent" / "state")]
    secret_files = [path.resolve() for path in (store, root / ".env", *(root / name for name in LOCAL_CONFIG_FILENAMES))]

    def same_inode(path: Path) -> bool:
        try:
            info = path.stat()
            return info.st_nlink > 1 and any(other.exists() and os.path.samestat(info, other.stat()) for other in secret_files)
        except OSError:
            return False

    def refusal(path: Path) -> str | None:
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):  # laço de links: destino não verificável
            return "outside"
        if (_secret_name(path) or _secret_name(resolved) or resolved in secret_files or same_inode(resolved)
                or any(resolved == folder or folder in resolved.parents for folder in secret_dirs)):
            return "secret"
        return None if resolved == root or root in resolved.parents else "outside"

    return refusal


def confined_path(root: Path, value: str | Path, *, label: str, base: Path | None = None) -> Path:
    """Caminho de argumento já resolvido, dentro do root e fora da área de segredos.

    Relativos partem de `base` (padrão: o root), como no comando que usa o argumento.
    """
    root = Path(root).resolve()
    candidate = Path(base or root) / value  # absoluto substitui a base
    reason = path_refusal(root)(candidate)
    if reason == "secret":
        raise ProtectedPathError(f"{label} recusado: {value} fica na área de segredos ({SECRETS_HINT}). Ferramentas locais e o MCP "
                                 "não leem nem gravam segredos; credenciais se gerenciam com `n8n-agent project credentials`.")
    if reason == "outside":
        raise ProtectedPathError(f"{label} fora do projeto: {value}. Use um caminho dentro de {root} "
                                 "(links simbólicos são resolvidos antes da verificação).")
    return candidate.resolve()


def _opened_path(fd: int) -> Path | None:
    """Caminho real do arquivo aberto (Linux: /proc/self/fd; macOS: F_GETPATH); None quando o sistema não informa."""
    try:
        return Path(os.readlink(f"/proc/self/fd/{fd}"))
    except OSError:
        try:
            import fcntl

            return Path(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0].decode())
        except (ImportError, AttributeError, OSError, UnicodeError):
            return None


def read_confined_text(root: Path, path: Path, *, errors: str = "strict") -> str:
    """Lê um caminho já aprovado por confined_path conferindo o arquivo efetivamente aberto: link trocado entre a
    verificação e a leitura não leva para fora do root nem à área de segredos."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)  # FIFO não trava a ferramenta
    with open(os.open(path, flags), encoding="utf-8", errors=errors) as stream:
        opened = _opened_path(stream.fileno())
        if opened is not None and path_refusal(root)(opened):
            raise ProtectedPathError(f"Arquivo trocado durante a leitura: {path}. Remova links simbólicos para fora do projeto e repita.")
        return stream.read()


def cli_path(root: Path, value: str | Path, *, label: str, base: Path | None = None) -> Path:
    """confined_path para argumentos de CLI: a recusa encerra o comando com a mensagem, sem traceback."""
    try:
        return confined_path(root, value, label=label, base=base)
    except ProtectedPathError as exc:
        raise SystemExit(str(exc)) from None


def guard_cli_paths(args: Any, root: Path, *, excludes_base: Path | None = None) -> None:
    """--output (relativo ao diretório atual, como em emit_result) e --excludes-file (relativo ao root lido pelas
    exclusões) confinados ao root antes de qualquer leitura ou escrita."""
    if getattr(args, "output", None):
        cli_path(root, args.output, label="--output", base=Path.cwd())
    if getattr(args, "excludes_file", None):
        cli_path(root, args.excludes_file, label="--excludes-file", base=excludes_base or root)


def safe_relative(path: Path, root: Path) -> Path:
    try:
        return path.resolve().relative_to(root.resolve())
    except ValueError:
        return path.resolve()


def file_record(path: Path, root: Path) -> FileRecord:
    return FileRecord(
        path=path,
        relative=safe_relative(path, root),
        size_bytes=path.stat().st_size,
    )


def collect_file_records(
    root: Path,
    *,
    include: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    use_default_excludes: bool = True,
    excludes: Any | None = None,
    max_depth: int | None = None,
) -> list[FileRecord]:
    return [
        file_record(path, root)
        for path in iter_files(
            root,
            include=include,
            exclude=exclude,
            use_default_excludes=use_default_excludes,
            excludes=excludes,
            max_depth=max_depth,
        )
    ]


def expand_input_paths_to_files(
    root: Path,
    values: Iterable[str | Path],
    *,
    include: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    use_default_excludes: bool = True,
    excludes: Any | None = None,
    max_depth: int | None = None,
) -> list[Path]:
    files: list[Path] = []
    for path in resolve_input_paths(root, values):
        if path.is_dir():
            files.extend(
                list(
                    iter_files(
                        path,
                        include=include,
                        exclude=exclude,
                        use_default_excludes=use_default_excludes,
                        excludes=excludes,
                        max_depth=max_depth,
                    )
                )
            )
            continue
        if path.is_file():
            files.append(path)
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in files:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        unique.append(resolved)
    return unique


def looks_like_text(path: Path, *, sample_size: int = 2048) -> bool:
    if path.suffix.lower() in TEXT_EXTENSIONS:
        return True
    try:
        chunk = path.read_bytes()[:sample_size]
    except OSError:
        return False
    if not chunk:
        return True
    if b"\x00" in chunk:
        return False
    return True
