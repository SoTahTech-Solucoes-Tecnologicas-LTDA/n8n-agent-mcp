from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from common.api import AuthError, Forbidden, NotFound, ServerError
from n8n_cloud import data_tables as dt

FILTER = {"type": "and", "filters": [{"columnName": "key", "condition": "eq", "value": "fictitious-a"}]}
SCHEMA = {"name": "Fictitious table", "columns": [{"name": "key", "type": "string"}, {"name": "score", "type": "number"}]}


class Client:
    host = "https://example.invalid"
    api_key = "fictitious-rest-key"
    verbose = False

    def __init__(self):
        self.calls = []
        self.tables = {}
        self.rows = {}
        self.failure = None
        self.discovery = None
        self.dependencies = []
        self.inaccessible = 0

    def get(self, endpoint, **kwargs):
        return self.request("GET", endpoint, **kwargs)

    def request(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint, copy.deepcopy(kwargs)))
        params = kwargs.get("params", {})
        body = copy.deepcopy(kwargs.get("json", {}))
        if endpoint == "/discover":
            if isinstance(self.discovery, Exception):
                raise self.discovery
            if self.discovery is None:
                raise NotFound("fictitious discovery unavailable", status_code=404)
            return self.discovery
        if self.failure:
            raise self.failure
        parts = endpoint.strip("/").split("/")
        table_id = parts[1] if len(parts) > 1 else None
        if len(parts) == 1:
            if method == "POST":
                table_id = "t" + str(len(self.tables) + 1)
                columns = [{**column, "id": f"c{index}", "index": index, "createdAt": "fixture-time"} for index, column in enumerate(body["columns"])]
                self.tables[table_id] = {"id": table_id, "name": body["name"], "columns": columns, "projectId": "fictitious-project", "createdAt": "fixture-time", "sizeBytes": 1}
                self.rows[table_id] = []
                return copy.deepcopy(self.tables[table_id])
            return self.page(list(self.tables.values()), params)
        if len(parts) == 2:
            if method == "DELETE":
                self.tables.pop(table_id)
                self.rows.pop(table_id)
                return None
            if method == "PATCH":
                self.tables[table_id]["name"] = body["name"]
            return copy.deepcopy(self.tables[table_id])
        if parts[2] == "dependencies":
            return {**self.page(self.dependencies, params), "inaccessibleCount": self.inaccessible}
        if parts[2] == "columns":
            columns = self.tables[table_id]["columns"]
            if method == "GET":
                return copy.deepcopy(columns)
            if method == "POST":
                column = {**body, "id": f"c{len(columns)}", "index": body.get("index", len(columns))}
                columns.append(column)
                return copy.deepcopy(column)
            column = next(column for column in columns if column["id"] == parts[3])
            if method == "DELETE":
                columns.remove(column)
                return None
            column.update(body)
            return copy.deepcopy(column)
        rows = self.rows[table_id]
        if len(parts) == 3:
            if method == "GET":
                selected = rows
                if "filter" in params:
                    selected = self.match(rows, json.loads(params["filter"]))
                return self.page(selected, params)
            inserted = [{**row, "id": len(rows) + index + 1} for index, row in enumerate(body["data"])]
            rows.extend(inserted)
            if body["returnType"] == "count":
                return {"success": True, "insertedRows": len(inserted)}
            if body["returnType"] == "id":
                return [{"id": row["id"]} for row in inserted]
            return copy.deepcopy(inserted)
        action = parts[3]
        if action == "clear":
            count = len(rows)
            rows.clear()
            return {"deletedCount": count}
        dry_run = body.get("dryRun") if action != "delete" else params["dryRun"] == "true"
        filter_value = body.get("filter") if action != "delete" else json.loads(params["filter"])
        selected = self.match(rows, filter_value)
        if action == "upsert" and not selected:
            changed = [{**body["data"], "id": len(rows) + 1}]
        elif action == "delete":
            changed = []
        else:
            changed = [{**row, **body["data"]} for row in selected]
        if dry_run:
            return [{**row, "dryRunState": "before"} for row in selected] + [{**row, "dryRunState": "after"} for row in changed]
        self.rows[table_id] = [row for row in rows if row not in selected] + changed
        return copy.deepcopy(changed) if body.get("returnData") or params.get("returnData") == "true" else True

    @staticmethod
    def page(items, params):
        start = int(params.get("cursor", "0"))
        limit = int(params.get("limit", "100"))
        page = items[start:start + limit]
        return {"data": copy.deepcopy(page), "nextCursor": str(start + limit) if start + limit < len(items) else None}

    @staticmethod
    def match(rows, filter_value):
        records = filter_value["filters"]
        return [row for row in rows if all(row.get(record["columnName"]) == record["value"] for record in records)]


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("N8N_AGENT_LOCAL_ONLY", raising=False)
    monkeypatch.delenv("N8N_AGENT_ROOT", raising=False)


