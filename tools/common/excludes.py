from __future__ import annotations

import fnmatch
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from common.fs import DEFAULT_EXCLUDES, split_patterns
from common.runtime import TOOLS_ROOT

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11 fallback.
    tomllib = None  # type: ignore[assignment]


@dataclass(slots=True)
class ExcludeSet:
    dirs: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)
    globs: set[str] = field(default_factory=set)
    include_all: bool = False

    def add_patterns(self, patterns: Iterable[str]) -> None:
        for pattern in split_patterns(patterns):
            clean = pattern.strip().strip("/")
            if not clean:
                continue
            if any(char in clean for char in "*?[]") or "/" in clean:
                self.globs.add(clean)
            elif "." in clean:
                self.files.add(clean)
            else:
                self.dirs.add(clean)

    def matches(self, relative: Path | str) -> bool:
        if self.include_all:
            return False
        rel = Path(relative)
        if rel == Path("."):
            return False
        rel_text = rel.as_posix()
        if any(part in self.dirs for part in rel.parts):
            return True
        if rel.name in self.files:
            return True
        return any(
            fnmatch.fnmatch(rel.name, pattern)
            or fnmatch.fnmatch(rel_text, pattern)
            or fnmatch.fnmatch(f"./{rel_text}", pattern)
            for pattern in self.globs
        )


def _load_plain_excludes(path: Path) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {"dirs": [], "files": [], "globs": []}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            key = key.strip()
            entries = [item.strip().strip('"').strip("'") for item in value.split(",")]
            values.setdefault(key, []).extend(item for item in entries if item)
            continue
        values["globs"].append(line)
    return values


def _load_excludes_file(path: Path) -> dict[str, list[str]]:
    if not path.exists():
        raise SystemExit(f"Arquivo de exclusões não encontrado: {path}")
    if path.suffix == ".toml" and tomllib is not None:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return {
            "dirs": [str(item) for item in data.get("dirs", [])],
            "files": [str(item) for item in data.get("files", [])],
            "globs": [str(item) for item in data.get("globs", [])],
        }
    return _load_plain_excludes(path)


def load_excludes(args: object, root: Path, *, extra_defaults: Iterable[str] | None = None) -> ExcludeSet:
    include_all = bool(getattr(args, "include_all", False))
    excludes = ExcludeSet(include_all=include_all)
    if include_all:
        print("include-all ativo: nenhuma exclusão será aplicada.", file=sys.stderr)
        return excludes

    if not bool(getattr(args, "no_default_excludes", False)):
        excludes.dirs.update(DEFAULT_EXCLUDES)
        excludes.add_patterns(extra_defaults)

    file_value = getattr(args, "excludes_file", None)
    candidates = [Path(file_value)] if file_value else [TOOLS_ROOT / "exclude.toml"]
    for candidate in candidates:
        if not candidate.is_absolute():
            candidate = (root / candidate).resolve()
        if not candidate.exists():
            continue
        loaded = _load_excludes_file(candidate)
        excludes.dirs.update(loaded.get("dirs", []))
        excludes.files.update(loaded.get("files", []))
        excludes.globs.update(loaded.get("globs", []))

    excludes.add_patterns(getattr(args, "exclude", []))
    return excludes
