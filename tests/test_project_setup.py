from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys

import pytest
import requests
import tomlkit

from common.api import AuthError, Forbidden
from common.project_config import resolve_project_credentials, set_project_credentials
from common.project_mode import is_local_only, write_mode
from n8n_project import setup


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # nada do diretório pessoal real (comandos de segredo rodam nele)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    for key in ("N8N_API_KEY", "N8N_HOST", "N8N_API_URL", "N8N_MCP_URL", "N8N_MCP_TOKEN", "N8N_AGENT_ROOT", "N8N_AGENT_LOCAL_ONLY", "N8N_AGENT_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("unexpected network"))
    monkeypatch.setattr(setup, "diagnose", lambda root, **kw: {"project": {"status": "ok"}, "local_mcp": {"status": "ok"}, "rest": {"status": "supported"}, "identity": {"status": "unverified"}})
    return tmp_path / "repo"


class API:
    host = "https://example.test/automation"
    api_key = "synthetic-rest-secret"
    def __init__(self):
        self.calls = []
        self.projects = [{"id": "p1", "name": "Team", "type": "team"}]
        self.folders = [{"id": "f1", "name": "Existing", "homeProject": {"id": "p1", "type": "personal"}, "parentFolderId": "0"}]
        self.auth_failure = False
        self.project_forbidden = False
        self.uncertain = False
        self.interrupt_folder = False
    def get(self, endpoint, **kw):
        self.calls.append(("GET", endpoint, kw))
        if self.auth_failure:
            raise AuthError("raw body synthetic-rest-secret")
        if endpoint == "/workflows":
            return {"data": [], "nextCursor": None}
        if endpoint == "/projects":
            if self.project_forbidden:
                raise Forbidden("raw body synthetic-rest-secret")
            return {"data": self.projects, "nextCursor": None}
        if endpoint.endswith("/folders"):
            return {"data": self.folders, "count": len(self.folders)}
        if "/folders/" in endpoint:
            return next(f for f in self.folders if endpoint.endswith("/" + f["id"]))
        raise AssertionError(endpoint)
    def request(self, method, endpoint, **kw):
        self.calls.append((method, endpoint, kw))
        if self.interrupt_folder and endpoint.endswith("/folders"):
            raise KeyboardInterrupt
        if self.uncertain:
            raise requests.Timeout("synthetic-rest-secret")
        if endpoint == "/projects":
            record = {"id": "pnew", "name": kw["json"]["name"], "type": "team"}
            self.projects.append(record)
        else:
            record = {"id": "fnew", "name": kw["json"]["name"], "parentFolderId": kw["json"]["parentFolderId"], "homeProject": {"id": "p1", "type": "personal"}}
            self.folders.append(record)
        return record


@pytest.fixture
def api(sandbox, monkeypatch):
    api = API()
    monkeypatch.setattr(setup, "build_client", lambda _: api)
    monkeypatch.setattr("common.capabilities.discover_capabilities", lambda *a, **k: {"status": "supported", "resources": {"projects": {"endpoints": [{"method": "POST", "path": "/projects"}, {"method": "POST", "path": "/projects/{projectId}/folders"}]}}, "scopes": []})
    return api


def connected(root, **kw):
    return {"root": str(root), "local_only": False, "host": "https://example.test/automation/settings/api", "api_key": "synthetic-rest-secret", "remote_project_id": "p1", **kw}


def run(options, **kw):
    return setup.run_setup(options, display=lambda _: None, **kw)


def journal(root):
    return json.loads(next((root / ".n8n-agent/state/setup").glob("*.json")).read_text())


@pytest.mark.parametrize(("source", "expected"), [("https://EXAMPLE.test/automation/settings/api/", "https://example.test/automation"), ("https://example.test/automation/api/v1", "https://example.test/automation"), ("https://example.test/settings/api", "https://example.test"), ("https://example.test/automation/", "https://example.test/automation")])
def test_host_subpaths(source, expected):
    assert setup.normalize_host(source) == expected


@pytest.mark.parametrize("url", ["https://u:secret@example.test", "https://example.test?token=secret", "https://example.test/#secret", "file:///tmp/secret"])
def test_reject_sensitive_host(url):
    with pytest.raises(setup.SetupError, match="HTTP"):
        setup.normalize_host(url)


def test_dry_run_zero_write_and_network(sandbox):
    result = run(connected(sandbox, dry_run=True, new_folder="planned", clients=["codex"]))
    assert result["dry_run_kind"] == "local_read_only"
    assert not sandbox.exists()
    assert not sandbox.parent.joinpath("config").exists()
    assert "synthetic-rest-secret" not in json.dumps(result)


def test_local_only_prepares_and_preserves_files_and_two_clients(sandbox):
    sandbox.mkdir()
    (sandbox / "README.md").write_text("keep me")
    (sandbox / ".codex").mkdir()
    (sandbox / ".codex/config.toml").write_text(tomlkit.dumps({"theme": "old", "mcp_servers": {"other": {"command": "other", "env": {"TOKEN": "preexisting-secret"}}}}))
    (sandbox / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "other", "env": {"TOKEN": "preexisting-secret"}}}}))
    result = run({"root": sandbox, "local_only": True, "clients": ["codex", "claude"], "native": True, "bootstrap": "pull"})
    assert result["status"] == "prepared" and result["local_ready"] and not result["ready"]
    assert is_local_only(sandbox)
    assert all(r["applied"] for r in result["registrations"])
    assert tomlkit.parse((sandbox / ".codex/config.toml").read_text())["mcp_servers"]["other"]["env"]["TOKEN"] == "preexisting-secret"
    assert json.loads((sandbox / ".mcp.json").read_text())["mcpServers"]["other"]["command"] == "other"
    assert "preexisting-secret" not in json.dumps(result)
    before = {str(p): p.read_bytes() for p in sandbox.rglob("*") if p.is_file() and "/state/" not in str(p)}
    again = run({"root": sandbox})
    assert all(not r["written"] for r in again["registrations"])
    assert before == {str(p): p.read_bytes() for p in sandbox.rglob("*") if p.is_file() and "/state/" not in str(p)}
    assert (sandbox / "README.md").read_text() == "keep me"
    assert ".n8n-agent/state/" in (sandbox / ".gitignore").read_text()


