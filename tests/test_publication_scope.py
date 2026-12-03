"""Workflow source selection applies before publication and tag side effects."""
from __future__ import annotations

import copy
import json
import socket
from pathlib import Path

import pytest

from common.api import N8nApiError, ServerError
from n8n_cloud import activate, create, publish, push, tags
from n8n_cloud.workflow_write import publication
import mcp_server


class ScopeServer:
    host = 'https://publication-scope.invalid'
    api_key = 'synthetic-only'

    def __init__(self):
        self.calls = []
        self.workflows = {}
        self.tags = {}
        self.associations = {}
        self.detail_changes = {}
        self.after_save_project = None
        self.fail_publish = False
        self.incomplete_catalog = False
        for identity, project, folder, archived in [('inside', 'p1', 'f1', False), ('outside', 'p2', 'f2', False), ('archived', 'p1', 'f1', True)]:
            self.workflows[identity] = {'id': identity, 'name': identity, 'projectId': project,
                'parentFolder': {'id': folder}, 'isArchived': archived, 'active': True,
                'versionId': 'v1', 'activeVersionId': 'v1', 'nodes': [], 'connections': {}, 'settings': {}}

    def get(self, endpoint, **kwargs):
        self.calls.append(('GET', endpoint, copy.deepcopy(kwargs)))
        if endpoint == '/discover':
            return {'data': {'scopes': [], 'specUrl': '/api/v1/openapi.json', 'resources': {'workflow': {'endpoints': [
                {'method': method, 'path': path} for method, path in [
                    ('POST', '/workflows/{id}/publish'), ('POST', '/workflows/{id}/unpublish'),
                    ('PUT', '/workflows/{id}'), ('POST', '/workflows')]]}}}}
        if endpoint == '/openapi.json':
            return {'paths': {'/workflows/{id}': {'put': {'parameters': [{'name': 'publishIfActive', 'in': 'query'}]}}}}
        if endpoint == '/workflows':
            if self.incomplete_catalog:
                raise ServerError('synthetic unavailable')
            project = kwargs.get('params', {}).get('projectId')
            return {'data': [copy.deepcopy(w) for w in self.workflows.values() if not project or w['projectId'] == project], 'nextCursor': None}
        if endpoint == '/projects/p1/folders':
            return {'data': [{'id': 'f1', 'name': 'Selected', 'parentFolderId': None},
                             {'id': 'f2', 'name': 'Other', 'parentFolderId': None}], 'count': 2}
        if endpoint == '/tags':
            return {'data': list(self.tags.values()), 'nextCursor': None}
        if endpoint.endswith('/tags'):
            return copy.deepcopy(self.associations.get(endpoint, []))
        identity = endpoint.split('/')[-1]
        result = copy.deepcopy(self.workflows[identity])
        result.update(copy.deepcopy(self.detail_changes))
        return result

    def post(self, endpoint, **kwargs):
        self.calls.append(('POST', endpoint, copy.deepcopy(kwargs)))
        if endpoint == '/tags':
            tag = {'id': 't' + str(len(self.tags) + 1), 'name': kwargs['json']['name']}
            self.tags[tag['id']] = tag
            return copy.deepcopy(tag)
        if endpoint == '/workflows':
            workflow = copy.deepcopy(kwargs['json'])
            workflow.update(id='created', active=False, versionId='v1', activeVersionId=None,
                            parentFolder=None, isArchived=False)
            self.workflows['created'] = workflow
            return copy.deepcopy(workflow)
        workflow = self.workflows[endpoint.split('/')[2]]
        workflow['activeVersionId'] = None if endpoint.endswith('/unpublish') else workflow['versionId']
        if self.fail_publish:
            raise ServerError('response lost', ambiguous=True)
        return copy.deepcopy(workflow)

    def put(self, endpoint, **kwargs):
        self.calls.append(('PUT', endpoint, copy.deepcopy(kwargs)))
        if endpoint.endswith('/tags'):
            self.associations[endpoint] = copy.deepcopy(kwargs['json'])
            return copy.deepcopy(kwargs['json'])
        workflow = self.workflows[endpoint.split('/')[-1]]
        workflow.update(copy.deepcopy(kwargs['json']), versionId='v2')
        if self.after_save_project:
            workflow['projectId'] = self.after_save_project
        return copy.deepcopy(workflow)

    @property
    def mutations(self):
        return [call for call in self.calls if call[0] != 'GET']


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'consumer'
    root.mkdir()
    (root / 'n8n-agent.json').write_text(json.dumps({'id': 'source-review', 'activeProfile': 'dev',
        'profiles': {'dev': {'remote': {'projectId': 'p1', 'archived': 'exclude'}},
                     'other': {'remote': {'projectId': 'p2'}}}}))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: pytest.fail('Network forbidden'))
    return root


