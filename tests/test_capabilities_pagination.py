from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from common.api import AuthError, N8nApiError, NotFound
from common.capabilities import capability_state, discover_capabilities, request_schema
from common.pagination import collect_pages
from n8n_cloud._shared import fetch_all_workflows
from n8n_cloud import api, discover
import mcp_server


# Shape follows n8n@2.50.6 discover.service.ts: data.resources[tag].endpoints,
# absolute public API template, body JSON schema, caller scopes and specUrl.
DISCOVERY = {"data": {"scopes": ["workflow:update"], "resources": {
    "workflow": {"operations": ["update"], "endpoints": [{"method": "PUT", "path": "/api/v1/workflows/{id}",
        "operationId": "updateWorkflow", "requestSchema": {"type": "object", "required": ["settings"],
        "properties": {"settings": {"type": "object"}}, "additionalProperties": False}}]}},
    "specUrl": "/api/v1/openapi.yml", "info": {"version": "1.1.1"}}}


class Client:
    def __init__(self, pages=None, *, host="https://example.invalid", api_key="fictional-key"):
        self.host, self.api_key = host, api_key
        self.pages = iter(pages if pages is not None else [DISCOVERY])
        self.calls = []

    def get(self, endpoint, **kwargs):
        self.calls.append((endpoint, kwargs))
        page = next(self.pages)
        if isinstance(page, BaseException):
            raise page
        return page

    def request(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint, kwargs))
        return {"ok": True}


@pytest.fixture(autouse=True)
def private_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


def test_discovery_cache_identity_refresh_and_permissions(tmp_path):
    client = Client([DISCOVERY, DISCOVERY])
    result = discover_capabilities(client, profile="a", root=tmp_path)
    assert result["status"] == "supported" and result["server_version"] is None
    assert client.calls == [("/discover", {"params": {"include": "schemas"}})]
    assert discover_capabilities(client, profile="a", root=tmp_path)["cached"] is True
    result["resources"].clear()
    assert discover_capabilities(client, profile="a", root=tmp_path)["resources"]
    assert discover_capabilities(client, profile="a", root=tmp_path, refresh=True)["cached"] is False
    for profile, host, key, root in [("b", client.host, client.api_key, tmp_path),
                                    ("a", "https://other.invalid", client.api_key, tmp_path),
                                    ("a", client.host, "rotated-key", tmp_path),
                                    ("a", client.host, client.api_key, tmp_path / "other")]:
        isolated = Client(host=host, api_key=key)
        assert not discover_capabilities(isolated, profile=profile, root=root)["cached"]
        assert len(isolated.calls) == 1
    for file in (tmp_path / "cache").rglob("*.json"):
        assert file.stat().st_mode & 0o777 == 0o600
        assert "fictional-key" not in file.read_text()
        assert "rotated-key" not in file.read_text()


def test_host_normalization_uses_same_cache():
    discover_capabilities(Client(host="https://EXAMPLE.invalid/api/v1/"))
    client = Client(pages=[])
    assert discover_capabilities(client)["cached"] is True
    assert not client.calls


@pytest.mark.parametrize("error,status", [(AuthError("secret server body"), "unauthenticated"),
    (PermissionError("secret server body"), "forbidden"), (NotFound("secret server body"), "unsupported"),
    (N8nApiError("secret server body"), "unknown")])
def test_discovery_status_does_not_echo_body(error, status):
    report = discover_capabilities(Client([error]), refresh=True)
    assert report["status"] == status
    assert "secret server body" not in json.dumps(report)
    assert capability_state(report, "PUT", "/workflows/id") == "unknown"
    assert report["server_version"] is None


def test_failed_refresh_invalidates_old_capability_cache():
    client = Client([DISCOVERY, AuthError("denied"), DISCOVERY])
    assert discover_capabilities(client)["status"] == "supported"
    assert discover_capabilities(client, refresh=True)["status"] == "unauthenticated"
    assert not discover_capabilities(client)["cached"]
    assert len(client.calls) == 3


def test_zero_ttl_and_malformed_discovery():
    client = Client([DISCOVERY, DISCOVERY, {"data": []}])
    assert not discover_capabilities(client, ttl=0)["cached"]
    assert not discover_capabilities(client, ttl=0)["cached"]
    assert discover_capabilities(client)["status"] == "unknown"