@pytest.mark.parametrize("source", ["env", "project"])
def test_connected_never_disables_local_only(sandbox, monkeypatch, source):
    if source == "env":
        monkeypatch.setenv("N8N_AGENT_LOCAL_ONLY", "1")
    else:
        write_mode(sandbox, local_only=True)
    monkeypatch.setattr(setup, "build_client", lambda _: pytest.fail("network client in local-only"))
    result = run(connected(sandbox, clients=["codex"]))
    assert result["local_only"] and not result["ready"]
    assert any("bloqueada" in item for item in result["pending"])


def test_success_connected_secret_absence_and_profile_isolation(sandbox, api):
    result = run(connected(sandbox, profile="a", clients=["codex", "claude"]))
    assert result["status"] == "prepared" and result["resolved_project_id"] == "p1"
    assert not result["ready"]  # client activation and node/runtime validation remain explicit
    assert resolve_project_credentials(sandbox, profile="a")["host"] == "https://example.test/automation"
    config = json.loads((sandbox / "n8n-agent.json").read_text())
    assert config["profiles"]["a"]["remote"]["projectId"] == "p1"
    assert not config["profiles"]["a"].get("api_key")
    set_project_credentials(sandbox, profile="b", host="https://other.test", api_key="synthetic-b-secret")
    run(connected(sandbox, profile="a"))
    assert resolve_project_credentials(sandbox, profile="b")["api_key"] == "synthetic-b-secret"
    assert len(list((sandbox / ".n8n-agent/state/setup").glob("*.json"))) == 1
    assert "synthetic-rest-secret" not in json.dumps(result)
    assert all("synthetic-rest-secret" not in p.read_text() for p in sandbox.rglob("*") if p.is_file())


def test_auth_failure_sanitized_and_resumable(sandbox, api):
    api.auth_failure = True
    with pytest.raises(setup.SetupError, match="Teste REST falhou") as error:
        run(connected(sandbox))
    assert "synthetic-rest-secret" not in str(error.value)
    assert (sandbox / "n8n-agent.json").exists()
    api.auth_failure = False
    assert run(connected(sandbox))["status"] == "prepared"


def test_project_403_personal_fallback_resolves_from_existing_folders(sandbox, api):
    api.project_forbidden = True
    result = run(connected(sandbox, remote_project_id="personal"))
    assert result["projects"]["status"] == "forbidden"
    assert "não identifica licença" in result["projects"]["diagnostic"]
    assert result["resolved_project_id"] == "p1"
    assert not any(method == "POST" for method, *_ in api.calls)


def test_empty_personal_never_creates_to_obtain_identity(sandbox, api):
    api.project_forbidden = True
    api.folders = []
    with pytest.raises(setup.SetupError, match="Árvore personal vazia"):
        run(connected(sandbox, remote_project_id="personal", bootstrap="pull", tags=["safe"], apply_remote=True))
    assert not any(method == "POST" for method, *_ in api.calls)


def test_plan_awaits_explicit_authorization_and_resume_is_idempotent(sandbox, api):
    opts = connected(sandbox, new_folder="Chosen", clients=["codex"])
    result = run(opts)
    assert result["status"] == "awaiting_authorization" and result["next_commands"]
    assert result["plan"]["remote"][0]["action"] == "create_folder"
    assert not any(method == "POST" for method, *_ in api.calls)
    result = run({"root": sandbox, "apply_remote": True})
    assert result["status"] == "prepared"
    assert journal(sandbox)["steps"]["create_folder"]["status"] == "done"
    result = run({"root": sandbox, "apply_remote": True})
    assert result["status"] == "prepared"
    assert sum(method == "POST" for method, *_ in api.calls) == 1


def test_cancel_and_resume_without_force(sandbox, api):
    def cancel(_):
        raise KeyboardInterrupt
    result = run(connected(sandbox), interactive=True, prompt=lambda q: "" if "Profile" in q or "Nome" in q or "Diretório" in q else cancel(q))
    assert result["cancelled"]
    assert (sandbox / "n8n-agent.json").exists()
    assert run(connected(sandbox))["status"] == "prepared"


def test_unknown_post_checkpoint_prevents_blind_retry(sandbox, api):
    api.uncertain = True
    with pytest.raises(setup.SetupError, match="incerto/parcial"):
        run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    assert journal(sandbox)["steps"]["create_folder"]["status"] == "unknown"
    assert journal(sandbox)["steps"]["create_folder"]["intent"]["name"] == "Chosen"
    api.uncertain = False
    with pytest.raises(setup.SetupError, match="POST não será repetido"):
        run({"root": sandbox, "apply_remote": True})
    assert sum(method == "POST" for method, *_ in api.calls) == 1
    # Selecting an existing folder proceeds without repeating POST; only the verified folder with the intended
    # name resolves the uncertainty itself (see test_setup_preexisting).
    assert run({"root": sandbox, "remote_folder_id": "f1", "apply_remote": True})["status"] == "prepared"
    assert sum(method == "POST" for method, *_ in api.calls) == 1


