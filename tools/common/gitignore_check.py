"""Confere, sem gravar nada, se caminhos locais do n8n-agent ficam fora do Git pelas regras do próprio repositório.

Com Git decide `git check-ignore --no-index -v` (padrões, negações e .gitignore de pastas acima, como num monorepo).
Exclusões pessoais não valem para quem clona o projeto: core.excludesFile é desligado na consulta e, quando
.git/info/exclude responde, valem as linhas do .gitignore da raiz. O marcador local .n8n-agent/state/.gitignore
(criado pelo lock do root e nunca versionado) também não conta. Sem Git, valem as linhas do .gitignore da raiz.
Usado por project migrate e pelo doctor.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Iterable

IGNORED, MISSING, OVERRIDDEN = "ignored", "missing", "overridden"


def git(root: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str] | None:
    """git somente leitura no root, sem variáveis GIT_* herdadas; None quando indisponível."""
    if not shutil.which("git"):
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"  # nem o índice é atualizado
    # O .git/config do repositório é editável por quem edita o projeto (inclusive um agente): nada dele executa programa aqui.
    safe = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.untrackedCache=false"]
    try:
        return subprocess.run(["git", *safe, "-C", str(root), *args], input=stdin, capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def git_toplevel(root: Path) -> Path | None:
    result = git(root, "rev-parse", "--show-toplevel")
    return Path(result.stdout.strip()).resolve() if result and result.returncode == 0 and result.stdout.strip() else None


def line_covered(lines: set[str], entry: str) -> bool:
    """A entrada (ou um padrão equivalente conhecido) aparece entre as linhas do .gitignore."""
    bare = entry.strip("/")
    candidates = {entry, bare, "/" + entry, "/" + bare, "**/" + entry, "**/" + bare}
    if entry.startswith(".n8n-agent/"):
        candidates |= {".n8n-agent", ".n8n-agent/", "/.n8n-agent", "/.n8n-agent/", ".n8n-agent/*", "/.n8n-agent/*"}
    if entry.endswith(".local.json"):
        candidates |= {"*.local.json", "**/*.local.json"}
    if entry == ".env":
        candidates |= {".env*", "**/.env*"}
    return bool(lines & candidates)


def ignore_status(root: Path, entries: Iterable[str]) -> dict[str, str]:
    """Entrada (relativa ao root; pasta termina em "/") → "ignored", "missing" ou "overridden".

    missing: falta regra, e acrescentar a entrada ao .gitignore da raiz resolve. overridden: a entrada já está no
    .gitignore da raiz, ou uma negação de um .gitignore mais fundo dentro do projeto a anula; acrescentá-la de novo
    não resolve (exige ajuste manual da regra).
    """
    root = Path(root).resolve()
    entries = list(entries)
    path = root / ".gitignore"
    lines = {line.strip() for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()} if path.exists() else set()
    by_lines = {entry: IGNORED if line_covered(lines, entry) else MISSING for entry in entries}
    top = git_toplevel(root)
    if top is None:
        return by_lines
    probes = {entry: entry + "migrate-probe" if entry.endswith("/") else entry for entry in entries}
    result = git(root, "-c", f"core.excludesFile={os.devnull}", "check-ignore", "--no-index", "--stdin", "-z", "-v",
                 stdin="\0".join(probes.values()) + "\0")
    if result is None or result.returncode not in (0, 1):
        return by_lines
    fields = result.stdout.split("\0")
    matches = {probe: (source, pattern) for source, _, pattern, probe in zip(*[iter(fields)] * 4)}
    marker = root / ".n8n-agent" / "state"
    status = {}
    for entry, probe in probes.items():
        source, pattern = matches.get(probe, ("", ""))
        origin = (top / source).resolve() if source else None  # o Git mostra a origem relativa ao topo do repositório
        if origin is None or origin.is_relative_to(marker):
            status[entry] = OVERRIDDEN if entry in lines else MISSING  # nenhuma regra efetiva (o marcador local não conta)
        elif origin.name == ".gitignore" and origin.is_relative_to(top):
            deeper = origin.parent != root and origin.parent.is_relative_to(root)
            status[entry] = IGNORED if not pattern.startswith("!") else OVERRIDDEN if deeper or entry in lines else MISSING
        else:
            status[entry] = by_lines[entry]  # exclusão pessoal (.git/info/exclude) respondeu: valem as linhas da raiz
    return status


def not_ignored(root: Path, entries: Iterable[str]) -> list[str]:
    """Entradas que um clone do repositório não ignoraria (faltando ou anuladas), na ordem recebida."""
    return [entry for entry, state in ignore_status(root, entries).items() if state != IGNORED]