@pytest.fixture
def client():
    value = Client()
    value.request("POST", "/data-tables", json=SCHEMA)
    value.rows["t1"] = [{"id": 1, "key": "fictitious-a", "score": 1}, {"id": 2, "key": "fictitious-b", "score": 2}]
    value.calls.clear()
    return value


def collect(monkeypatch, client, *argv):
    monkeypatch.setattr(dt, "build_client", lambda _: client)
    return dt.collect_payload(dt.build_parser().parse_args(list(argv)))


def test_schema_roundtrip_preserves_order_without_operational_data():
    full = {"id": "t1", "name": "Fictitious", "projectId": "private-project", "rows": [{"token": "fictitious-private"}], "createdAt": "volatile", "columns": [{"id": "c1", "name": "second", "type": "number", "index": 1}, {"id": "c2", "name": "first", "type": "boolean", "index": 0}]}
    schema = dt.versionable_schema(full)
    assert schema == {"name": "Fictitious", "columns": [{"name": "first", "type": "boolean"}, {"name": "second", "type": "number"}]}
    assert dt.create_table_dto(schema, project_id="new-project") == {**schema, "projectId": "new-project"}
    assert "fictitious-private" not in json.dumps(schema)
    with pytest.raises(dt.DataTableError):
        dt.create_table_dto(full)


@pytest.mark.parametrize("columns", [[{"name": "bad-name", "type": "string"}], [{"name": "good", "type": "object"}], [{"name": "id", "type": "number"}], [{"name": "same", "type": "string"}, {"name": "same", "type": "date"}], [{"name": "good", "type": "number", "id": "readonly"}]])
def test_column_types_and_names_reject_before_network(monkeypatch, columns):
    monkeypatch.setattr(dt, "build_client", lambda _: pytest.fail("invalid DTO must not connect"))
    with pytest.raises(dt.DataTableError):
        dt.collect_payload(dt.build_parser().parse_args(["create", "--name", "Fictitious", "--columns-json", json.dumps(columns), "--write"]))


def test_column_reorder_and_type_guard(monkeypatch, client):
    result = collect(monkeypatch, client, "column-update", "--table-id", "t1", "--column-id", "c1", "--name", "reordered", "--index", "0", "--write")
    assert result["ok"] is True
    assert client.calls[-1] == ("PATCH", "/data-tables/t1/columns/c1", {"json": {"name": "reordered", "index": 0}})
    with pytest.raises(dt.DataTableError, match="PATCH"):
        collect(monkeypatch, client, "column-update", "--table-id", "t1", "--column-id", "c1", "--type", "date", "--write")


@pytest.mark.parametrize("action", ["rows-update", "rows-upsert", "rows-delete"])
def test_remote_preview_preserves_rows(monkeypatch, client, action):
    before = copy.deepcopy(client.rows)
    monkeypatch.setenv("TEST_G_DATA", json.dumps({"score": 9}))
    extra = ["--data-env", "TEST_G_DATA"] if action != "rows-delete" else []
    result = collect(monkeypatch, client, action, "--table-id", "t1", "--filter-json", json.dumps(FILTER), "--include-data", *extra)
    assert result["mode"] == "remote_preview" and result["write"] is False
    assert client.rows == before
    if action == "rows-delete":
        assert client.calls[-1][0:2] == ("DELETE", "/data-tables/t1/rows/delete")
        assert client.calls[-1][2]["params"]["dryRun"] == "true"
        assert json.loads(client.calls[-1][2]["params"]["filter"]) == FILTER
        assert "json" not in client.calls[-1][2]
    else:
        assert client.calls[-1][2]["json"]["dryRun"] is True
    assert "fictitious-a" in json.dumps(result)


