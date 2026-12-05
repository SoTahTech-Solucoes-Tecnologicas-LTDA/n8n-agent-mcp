"""Segredos por referência a comando: o store pessoal guarda o comando (lista de argumentos), nunca o valor.

O comando roda sem shell, com stdin vazio e no diretório pessoal, somente quando uma conexão precisa do
valor; vale a primeira linha do stdout. Saída e stderr do comando nunca vão para mensagens, logs ou disco.
Exemplos: `op read op://Cofre/item/credential`, `security find-generic-password -s n8n-agent -a prod -w`,
`secret-tool lookup service n8n-agent account prod`, `pass show n8n/prod`, `bw get password n8n-prod`.
"""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
from typing import Any

TIMEOUT = 120.0  # s: inclui a aprovação do usuário no gerenciador (biometria, pinentry, diálogo do Keychain)
TIMEOUT_ENV = "N8N_AGENT_SECRET_COMMAND_TIMEOUT"


class SecretCommandError(RuntimeError):
    """Falha ao obter segredo por comando: mensagem acionável, sem a saída do comando."""


def parse_secret_command(text: str) -> list[str]:
    """Linha de comando → lista de argumentos (aspas como no shell, sem expansão nem pipes)."""
    try:
        argv = shlex.split(str(text), posix=os.name != "nt")
    except ValueError:
        raise ValueError("Comando de segredo inválido (aspas sem fechamento). Exemplo: --api-key-command \"op read op://Cofre/item/credential\".") from None
    if os.name == "nt":
        argv = [item[1:-1] if len(item) > 1 and item[0] == item[-1] == '"' else item for item in argv]
    if not argv or not all(argv):
        raise ValueError("Comando de segredo vazio. Exemplo: --api-key-command \"op read op://Cofre/item/credential\".")
    return argv


def secret_command(value: Any) -> list[str] | None:
    """Lista de argumentos válida guardada no store, ou None."""
    if isinstance(value, list) and value and all(isinstance(item, str) and item for item in value):
        return list(value)
    return None


def _timeout() -> float:
    try:
        value = float(os.environ.get(TIMEOUT_ENV) or TIMEOUT)
    except ValueError:
        return TIMEOUT
    return value if value > 0 else TIMEOUT


def run_secret_command(argv: list[str], *, label: str) -> str:
    """Executa a referência e devolve a primeira linha do stdout; nunca grava nem ecoa o valor."""
    argv = secret_command(argv)
    if argv is None:
        raise SecretCommandError(f"Referência por comando de {label} inválida no store pessoal; salve-a de novo com `n8n-agent project credentials set`.")
    name = Path(argv[0]).name
    timeout = _timeout()
    home = Path.home()
    try:
        completed = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, shell=False, check=False,
                                   cwd=home if home.is_dir() else None)
    except subprocess.TimeoutExpired:
        raise SecretCommandError(f"O comando de {label} ({name}) não respondeu em {timeout:g} s; aprove o acesso no gerenciador de segredos (ou desbloqueie-o) e execute de novo. Saída omitida.") from None
    except OSError:
        raise SecretCommandError(f"Não foi possível executar o comando de {label} ({name}): executável ausente no PATH ou sem permissão. Confira-o e salve de novo com `n8n-agent project credentials set`.") from None
    if completed.returncode != 0:
        raise SecretCommandError(f"O comando de {label} ({name}) terminou com código {completed.returncode}; saída omitida. Confira se o gerenciador está desbloqueado, se o item existe e se o acesso foi aprovado.")
    try:
        lines = completed.stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        lines = []
    value = lines[0].strip() if lines else ""
    if not value:
        raise SecretCommandError(f"O comando de {label} ({name}) não devolveu o valor na primeira linha do stdout; confira o item no gerenciador. Saída omitida.")
    return value