def args(module, project, *extra, profile='dev'):
    return module.build_parser().parse_args(['--root', str(project), '--profile', profile, *extra])


def configure(project, **remote):
    config = json.loads((project / 'n8n-agent.json').read_text())
    config['profiles']['dev']['remote'].update(remote)
    (project / 'n8n-agent.json').write_text(json.dumps(config))


OPERATIONS = [(publish, ('inside',)), (publish, ('inside', '--unpublish')),
              (activate, ('--workflow', 'inside', '--on')), (activate, ('--workflow', 'inside', '--off')),
              (tags, ('--apply', 'inside', 'Missing')), (tags, ('--clear', 'inside'))]


@pytest.mark.parametrize('module,extra', OPERATIONS)
@pytest.mark.parametrize('restriction', ['project', 'folder', 'archive'])
def test_workflow_mutations_reject_sources_before_any_side_effect(project, monkeypatch, module, extra, restriction):
    server = ScopeServer()
    if restriction == 'project': configure(project, projectId='p2')
    elif restriction == 'folder': configure(project, folderId='f2', recursive=False)
    else: configure(project, archived='only')
    monkeypatch.setattr(module, 'build_client', lambda _: server)
    with pytest.raises(ValueError, match='ID não pertence'):
        module.collect_payload(args(module, project, *extra))
    assert not server.mutations and not server.tags
    assert not any(endpoint == '/tags' for _, endpoint, _ in server.calls)


@pytest.mark.parametrize('module,extra', OPERATIONS)
@pytest.mark.parametrize('changed', ['project', 'folder', 'archive'])
def test_catalogue_to_detail_race_blocks_before_mutation(project, monkeypatch, module, extra, changed):
    server = ScopeServer()
    server.detail_changes = {'projectId': 'p2'} if changed == 'project' else {'parentFolder': {'id': 'f2'}} if changed == 'folder' else {'isArchived': True}
    monkeypatch.setattr(module, 'build_client', lambda _: server)
    with pytest.raises(ValueError, match='Projeto|Pasta|Arquivamento'):
        module.collect_payload(args(module, project, *extra))
    assert not server.mutations and not server.tags


@pytest.mark.parametrize('module,extra', OPERATIONS)
def test_selected_workflow_mutation_still_succeeds(project, monkeypatch, module, extra):
    server = ScopeServer()
    monkeypatch.setattr(module, 'build_client', lambda _: server)
    result = module.collect_payload(args(module, project, *extra))
    assert result.get('publication_confirmed', result.get('ok')) is True
    assert server.mutations
    if module is tags and '--apply' in extra:
        assert server.mutations[-1][2]['json'] == [{'id': 't1'}]


@pytest.mark.parametrize('module,extra', [(publish, ('outside',)), (activate, ('--workflow', 'outside', '--on')), (tags, ('--clear', 'outside'))])
def test_explicit_profile_and_source_override_are_respected(project, monkeypatch, module, extra):
    server = ScopeServer()
    monkeypatch.setattr(module, 'build_client', lambda _: server)
    result = module.collect_payload(args(module, project, *extra, profile='other'))
    assert result.get('publication_confirmed', result.get('ok')) is True
    result = module.collect_payload(args(module, project, *extra, '--remote-project-id', 'p2'))
    assert result.get('publication_confirmed', result.get('ok')) is True


@pytest.mark.parametrize('module,extra', [(publish, ('archived',)), (activate, ('--workflow', 'archived', '--off')), (tags, ('--clear', 'archived'))])
def test_archived_override_is_explicit(project, monkeypatch, module, extra):
    server = ScopeServer()
    monkeypatch.setattr(module, 'build_client', lambda _: server)
    with pytest.raises(ValueError): module.collect_payload(args(module, project, *extra))
    assert not server.mutations
    result = module.collect_payload(args(module, project, *extra, '--remote-folder-id', 'f1', '--no-recursive', '--archived', 'only'))
    assert result.get('publication_confirmed', result.get('ok')) is True