def test_local_dry_run_never_connects_or_writes_output(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(dt, "build_client", lambda _: pytest.fail("dry-run cannot connect"))
    output = tmp_path / "should-not-exist.json"
    monkeypatch.setattr(sys, "argv", ["data-tables", "create", "--name", "Fictitious", "--columns-json", json.dumps(SCHEMA["columns"]), "--dry-run", "--output", str(output), "--format", "json"])
    dt.main()
    result = json.loads(capsys.readouterr().out)
    assert result["network"] is False and result["write"] is False and not output.exists()


@pytest.mark.parametrize("action", ["rows-update", "rows-upsert", "rows-delete"])
@pytest.mark.parametrize("filter_value", [None, {"filters": []}, {"type": "sql", "filters": FILTER["filters"]}, {"filters": [{"columnName": "score", "condition": "drop", "value": 1}]}])
def test_mutation_filters_required_never_fall_back_to_clear(monkeypatch, action, filter_value):
    monkeypatch.setattr(dt, "build_client", lambda _: pytest.fail("unsafe filter must not connect"))
    argv = [action, "--table-id", "t1"]
    if filter_value is not None:
        argv.extend(["--filter-json", json.dumps(filter_value)])
    with pytest.raises(dt.DataTableError):
        dt.collect_payload(dt.build_parser().parse_args(argv))


@pytest.mark.parametrize("action", ["delete", "column-delete", "rows-clear", "rows-delete"])
def test_destructive_write_requires_explicit_confirmation(monkeypatch, client, action):
    argv = [action, "--table-id", "t1", "--write"]
    if action == "column-delete":
        argv.extend(["--column-id", "c1"])
    if action == "rows-delete":
        argv.extend(["--filter-json", json.dumps(FILTER)])
    with pytest.raises(dt.DataTableError, match="confirm-destructive"):
        collect(monkeypatch, client, *argv)
    result = collect(monkeypatch, client, *argv, "--confirm-destructive")
    assert result["ok"] is True and result["mode"] == "write"


@pytest.mark.parametrize("return_type", ["count", "id", "all"])
def test_insert_return_shapes(monkeypatch, client, return_type):
    monkeypatch.setenv("TEST_G_ROWS", json.dumps([{"key": "fictitious-c", "score": 3}]))
    result = collect(monkeypatch, client, "rows-insert", "--table-id", "t1", "--data-env", "TEST_G_ROWS", "--return-type", return_type, "--include-data", "--write")
    assert result["ok"] is True and client.calls[-1][2]["json"]["returnType"] == return_type
    if return_type == "count":
        assert result["response"]["insertedRows"] == 1
    elif return_type == "id":
        assert result["response"]["data"] == [{"id": 3}]
    else:
        assert result["response"]["data"][0]["key"] == "fictitious-c"


def test_rows_pagination_presentation_and_filters(monkeypatch, client):
    result = collect(monkeypatch, client, "rows", "--table-id", "t1", "--limit", "1", "--max-results", "1", "--include-data", "--sort-by", "score:DESC", "--search", "fictitious")
    assert result["complete"] is True and result["collected"] == 2
    assert result["response"]["shown"] == 1 and result["response"]["truncated"] is True
    assert client.calls[-1][2]["params"]["cursor"] == "1"
    assert client.calls[-1][2]["params"]["sortBy"] == "score:desc"
    limited = collect(monkeypatch, client, "rows", "--table-id", "t1", "--limit", "1", "--max-pages", "1")
    assert limited["complete"] is False and limited["ok"] is False
    assert "fictitious-a" not in json.dumps(limited)
    assert limited["response"]["data_omitted"] is True


def test_dependencies_account_for_inaccessible_resources(monkeypatch, client):
    client.dependencies = [{"id": "wf1", "name": "Fictitious", "type": "parentWorkflow"}, {"id": "wf2", "name": "Fictitious 2", "type": "parentWorkflow"}]
    result = dt.table_dependencies(client, "t1", params={"limit": 1})
    assert result["complete"] is True and result["collected"] == 2 and result["inaccessibleCount"] == 0
    client.inaccessible = 2
    result = collect(monkeypatch, client, "dependencies", "--table-id", "t1")
    assert result["complete"] is False and result["response"]["accessible_complete"] is True
    assert result["response"]["inaccessibleCount"] == 2


@pytest.mark.parametrize("error,code", [(AuthError("fictitious-sensitive", status_code=401), "unauthenticated"), (Forbidden("fictitious-sensitive", status_code=403), "forbidden"), (NotFound("fictitious-sensitive", status_code=404), "not_found"), (ServerError("fictitious-sensitive", status_code=500), "remote_failure")])
def test_capability_and_error_diagnostics_never_echo_bodies(monkeypatch, client, error, code):
    client.failure = error
    result = collect(monkeypatch, client, "get", "--table-id", "t1")
    assert result["ok"] is False and result["error"]["code"] == code
    assert "fictitious-sensitive" not in json.dumps(result)
    client.failure = None
    client.discovery = {"data": {"resources": {}, "scopes": []}}
    with pytest.raises(dt.DataTableError) as unavailable:
        collect(monkeypatch, client, "get", "--table-id", "t1")
    assert unavailable.value.code == "not_advertised"


def test_schema_file_validates_specific_types_and_blocks_operational_output(monkeypatch, client, tmp_path):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(json.dumps(SCHEMA))
    monkeypatch.setenv("TEST_G_DATA", json.dumps({"score": "wrong-type-fictitious"}))
    with pytest.raises(dt.DataTableError, match="tipo"):
        collect(monkeypatch, client, "rows-update", "--root", str(tmp_path), "--table-id", "t1", "--filter-json", json.dumps(FILTER), "--schema-file", str(schema_file), "--data-env", "TEST_G_DATA")
    with pytest.raises(dt.DataTableError, match="Output"):
        collect(monkeypatch, client, "rows", "--root", str(tmp_path), "--table-id", "t1", "--output", str(tmp_path / "production.json"))


@pytest.fixture
def http_fixture(client):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def handle_api(self):
            parsed = urlsplit(self.path)
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            kwargs = {"params": query} if query else {}
            size = int(self.headers.get("Content-Length", 0))
            if size:
                kwargs["json"] = json.loads(self.rfile.read(size))
            try:
                response = client.request(self.command, parsed.path.removeprefix("/api/v1"), **kwargs)
                status = 204 if response is None else 200
            except (AuthError, Forbidden, NotFound, ServerError) as exc:
                response, status = {"message": "fictitious-private-error"}, exc.status_code or 500
            self.send_response(status)
            self.end_headers()
            if response is not None:
                self.wfile.write(json.dumps(response).encode())
        do_GET = do_POST = do_PATCH = do_DELETE = handle_api
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield client, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_cli_mcp_integrated_fixture_flow_and_schema_export(monkeypatch, tmp_path, http_fixture):
    client, host = http_fixture
    project = tmp_path / "consumer"
    project.mkdir()
    (project / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "consumer", "name": "consumer"}))
    monkeypatch.setenv("N8N_HOST", host)
    monkeypatch.setenv("N8N_API_KEY", "fictitious-key")
    monkeypatch.setenv("TEST_G_DATA", json.dumps({"score": 99}))
    def cli(*argv):
        result = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "cloud", "data-tables", *argv, "--root", str(project), "--format", "json"], env=os.environ.copy(), cwd=tmp_path, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout) if result.stdout else None
    # Update/upsert previews are real HTTP requests and demonstrably preserve the fixture rows.
    before = copy.deepcopy(client.rows)
    preview = cli("rows-update", "--table-id", "t1", "--filter-json", json.dumps(FILTER), "--data-env", "TEST_G_DATA", "--include-data")
    assert preview["mode"] == "remote_preview" and client.rows == before
    preview = cli("rows-upsert", "--table-id", "t1", "--filter-json", json.dumps(FILTER), "--data-env", "TEST_G_DATA")
    assert preview["mode"] == "remote_preview" and client.rows == before
    cli("rows-update", "--table-id", "t1", "--filter-json", json.dumps(FILTER), "--data-env", "TEST_G_DATA", "--write")
    assert next(row for row in client.rows["t1"] if row["key"] == "fictitious-a")["score"] == 99
    cli("rename", "--table-id", "t1", "--name", "Fictitious renamed", "--write")
    cli("column-create", "--table-id", "t1", "--name", "enabled", "--type", "boolean", "--write")
    cli("column-update", "--table-id", "t1", "--column-id", "c2", "--index", "0", "--write")
    assert client.tables["t1"]["columns"][-1]["index"] == 0
    schema_file = project / "table-schema.json"
    cli("schema-export", "--table-id", "t1", "--output", str(schema_file))
    exported = json.loads(schema_file.read_text())
    assert set(exported) == {"name", "columns"} and not {"id", "projectId", "rows"} & exported.keys()
    created = cli("create", "--schema-file", str(schema_file), "--write")
    assert created["ok"] is True and len(client.tables) == 2
    import mcp_server
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", project)
    mcp_result = json.loads(mcp_server._cloud_data_tables({"action": "rows-delete", "table_id": "t1", "filter": FILTER, "include_data": True, "format": "json"}))
    assert mcp_result["mode"] == "remote_preview"
    assert len(client.rows["t1"]) == 2
    mcp_result = json.loads(mcp_server._cloud_data_tables({"action": "rows-delete", "table_id": "t1", "filter": FILTER, "write": True, "confirm_destructive": True, "format": "json"}))
    assert mcp_result["ok"] is True and len(client.rows["t1"]) == 1
    assert client.calls[-1][1].endswith("/rows/delete") and "json" not in client.calls[-1][2]
    cli("rows-clear", "--table-id", "t1", "--write", "--confirm-destructive")
    assert client.rows["t1"] == [] and "t1" in client.tables
    cli("column-delete", "--table-id", "t1", "--column-id", "c2", "--write", "--confirm-destructive")
    cli("delete", "--table-id", "t1", "--write", "--confirm-destructive")
    assert "t1" not in client.tables


