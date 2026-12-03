from __future__ import annotations

import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from common.api import NotFound, ServerError
from common.cli import emit_result
from n8n_cloud import credentials
from n8n_examples._shared import sanitized_node

FAKE_SECRET = "ficticio-curto-h"
SCHEMA = {"type": "object", "additionalProperties": False, "properties": {"user": {"type": "string"}, "password": {"type": "string"}}, "required": ["user", "password"]}


class Client:
    host = "https://example.invalid"
    api_key = "fictitious-connection-key"
    verbose = True

    def __init__(self, schema=None, error=None, discovery=None, packages=None):
        self.schema = copy.deepcopy(schema or SCHEMA)
        self.error = error
        self.discovery = discovery
        self.packages = packages
        self.calls = []
        self.stored = {"user": "preserved-fictitious-user", "password": "old-fictitious-password"}

    def get(self, endpoint, **kwargs):
        self.calls.append(("GET", endpoint, copy.deepcopy(kwargs)))
        if endpoint == "/discover":
            if self.discovery is None:
                raise NotFound("unavailable fictitious discovery")
            return self.discovery
        if endpoint == "/community-packages":
            return self.packages
        if endpoint.startswith("/credentials/schema/"):
            if isinstance(self.schema, Exception):
                raise self.schema
            return self.schema
        # No secret read permission; writes are separately allowed.
        raise PermissionError("credential:read denied fictitious details")

    def request(self, method, endpoint, **kwargs):
        if self.verbose:
            print("UNSAFE REQUEST " + repr(kwargs))
        self.calls.append((method, endpoint, copy.deepcopy(kwargs)))
        if self.error:
            raise self.error
        body = kwargs.get("json", {})
        if method == "PATCH" and body.get("isPartialData"):
            self.stored.update(body["data"])
        return {"id": "credential-1", "name": body.get("name", "Fictitious credential"), "type": "httpBasicAuth", "data": {"password": FAKE_SECRET}, "token": FAKE_SECRET, "description": FAKE_SECRET}


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("N8N_AGENT_ROOT", raising=False)
    monkeypatch.delenv("N8N_AGENT_LOCAL_ONLY", raising=False)


def collect(monkeypatch, client, *argv):
    monkeypatch.setattr(credentials, "build_client", lambda _: client)
    return credentials.collect_payload(credentials.build_parser().parse_args(list(argv)))


def test_create_no_read_permission_required_and_safe_reference(monkeypatch, capsys):
    client = Client()
    monkeypatch.setenv("TEST_H_DATA", json.dumps({"user": "fictitious", "password": FAKE_SECRET}))
    result = collect(monkeypatch, client, "--allow-sensitive", "--write", "create", "--name", "Fictitious credential", "--type", "httpBasicAuth", "--data-env", "TEST_H_DATA", "--verbose")
    assert result["ok"] is True
    assert result["reference"] == {"id": "credential-1", "name": "Fictitious credential"}
    assert set(result["credential"]) == {"id", "name", "type"}
    assert not [call for call in client.calls if call[0] == "GET" and call[1] == "/credentials/credential-1"]
    assert client.calls[-1][2]["json"]["data"]["password"] == FAKE_SECRET
    assert FAKE_SECRET not in json.dumps(result) + capsys.readouterr().out


def test_partial_update_omits_type_and_preserves_omitted_fields(monkeypatch):
    client = Client()
    monkeypatch.setenv("TEST_H_PASSWORD", FAKE_SECRET)
    result = collect(monkeypatch, client, "update", "credential-1", "--type", "httpBasicAuth", "--secret-ref", "password=TEST_H_PASSWORD", "--allow-sensitive", "--write")
    assert result["ok"] is True
    assert client.calls[-1] == ("PATCH", "/credentials/credential-1", {"json": {"data": {"password": FAKE_SECRET}, "isPartialData": True}})
    assert client.stored == {"user": "preserved-fictitious-user", "password": FAKE_SECRET}
    assert all(call[1] in {"/discover", "/credentials/schema/httpBasicAuth", "/credentials/credential-1"} for call in client.calls)
    assert not [call for call in client.calls if call[:2] == ("GET", "/credentials/credential-1")]