def test_cancel_between_remote_mutations_does_not_repeat_project(sandbox, api, monkeypatch):
    from n8n_cloud import organization
    original = organization.folder_mutation
    def cancel(*a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(organization, "folder_mutation", cancel)
    result = run(connected(sandbox, remote_project_id=None, new_project="Team new", new_folder="Chosen", apply_remote=True))
    assert result["cancelled"]
    assert journal(sandbox)["steps"]["create_project"]["status"] == "done"
    assert journal(sandbox)["steps"]["create_folder"]["status"] == "unknown"
    monkeypatch.setattr(organization, "folder_mutation", original)
    with pytest.raises(setup.SetupError, match="POST não será repetido"):
        run({"root": sandbox, "apply_remote": True})
    assert sum(method == "POST" and endpoint == "/projects" for method, endpoint, _ in api.calls) == 1


def test_concurrent_same_root_profile_blocked(sandbox):
    with setup._journal(sandbox, "default"):
        with pytest.raises(setup.SetupError, match="Outro setup"):
            run({"root": sandbox, "local_only": True})


def test_empty_scope_blocks_even_prior_to_creation(sandbox, api):
    with pytest.raises(setup.SetupError, match="Pull exige escopo explícito"):
        run(connected(sandbox, new_folder="Chosen", bootstrap="pull", apply_remote=True))
    assert not any(method == "POST" for method, *_ in api.calls)


def test_inline_key_rejected_and_stdin_json_supported(sandbox, monkeypatch):
    args = setup.build_parser().parse_args(["--root", str(sandbox), "--connected", "--api-key", "synthetic-rest-secret", "--non-interactive"])
    with pytest.raises(setup.SetupError, match="linha de comando"):
        setup.collect_payload(args)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"root": str(sandbox), "local_only": True, "clients": ["codex"]})))
    args = setup.build_parser().parse_args(["--stdin-config", "--non-interactive"])
    assert setup.collect_payload(args)["status"] == "prepared"


def test_cli_and_mcp_use_same_engine_and_session_guard(sandbox, monkeypatch):
    import mcp_server
    from n8n_agent.cli import _resolve
    assert _resolve(["project", "setup", "--dry-run"])[0] == "n8n_project.setup"
    assert _resolve(["start"])[0] == "n8n_project.setup"
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", True)
    result = json.loads(mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "clients": ["codex"]}))
    assert result["status"] == "prepared" and result["local_only"]
    with pytest.raises(ValueError, match="segredos"):
        mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "api_key": "must-not-pass"})


def test_json_secret_config_must_be_private_and_outside_repo(sandbox, tmp_path):
    sandbox.mkdir()
    path = sandbox / "setup.json"
    path.write_text(json.dumps(connected(sandbox)))
    path.chmod(0o600)
    args = setup.build_parser().parse_args(["--config", str(path), "--non-interactive"])
    with pytest.raises(setup.SetupError, match="fora do root"):
        setup.collect_payload(args)
    outside = tmp_path / "private.json"
    outside.write_text(json.dumps({"root": str(sandbox), "local_only": True, "api_key": "synthetic-secret"}))
    outside.chmod(0o644)
    args = setup.build_parser().parse_args(["--config", str(outside), "--non-interactive"])
    with pytest.raises(setup.SetupError, match="0600"):
        setup.collect_payload(args)
    outside.chmod(0o600)
    assert setup.collect_payload(args)["status"] == "prepared"


def test_dry_run_output_rejected_without_writing(sandbox, tmp_path):
    output = tmp_path / "output.json"
    args = setup.build_parser().parse_args(["--root", str(sandbox), "--local-only", "--non-interactive", "--dry-run", "--output", str(output)])
    with pytest.raises(setup.SetupError, match="remova --output"):
        setup.collect_payload(args)
    assert not sandbox.exists() and not output.exists()


def test_windows_lock_adapter_mocked_and_unsupported_platform_actionable(sandbox, monkeypatch):
    from common import file_lock  # adapter compartilhado pelos locks do journal, do root e do store
    class WindowsLock:
        LK_NBLCK = 1
        LK_UNLCK = 2
        def __init__(self): self.calls = []
        def locking(self, fd, mode, count): self.calls.append((mode, count))
    adapter = WindowsLock()
    monkeypatch.setattr(file_lock, "fcntl", None)
    monkeypatch.setattr(file_lock, "msvcrt", adapter)
    with setup._journal(sandbox, "win"):
        pass
    assert adapter.calls == [(1, 1), (2, 1)]
    monkeypatch.setattr(file_lock, "msvcrt", None)
    with pytest.raises(setup.SetupError, match="Plataforma sem lock"):
        with setup._journal(sandbox, "unknown"):
            pass


def test_native_url_token_separate_and_unverified_identity_pending(sandbox, api):
    result = run(connected(sandbox, native=True, native_url="https://example.test/automation/mcp-server/http", native_token="synthetic-native-token"))
    from common.native_mcp import native_connection
    native = native_connection(sandbox)
    assert native.token == "synthetic-native-token"
    assert resolve_project_credentials(sandbox)["api_key"] == "synthetic-rest-secret"
    assert any("Identidade REST/MCP não comprovada" in p for p in result["pending"])
    assert "synthetic-native-token" not in json.dumps(result)
    assert "synthetic-native-token" not in json.dumps(journal(sandbox))


def test_explicit_personal_folder_creation_can_resolve_real_project(sandbox, api):
    api.folders = []
    result = run(connected(sandbox, remote_project_id="personal", new_folder="Chosen", apply_remote=True))
    assert result["resolved_project_id"] == "p1"
    assert sum(method == "POST" for method, *_ in api.calls) == 1


def test_post_intent_exists_before_request(sandbox, api):
    original = api.request
    def inspect(method, endpoint, **kw):
        assert journal(sandbox)["steps"]["create_folder"]["status"] == "intent"
        return original(method, endpoint, **kw)
    api.request = inspect
    run(connected(sandbox, new_folder="Chosen", apply_remote=True))


def test_confirmed_creation_is_not_planned_again_and_authorization_survives(sandbox, api):
    first = run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    assert first["status"] == "prepared"
    second = run({"root": sandbox})
    assert second["status"] == "prepared"
    assert second["plan"]["remote"] == []
    assert sum(method == "POST" for method, *_ in api.calls) == 1