def test_write_transport_is_not_retried(monkeypatch, tmp_path, http_fixture):
    client, host = http_fixture
    from common.api import N8nClient
    real = N8nClient(host, "fictitious-key")
    monkeypatch.setattr(dt, "build_client", lambda _: real)
    client.failure = ServerError("fictitious-private", status_code=500)
    result = dt.collect_payload(dt.build_parser().parse_args(["rename", "--table-id", "t1", "--name", "Fictitious", "--write"]))
    assert result["ok"] is False and result["state"] == "unknown"
    assert len([call for call in client.calls if call[0] == "PATCH"]) == 1


def test_mcp_wrapper_accepts_actions_and_preserves_flags(monkeypatch):
    import mcp_server
    calls = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda script, args, cmd: calls.append((script, args, cmd)) or "ok")
    for action in dt.ACTIONS:
        args = {"action": action, "table_id": "t1", "column_id": "c1", "profile": "isolated", "allow_cloud": True, "format": "json", "write": True, "confirm_destructive": True}
        assert mcp_server.TOOLS["n8n_cloud_data_tables"].handler(args) == "ok"
        parsed = dt.build_parser().parse_args([*calls[-1][2], "--format", "json"])
        assert parsed.action == action and parsed.profile == "isolated" and parsed.allow_cloud is True
    assert "column_type" in mcp_server.TOOLS["n8n_cloud_data_tables"].input_schema["properties"]