def test_rename_and_delete_do_not_fetch_schema_or_secret(monkeypatch):
    for action, extra, method in [("rename", ["--name", "Renamed"], "PATCH"), ("delete", [], "DELETE")]:
        client = Client()
        result = collect(monkeypatch, client, action, "credential-1", *extra, "--allow-sensitive", "--write")
        assert result["ok"] is True
        assert client.calls[-1][0] == method
        assert len(client.calls) == 2  # discovery + mutation; no read of stored credential
        assert "data" not in client.calls[-1][2].get("json", {})


def test_discovery_read_scope_absent_does_not_block_advertised_write(monkeypatch):
    report = {"data": {"resources": {"Credential": {"endpoints": [{"method": "PATCH", "path": "/credentials/{credentialId}"}]}}, "scopes": ["credential:update"]}}
    client = Client(discovery=report)
    result = collect(monkeypatch, client, "rename", "credential-1", "--name", "new", "--allow-sensitive", "--write")
    assert result["ok"] is True and result["capability"] == "supported"


def test_unadvertised_mutation_blocks_without_secret_lookup(monkeypatch):
    client = Client(discovery={"data": {"resources": {}, "scopes": ["credential:read"]}})
    with pytest.raises(credentials.CredentialOperationError, match="não anunciada"):
        collect(monkeypatch, client, "delete", "credential-1", "--allow-sensitive", "--write")
    assert len(client.calls) == 1


def test_forbidden_discovery_does_not_infer_all_writes_forbidden(monkeypatch):
    client = Client()
    original = client.get
    def get(endpoint, **kwargs):
        if endpoint == "/discover":
            raise PermissionError("fictitious discovery permission")
        return original(endpoint, **kwargs)
    client.get = get
    result = collect(monkeypatch, client, "rename", "credential-1", "--name", "new", "--allow-sensitive", "--write")
    assert result["ok"] is True and result["capability"] == "unknown"


@pytest.mark.parametrize("flags", [[], ["--allow-sensitive"], ["--write"]])
def test_guards_before_client(monkeypatch, flags):
    monkeypatch.setattr(credentials, "build_client", lambda _: pytest.fail("client must not be built"))
    with pytest.raises(credentials.CredentialOperationError):
        credentials.collect_payload(credentials.build_parser().parse_args(["delete", "credential-1", *flags]))


def test_schema_missing_and_community_failed_load_stop_create(monkeypatch):
    monkeypatch.setenv("TEST_H_DATA", json.dumps({"user": "fictitious", "password": FAKE_SECRET}))
    client = Client()
    client.schema = NotFound(FAKE_SECRET)
    with pytest.raises(credentials.CredentialOperationError) as missing:
        collect(monkeypatch, client, "create", "--name", "fictitious", "--type", "missingType", "--data-env", "TEST_H_DATA", "--allow-sensitive", "--write")
    assert missing.value.code == "credential_type_unavailable"
    assert "pacote não carregado" in str(missing.value) and FAKE_SECRET not in str(missing.value)
    client = Client(packages=[{"packageName": "n8n-nodes-fictitious", "failedLoading": True, "data": FAKE_SECRET}])
    with pytest.raises(credentials.CredentialOperationError) as failed:
        collect(monkeypatch, client, "create", "--name", "fictitious", "--type", "fakeType", "--community-package", "n8n-nodes-fictitious", "--data-env", "TEST_H_DATA", "--allow-sensitive", "--write")
    assert failed.value.code == "package_failed_loading"
    assert all(call[0] == "GET" for call in client.calls)


def test_community_missing_and_installed_status(monkeypatch):
    for packages, expected in [([], "package_missing"), ([{"packageName": "n8n-nodes-test", "failedLoading": False}], None)]:
        client = Client(packages=packages)
        if expected:
            with pytest.raises(credentials.CredentialOperationError) as caught:
                collect(monkeypatch, client, "schema", "httpBasicAuth", "--community-package", "n8n-nodes-test", "--allow-sensitive")
            assert caught.value.code == expected
        else:
            result = collect(monkeypatch, client, "schema", "httpBasicAuth", "--community-package", "n8n-nodes-test", "--allow-sensitive")
            assert result["package"] == {"package": "n8n-nodes-test", "installed": True, "failedLoading": False}


def test_schema_never_echoes_defaults_or_response_extras(monkeypatch):
    schema = copy.deepcopy(SCHEMA)
    schema["data"] = {"password": FAKE_SECRET}
    schema["properties"]["password"]["default"] = FAKE_SECRET
    result = collect(monkeypatch, Client(schema=schema), "schema", "httpBasicAuth", "--allow-sensitive")
    assert result["schema"]["properties"]["password"]["type"] == "string"
    assert FAKE_SECRET not in json.dumps(result)