def test_pull_real_helpers_metadata_only_artifacts_and_local_conflict(sandbox, api):
    workflow = {"id": "w1", "name": "Workflow", "nodes": [{"name": "Set", "type": "n8n-nodes-base.set", "typeVersion": 3, "position": [0, 0], "parameters": {"assignment": "sensitive-operational-value"}}], "connections": {}, "settings": {}, "isArchived": False, "parentFolder": {"id": "f1"}, "homeProject": {"id": "p1"}, "pinData": {"secret": "operational-pin"}, "staticData": {"secret": "operational-static"}, "tags": [{"name": "safe"}]}
    original = api.get
    def get(endpoint, **kwargs):
        if endpoint == "/workflows":
            api.calls.append(("GET", endpoint, kwargs))
            return {"data": [workflow], "nextCursor": None}
        if endpoint == "/workflows/w1":
            api.calls.append(("GET", endpoint, kwargs))
            return workflow
        return original(endpoint, **kwargs)
    api.get = get
    result = run(connected(sandbox, bootstrap="pull", tags=["safe"], apply_remote=True, indices=True, examples=True))
    assert result["sync"]["written"] == 1
    exported = next((sandbox / "n8n-workflows").rglob("*.json"))
    assert "pinData" not in exported.read_text() and "staticData" not in exported.read_text()
    assert result["artifacts"]["indices"] == result["artifacts"]["examples"] == 1
    for directory in ("indices", "examples"):
        text = next((sandbox / ".n8n-agent" / directory).glob("*.json")).read_text()
        assert "n8n-nodes-base.set" in text
        assert "sensitive-operational-value" not in text and "operational-pin" not in text
    local = json.loads(exported.read_text())
    local["name"] = "Locally modified"
    exported.write_text(json.dumps(local))
    result = run({"root": sandbox})
    assert result["sync"]["blocked"]
    assert json.loads(exported.read_text())["name"] == "Locally modified"
    assert not any(method == "POST" for method, *_ in api.calls)


@pytest.mark.parametrize("interface", ["cli", "mcp"])
@pytest.mark.parametrize("shape", ["header", "inline"])
@pytest.mark.parametrize("existing_export", [False, True])
def test_bootstrap_pull_real_export_guard_preserves_files_state_and_public_output(
    sandbox, api, monkeypatch, capsys, interface, shape, existing_export,
):
    from common.export_safety import ExportSafetyError, assert_versionable_export
    from common.sync_state import state_path
    from n8n_cloud import remote_sync
    import mcp_server

    secret = "synthetic-bootstrap-export-secret"
    private_key = "private-field-must-not-appear"
    safe = {"id": "w1", "name": "Safe workflow", "nodes": [], "connections": {}, "settings": {},
            "isArchived": False, "parentFolder": {"id": "f1"}, "homeProject": {"id": "p1"}, "tags": [{"name": "safe"}]}
    workflows = [safe]
    original = api.get

    def get(endpoint, **kwargs):
        if endpoint == "/workflows":
            return {"data": workflows, "nextCursor": None}
        if endpoint.startswith("/workflows/"):
            return next(item for item in workflows if endpoint.endswith("/" + item["id"]))
        return original(endpoint, **kwargs)

    api.get = get
    if existing_export:
        run(connected(sandbox, bootstrap="pull", tags=["safe"], apply_remote=True, indices=True, examples=True))
    def managed_files():
        return [*(sandbox / "n8n-workflows").rglob("*.json"),
                *(sandbox / ".n8n-agent/indices").glob("*.json"),
                *(sandbox / ".n8n-agent/examples").glob("*.json")]

    tracked = managed_files()
    sync_state = state_path(sandbox, "default")
    before = {path: path.read_bytes() for path in tracked}
    before_state = sync_state.read_bytes() if sync_state.exists() else None
    unsafe = {**safe, "id": "w2", "name": "Unsafe workflow", "nodes": [{"name": "HTTP", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2,
               "position": [0, 0], "parameters": {"headerParameters": {"parameters": [{"name": "Authorization", "value": secret}]}}}]}
    if shape == "inline":
        unsafe["nodes"][0]["parameters"] = {}
        unsafe["nodes"][0]["credentials"] = {"httpHeaderAuth": {"id": "c1", "name": "Reference", "data": {private_key: secret}}}
    workflows.append(unsafe)
    observed = []

    def real_guard(payload):
        try:
            assert_versionable_export(payload)
        except ExportSafetyError as exc:
            observed.append(exc)
            raise

    monkeypatch.setattr(remote_sync, "assert_versionable_export", real_guard)
    monkeypatch.setenv("N8N_HOST", api.host)
    monkeypatch.setenv("N8N_API_KEY", api.api_key)
    if interface == "cli":
        monkeypatch.setattr(sys, "argv", ["setup", "--root", str(sandbox), "--connected", "--remote-project-id", "p1", "--bootstrap", "pull", "--tag", "safe", "--apply-remote", "--indices", "--examples", "--non-interactive", "--format", "json"])
        setup.main()
        output = capsys.readouterr()
        result = json.loads(output.out)
        public = output.out + output.err
    else:
        monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
        monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
        public = mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "remote_project_id": "p1", "bootstrap": "pull", "tags": ["safe"], "apply_remote": True, "indices": True, "examples": True})
        result = json.loads(public)
        output = capsys.readouterr()
        public += output.out + output.err
    assert observed and all(isinstance(exc, ExportSafetyError) for exc in observed)
    assert result["sync"]["written"] == 0 and not result["sync"]["complete"]
    assert any(item.get("reason") == "unsafe_versionable_export" for item in result["sync"]["actions"])
    assert result["pending"] and not result["ready"]
    assert result["artifacts"]["indices"] == result["artifacts"]["examples"] == 0
    assert before == {path: path.read_bytes() for path in managed_files()}
    assert (sync_state.read_bytes() if sync_state.exists() else None) == before_state
    assert secret not in public and private_key not in public
    assert all(secret.encode() not in path.read_bytes() and private_key.encode() not in path.read_bytes()
               for path in sandbox.rglob("*") if path.is_file())
    assert journal(sandbox)["steps"]["pull"]["status"] == "partial"
    assert not any(method == "POST" for method, *_ in api.calls)