def test_advertised_template_and_schema():
    report = discover_capabilities(Client())
    assert capability_state(report, "put", "/workflows/abc") == "supported"
    assert capability_state(report, "PUT", "/workflows/abc/extra") == "not_advertised"
    assert capability_state(report, "GET", "/workflows/abc") == "not_advertised"
    schema = request_schema(report, "PUT", "/workflows/abc")
    assert schema["required"] == ["settings"]
    schema.clear()
    assert request_schema(report, "PUT", "/workflows/abc")


def test_cursor_pages_preserve_params_and_stop_at_null():
    client = Client([{"data": [{"id": 1}], "nextCursor": "opaque"}, {"data": [{"id": 2}], "nextCursor": None}])
    params = {"limit": 1, "active": "true"}
    result = collect_pages(client, "/workflows", params=params)
    assert result["complete"] and result["collected"] == 2
    assert result["pagination"]["pages"] == 2
    assert client.calls[1][1]["params"] == {"limit": 1, "active": "true", "cursor": "opaque"}
    assert params == {"limit": 1, "active": "true"}


@pytest.mark.parametrize("pages,reason", [
    ([{"data": [1], "nextCursor": "repeat"}, {"data": [2], "nextCursor": "repeat"}], "repeated_cursor"),
    ([{"data": []}], "missing_cursor_metadata"),
    ([{"data": "oops"}], "invalid_page"),
    ([{"data": [1], "nextCursor": "next"}, N8nApiError("do not echo")], "request_failed"),
])
def test_incomplete_cursor_pages(pages, reason):
    result = collect_pages(Client(pages), "/tags")
    assert result["complete"] is False
    assert result["pagination"]["reason"] == reason
    assert "do not echo" not in json.dumps(result)


def test_cap_and_failed_first_page_preserve_continuation():
    result = collect_pages(Client([{"data": [1], "nextCursor": "next"}]), "/tags", max_pages=1)
    assert not result["complete"] and result["nextCursor"] == "next"
    assert result["pagination"]["reason"] == "page_limit"
    result = collect_pages(Client([N8nApiError("no")]), "/tags", params={"cursor": "resume"})
    assert not result["complete"] and result["nextCursor"] == "resume"
    result = collect_pages(Client([N8nApiError("no")]), "/projects/p/folders", params={"skip": 10})
    assert result["nextSkip"] == 10


def test_folders_offset_contract_and_changing_count():
    client = Client([{"count": 3, "data": [1, 2]}, {"count": 3, "data": [3]}])
    result = collect_pages(client, "/projects/p/folders", params={"take": 2, "filter": "{}"})
    assert result["complete"] and result["collected"] == 3
    assert result["pagination"]["mode"] == "offset"
    assert client.calls[1][1]["params"] == {"take": 2, "skip": 2, "filter": "{}"}
    result = collect_pages(Client([{"count": 3, "data": [1]}, {"count": 2, "data": [2]}]), "/projects/p/folders")
    assert not result["complete"] and result["pagination"]["reason"] == "inconsistent_count"
    result = collect_pages(Client([{"count": 3, "data": []}]), "/projects/p/folders")
    assert not result["complete"] and result["pagination"]["reason"] == "empty_page_before_total"


def test_fetch_all_compatibility_fails_closed():
    assert fetch_all_workflows(Client([{"data": [{"id": "wf"}], "nextCursor": None}])) == [{"id": "wf"}]
    with pytest.raises(N8nApiError, match="incomplete"):
        fetch_all_workflows(Client([{"data": [{"id": "wf"}]}]))


@pytest.mark.parametrize("endpoint", ["https://example.com/workflows", "//evil/workflows", "/workflows/../rest", "/workflows/%2e%2e", "/workflows/a?x=1", "/workflows/a#x", "/workflows/a\\rest", "/rest/workflows", "/workflows/./a"])
def test_gateway_rejects_path_confusion(endpoint):
    with pytest.raises(SystemExit):
        api._endpoint(endpoint, allow_sensitive=True)


def test_gateway_allowlist_and_sensitive_guard():
    assert api._endpoint("/discover") == "/discover"
    assert api._endpoint("data-tables/t/rows") == "/data-tables/t/rows"
    with pytest.raises(SystemExit, match="sensível"):
        api._endpoint("/credentials/schema/httpHeaderAuth")
    assert api._endpoint("/credentials/schema/httpHeaderAuth", allow_sensitive=True)


