from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import requests

from common.native_mcp import (NativeMCPClient, NativeMCPError, compare_identity, native_connection, require_matching_identity, structured_result)
from common.project_config import set_project_credentials
from common.project_mode import write_mode
from n8n_project import doctor


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    for key in ("N8N_API_KEY", "N8N_HOST", "N8N_MCP_URL", "N8N_MCP_TOKEN", "N8N_AGENT_ROOT", "N8N_AGENT_LOCAL_ONLY"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "consumer"
    root.mkdir()
    (root / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "consumer-id", "profiles": {"a": {}, "b": {}}, "activeProfile": "a"}))
    return root


class Response:
    def __init__(self, payload=None, *, status=200, headers=None, chunks=None):
        self.status_code = status
        self.headers = headers or {"Content-Type": "application/json"}
        self.payload = payload
        self.chunks = chunks
        self.closed = False
    def iter_content(self, chunk_size=1024):
        yield from self.chunks if self.chunks is not None else [json.dumps(self.payload).encode()]
    def close(self):
        self.closed = True


class Session:
    def __init__(self, callback):
        self.callback, self.calls = callback, []
    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.callback(kwargs["json"], kwargs)
    def close(self):
        pass


def response(message, result, **kwargs):
    return Response({"jsonrpc": "2.0", "id": message["id"], "result": result}, **kwargs)


def test_streamable_json_handshake_session_pagination_and_calls():
    def handler(message, options):
        assert options["allow_redirects"] is False
        assert options["headers"]["Authorization"] == "Bearer synthetic-native-secret"
        assert options["headers"]["Accept"] == "application/json, text/event-stream"
        if message["method"] == "initialize":
            return response(message, {"protocolVersion": "2025-06-18", "serverInfo": {"name": "mock", "version": "1"}}, headers={"Content-Type": "application/json", "Mcp-Session-Id": "synthetic-session"})
        assert options["headers"]["Mcp-Session-Id"] == "synthetic-session"
        assert options["headers"]["MCP-Protocol-Version"] == "2025-06-18"
        if message["method"] == "notifications/initialized":
            return Response(status=202)
        if message["method"] == "tools/list":
            if not message["params"].get("cursor"):
                return response(message, {"tools": [{"name": "search_nodes"}], "nextCursor": "page2"})
            return response(message, {"tools": [{"name": "get_node_types"}]})
        return response(message, {"content": [{"type": "text", "text": '{"definitions":"TypeScript source"}'}]})
    session = Session(handler)
    with NativeMCPClient("https://example.test/mcp-server/http", "synthetic-native-secret", session=session) as client:
        assert [t["name"] for t in client.list_tools()] == ["search_nodes", "get_node_types"]
        assert structured_result(client.call_tool("get_node_types", {"nodeIds": ["demo"]}))["definitions"] == "TypeScript source"
        assert all(call[1]["json"]["method"] != "execute_workflow" for call in session.calls)
    assert len(session.calls) == 5


def test_sse_handles_notifications_multiline_and_split_chunks():
    content = b': heartbeat\n\ndata: {"jsonrpc":"2.0","method":"notifications/message"}\n\ndata: {"jsonrpc":"2.0",\ndata: "id":1,"result":{"tools":[]}}\n\n'
    session = Session(lambda *_: Response(headers={"Content-Type": "text/event-stream"}, chunks=[content[i:i+3] for i in range(0, len(content), 3)]))
    client = NativeMCPClient("https://example.test/mcp", None, session=session)
    assert client._post("tools/list") == {"tools": []}