def test_real_cli_dry_run_json_and_missing_fields_do_not_prompt(sandbox):
    process = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "project", "setup", "--root", str(sandbox), "--local-only", "--non-interactive", "--dry-run", "--format", "json"], text=True, capture_output=True, input="", timeout=10)
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)["dry_run"]
    assert not sandbox.exists()
    process = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "project", "setup", "--root", str(sandbox), "--non-interactive"], text=True, capture_output=True, input="", timeout=10)
    assert process.returncode != 0
    assert "Escolha --local-only ou --connected" in process.stderr
    assert "API key REST (oculta)" not in process.stderr
    assert not sandbox.exists()


def test_sensitive_url_rejected_before_interactive_prompt(sandbox, api):
    prompts = []
    def prompt(text):
        prompts.append(text)
        return ""
    with pytest.raises(setup.SetupError, match="sem usuário"):
        run(connected(sandbox, host="https://example.test/automation?token=must-not-print"), interactive=True, prompt=prompt)
    assert "must-not-print" not in "\n".join(prompts)


def test_existing_config_name_choice_preserves_unknown_fields(sandbox, api):
    run(connected(sandbox))
    path = sandbox / "n8n-agent.json"
    raw = json.loads(path.read_text())
    raw["custom"] = {"keep": True}
    path.write_text(json.dumps(raw))
    run({"root": sandbox, "name": "Chosen name"})
    updated = json.loads(path.read_text())
    assert updated["name"] == "Chosen name" and updated["custom"] == {"keep": True}
    assert updated["id"] == raw["id"]


def test_resume_init_interrupted_after_config_creation(sandbox, monkeypatch):
    original = setup.project_init.collect_payload
    def partial(args):
        sandbox.mkdir(exist_ok=True)
        (sandbox / "n8n-agent.json").write_text(json.dumps(setup.project_init._config_payload(sandbox, args)))
        raise KeyboardInterrupt
    monkeypatch.setattr(setup.project_init, "collect_payload", partial)
    assert run({"root": sandbox, "local_only": True})["status"] == "cancelled"
    assert not (sandbox / "n8n-workflows").exists()
    monkeypatch.setattr(setup.project_init, "collect_payload", original)
    result = run({"root": sandbox})
    assert result["status"] == "prepared"
    assert (sandbox / "n8n-workflows").is_dir()
    assert list((sandbox / "context/n8n-agent").glob("*.md"))


def test_failed_replacement_key_preserves_previously_saved_credentials(sandbox, api):
    run(connected(sandbox))
    api.auth_failure = True
    with pytest.raises(setup.SetupError, match="Teste REST falhou"):
        run(connected(sandbox, api_key="synthetic-invalid-key"))
    assert resolve_project_credentials(sandbox)["api_key"] == "synthetic-rest-secret"


def test_unadvertised_create_does_not_poison_journal_as_unknown(sandbox, api, monkeypatch):
    monkeypatch.setattr("common.capabilities.discover_capabilities", lambda *a, **k: {"status": "unsupported", "resources": {}, "scopes": []})
    with pytest.raises(setup.SetupError, match="Criação de pasta não comprovada"):
        run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    assert "create_folder" not in journal(sandbox)["steps"]
    assert not any(method == "POST" for method, *_ in api.calls)


@pytest.mark.parametrize(("replacement", "refusal"), [
    # Só o host: a chave salva pertence ao host anterior e nem chega a ser enviada (recusa antes da rede).
    ({"host": "https://other.test"}, "chave salva"),
    ({"host": "https://other.test", "api_key": "synthetic-rest-secret"}, "conexão REST difere"),
    ({"api_key": "different-account-key"}, "conexão REST difere"),
])
def test_remote_journal_cannot_reuse_ids_or_authorization_on_another_connection(sandbox, api, replacement, refusal):
    run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    previous_secret = resolve_project_credentials(sandbox)
    with pytest.raises(setup.SetupError, match=refusal):
        run({"root": sandbox, "new_folder": "Another", "remote_folder_id": None, **replacement})
    assert sum(method == "POST" for method, *_ in api.calls) == 1
    assert resolve_project_credentials(sandbox) == previous_secret
    assert "different-account-key" not in json.dumps(journal(sandbox))


def test_existing_profile_folder_scope_is_preserved_during_setup(sandbox, api):
    run(connected(sandbox, remote_folder_id="f1"))
    config_path = sandbox / "n8n-agent.json"
    config = json.loads(config_path.read_text())
    config["profiles"]["default"]["remote"].update(recursive=False, archived="only")
    config_path.write_text(json.dumps(config))
    # A preexisting repository may have no setup journal (e.g. scope configured manually).
    next((sandbox / ".n8n-agent/state/setup").glob("*.json")).unlink()
    result = run({"root": sandbox, "local_only": False, "bootstrap": "pull", "tags": ["safe"]})
    assert result["status"] == "awaiting_authorization"
    assert result["plan"]["remote"][0]["folder_id"] == "f1"
    run({"root": sandbox, "apply_remote": True})
    assert json.loads(config_path.read_text())["profiles"]["default"]["remote"] == config["profiles"]["default"]["remote"]


def test_personal_credential_store_must_remain_outside_repository(sandbox, api, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(sandbox / "config"))
    with pytest.raises(setup.SetupError, match="store pessoal.*fora do root"):
        run(connected(sandbox))
    assert not (sandbox / "config/n8n-agent/credentials.json").exists()
    assert not api.calls


@pytest.mark.parametrize("content", [b'{"version": 1, "projects": {"x": ', b"[]", b"\xff\xfe\x00"], ids=["truncado", "lista", "binario"])
@pytest.mark.parametrize("interface", ["engine", "dry-run", "mcp"])
def test_unreadable_personal_store_is_actionable_in_connected_setup(sandbox, api, monkeypatch, content, interface):
    import mcp_server
    store = sandbox.parent / "config/n8n-agent/credentials.json"
    store.parent.mkdir(parents=True)
    store.write_bytes(content)
    with pytest.raises(setup.SetupError, match="Store pessoal de credenciais ilegível.*Conteúdo omitido"):
        if interface == "mcp":
            monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
            monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
            mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "remote_project_id": "p1"})
        else:
            run(connected(sandbox, dry_run=interface == "dry-run"))
    assert not sandbox.exists() and not api.calls and store.read_bytes() == content
    # local-only não usa o store pessoal: segue preparando o repositório.
    assert run({"root": sandbox, "local_only": True})["status"] == "prepared"


def test_rotated_key_on_same_host_resumes_profile_only_with_explicit_option(sandbox, api):
    run(connected(sandbox, new_folder="Chosen", apply_remote=True))
    set_project_credentials(sandbox, api_key="synthetic-rotated-key")  # rotação consciente: mesmo host, mesma conta
    with pytest.raises(setup.SetupError, match=r"conexão REST difere do journal.*--rotated-key"):
        run({"root": sandbox})
    result = run({"root": sandbox, "rotated_key": True})
    assert result["status"] == "prepared" and any("--rotated-key" in item for item in result["pending"])
    assert run({"root": sandbox})["status"] == "prepared"  # identidade nova registrada: retomadas seguem sem a opção
    assert sum(method == "POST" for method, *_ in api.calls) == 1  # IDs e autorizações do journal seguem valendo
    assert "synthetic-rotated-key" not in json.dumps(journal(sandbox))
    # Outro host continua exigindo outro profile, mesmo com --rotated-key; nada é gravado.
    previous = resolve_project_credentials(sandbox)
    with pytest.raises(setup.SetupError, match="conexão REST difere do journal"):
        run({"root": sandbox, "host": "https://other.test", "api_key": "synthetic-other-key", "rotated_key": True})
    assert resolve_project_credentials(sandbox) == previous


def test_mcp_refuses_user_only_decisions(sandbox, monkeypatch):
    import mcp_server
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
    for decision in ({"rotated_key": True}, {"discard_uncertain": ["create_folder"]}):
        with pytest.raises(ValueError, match="terminal"):
            mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, **decision})
    assert not sandbox.exists()
    schema = mcp_server.TOOLS["project_setup"].input_schema["properties"]
    assert "rotated_key" not in schema and "discard_uncertain" not in schema
    assert "já salvo" in schema["host"]["description"] and "N8N_HOST" in schema["instance"]["description"]


def test_setup_help_describes_host_binding_and_user_decisions():
    parser = setup.build_parser()
    options = parser._option_string_actions
    assert "sozinho é recusado" not in options["--host"].help and "host do próprio registro" in options["--host"].help
    assert parser.parse_args(["--discard-uncertain", "create_folder", "--rotated-key"]).discard_uncertain == ["create_folder"]
    assert "não foi criado" in options["--discard-uncertain"].help and "mesmo host" in options["--rotated-key"].help
    with pytest.raises(SystemExit):
        parser.parse_args(["--discard-uncertain", "pull"])


@pytest.mark.parametrize(("selection", "folder_id"), [("todas", None), ("nova:Chosen", "fnew")])
def test_interactive_folder_choice_can_replace_previous_filter(sandbox, api, selection, folder_id):
    run(connected(sandbox, remote_folder_id="f1"))
    result = run({"root": sandbox, "apply_remote": True}, interactive=True,
                 prompt=lambda label: selection if label.startswith("Pasta:") else "")
    assert result["status"] == "prepared"
    assert json.loads((sandbox / "n8n-agent.json").read_text())["profiles"]["default"]["remote"]["folderId"] == folder_id
    assert run({"root": sandbox})["status"] == "prepared"
    assert json.loads((sandbox / "n8n-agent.json").read_text())["profiles"]["default"]["remote"]["folderId"] == folder_id
    assert sum(method == "POST" for method, *_ in api.calls) == (1 if folder_id else 0)


def test_detect_root_ignores_outer_git_repo_until_project_config_exists(sandbox, monkeypatch):
    outer = sandbox
    (outer / ".git").mkdir(parents=True)
    sub = outer / "workspaces" / "client" / "proj"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert setup.detect_root(None) == sub.resolve()
    result = run({"local_only": True, "name": "proj"})
    assert result["status"] == "prepared"
    assert (sub / "n8n-agent.json").is_file()
    assert not (outer / "n8n-agent.json").exists() and not (outer / ".gitignore").exists()
    monkeypatch.chdir(sub / "n8n-workflows")
    assert setup.detect_root(None) == sub.resolve()


def test_personal_folder_404_allows_real_id_replacement_or_empty_fallback(sandbox, api):
    from common.api import NotFound

    api.project_forbidden = True
    original = api.get

    def get(endpoint, **kwargs):
        if endpoint == "/projects/personal/folders":
            api.calls.append(("GET", endpoint, kwargs))
            raise NotFound('Project with ID "personal" not found')
        return original(endpoint, **kwargs)

    api.get = get

    # Interactive: replacing personal with real ID resolves folders cleanly.
    res_real = run(
        connected(sandbox, remote_project_id=None),
        interactive=True,
        prompt=lambda q: "personal" if q.startswith("Projeto:") else ("p1" if q.startswith("ID real do projeto") else ""),
    )
    assert res_real["status"] == "prepared"
    assert res_real["resolved_project_id"] == "p1"
    assert json.loads((sandbox / "n8n-agent.json").read_text())["profiles"]["default"]["remote"]["projectId"] == "p1"

    # Interactive on a fresh repo: keeping personal with empty bootstrap succeeds without listing folders.
    sub = sandbox / "sub"
    sub.mkdir()
    res_empty = run(
        connected(sub, remote_project_id=None),
        interactive=True,
        prompt=lambda q: "personal" if q.startswith("Projeto:") else ("" if not q.startswith("Pasta:") else pytest.fail("should not ask folder filter when 404")),
    )
    assert res_empty["status"] == "prepared"
    assert res_empty["resolved_project_id"] is None
    assert any("404" in p for p in res_empty["pending"])
    assert json.loads((sub / "n8n-agent.json").read_text())["profiles"]["default"]["remote"] == {
        "projectId": "personal", "folderId": None, "recursive": True, "archived": "exclude",
    }

    # Non-interactive: empty succeeds cleanly, while pull / folder selection / creation raise actionable 404 errors.
    sub_ni = sandbox / "sub_ni"
    assert run(connected(sub_ni, remote_project_id="personal", bootstrap="empty"))["status"] == "prepared"
    for bad in (
        {"bootstrap": "pull", "allow_all_scope": True},
        {"remote_folder_id": "f1"},
        {"new_folder": "Chosen", "apply_remote": True},
    ):
        with pytest.raises(setup.SetupError, match="not_found.*personal"):
            run(connected(sub_ni, remote_project_id="personal", **bad))


def test_interactive_numbered_menus_and_terminal_formatter(sandbox, api, monkeypatch):
    from common.project_config import set_project_credentials
    from n8n_project import setup_ui

    set_project_credentials(sandbox, instance="alpha", host=api.host, api_key=api.api_key, link=False)
    api.projects = [
        {"id": "p_first", "name": "Alpha Team", "type": "team"},
        {"id": "p_second", "name": "Beta Team", "type": "team"},
    ]
    api.folders = [
        {"id": "f_beta", "name": "Beta", "homeProject": {"id": "p_second"}, "parentFolderId": "0"},
        {"id": "f_child", "name": "Nested", "homeProject": {"id": "p_second"}, "parentFolderId": "f_alpha"},
        {"id": "f_alpha", "name": "Alpha", "homeProject": {"id": "p_second"}, "parentFolderId": "0"},
    ]
    answers = {
        "Modo": "2",
        "Conexão": "1",
        "Projeto:": "2",
        "Pasta:": "2",  # ordered tree: [1] Alpha, [2] Nested, [3] Beta
        "Conteúdo inicial": "1",
        "Clientes": "1,2",
    }
    shown = []
    result = setup.run_setup(
        {"root": str(sandbox)},
        interactive=True,
        prompt=lambda q: next((v for k, v in answers.items() if q.startswith(k)), ""),
        hidden=lambda _: pytest.fail("chave já salva na instância"),
        display=shown.append,
    )
    assert result["status"] == "prepared"
    assert result["instance"]["name"] == "alpha"
    assert [r["client"] for r in result["registrations"]] == ["codex", "claude"]
    config = json.loads((sandbox / "n8n-agent.json").read_text())
    assert config["profiles"]["default"]["remote"]["projectId"] == "p_second"
    assert config["profiles"]["default"]["remote"]["folderId"] == "f_child"

    formatted = "\n".join(setup_ui.format_terminal_event(item) for item in shown)
    assert "staging" in formatted and "prod" in formatted
    assert "[1] alpha" in formatted and "Settings → n8n API" in formatted
    assert "[2] Beta Team" in formatted
    assert "[2] Nested  (id: f_child)" in formatted
    assert "[1] codex" in formatted and "[2] claude" in formatted
    assert setup_ui.resolve_instance_answer("0", [{"name": "alpha"}]) == "direta"
    assert setup_ui.resolve_project_answer("0", {"data": api.projects}) == "todos"
    assert setup_ui.resolve_folder_answer("t", setup_ui.order_folders(api.folders)) == "todas"
    assert setup_ui.resolve_clients_answer("todos", setup.CLIENTS) == list(setup.CLIENTS)


def test_todos_mode_allows_operating_all_projects_and_pulling_flat_scope(sandbox, api):
    api.project_forbidden = True
    wf_a = {"id": "wa", "name": "Flow A", "nodes": [{"name": "Trigger", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1, "position": [0, 0], "parameters": {}}], "connections": {}, "settings": {}, "shared": [{"projectId": "p_a"}], "tags": [{"name": "safe"}]}
    wf_b = {"id": "wb", "name": "Flow B", "nodes": [{"name": "Trigger", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1, "position": [0, 0], "parameters": {}}], "connections": {}, "settings": {}, "shared": [{"projectId": "p_b"}], "tags": [{"name": "safe"}]}
    original = api.get

    def get(endpoint, **kwargs):
        if endpoint == "/workflows":
            api.calls.append(("GET", endpoint, kwargs))
            return {"data": [wf_a, wf_b], "nextCursor": None}
        if endpoint == "/workflows/wa":
            api.calls.append(("GET", endpoint, kwargs))
            return wf_a
        if endpoint == "/workflows/wb":
            api.calls.append(("GET", endpoint, kwargs))
            return wf_b
        if endpoint.endswith("/folders"):
            pytest.fail("todos mode must not query project folders")
        return original(endpoint, **kwargs)

    api.get = get
    # Interactive default uses todos without hitting 404 folder lookup.
    res = run(connected(sandbox, remote_project_id=None), interactive=True, prompt=lambda _: "")
    assert res["status"] == "prepared"
    assert res["remote_scope_mode"] == "all_projects"
    assert json.loads((sandbox / "n8n-agent.json").read_text())["profiles"]["default"]["remote"] == {
        "projectId": None, "folderId": None, "recursive": True, "archived": "exclude",
    }
    assert not any("ID real pessoal não comprovado" in item for item in res["pending"])

    # Pull with todos pulls workflows across multiple projects in flat layout.
    pulled = run(connected(sandbox, remote_project_id="todos", bootstrap="pull", tags=["safe"], apply_remote=True, indices=True))
    assert pulled["status"] == "prepared"
    assert pulled["sync"]["written"] == 2
    assert pulled["artifacts"]["indices"] == 2
    assert len(list((sandbox / "n8n-workflows").glob("*.json"))) == 2

    # Combining todos with folder selection/creation fails cleanly before writes.
    with pytest.raises(setup.SetupError, match="exige --remote-project-id específico"):
        run(connected(sandbox, remote_project_id="todos", remote_folder_id="f1"))