def test_json_field_and_expression_are_handled_explicitly(monkeypatch):
    schema = {"type": "object", "additionalProperties": False, "properties": {"json": {"type": "json"}}, "required": ["json"]}
    client = Client(schema=schema)
    monkeypatch.setenv("TEST_H_DATA", json.dumps({"json": {"headers": {"Authorization": FAKE_SECRET}}}))
    result = collect(monkeypatch, client, "create", "--name", "fictitious", "--type", "httpCustomAuth", "--data-env", "TEST_H_DATA", "--allow-sensitive", "--write")
    assert result["ok"] is True
    assert json.loads(client.calls[-1][2]["json"]["data"]["json"])["headers"]["Authorization"] == FAKE_SECRET
    expression = {"json": "={{ $secrets.test.fictitious }}"}
    assert credentials._validate_data(expression, schema, partial=False) == expression
    with pytest.raises(credentials.CredentialOperationError):
        credentials._validate_data({"json": "bad JSON"}, schema, partial=False)


def test_conditionals_full_create_and_partial_semantics():
    schema = {"type": "object", "additionalProperties": False, "properties": {"mode": {"type": "string"}, "key": {"type": "string"}}, "required": ["mode"], "allOf": [{"if": {"properties": {"mode": {"const": "key"}}}, "then": {"required": ["key"]}}]}
    with pytest.raises(credentials.CredentialOperationError):
        credentials._validate_data({"mode": "key"}, schema, partial=False)
    assert credentials._validate_data({"key": "fictitious"}, schema, partial=True) == {"key": "fictitious"}


def test_change_type_requires_complete_new_data(monkeypatch):
    monkeypatch.setenv("TEST_H_DATA", json.dumps({"password": FAKE_SECRET}))
    client = Client()
    with pytest.raises(credentials.CredentialOperationError):
        collect(monkeypatch, client, "update", "credential-1", "--type", "httpBasicAuth", "--change-type", "--data-env", "TEST_H_DATA", "--allow-sensitive", "--write")
    assert all(call[0] == "GET" for call in client.calls)
    monkeypatch.setenv("TEST_H_DATA", json.dumps({"user": "fictitious", "password": FAKE_SECRET}))
    result = collect(monkeypatch, client, "update", "credential-1", "--type", "httpBasicAuth", "--change-type", "--data-env", "TEST_H_DATA", "--allow-sensitive", "--write")
    assert result["ok"] is True
    assert client.calls[-1][2]["json"]["type"] == "httpBasicAuth" and client.calls[-1][2]["json"]["isPartialData"] is False


def test_protected_external_file_scope_mode_and_symlink(tmp_path):
    root = tmp_path / "consumer"
    root.mkdir()
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"password": FAKE_SECRET}))
    secret.chmod(0o600)
    assert credentials._read_protected_file(str(secret), root) == secret.read_text()
    secret.chmod(0o644)
    with pytest.raises(credentials.CredentialOperationError):
        credentials._read_protected_file(str(secret), root)
    inside = root / "secret.json"
    inside.write_text("{}")
    inside.chmod(0o600)
    with pytest.raises(credentials.CredentialOperationError):
        credentials._read_protected_file(str(inside), root)
    link = tmp_path / "link"
    link.symlink_to(secret)
    with pytest.raises(credentials.CredentialOperationError):
        credentials._read_protected_file(str(link), root)