def test_sse_without_newline_is_bounded_by_size_and_deadline(monkeypatch):
    session = Session(lambda *_: Response(headers={"Content-Type": "text/event-stream"}, chunks=(b'x' * 1024 for _ in range(8193))))
    client = NativeMCPClient("https://example.test/mcp", None, session=session)
    with pytest.raises(NativeMCPError) as error:
        client._post("tools/list")
    assert error.value.status == "response_limit"
    ticks = iter([0, 0, 0.5, 2])
    monkeypatch.setattr("common.native_mcp.time.monotonic", lambda: next(ticks))
    session = Session(lambda *_: Response(headers={"Content-Type": "text/event-stream"}, chunks=[b'no-newline', b'also-no-newline']))
    with pytest.raises(NativeMCPError) as error:
        NativeMCPClient("https://example.test/mcp", None, timeout=1, session=session)._post("tools/list")
    assert error.value.status == "timeout"


@pytest.mark.parametrize("status,state", [(401,"unauthenticated"),(403,"forbidden"),(404,"unavailable"),(302,"redirect_refused"),(500,"http_error")])
def test_native_status_errors_never_echo_auth_or_body(status, state):
    session = Session(lambda *_: Response({"token": "synthetic-do-not-echo"}, status=status))
    client = NativeMCPClient("https://example.test/mcp", "synthetic-do-not-echo", session=session)
    with pytest.raises(NativeMCPError) as error:
        client.initialize()
    assert error.value.status == state
    assert "synthetic-do-not-echo" not in str(error.value)
    assert len(session.calls) == 1
    assert session.calls[0][1]["allow_redirects"] is False


def test_native_timeout_no_retry_and_explicit_cancel():
    def timeout(*_):
        raise requests.Timeout("synthetic-token-must-not-leak")
    session = Session(timeout)
    with pytest.raises(NativeMCPError) as error:
        NativeMCPClient("https://example.test/mcp", "secret", session=session).initialize()
    assert "synthetic-token" not in str(error.value)
    assert len(session.calls) == 1
    def interrupt(message, _):
        if message["method"] == "initialize":
            raise KeyboardInterrupt()
        assert message["method"] == "notifications/cancelled"
        assert message["params"]["requestId"] == 1
        return Response(status=202)
    session = Session(interrupt)
    with pytest.raises(KeyboardInterrupt):
        NativeMCPClient("https://example.test/mcp", None, session=session).initialize()
    assert len(session.calls) == 2


def test_native_invalid_handshake_and_incomplete_catalogue():
    client = NativeMCPClient("https://example.test/mcp", None, session=Session(lambda m, _: response(m, {"serverInfo": {}})))
    with pytest.raises(NativeMCPError, match="Handshake"):
        client.initialize()
    client._protocol = "2025-06-18"
    client._session = Session(lambda m, _: response(m, {"tools": [], "nextCursor": "again"}))
    with pytest.raises(NativeMCPError) as error:
        client.list_tools()
    assert error.value.status == "incomplete"
    assert client._tools is None


def test_readonly_and_cross_connection_guard_happen_before_request():
    session = Session(lambda *_: pytest.fail("must not request"))
    client = NativeMCPClient("https://example.test/mcp", None, session=session)
    with pytest.raises(NativeMCPError, match="somente ferramentas"):
        client.call_tool("execute_workflow")
    with pytest.raises(NativeMCPError, match="identidade"):
        client.call_tool("get_node_types", {}, cross_connection_ids=True)
    client._tools = [{"name":"search_nodes", "annotations":{"readOnlyHint":False}}]
    with pytest.raises(NativeMCPError, match="não somente leitura"):
        client.call_tool("search_nodes")


def test_identity_requires_actor_bound_evidence_and_compares_every_field():
    visible = {"authority":"same-host", "personal_project_id":"visible-personal"}
    assert compare_identity(visible, visible)["status"] == "unverified"
    rest = {"actor_bound":True,"authority":"instance-a","subject":"user-a","personal_project_id":"personal-a"}
    native = {**rest,"personal_project_id":"personal-b"}
    assert compare_identity(rest, native)["status"] == "mismatch"
    native = {**rest,"subject":"user-b"}
    report = compare_identity(rest, native)
    assert not report["cross_id_reuse_allowed"]
    assert report["rest_operations_allowed"]
    with pytest.raises(NativeMCPError):
        require_matching_identity(report)
    assert compare_identity(rest, rest)["status"] == "verified"
    require_matching_identity(compare_identity(rest, rest))


