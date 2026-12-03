"""Session-only isolation must cover direct handlers as well as CLI wrappers."""
import importlib
import json
import os

import pytest


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.delenv('N8N_AGENT_LOCAL_ONLY', raising=False)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    project = tmp_path / 'consumer'
    project.mkdir()
    (project / 'n8n-agent.json').write_text(json.dumps({'id': 'session-consumer', 'profiles': {'default': {}}}))
    mcp = importlib.import_module('mcp_server')
    monkeypatch.setattr(mcp, 'PROJECT_ROOT', project)
    monkeypatch.setattr(mcp, '_SESSION_LOCAL_ONLY', False)
    monkeypatch.setattr(mcp, '_SESSION_LOCAL_ONLY_REASON', '')
    return mcp


def call(server, name, **arguments):
    return server._handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                           'params': {'name': name, 'arguments': arguments}})['result']


def test_session_local_only_blocks_native_catalogue_before_connection(server, monkeypatch):
    from common.native_mcp import NativeMCPClient
    def forbidden(*args, **kwargs):
        pytest.fail('Session local-only attempted a native connection')
    monkeypatch.setattr(NativeMCPClient, 'from_profile', forbidden)
    assert not call(server, 'project_mode_set', mode='local-only', scope='session')['isError']
    result = call(server, 'n8n_nodes_search', query='http', native=True)
    assert result['isError']
    assert 'local-only' in result['content'][0]['text']
    assert 'N8N_AGENT_LOCAL_ONLY' not in os.environ
    # An invalid call must leave the MCP session alive and local reads available.
    assert not call(server, 'project_config_read')['isError']
    mode = call(server, 'project_mode_read')['content'][0]['text']
    assert 'session_local_only: true' in mode and 'env_local_only: false' in mode


def test_session_local_only_keeps_doctor_offline_and_can_be_cleared(server, monkeypatch):
    from n8n_project import doctor
    def forbidden(*args, **kwargs):
        pytest.fail('Session local-only attempted a REST connection')
    monkeypatch.setattr(doctor, 'build_client', forbidden)
    monkeypatch.setattr(doctor, 'local_handshake', lambda *a, **kw: {'status': 'ok', 'tools': []})
    call(server, 'project_mode_set', mode='local-only', scope='session')
    result = call(server, 'project_doctor', online=True, native=True)
    assert not result['isError']
    report = json.loads(result['content'][0]['text'])
    assert report['rest']['status'] == 'blocked_local_only'
    assert report['native']['status'] == 'blocked_local_only'
    assert 'N8N_AGENT_LOCAL_ONLY' not in os.environ
    cleared = call(server, 'project_mode_set', mode='cloud-ok', scope='session')
    assert not cleared['isError']
    assert 'effective_local_only: false' in cleared['content'][0]['text']


def test_session_guard_restores_existing_environment_on_handler_error(server, monkeypatch):
    monkeypatch.setenv('N8N_AGENT_LOCAL_ONLY', 'false')
    call(server, 'project_mode_set', mode='local-only', scope='session')
    result = call(server, 'n8n_nodes_describe', native=True)
    assert result['isError']
    assert os.environ['N8N_AGENT_LOCAL_ONLY'] == 'false'