def test_stdin_input_and_interactive_cancellation(monkeypatch):
    client = Client()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"user": "fictitious", "password": FAKE_SECRET})))
    result = collect(monkeypatch, client, "create", "--name", "fictitious", "--type", "httpBasicAuth", "--data-stdin", "--allow-sensitive", "--write")
    assert result["ok"] is True
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(credentials.getpass, "getpass", lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
    client = Client()
    with pytest.raises(credentials.CredentialOperationError) as caught:
        collect(monkeypatch, client, "create", "--name", "fictitious", "--type", "httpBasicAuth", "--interactive", "--allow-sensitive", "--write")
    assert caught.value.code == "cancelled"
    assert all(call[0] == "GET" for call in client.calls)


@pytest.mark.parametrize("error", [PermissionError(FAKE_SECRET), ServerError(FAKE_SECRET), TimeoutError(FAKE_SECRET)])
@pytest.mark.parametrize("fmt", ["json", "toon", "text"])
def test_safe_errors_and_output_formats(monkeypatch, capsys, error, fmt):
    args = credentials.build_parser().parse_args(["rename", "credential-1", "--name", "public", "--allow-sensitive", "--write", "--format", fmt])
    monkeypatch.setattr(credentials, "build_client", lambda _: Client(error=error))
    payload = credentials.collect_payload(args)
    emit_result(args, payload, credentials.render_text)
    output = capsys.readouterr().out
    assert not payload["ok"] and payload["state"] == "unknown"
    assert FAKE_SECRET not in output
    assert "error" in output


def test_node_reference_and_examples_never_export_data():
    ref = credentials.credential_reference({"id": "credential-1", "name": "Fictitious", "data": {"password": FAKE_SECRET}})
    assert set(ref) == {"id", "name"}
    node = {"name": "HTTP", "type": "n8n-nodes-base.httpRequest", "parameters": {"headerParameters": {"parameters": [{"name": "Authorization", "value": FAKE_SECRET}, {"name": "X-Api-Key", "value": "short-fictitious"}, {"name": "Accept", "value": "application/json"}]}, "queryParameters": {"parameters": [{"key": "access_token", "value": FAKE_SECRET}]}}, "credentials": {"httpBasicAuth": {**ref, "data": {"password": FAKE_SECRET}}}}
    example = sanitized_node(node)
    assert FAKE_SECRET not in json.dumps(example) and "short-fictitious" not in json.dumps(example)
    assert "application/json" in json.dumps(example)
    assert set(example["credentials"]["httpBasicAuth"]) == {"id", "name"}


def test_cli_mcp_wrapper_schema_and_guards(monkeypatch):
    import mcp_server
    calls = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda script, args, cmd: calls.append((script, args, cmd)) or "ok")
    for action, values in [("schema", {"credential_type": "httpBasicAuth"}), ("create", {"credential_type": "httpBasicAuth", "name": "fictitious", "data_env": "TEST_H_DATA"}), ("rename", {"credential_id": "credential-1", "name": "public"}), ("update", {"credential_id": "credential-1", "credential_type": "httpBasicAuth", "secret_refs": ["password=TEST_H_PASSWORD"]}), ("delete", {"credential_id": "credential-1"})]:
        args = {"action": action, "allow_sensitive": True, "write": action != "schema", "profile": "test", "format": "json", **values}
        assert mcp_server.TOOLS["n8n_cloud_credentials"].handler(args) == "ok"
        parser_args = credentials.build_parser().parse_args([*calls[-1][2], "--format", "json"])
        assert parser_args.profile == "test" and parser_args.action == action
        assert FAKE_SECRET not in str(calls)
    schema = mcp_server.TOOLS["n8n_cloud_credentials"].input_schema["properties"]
    assert not {"data", "body_json", "api_key", "data_stdin", "interactive"} & schema.keys()


def test_credential_cli_against_isolated_http_fixture(tmp_path, monkeypatch):
    requests_seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            if self.path.startswith("/api/v1/discover"):
                response, status = {}, 404
            elif self.path == "/api/v1/credentials/schema/httpBasicAuth":
                response, status = SCHEMA, 200
            else:
                response, status = {"message": FAKE_SECRET}, 403
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())
        def do_POST(self):
            requests_seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"id": "fictitious-1", "name": "Fictitious", "type": "httpBasicAuth", "data": {"password": FAKE_SECRET}}).encode())
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        project = tmp_path / "consumer"
        project.mkdir()
        (project / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "consumer", "name": "consumer"}))
        env = {**os.environ, "N8N_HOST": f"http://127.0.0.1:{server.server_port}", "N8N_API_KEY": "fictitious-key", "TEST_H_DATA": json.dumps({"user": "fictitious", "password": FAKE_SECRET})}
        result = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "cloud", "credentials", "create", "--root", str(project), "--name", "Fictitious", "--type", "httpBasicAuth", "--data-env", "TEST_H_DATA", "--allow-sensitive", "--write", "--format", "json", "--verbose"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["reference"] == {"id": "fictitious-1", "name": "Fictitious"}
        assert FAKE_SECRET not in result.stdout + result.stderr
        import mcp_server
        monkeypatch.setattr(mcp_server, "PROJECT_ROOT", project)
        for key in ("N8N_HOST", "N8N_API_KEY", "TEST_H_DATA"):
            monkeypatch.setenv(key, env[key])
        output = mcp_server._cloud_credentials({"action": "create", "name": "Fictitious", "credential_type": "httpBasicAuth", "data_env": "TEST_H_DATA", "allow_sensitive": True, "write": True, "format": "json"})
        assert json.loads(output)["reference"] == json.loads(result.stdout)["reference"]
        assert FAKE_SECRET not in output
        assert requests_seen == [{"name": "Fictitious", "type": "httpBasicAuth", "data": {"user": "fictitious", "password": FAKE_SECRET}}] * 2
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_schema_without_required_and_package_read_unavailable(monkeypatch):
    client = Client(schema={"type": "object", "additionalProperties": False, "properties": {"user": {"type": "string"}}})
    original = client.get
    def get(endpoint, **kwargs):
        if endpoint == "/community-packages":
            raise PermissionError("fictitious package read denial")
        return original(endpoint, **kwargs)
    client.get = get
    result = collect(monkeypatch, client, "schema", "optionalType", "--community-package", "n8n-nodes-test", "--allow-sensitive")
    assert result["schema"]["required"] == [] and result["package"]["state"] == "unknown"


