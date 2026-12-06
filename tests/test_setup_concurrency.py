"""Execuções simultâneas: arquivos compartilhados do root e store pessoal sem perda de atualização."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
import tomlkit

# Reutiliza sandbox/fake API do setup também com --import-mode=importlib.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import api, connected, run, sandbox  # noqa: E402,F401
from common import project_config  # noqa: E402
from common.project_config import project_fingerprint, resolve_project_credentials, set_project_credentials  # noqa: E402
from n8n_project import registration, setup  # noqa: E402

WAIT = 0.3  # s: sem lock as execuções se encontram; com lock a outra fica bloqueada e a espera expira.

HOLDER = """import sys
handle = open(sys.argv[1], "a+")
try:
    import fcntl
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
except ImportError:  # Windows
    import msvcrt
    handle.seek(0)
    if not handle.read(1):
        handle.write("0")
        handle.flush()
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
print("ok", flush=True)
sys.stdin.read()
"""


def concurrently(*calls):
    """Inicia as chamadas juntas em threads; devolve resultado ou exceção de cada uma sem travar a suíte."""
    start = threading.Barrier(len(calls), timeout=10)
    outcomes: list = [None] * len(calls)

    def worker(index, call):
        try:
            start.wait()
            outcomes[index] = call()
        except BaseException as exc:  # registrada para o assert
            outcomes[index] = exc

    threads = [threading.Thread(target=worker, args=item, daemon=True) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(thread.is_alive() for thread in threads), "execuções simultâneas não terminaram (deadlock)"
    return outcomes


def interleave(monkeypatch, target, name, *, parties=2, when=lambda *a, **k: True):
    """Força leitura-modificação-escrita intercalada no ponto de gravação `target.name`.

    Cada execução espera as demais chegarem (todas já leram o estado) e grava uma por vez. Com o lock
    correto as demais ficam bloqueadas antes de ler: a espera expira em WAIT e a execução segue serializada.
    """
    arrived, turn, original = threading.Barrier(parties, timeout=WAIT), threading.Lock(), getattr(target, name)

    def wrapper(*args, **kwargs):
        if not when(*args, **kwargs):
            return original(*args, **kwargs)
        try:
            arrived.wait()
        except threading.BrokenBarrierError:
            pass
        with turn:
            return original(*args, **kwargs)

    monkeypatch.setattr(target, name, wrapper)


@contextmanager
def held_by_another_process(path):
    """Outro processo detém o lock (mesmo arquivo e mesmo mecanismo) até o fim do bloco."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with subprocess.Popen([sys.executable, "-c", HOLDER, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder:
        try:
            assert holder.stdout.readline().strip() == "ok"
            yield
        finally:
            holder.stdin.close()  # encerra o processo e libera o lock
            holder.wait(timeout=10)


def prepared(outcomes):
    assert [outcome if isinstance(outcome, BaseException) else outcome["status"] for outcome in outcomes] == ["prepared"] * len(outcomes)