def test_native_secrets_and_namespaces_are_profile_and_root_isolated(project, monkeypatch):
    set_project_credentials(project, profile="a", api_key="REST-ONLY", secrets={"nativeMcpUrl":"https://example.test/mcp", "nativeMcpToken":"NATIVE-A"})
    set_project_credentials(project, profile="b", secrets={"nativeMcpUrl":"https://example.test/mcp", "nativeMcpToken":"NATIVE-B"})
    a = native_connection(project, "a")
    b = native_connection(project, "b")
    assert a.token == "NATIVE-A" and b.token == "NATIVE-B"
    assert a.namespace != b.namespace
    assert "NATIVE-A" not in repr(a)
    monkeypatch.setenv("N8N_MCP_TOKEN", "NATIVE-OVERRIDE")
    assert native_connection(project, "a").namespace != a.namespace
    monkeypatch.delenv("N8N_MCP_TOKEN")
    set_project_credentials(project, profile="b", secrets={"nativeMcpToken":""})
    with pytest.raises(NativeMCPError) as error:
        NativeMCPClient.from_profile(project, profile="b")
    assert error.value.status == "authentication_required"
    write_mode(project, local_only=True)
    with pytest.raises(SystemExit, match="local-only"):
        NativeMCPClient.from_profile(project, profile="a")


def test_doctor_offline_real_handshake_and_no_secrets(project, tmp_path, monkeypatch):
    from common.project_config import load_secret_store, save_secret_store, secret_store_lock
    legacy_host = "https://user:password@example.test/?api_key=secret"
    with pytest.raises(ValueError, match="sem usuário, senha"):  # o gravador recusa host com credenciais
        set_project_credentials(project, profile="a", host=legacy_host, api_key="REST-TOKEN")
    set_project_credentials(project, profile="a", api_key="REST-TOKEN", secrets={"nativeMcpUrl":"https://example.test/mcp", "nativeMcpToken":"NATIVE-TOKEN"})
    with secret_store_lock():  # registro como uma versão antiga o gravava
        store = load_secret_store()
        store["projects"]["consumer-id"]["profiles"]["a"]["host"] = legacy_host
        save_secret_store(store)
    monkeypatch.setattr(doctor, "build_client", lambda *_: pytest.fail("offline must not build online client"))
    monkeypatch.setattr(NativeMCPClient, "from_profile", lambda *_a, **_kw: pytest.fail("offline must not connect native"))
    data = doctor.diagnose(project, home=tmp_path / "home")
    assert data["offline"]
    assert data["local_mcp"]["status"] == "ok"
    assert "project_doctor" in data["local_mcp"]["tools"]
    assert data["connection"]["api_key_present"] is True
    dumped = json.dumps(data)
    assert all(secret not in dumped for secret in ("REST-TOKEN","NATIVE-TOKEN","password","api_key=secret"))
    assert not (tmp_path / "home").exists()
    assert data["identity"]["status"] == "unverified"


def test_doctor_invalid_root_identity_and_local_only(project, tmp_path, monkeypatch):
    assert doctor.diagnose(tmp_path / "missing")["project"]["status"] == "invalid_root"
    assert doctor.diagnose(project, expected_project_id="different")["project"]["status"] == "invalid_root"
    write_mode(project, local_only=True)
    monkeypatch.setattr(doctor, "build_client", lambda *_: pytest.fail("local-only must block before build client"))
    report = doctor.diagnose(project, online=True, native=True, home=tmp_path / "home")
    assert report["rest"]["status"] == report["native"]["status"] == "blocked_local_only"