def test_table_and_column_reads_do_not_echo_extra_operational_fields(monkeypatch, client):
    client.tables["t1"]["secret"] = "fictitious-sensitive"
    client.tables["t1"]["rows"] = [{"payload": "fictitious-sensitive"}]
    client.tables["t1"]["columns"][0]["data"] = "fictitious-sensitive"
    for action in ("list", "get", "columns", "schema-export"):
        args = [] if action == "list" else ["--table-id", "t1"]
        result = collect(monkeypatch, client, action, *args)
        assert result["ok"] is True and "fictitious-sensitive" not in json.dumps(result)


def test_dependencies_without_access_metadata_cannot_claim_complete(client):
    original = client.get
    def get(endpoint, **kwargs):
        response = original(endpoint, **kwargs)
        response.pop("inaccessibleCount", None)
        return response
    client.get = get
    result = dt.table_dependencies(client, "t1")
    assert result["complete"] is False and result["inaccessibleCount"] is None
    assert result["pagination"]["reason"] == "missing_access_metadata"


def test_rows_with_schema_validate_all_types():
    schema = {"name": "Fictitious", "columns": [{"name": "s", "type": "string"}, {"name": "n", "type": "number"}, {"name": "b", "type": "boolean"}, {"name": "d", "type": "date"}]}
    valid = {"s": "text", "n": 2.5, "b": False, "d": "2026-12-03T00:00:00Z"}
    assert dt._row_data(valid, schema=schema) == valid
    for wrong in ({"n": True}, {"d": "2026-12-03"}, {"b": "false"}, {"s": 42}, {"n": float("nan")}, {"id": 123}, {"unknown": None}):
        with pytest.raises(dt.DataTableError):
            dt._row_data(wrong, schema=schema)