def test_publication_reconciles_lost_response_once_after_source_guard(project):
    server = ScopeServer()
    server.fail_publish = True
    result = publication(server, 'inside', publish=False, root=project, profile='dev')
    assert result['publication_confirmed'] and result['state'] == 'verified' and result['error']
    assert len(server.mutations) == 1
    assert server.calls[-1][1] == '/workflows/inside'


def test_activate_list_active_obeys_source_selection_and_complete_catalogue(project, monkeypatch):
    server = ScopeServer()
    monkeypatch.setattr(activate, 'build_client', lambda _: server)
    result = activate.collect_payload(args(activate, project, '--list-active'))
    assert [w['id'] for w in result['active']] == ['inside']
    assert result['total'] == 1 and not server.mutations
    server.incomplete_catalog = True
    with pytest.raises(N8nApiError): activate.collect_payload(args(activate, project, '--list-active'))


@pytest.mark.parametrize('change_after_save', [None, 'p2'])
def test_push_activate_after_revalidates_source_and_preserves_saved_draft(project, monkeypatch, change_after_save):
    server = ScopeServer()
    server.after_save_project = change_after_save
    monkeypatch.setattr(push, 'build_client', lambda _: server)
    local = project / 'edit.json'
    data = copy.deepcopy(server.workflows['inside'])
    data['name'] = 'Edited draft'
    local.write_text(json.dumps(data))
    result = push.collect_payload(args(push, project, str(local), '--force', '--no-validate', '--activate-after'))
    assert result['pushed'] and server.workflows['inside']['name'] == 'Edited draft'
    if change_after_save:
        assert result['partial'] and not result['activated']
        assert result['publish_result']['state'] == 'not_attempted'
        assert [call[0] for call in server.mutations] == ['PUT']
    else:
        assert result['activated'] and not result['partial']
        assert [call[0] for call in server.mutations] == ['PUT', 'POST']


def test_create_activate_after_keeps_explicit_new_destination_outside_source_profile(project, monkeypatch):
    server = ScopeServer()
    monkeypatch.setattr(create, 'build_client', lambda _: server)
    local = project / 'new.json'
    local.write_text(json.dumps({'name': 'New explicit destination', 'nodes': [], 'connections': {}, 'settings': {}}))
    result = create.collect_payload(args(create, project, str(local), '--project-id', 'p2', '--no-validate', '--activate-after'))
    assert result['created'] and result['activated'] and not result['partial']
    assert server.workflows['created']['projectId'] == 'p2'
    assert [call[1] for call in server.mutations] == ['/workflows', '/workflows/created/publish']


@pytest.mark.parametrize('operation', ['publish', 'unpublish', 'apply', 'clear'])
def test_mcp_and_cli_share_guards_and_explicit_source_flags(project, monkeypatch, operation):
    server = ScopeServer()
    module = publish if operation in {'publish', 'unpublish'} else tags
    tool_name = 'n8n_cloud_publish' if module is publish else 'n8n_cloud_tags'
    monkeypatch.setattr(module, 'build_client', lambda _: server)
    def run(script, tool_args, command):
        assert script == 'n8n_cloud/' + module.__name__.split('.')[-1] + '.py'
        return json.dumps(module.collect_payload(module.build_parser().parse_args(['--root', str(project), *command])))
    monkeypatch.setattr(mcp_server, '_run_script', run)
    parameters = {'workflow_id': 'outside', 'profile': 'dev'}
    if module is publish: parameters['unpublish'] = operation == 'unpublish'
    else: parameters.update(action=operation, names=['Missing'])
    with pytest.raises(ValueError, match='ID não pertence'):
        mcp_server.TOOLS[tool_name].handler(parameters)
    assert not server.mutations
    parameters.update(remote_project_id='p2', archived='include', recursive=False)
    response = json.loads(mcp_server.TOOLS[tool_name].handler(parameters))
    assert response.get('publication_confirmed', response.get('ok')) is True
    assert {'remote_project_id', 'remote_folder_id', 'recursive', 'archived'} <= set(mcp_server.TOOLS[tool_name].input_schema['properties'])


@pytest.mark.parametrize('module,extra', OPERATIONS)
@pytest.mark.parametrize('observed_id', [None, 'different-workflow'])
def test_detail_must_confirm_selected_workflow_identity(project, monkeypatch, module, extra, observed_id):
    server = ScopeServer()
    server.detail_changes = {'id': observed_id}
    monkeypatch.setattr(module, 'build_client', lambda _: server)
    with pytest.raises(ValueError, match='did not confirm'):
        module.collect_payload(args(module, project, *extra))
    assert not server.mutations and not server.tags