def test_local_handshake_invalid_output_timeout_and_divergent_install(project, tmp_path, monkeypatch):
    assert doctor.local_handshake([sys.executable,"-c","print('not-json')"],project)["status"] == "invalid_handshake"
    assert doctor.local_handshake([sys.executable,"-c","import time; time.sleep(10)"],project,timeout=0.05)["status"] == "timeout"
    executable = tmp_path / "old-n8n-agent"
    executable.write_text("#!/wrong/python\n")
    monkeypatch.setattr(doctor.shutil,"which",lambda _:str(executable))
    assert doctor.installation_report()["status"] == "divergent"
    monkeypatch.setattr(doctor,"local_handshake",lambda cmd,*_a,**_kw:{"status":"ok","tools":["old"] if cmd[0]==str(executable) else ["new"],"tools_count":1})
    report = doctor.diagnose(project,home=tmp_path/'home')
    assert report['installation']['status']=='divergent'
    assert report['path_mcp']['n8n-agent']['matches_runtime_tools'] is False


def test_direct_url_metadata_removes_userinfo_query_fragment(monkeypatch):
    class Distribution:
        version = "0.1.0"
        entry_points = []
        def read_text(self,_): return json.dumps({'url':'https://login:synthetic-private-token@example.test/repo.zip?token=other#auth'})
        def locate_file(self,_): return Path('/temporary/venv')
    monkeypatch.setattr(doctor.metadata,"distribution",lambda _:Distribution())
    result = doctor._distribution('n8n-agent-mcp')
    assert result['origin']=='https://example.test/repo.zip'
    assert 'synthetic-private-token' not in json.dumps(result)


def test_safe_url_never_shows_the_host_of_a_forged_url():
    from common.native_mcp import safe_url
    for forged in ("https://evil.test\\@acme.test/mcp-server/http", "https://acme.test /mcp", "https://acme.test\x1b[2J/mcp"):
        assert safe_url(forged) == "<invalid-url>"  # um parser leria acme.test; o cliente HTTP, outro servidor
        with pytest.raises(NativeMCPError) as error:
            NativeMCPClient(forged, "synthetic-native-secret")
        assert error.value.status == "invalid_configuration"
    assert safe_url("https://login:synthetic-password@acme.test/mcp?token=x") == "https://acme.test/mcp"


def test_doctor_cli_mcp_parity_without_online(project, tmp_path):
    env=os.environ.copy();env['N8N_AGENT_ROOT']=str(project)
    cli=subprocess.run([sys.executable,'-m','n8n_agent.cli','doctor','--root',str(project),'--format','json'],cwd=project,env=env,text=True,capture_output=True,timeout=30)
    assert cli.returncode==0,cli.stderr
    request={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'project_doctor','arguments':{}}}
    mcp=subprocess.run([sys.executable,'-m','mcp_server'],cwd=project,env=env,input=json.dumps(request)+'\n',text=True,capture_output=True,timeout=30)
    assert mcp.returncode==0,mcp.stderr
    left=json.loads(cli.stdout); right=json.loads(json.loads(mcp.stdout)['result']['content'][0]['text'])
    for field in ('offline','identity','connection','local_mcp','rest','native'):
        assert left[field]==right[field]


def test_personal_alias_evidence_and_context_mismatch_without_claiming_same_account():
    from common.native_mcp import rest_personal_project_evidence, compare_personal_project_access
    class Rest:
        host='https://example.test'
        def get(self,path,params):
            assert path=='/projects/personal/folders'
            assert json.loads(params['select'])==['id','project']
            return {'data':[{'homeProject':{'type':'personal','id':'rest-personal'}}]}
    evidence=rest_personal_project_evidence(Rest())
    assert evidence['actor_bound'] is True
    different={'data':[{'id':'native-personal','type':'personal'}],'count':1}
    result=compare_personal_project_access(evidence,different,native_authority='https://example.test')
    assert result['status']=='mismatch' and result['kind']=='project_context'
    assert result['rest_operations_allowed'] and not result['cross_id_reuse_allowed']
    same={'data':[{'id':'rest-personal','type':'personal'}],'count':1}
    assert compare_personal_project_access(evidence,same,native_authority='https://example.test')['status']=='unverified'
    assert compare_personal_project_access(evidence,{**different,'count':2},native_authority='https://example.test')['status']=='unverified'
    assert compare_personal_project_access(evidence,different,native_authority='https://other.test')['status']=='unverified'
    class Forbidden(Rest):
        def get(self,*_a,**_kw): raise PermissionError('synthetic-token')
    assert rest_personal_project_evidence(Forbidden()) is None