def test_filter_conditions_match_distinct_update_and_delete_contracts():
    extended = {"filters": [{"columnName": "key", "condition": "isEmpty", "value": None}]}
    assert dt.validate_filter(extended, mutation=True)["filters"][0]["condition"] == "isEmpty"
    with pytest.raises(dt.DataTableError):
        dt.validate_filter(extended, mutation=True, legacy=True)


def test_local_only_and_profile_guards(monkeypatch, tmp_path):
    from common.api import N8nClient
    from common.project_config import ProjectRootError
    args = dt.build_parser().parse_args(["get", "--table-id", "t1", "--root", str(tmp_path), "--profile", "isolated"])
    with pytest.raises(ProjectRootError):
        dt.collect_payload(args)
    (tmp_path / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "test", "name": "consumer"}))
    monkeypatch.setenv("N8N_AGENT_LOCAL_ONLY", "1")
    monkeypatch.setattr(N8nClient, "from_env", lambda **kwargs: pytest.fail("lookup blocked"))
    with pytest.raises(SystemExit, match="local-only"):
        dt.collect_payload(args)
    monkeypatch.delenv("N8N_AGENT_LOCAL_ONLY")
    seen = []
    fake = Client()
    fake.request("POST", "/data-tables", json=SCHEMA)
    monkeypatch.setattr(N8nClient, "from_env", lambda **kwargs: seen.append(kwargs) or fake)
    assert dt.collect_payload(args)["ok"] is True
    assert seen[0]["profile"] == "isolated" and seen[0]["root"] == tmp_path


@pytest.mark.parametrize("fmt", ["text", "json", "toon"])
def test_formats_present_preview_counts_as_entries(monkeypatch, client, fmt, capsys):
    from common.cli import emit_result
    monkeypatch.setenv("TEST_G_DATA", json.dumps({"score": 4}))
    argv = ["rows-update", "--table-id", "t1", "--filter-json", json.dumps(FILTER), "--data-env", "TEST_G_DATA", "--format", fmt]
    payload = collect(monkeypatch, client, *argv)
    assert payload["response"]["preview_entries"] == 2
    assert payload["response"]["before_count"] == payload["response"]["after_count"] == 1
    emit_result(dt.build_parser().parse_args(argv), payload, dt.render_text)
    output = capsys.readouterr().out
    assert "remote_preview" in output and "fictitious-a" not in output


def test_delete_rejects_ignored_search_argument(monkeypatch):
    monkeypatch.setattr(dt, "build_client", lambda _: pytest.fail("must reject ignored search"))
    with pytest.raises(dt.DataTableError, match="não se aplica"):
        dt.collect_payload(dt.build_parser().parse_args(["rows-delete", "--table-id", "t1", "--filter-json", json.dumps(FILTER), "--search", "must-not-be-ignored"]))