def files(root, *, locks=True):
    """Conteúdo de todos os arquivos do root; arquivos de lock vazios não são estado."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file() and (locks or path.suffix != ".lock")}


def config(root):
    return json.loads((root / "n8n-agent.json").read_text())


def writes_config(target, data):
    return Path(target).name == "n8n-agent.json"


def after_prepare(monkeypatch):
    """Alinha as execuções depois do prepare, fora de qualquer lock: as próximas seções começam juntas."""
    interleave(monkeypatch, setup, "resolve_project_credentials")


def test_concurrent_profiles_keep_every_shared_config_update(sandbox, monkeypatch):
    run({"root": sandbox, "local_only": True})
    before = config(sandbox)
    before["custom"] = {"keep": True}
    before["profiles"]["other"] = {"host": "https://other.test", "remote": {"projectId": "p9", "folderId": "f9"}}
    (sandbox / "n8n-agent.json").write_text(json.dumps(before))
    interleave(monkeypatch, setup, "_save", when=writes_config)
    outcomes = concurrently(*(lambda profile=profile: run({"root": sandbox, "profile": profile, "local_only": True}) for profile in ("a", "b")))
    prepared(outcomes)
    # Cada execução só acrescenta o próprio profile: nome, workflowsDir, campos desconhecidos e outros profiles intactos.
    assert config(sandbox) == {**before, "profiles": {**before["profiles"], "a": {}, "b": {}}}
    assert not list(sandbox.rglob("*.tmp"))


def test_concurrent_setups_initializing_same_root_keep_both_profiles(sandbox, monkeypatch):
    interleave(monkeypatch, setup.project_init, "collect_payload")
    outcomes = concurrently(*(lambda profile=profile: run({"root": sandbox, "profile": profile, "local_only": True}) for profile in ("a", "b")))
    prepared(outcomes)
    data = config(sandbox)
    assert set(data["profiles"]) == {"a", "b"} and data["activeProfile"] in {"a", "b"}
    assert (sandbox / ".gitignore").read_text() == setup.project_init.GITIGNORE_DEFAULTS
    assert not list(sandbox.rglob("*.tmp"))


@pytest.mark.parametrize("clients", [(["codex"], ["claude"]), (["claude"], ["claude"])], ids=["clientes-distintos", "mesmo-cliente"])
def test_concurrent_client_registrations_keep_shared_files_intact(sandbox, monkeypatch, clients):
    run({"root": sandbox, "local_only": True})
    (sandbox / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "other"}}, "custom": 42}))
    (sandbox / ".codex").mkdir()
    (sandbox / ".codex/config.toml").write_text(tomlkit.dumps({"theme": "keep", "mcp_servers": {"other": {"command": "other"}}}))
    scope = (sandbox / ".n8n-agent/cloud-scope.json").read_bytes()
    after_prepare(monkeypatch)
    interleave(monkeypatch, registration, "apply_registration_plan")
    outcomes = concurrently(*(lambda profile=profile, selected=selected: run({"root": sandbox, "profile": profile, "local_only": True, "clients": selected})
                              for profile, selected in zip(("a", "b"), clients)))
    prepared(outcomes)
    assert all(item["applied"] for outcome in outcomes for item in outcome["registrations"])
    mcp = json.loads((sandbox / ".mcp.json").read_text())
    assert mcp["custom"] == 42 and mcp["mcpServers"]["other"] == {"command": "other"} and "n8n-agent" in mcp["mcpServers"]
    codex = tomlkit.parse((sandbox / ".codex/config.toml").read_text())
    assert codex["theme"] == "keep" and codex["mcp_servers"]["other"]["command"] == "other"
    assert ("n8n-agent" in codex["mcp_servers"]) == ("codex" in clients[0] + clients[1])
    skill = registration.asset_root().joinpath("skills/n8n-agent/SKILL.md").read_text()
    for client in {*clients[0], *clients[1]}:
        assert Path(registration.plan_registration(client, "project", sandbox)["entries"][0]["path"]).read_text() == skill
    assert json.loads((sandbox / ".n8n-agent/mode.json").read_text())["localOnly"] is True
    assert (sandbox / ".n8n-agent/cloud-scope.json").read_bytes() == scope
    assert set(config(sandbox)["profiles"]) == {"default", "a", "b"}
    assert not list(sandbox.rglob("*.tmp"))


def test_concurrent_connected_setups_keep_selectors_scope_and_credentials(sandbox, api, monkeypatch):
    run(connected(sandbox))
    before = config(sandbox)
    before["profiles"].update(a={"note": "keep-a"}, b={"note": "keep-b"})
    before["custom"] = {"keep": True}
    (sandbox / "n8n-agent.json").write_text(json.dumps(before))
    after_prepare(monkeypatch)
    interleave(monkeypatch, setup, "_save", when=writes_config)
    outcomes = concurrently(*(lambda profile=profile: run(connected(sandbox, profile=profile, tags=["tag-" + profile], api_key="synthetic-key-" + profile))
                              for profile in ("a", "b")))
    prepared(outcomes)
    selectors = {"projectId": "p1", "folderId": None, "recursive": True, "archived": "exclude"}
    assert config(sandbox) == {**before, "profiles": {**before["profiles"], "a": {"note": "keep-a", "remote": selectors}, "b": {"note": "keep-b", "remote": selectors}}}
    # Escopo explícito substitui o do root (última execução vence), sem arquivo parcial.
    assert json.loads((sandbox / ".n8n-agent/cloud-scope.json").read_text())["tags"] in (["tag-a"], ["tag-b"])
    for profile, key in (("default", "synthetic-rest-secret"), ("a", "synthetic-key-a"), ("b", "synthetic-key-b")):
        assert resolve_project_credentials(sandbox, profile=profile)["api_key"] == key
    assert not any(b"synthetic-key" in content for content in files(sandbox).values())


def test_concurrent_credential_writes_preserve_all_and_store_stays_private(sandbox, tmp_path, monkeypatch):
    roots = [tmp_path / name for name in ("r1", "r2", "r3")]
    store = project_config.secret_store_path()  # criado durante as gravações simultâneas
    violations, temporaries = [], []

    def private_now(label):
        if os.name != "nt" and store.exists() and stat.S_IMODE(store.stat().st_mode) != 0o600:
            violations.append(label)

    def watch(target, name, label):
        original = getattr(target, name)
        def wrapper(*args, **kwargs):
            if name == "replace" and os.path.realpath(args[1]) == os.path.realpath(store):
                temporaries.append(Path(args[0]))
                if os.name != "nt" and stat.S_IMODE(os.stat(args[0]).st_mode) != 0o600:
                    violations.append("temporário não privado")
            private_now("antes de " + label)
            try:
                return original(*args, **kwargs)
            finally:
                private_now("depois de " + label)
        monkeypatch.setattr(target, name, wrapper)

    for target, name in ((os, "replace"), (os, "chmod"), (Path, "chmod"), (Path, "write_text")):
        watch(target, name, name)
    interleave(monkeypatch, project_config, "save_secret_store", parties=5)

    def global_instance():
        # Gravador futuro de instâncias globais usa o mesmo lock do store.
        with project_config.secret_store_lock():
            data = project_config.load_secret_store()
            data["instances"]["global"] = {"host": "https://global.test", "api_key": "synthetic-global"}
            project_config.save_secret_store(data)

    previous = os.umask(0o022)
    try:
        outcomes = concurrently(
            lambda: set_project_credentials(roots[0], profile="a", host="https://a.test", api_key="synthetic-a"),
            lambda: set_project_credentials(roots[0], profile="b", host="https://b.test", api_key="synthetic-b", secrets={"extra": "synthetic-extra"}),
            lambda: set_project_credentials(roots[1], profile="a", host="https://c.test", api_key="synthetic-c"),
            lambda: set_project_credentials(roots[2], instance="shared", host="https://shared.test", api_key="synthetic-shared"),
            global_instance,
        )
    finally:
        os.umask(previous)
    assert not [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    data = json.loads(store.read_text())
    profiles = {root.name: data["projects"][project_fingerprint(root)]["profiles"] for root in roots}
    assert profiles["r1"]["a"]["api_key"] == "synthetic-a" and profiles["r1"]["b"]["api_key"] == "synthetic-b"
    assert profiles["r1"]["b"]["secrets"] == {"extra": "synthetic-extra"}
    assert profiles["r2"]["a"]["api_key"] == "synthetic-c"
    assert profiles["r3"]["default"] == {"credentialRef": "shared"}
    assert {name: item["api_key"] for name, item in data["instances"].items()} == {"shared": "synthetic-shared", "global": "synthetic-global"}
    assert resolve_project_credentials(roots[2])["api_key"] == "synthetic-shared"
    if os.name != "nt":
        # Temporário único por gravação, criado já 0600 e trocado por os.replace; nunca uma janela com outra permissão.
        assert not violations and stat.S_IMODE(store.stat().st_mode) == 0o600
        assert len(temporaries) == len(set(temporaries)) == 5
    assert sorted(path.name for path in store.parent.iterdir()) == ["credentials.json", "credentials.json.lock"]


def test_same_profile_concurrent_setup_is_refused_before_changing_state(sandbox):
    run({"root": sandbox, "local_only": True})
    entered, release = threading.Event(), threading.Event()

    def hold():
        with setup._journal(sandbox, "default"):
            entered.set()
            release.wait(10)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert entered.wait(10)
        before = files(sandbox)
        with pytest.raises(setup.SetupError, match="Outro setup.*aguarde sua conclusão e retome"):
            run({"root": sandbox, "local_only": True, "clients": ["codex"]})
        assert files(sandbox) == before
    finally:
        release.set()
        holder.join(10)
    assert run({"root": sandbox, "clients": ["codex"]})["status"] == "prepared"


def test_root_lock_busy_beyond_timeout_is_actionable_and_changes_nothing(sandbox, monkeypatch):
    from common import file_lock
    run({"root": sandbox, "local_only": True})
    monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 0.3)
    before = files(sandbox, locks=False)
    with held_by_another_process(sandbox / ".n8n-agent/state/root.lock"):
        started = time.monotonic()
        with pytest.raises(setup.SetupError, match="Outra execução do n8n-agent.*aguarde") as error:
            run({"root": sandbox, "profile": "b", "local_only": True, "clients": ["codex"]})
        assert time.monotonic() - started >= 0.3
    assert str(sandbox) not in str(error.value)
    assert files(sandbox, locks=False) == before  # nem o journal de b foi criado
    assert run({"root": sandbox, "profile": "b", "local_only": True, "clients": ["codex"]})["status"] == "prepared"
    assert "b" in config(sandbox)["profiles"]


def test_store_lock_busy_beyond_timeout_is_actionable_and_keeps_store(sandbox, tmp_path, monkeypatch):
    from common import file_lock
    root = tmp_path / "r1"
    set_project_credentials(root, profile="a", host="https://a.test", api_key="synthetic-a")
    store = project_config.secret_store_path()
    before = store.read_bytes()
    monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 0.3)
    with held_by_another_process(store.with_name(store.name + ".lock")):
        with pytest.raises(file_lock.FileLockError, match="store pessoal.*aguarde") as error:
            set_project_credentials(root, profile="b", host="https://b.test", api_key="synthetic-b")
    assert "synthetic" not in str(error.value) and str(store) not in str(error.value)
    assert store.read_bytes() == before
    set_project_credentials(root, profile="b", host="https://b.test", api_key="synthetic-b")
    assert resolve_project_credentials(root, profile="a")["api_key"] == "synthetic-a"


@pytest.mark.parametrize("writer", ["scope-add", "profile-set-active"])
def test_root_writers_outside_setup_keep_concurrent_updates(sandbox, monkeypatch, writer):
    from n8n_project import profile, scope
    run({"root": sandbox, "local_only": True})
    if writer == "scope-add":
        interleave(monkeypatch, scope, "write_cloud_scope")
        calls = [lambda i=i: scope.collect_payload(scope.build_parser().parse_args(["--root", str(sandbox), "add", "--workflow-id", f"w{i}"])) for i in (1, 2)]
    else:
        codec = SimpleNamespace(loads=json.loads, dumps=json.dumps)
        monkeypatch.setattr(profile, "json", codec)
        interleave(monkeypatch, codec, "dumps")
        calls = [lambda i=i: profile.collect_payload(profile.build_parser().parse_args(["--root", str(sandbox), "set-active", f"p{i}", "--host", f"https://p{i}.test"])) for i in (1, 2)]
    outcomes = concurrently(*calls)
    assert not [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    if writer == "scope-add":
        assert sorted(json.loads((sandbox / ".n8n-agent/cloud-scope.json").read_text())["workflowIds"]) == ["w1", "w2"]
    else:
        data = config(sandbox)
        assert {name: data["profiles"][name]["host"] for name in ("p1", "p2")} == {"p1": "https://p1.test", "p2": "https://p2.test"}
        assert data["activeProfile"] in {"p1", "p2"} and "default" in data["profiles"]


@pytest.mark.skipif(os.name == "nt", reason="modos POSIX")
def test_shared_root_files_are_replaced_atomically_keeping_mode(sandbox, monkeypatch):
    from common.cloud_scope import write_cloud_scope
    from common.project_mode import is_local_only, write_mode
    run({"root": sandbox, "local_only": True})
    targets = [sandbox / ".n8n-agent/mode.json", sandbox / ".n8n-agent/cloud-scope.json", sandbox / "n8n-agent.json", sandbox / ".gitignore"]
    (sandbox / ".gitignore").write_text("custom\n")
    for path in targets:
        path.chmod(0o640)
    before = {path.name: path.read_bytes() for path in targets}
    replaced, temporaries, contents, original = [], [], {}, os.replace

    def replace(source, destination):
        # Até a troca, um leitor concorrente vê o conteúdo anterior completo; o temporário irmão já tem o novo inteiro.
        target = Path(destination)
        replaced.append((target.name, Path(source).parent == target.parent, stat.S_IMODE(os.stat(source).st_mode), target.read_bytes() == before[target.name]))
        temporaries.append(Path(source).name)
        contents[target.name] = Path(source).read_bytes()
        return original(source, destination)

    monkeypatch.setattr(os, "replace", replace)
    write_mode(sandbox, local_only=True, reason="atomic")
    write_cloud_scope(sandbox, {"mode": "manifest", "workflowIds": ["w1"]})
    setup._save(sandbox / "n8n-agent.json", {**config(sandbox), "custom": True})
    setup.project_init._ensure_gitignore(sandbox, written=[], skipped=[])
    assert replaced == [(path.name, True, 0o640, True) for path in targets]
    assert len(set(temporaries)) == len(temporaries) and all(path.read_bytes() == contents[path.name] for path in targets)
    assert is_local_only(sandbox) and config(sandbox)["custom"] is True
    assert (sandbox / ".gitignore").read_text().startswith("custom\n") and ".n8n-agent/state/" in (sandbox / ".gitignore").read_text()
    monkeypatch.setattr(os, "replace", original)
    (sandbox / ".n8n-agent/mode.json").unlink()
    previous = os.umask(0o022)
    try:
        write_mode(sandbox, local_only=True)
    finally:
        os.umask(previous)
    assert stat.S_IMODE((sandbox / ".n8n-agent/mode.json").stat().st_mode) == 0o644  # arquivo novo segue o umask
    assert not list(sandbox.rglob("*.tmp"))


def test_lock_adapter_polls_with_windows_mock_and_refuses_unsupported_platform(tmp_path, monkeypatch):
    from common import file_lock

    class WindowsLock:
        LK_NBLCK = 1
        LK_UNLCK = 2
        def __init__(self, busy):
            self.busy, self.calls = busy, []
        def locking(self, fd, mode, count):
            self.calls.append((mode, count))
            if mode == self.LK_NBLCK and self.busy:
                self.busy -= 1
                raise PermissionError(13, "locked")  # violação de lock do CRT

    adapter = WindowsLock(busy=2)
    monkeypatch.setattr(file_lock, "fcntl", None)
    monkeypatch.setattr(file_lock, "msvcrt", adapter)
    with file_lock.root_lock(tmp_path):
        pass
    assert adapter.calls == [(1, 1)] * 3 + [(2, 1)]
    adapter.busy = 10**6
    monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 0.2)
    with pytest.raises(file_lock.FileLockError, match="aguarde"):
        with file_lock.root_lock(tmp_path):
            pytest.fail("seção protegida executada sem lock")
    monkeypatch.setattr(file_lock, "msvcrt", None)
    with pytest.raises(file_lock.FileLockError, match="Plataforma sem lock"):
        with file_lock.root_lock(tmp_path):
            pytest.fail("seção protegida executada sem lock")


# Regressões da verificação adversarial do lock: CLI sem traceback, estado nunca versionado e FS sem lock.


def test_credentials_set_reports_busy_store_without_traceback(sandbox, monkeypatch):
    from common import file_lock
    from n8n_project import credentials
    monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 0.2)
    path = project_config.secret_store_path()
    monkeypatch.setattr(sys, "argv", ["credentials", "--root", str(sandbox), "set", "--profile", "p", "--host", "https://h.test"])
    with held_by_another_process(path.with_name(path.name + ".lock")):
        with pytest.raises(SystemExit) as exc:
            credentials.main()
    assert exc.value.code == project_config.STORE_BUSY  # mensagem acionável como código de saída, sem traceback
    assert not path.exists()


def test_root_lock_never_leaves_versionable_state_in_repositories_without_defaults(tmp_path):
    import shutil
    from common import file_lock
    with file_lock.root_lock(tmp_path):
        pass
    state = tmp_path / ".n8n-agent" / "state"
    assert (state / ".gitignore").read_text().splitlines()[0] == "*"
    if shutil.which("git"):
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        listed = subprocess.run(["git", "-C", str(tmp_path), "status", "--porcelain", "--untracked-files=all"], capture_output=True, text=True, check=True).stdout
        assert ".n8n-agent" not in listed


def test_filesystem_without_lock_support_fails_fast_instead_of_blaming_another_run(tmp_path, monkeypatch):
    import errno
    from common import file_lock
    def unsupported(fd, operation):
        raise OSError(errno.ENOLCK, "No locks available")
    monkeypatch.setattr(file_lock, "fcntl", SimpleNamespace(flock=unsupported, LOCK_EX=2, LOCK_NB=4, LOCK_UN=8))
    monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 5)
    started = time.monotonic()
    with pytest.raises(file_lock.FileLockError) as exc:
        with file_lock.root_lock(tmp_path):
            pass
    assert time.monotonic() - started < 1 and str(exc.value) == file_lock.UNSUPPORTED_FS