def test_doctor_rest_remains_available_when_optional_native_forbidden(project,tmp_path,monkeypatch):
    monkeypatch.setattr(doctor,'build_client',lambda _:object())
    monkeypatch.setattr(doctor,'discover_capabilities',lambda *_a,**_kw:{'status':'supported'})
    monkeypatch.setattr(doctor,'rest_personal_project_evidence',lambda *_:None)
    def denied(*_a,**_kw): raise NativeMCPError('forbidden','MCP 403: scopes/permissão/licença')
    monkeypatch.setattr(NativeMCPClient,'from_profile',denied)
    report=doctor.diagnose(project,online=True,native=True,home=tmp_path/'home')
    assert report['rest']['status']=='supported'
    assert report['native']['status']=='forbidden'
    assert report['identity']['status']=='unverified'
    assert report['identity']['rest_operations_allowed']


def test_doctor_local_probe_budget_reports_partial(project,tmp_path,monkeypatch):
    ticks=iter([0,20,20])
    monkeypatch.setattr(doctor.time,'monotonic',lambda:next(ticks))
    monkeypatch.setattr(doctor,'local_handshake',lambda *_a,**_kw:{'status':'timeout'})
    report=doctor.diagnose(project,home=tmp_path/'home',timeout=1)
    assert report['partial'] is True
    assert all(item['status']=='not_run_budget' for item in report['path_mcp'].values())


def test_native_streamable_http_against_disposable_local_mock():
    from http.server import BaseHTTPRequestHandler,HTTPServer
    from threading import Thread
    calls=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_): pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((body['method'],dict(self.headers)))
            assert self.headers['Authorization']=='Bearer synthetic-local-native'
            if body['method']=='notifications/initialized':
                self.send_response(202);self.send_header('Content-Length','0');self.end_headers();return
            if body['method']=='initialize':
                result={'protocolVersion':'2025-06-18','serverInfo':{'name':'disposable-local-mock','version':'1'}}
                data=json.dumps({'jsonrpc':'2.0','id':body['id'],'result':result}).encode()
                kind='application/json'
            else:
                assert self.headers['Mcp-Session-Id']=='mock-session'
                assert self.headers['MCP-Protocol-Version']=='2025-06-18'
                result={'tools':[{'name':'search_nodes','annotations':{'readOnlyHint':True}}]}
                data=('data: '+json.dumps({'jsonrpc':'2.0','id':body['id'],'result':result})+'\n\n').encode()
                kind='text/event-stream'
            self.send_response(200);self.send_header('Content-Type',kind);self.send_header('Mcp-Session-Id','mock-session');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    server=HTTPServer(('127.0.0.1',0),Handler)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with NativeMCPClient(f'http://127.0.0.1:{server.server_port}/mcp','synthetic-local-native',timeout=2) as client:
            assert client.list_tools()[0]['name']=='search_nodes'
        assert [method for method,_ in calls]==['initialize','notifications/initialized','tools/list']
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)


def test_invalid_personal_store_does_not_misdiagnose_project_root(project,tmp_path):
    from common.project_config import secret_store_path
    path=secret_store_path();path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text('{invalid-personal-store')
    report=doctor.diagnose(project,home=tmp_path/'home')
    assert report['project']['status']=='ok'
    assert report['connection']['status']=='invalid_configuration'
    assert report['local_mcp']['status']=='ok'
    with pytest.raises(NativeMCPError) as error:
        NativeMCPClient.from_profile(project)
    assert error.value.status=='invalid_configuration'