def test_root_local_only_and_profile_guards(monkeypatch, tmp_path):
    from common.api import N8nClient
    from common.project_config import ProjectRootError
    args = credentials.build_parser().parse_args(["schema", "httpBasicAuth", "--root", str(tmp_path), "--profile", "isolated", "--allow-sensitive"])
    with pytest.raises(ProjectRootError):
        credentials.collect_payload(args)
    (tmp_path / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "test", "name": "consumer"}))
    monkeypatch.setenv("N8N_AGENT_LOCAL_ONLY", "1")
    monkeypatch.setattr(N8nClient, "from_env", lambda **kwargs: pytest.fail("blocked before credential lookup"))
    with pytest.raises(SystemExit, match="local-only"):
        credentials.collect_payload(args)
    monkeypatch.delenv("N8N_AGENT_LOCAL_ONLY")
    seen = []
    monkeypatch.setattr(N8nClient, "from_env", lambda **kwargs: seen.append(kwargs) or Client())
    assert credentials.collect_payload(args)["ok"] is True
    assert seen[0]["root"] == tmp_path and seen[0]["profile"] == "isolated"


def test_remote_reference_can_be_applied_to_local_node_without_data(tmp_path):
    from n8n_local import edit_node
    project = tmp_path / "consumer"
    project.mkdir()
    (project / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "consumer", "name": "consumer"}))
    workflow = project / "n8n-workflows" / "demo.json"
    workflow.parent.mkdir()
    workflow.write_text(json.dumps({"name": "Demo", "nodes": [{"id": "http", "name": "HTTP", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4, "position": [0, 0], "parameters": {"url": "https://example.invalid"}}], "connections": {}, "settings": {}}))
    ref = credentials.credential_reference({"id": "credential-1", "name": "Fictitious", "data": {"password": FAKE_SECRET}})
    args = edit_node.build_parser().parse_args([str(workflow), "--root", str(project), "--name", "HTTP", "--set-credential", f"httpBasicAuth={ref['id']}:{ref['name']}", "--apply"])
    result = edit_node.collect_payload(args)
    assert result["applied"] is True
    assert json.loads(workflow.read_text())["nodes"][0]["credentials"]["httpBasicAuth"] == ref
    assert FAKE_SECRET not in workflow.read_text() + json.dumps(result, default=str)


def test_cancellation_during_mutation_reports_unknown(monkeypatch):
    class Interrupted(Client):
        def request(self, *args, **kwargs):
            raise KeyboardInterrupt()
    result = collect(monkeypatch, Interrupted(), "delete", "credential-1", "--allow-sensitive", "--write")
    assert result["state"] == "unknown" and result["error"]["code"] == "cancelled"


def test_interactive_never_falls_back_to_echo(monkeypatch):
    import warnings
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    def unavailable(prompt):
        warnings.warn("No echo control", credentials.getpass.GetPassWarning)
        pytest.fail("must not continue to input with echo")
    monkeypatch.setattr(credentials.getpass, "getpass", unavailable)
    with pytest.raises(credentials.CredentialOperationError) as caught:
        credentials._interactive(SCHEMA, partial=False)
    assert caught.value.code == "terminal_required"