def test_gateway_body_guards_and_no_echo(tmp_path):
    outside = tmp_path.parent / "outside.json"
    outside.write_text('{"secret":"private"}')
    args = api.build_parser().parse_args(["POST", "/workflows", "--write", "--body-file", str(outside)])
    with pytest.raises(Exception):
        api._body(args, root=tmp_path)
    (tmp_path / "link").symlink_to(outside)
    args.body_file = "link"
    with pytest.raises(Exception):
        api._body(args, root=tmp_path)
    args.body_file = None
    args.body_json = 'private invalid JSON'
    with pytest.raises(SystemExit) as error:
        api._body(args, root=tmp_path)
    assert "private" not in str(error.value)


def test_gateway_schema_validation_and_metadata(monkeypatch, tmp_path):
    client = Client([DISCOVERY, {"data": [{"id": 1}, {"id": 2}], "nextCursor": None}])
    monkeypatch.setattr(api, "build_client", lambda args: client)
    args = api.build_parser().parse_args(["PUT", "/workflows/wf", "--root", str(tmp_path), "--write", "--body-json", '{"settings":{}}', "--validate-schema"])
    assert api.collect_payload(args)["response"] == {"ok": True}
    assert client.calls[1] == ("PUT", "/workflows/wf", {"json": {"settings": {}}})
    args.body_json = '{"secret":"do-not-echo"}'
    with pytest.raises(SystemExit) as error:
        api.collect_payload(args)
    assert "do-not-echo" not in str(error.value)
    assert len(client.calls) == 2
    args = api.build_parser().parse_args(["GET", "/tags", "--root", str(tmp_path), "--paginate", "--max-results", "1"])
    response = api.collect_payload(args)["response"]
    assert response["complete"] and response["collected"] == 2 and response["returned"] == 1 and response["truncated"]


def test_gateway_schema_external_refs_never_fetch(monkeypatch, tmp_path):
    import copy
    payload = copy.deepcopy(DISCOVERY)
    payload["data"]["resources"]["workflow"]["endpoints"][0]["requestSchema"] = {"$ref": "https://example.invalid/schema"}
    client = Client([payload])
    monkeypatch.setattr(api, "build_client", lambda args: client)
    args = api.build_parser().parse_args(["PUT", "/workflows/wf", "--root", str(tmp_path), "--write", "--body-json", '{}', "--validate-schema"])
    with pytest.raises(SystemExit, match="referências externas"):
        api.collect_payload(args)
    assert len(client.calls) == 1


def test_gateway_credential_response_suppresses_arbitrary_values(monkeypatch, tmp_path):
    client = Client()
    client.request = lambda *args, **kwargs: {"data": {"value": "arbitrary-secret"}, "id": "safe-reference"}
    monkeypatch.setattr(api, "build_client", lambda args: client)
    args = api.build_parser().parse_args(["GET", "/credentials/c", "--allow-sensitive", "--root", str(tmp_path)])
    response = api.collect_payload(args)["response"]
    assert response["redacted"] and "arbitrary-secret" not in json.dumps(response)


def test_mcp_gateway_discovery_options_use_same_implementation(monkeypatch):
    captured = []
    monkeypatch.setattr(mcp_server, "_run_script", lambda path, args, cmd: captured.append((path, cmd)) or "ok")
    mcp_server._cloud_api({"endpoint": "/data-tables", "paginate": True, "pagination_mode": "cursor", "max_pages": 2,
                           "validate_schema": True, "refresh_discovery": True, "body_file": "payload.json"})
    assert captured[0] == ("n8n_cloud/api.py", ["GET", "/data-tables", "--paginate", "--body-file", "payload.json", "--pagination-mode", "cursor", "--max-pages", "2", "--validate-schema", "--refresh-discovery"])
    mcp_server._cloud_discover({"profile": "dev", "refresh": True, "cache_ttl": 0})
    assert captured[1] == ("n8n_cloud/discover.py", ["--profile", "dev", "--refresh", "--cache-ttl", "0"])
    assert "n8n_cloud_discover" in mcp_server.TOOLS