def test_subcommand_cli_accepts_format_after_subcommand_and_mcp_scope_read(sandbox, monkeypatch):
    import mcp_server
    from n8n_project import config as cfg_cli, context as ctx_cli, credentials as cred_cli, mode as mode_cli, profile as prof_cli, scope as scope_cli

    for mod, sub in ((scope_cli, "show"), (cfg_cli, "show"), (prof_cli, "list"), (mode_cli, "show"), (ctx_cli, "show"), (cred_cli, "list")):
        parser = mod.build_parser()
        assert parser.parse_args(["--format", "json", sub]).format == "json"
        assert parser.parse_args([sub, "--format", "toon"]).format == "toon"

    assert run({"root": sandbox, "local_only": True})["status"] == "prepared"
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    out = mcp_server._invoke_tool(mcp_server.TOOLS["project_scope_read"], {"format": "toon"})
    assert "mode: manifest" in out


def test_tty_menu_state_navigation_filter_and_pty_roundtrip(monkeypatch):
    import os
    import pty
    from n8n_project.tty_menu import MenuOption, MenuState, tty_select

    opts = [
        MenuOption("codex", "codex", "Codex CLI"),
        MenuOption("claude", "claude", "Claude Code"),
        MenuOption("gemini", "gemini", "Gemini CLI"),
    ]
    state = MenuState("Clientes", opts, multi=True)
    state.handle_key("DOWN")
    state.handle_key(" ")  # check claude
    state.handle_key("/")
    for ch in "gem":
        state.handle_key(ch)
    assert [o.value for o in state.filtered()] == ["gemini"]
    state.handle_key(" ")  # check gemini while filtered
    state.handle_key("ESC")  # clear filter without losing claude
    assert state.selected_values() == ["claude", "gemini"]
    rendered = state.render_lines(cols=42, max_rows=2)
    assert any("mostrando 1-2 de 3" in line for line in rendered)

    master, slave = pty.openpty()
    try:
        slave_in = os.fdopen(os.dup(slave), "r", encoding="utf-8", closefd=True)
        slave_out = os.fdopen(os.dup(slave), "w", encoding="utf-8", closefd=True)
        monkeypatch.setattr(sys, "stdin", slave_in)
        keys = iter(["DOWN", "\r"])
        picked = tty_select(
            "Escolha",
            [MenuOption("a", "A"), MenuOption("b", "B")],
            stream=slave_out,
            key_reader=lambda _fd: next(keys),
        )
        assert picked == ["b"]
    finally:
        slave_in.close()
        slave_out.close()
        os.close(master)
        os.close(slave)


def test_setup_interactive_selectors_profile_scope_and_native_auth(sandbox, api):
    from common.native_mcp import native_connection
    from common.project_config import set_project_credentials
    from n8n_project.setup_ui import known_profiles

    set_project_credentials(sandbox, instance="shared-prod", host=api.host, api_key=api.api_key, link=False)
    selected_titles = []

    def fake_select(title, opts, **kw):
        selected_titles.append((title, [o.value for o in opts]))
        if title.startswith("Profile"):
            return ["__custom__"]
        if title.startswith("Modo"):
            return ["conectado"]
        if title.startswith("Conexão REST"):
            return ["shared-prod"]
        if title.startswith("Projeto remoto"):
            return ["todos"]
        if title.startswith("Conteúdo inicial"):
            return ["empty"]
        if title.startswith("Escopo cloud"):
            return ["all"]
        if title.startswith("Clientes"):
            return ["codex", "claude"]
        if title.startswith("Configurar MCP nativo"):
            return ["yes"]
        if title.startswith("Autenticação do MCP nativo"):
            return ["oauth"]
        return [opts[0].value]

    hidden_calls = []
    res = run(
        {"root": sandbox},
        interactive=True,
        select=fake_select,
        prompt=lambda q: "staging" if "novo profile" in q else ("https://example.test/mcp-server/http" if "Server URL nativo" in q else ""),
        hidden=lambda q: hidden_calls.append(q) or "",
    )
    assert res["status"] == "prepared" and res["profile"] == "staging"
    assert hidden_calls == []  # OAuth chosen: no token prompt
    assert json.loads((sandbox / ".n8n-agent/cloud-scope.json").read_text())["mode"] == "all"
    assert native_connection(sandbox, "staging").url == "https://example.test/mcp-server/http"
    assert native_connection(sandbox, "staging").token is None

    # Profile selector discovers newly saved profile with safe metadata and no secrets.
    profiles, instances = known_profiles(sandbox, json.loads((sandbox / "n8n-agent.json").read_text()), "default")
    staging_entry = next(p for p in profiles if p["name"] == "staging")
    assert "shared-prod" in staging_entry["summary"] and "todos" in staging_entry["summary"]
    assert api.api_key not in json.dumps(profiles) and "shared-prod" in instances

    # Choosing Access Token asks hidden input and stores nativeMcpToken.
    def select_token(title, opts, **kw):
        if title.startswith("Profile"):
            return ["staging"]
        if title.startswith("Configurar MCP nativo"):
            return ["yes"]
        if title.startswith("Autenticação do MCP nativo"):
            return ["token"]
        return fake_select(title, opts, **kw)

    res_tok = run(
        {"root": sandbox},
        interactive=True,
        select=select_token,
        prompt=lambda q: "https://example.test/mcp-server/http" if "Server URL nativo" in q else "",
        hidden=lambda q: "synthetic-native-bearer",
    )
    assert res_tok["status"] == "prepared"
    assert native_connection(sandbox, "staging").token == "synthetic-native-bearer"
