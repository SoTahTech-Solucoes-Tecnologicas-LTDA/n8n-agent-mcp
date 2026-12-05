"""Exclusão entre processos/threads e gravação atômica de arquivos compartilhados.

Arquivos do root usados por todos os profiles (n8n-agent.json, escopo, modo, registros de clientes)
são relidos e gravados sob `.n8n-agent/state/root.lock`. O store pessoal tem lock próprio ao lado do
arquivo, fora do repositório. Mensagens não contêm caminhos, IDs ou segredos.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
import os
from pathlib import Path
import secrets
import stat
import threading
import time
from typing import Iterator

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

LOCK_TIMEOUT = 10.0  # s; seções protegidas fazem só E/S local curta, sem rede nem prompts
POLL = 0.05
ROOT_BUSY = "Outra execução do n8n-agent está gravando arquivos compartilhados deste root (config, escopo ou registros de clientes); aguarde sua conclusão e execute novamente. Esta etapa não gravou esses arquivos."
UNSUPPORTED = "Plataforma sem lock de arquivo suportado; nenhuma gravação foi executada. Use sistema POSIX ou Windows com Python padrão."
_held = threading.local()


class FileLockError(RuntimeError):
    """Lock indisponível: mensagem acionável e sanitizada."""


def require_support() -> None:
    if fcntl is None and msvcrt is None:
        raise FileLockError(UNSUPPORTED)


def _try_lock(handle) -> bool:
    try:
        if fcntl is not None:
            # flock vale por descritor aberto: exclui outros processos e também outras threads.
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif msvcrt is not None:
            handle.seek(0)
            if not handle.read(1):
                handle.write("0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            raise FileLockError(UNSUPPORTED)
    except OSError:
        return False
    return True


def _unlock(handle) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def exclusive_lock(path: Path, *, busy: str, timeout: float | None = None, reentrant: bool = True, private: bool = False) -> Iterator[None]:
    """Lock exclusivo com espera limitada (timeout 0 recusa na hora).

    reentrant permite seções aninhadas na mesma thread (p. ex. init dentro do setup); um lock não
    reentrante recusa também uma segunda entrada da mesma thread.
    """
    key = os.path.normcase(os.path.abspath(path))
    depth = _held.__dict__.setdefault("depth", {})
    if reentrant and depth.get(key):
        depth[key] += 1
        try:
            yield
        finally:
            depth[key] -= 1
        return
    require_support()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    mode = 0o600 if private else 0o666
    with open(path, "a+", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, mode)) as handle:
        deadline = time.monotonic() + (LOCK_TIMEOUT if timeout is None else timeout)
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise FileLockError(busy)
            time.sleep(POLL)
        depth[key] = 1
        try:
            yield
        finally:
            depth.pop(key, None)
            _unlock(handle)


def root_lock(root: Path, *, timeout: float | None = None):
    """Seção curta de leitura-modificação-escrita dos arquivos do root compartilhados entre profiles."""
    return exclusive_lock(Path(root).resolve() / ".n8n-agent" / "state" / "root.lock", busy=ROOT_BUSY, timeout=timeout)


def atomic_write_text(path: Path, text: str, *, private: bool = False) -> None:
    """Grava por temporário exclusivo no mesmo diretório e os.replace: leitores nunca veem conteúdo parcial.

    Como tempfile.mkstemp (O_EXCL, nome aleatório), mas com o modo final: private nasce 0600; os demais
    mantêm o modo do arquivo existente ou o padrão do umask.
    """
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        current = None if private else stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        current = None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(100):
        temporary = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
        try:
            descriptor = os.open(temporary, flags, 0o600 if private else 0o666)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError("Não foi possível criar temporário exclusivo.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            if private or current is not None:
                with suppress(OSError):  # FS sem chmod: o temporário privado já nasceu no máximo 0600
                    os.chmod(temporary, 0o600 if private else current)
            handle.write(text)
        os.replace(temporary, target)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise
