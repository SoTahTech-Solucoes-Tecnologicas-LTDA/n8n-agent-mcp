from __future__ import annotations
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
import pytest

from common.native_mcp import NativeMCPError
from common.project_mode import write_mode
from n8n_nodes.catalog import CatalogError,NodeCatalog,parse_search
from n8n_nodes.schema import parse_typescript,resolve_parameters
from n8n_nodes.scaffold import scaffold
from n8n_local import connect,remove_node,format as local_format

HTTP='n8n-nodes-base.httpRequest'
GLOBALS='n8n-nodes-globals.globalConstants'
MANUAL='n8n-nodes-base.manualTrigger'
TEXT='''# TypeScript Type Definitions
## n8n-nodes-base.httpRequest (v45)
```typescript
export interface HttpRequestV45Params {
  /** Method
   * @default GET
   */
  method?: 'GET' | 'POST' | Expression<string>;
  /** URL to contact */
  url: string | Expression<string>;
  /** Enable body
   * @default false
   */
  sendBody?: boolean | Expression<boolean>;
  /** Body required when enabled
   * @displayOptions.show { sendBody: [true] }
   * @required when the displayOptions conditions above match
   */
  body?: string | Expression<string>;
  /** Options
   * @default {}
   */
  options?: {
    /** @default 10000 */
    timeout?: number;
  };
}
interface HttpRequestV45NodeBase { type: 'n8n-nodes-base.httpRequest'; version: 4.5; }
```
'''


def search_text(node_type=HTTP,version=4.5):
    return f'## "http request"\n\n- {node_type}\n  Display Name: HTTP Request\n  Version: {version}\n  Description: Requests\n'


@pytest.fixture
def project(tmp_path,monkeypatch):
    monkeypatch.setenv('XDG_CACHE_HOME',str(tmp_path/'cache'))
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    for key in ('N8N_AGENT_ROOT','N8N_AGENT_LOCAL_ONLY','N8N_MCP_TOKEN','N8N_MCP_URL','N8N_API_KEY'):
        monkeypatch.delenv(key,raising=False)
    root=tmp_path/'project';root.mkdir()
    (root/'n8n-agent.json').write_text(json.dumps({'version':1,'id':'catalog-test','workflowsDir':'flows'}))
    (root/'flows').mkdir()
    (root/'flows/demo.json').write_text(json.dumps({'name':'Demo','settings':{},'nodes':[],'connections':{}}))
    return root


@pytest.fixture
def snapshot(project,tmp_path):
    nodes=[{'name':MANUAL,'displayName':'Manual Trigger','version':1,'properties':[]},
           {'name':GLOBALS,'displayName':'Globals','version':1,'properties':[], 'credentials':[{'name':'globalConstantsApi','required':True}], 'package':{'name':'n8n-nodes-globals','version':'1.0-fixture','state':'loaded'}},
           {'name':HTTP,'displayName':'HTTP Request','version':[4,4.5], 'properties':[
             {'name':'method','type':'options','default':'GET','options':[{'name':'GET','value':'GET'},{'name':'POST','value':'POST'}]},
             {'name':'url','type':'string','required':True,'default':''},
             {'name':'sendBody','type':'boolean','default':False},
             {'name':'body','type':'string','required':True,'displayOptions':{'show':{'sendBody':[True]}}}]}]
    data={'format':'n8n-agent-node-catalog/v1','provenance':{'source':'authorized-test-fixture','capturedAt':datetime.now(timezone.utc).isoformat(),'instance':'https://fixture.test','serverVersion':'2.50.6-fixture'},'complete':False,'nodes':nodes}
    path=project/'catalog.json';path.write_text(json.dumps(data));return path  # catalog_file fica confinado ao projeto


class Native:
    namespace='synthetic-auth-a'
    def __init__(self):self.calls=[];self.loaded=True;self.version='1';self.text=TEXT;self.search_node=HTTP;self.node_version=4.5
    def initialize(self):return {'protocolVersion':'2025-06-18','serverInfo':{'name':'native-fixture','version':self.version}}
    def close(self):pass
    def call_tool(self,name,args,**kwargs):
        self.calls.append((name,args,kwargs))
        if name=='search_nodes':return {'structuredContent':{'results':search_text(self.search_node,self.node_version) if self.loaded else 'No matching nodes found.'}}
        if name=='get_node_types':
            assert isinstance(args['nodeIds'][0],dict)
            return {'structuredContent':{'definitions':self.text}}
        if name=='validate_node_config':return {'structuredContent':{'valid':True,'results':[{'valid':True}]}}
        if name=='list_credentials':return {'structuredContent':{'credentials':[{'id':'native-credential','name':'Native Ref','type':'demoApi'}],'count':1}}
        if name=='explore_node_resources':
            if kwargs.get('cross_connection_ids'):raise NativeMCPError('identity_mismatch','cross identity blocked')
            return {'structuredContent':{'results':[{'name':'Option','value':'safe-option'}],'paginationToken':'next-page'}}
        raise AssertionError(name)


def test_real_search_text_and_registry_tier_are_distinguished():
    text=search_text()+ '\n## Verified community nodes (not installed on this instance)\n\n'+search_text(GLOBALS,1)
    data={n['name']:n for n in parse_search(text)}
    assert data[HTTP]['availability']=='loaded_observed'
    assert data[GLOBALS]['availability']=='registry_available'
    assert data[HTTP]['version']==4.5


def test_typescript_defaults_required_conditions_nested_and_version_authority():
    schema=parse_typescript(TEXT,HTTP,version=4.5)
    params,pending=resolve_parameters(schema,{'url':'https://example.test'})
    assert pending==[]
    assert params=={'method':'GET','url':'https://example.test','sendBody':False,'options':{'timeout':10000}}
    assert any('body' in p for p in resolve_parameters(schema,{'url':'https://example.test','sendBody':True})[1])
    assert any('url' in p for p in resolve_parameters(schema,{})[1])
    assert parse_typescript(TEXT.replace('(v45)','(v10)'),HTTP,version=10)['version']==10
    assert parse_typescript(TEXT,HTTP)['version'] is None


def test_discriminator_variants_never_choose_unrequested_business_branch():
    definitions="export type DemoGetConfig = { resource: 'row'; operation: 'get'; rowId: string; };\nexport type DemoInsertConfig = { resource: 'row'; operation: 'insert'; value: string; };"
    ambiguous=parse_typescript(definitions,'demo.node',version=1)
    assert not ambiguous['schema_complete']
    selected=parse_typescript(definitions,'demo.node',version=1,selectors={'resource':'row','operation':'get'})
    params,pending=resolve_parameters(selected,{'rowId':'id'})
    assert params=={'resource':'row','operation':'get','rowId':'id'} and not pending
    assert not parse_typescript('export interface XParams extends Imported { value?: string; }','demo.node',version=1)['schema_complete']


def test_native_cache_auth_version_ttl_refresh_and_package_reload(project,monkeypatch):
    native=Native()
    with NodeCatalog(project,native=True,client=native) as cat:
        assert not cat.search('http')['cache']['hit']
        assert cat.search('http')['cache']['hit']
        native.loaded=False
        assert not cat.search('http',refresh=True)['nodes']
        native.loaded=True
        assert cat.search('http',refresh=True)['nodes']
    second=Native();second.namespace='synthetic-auth-b'
    with NodeCatalog(project,native=True,client=second) as cat:assert not cat.search('http')['cache']['hit']
    third=Native();third.version='2'
    with NodeCatalog(project,native=True,client=third) as cat:assert not cat.search('http')['cache']['hit']
    with NodeCatalog(project,native=True,client=Native(),ttl=0) as cat:
        assert not cat.search('http')['cache']['hit'];assert not cat.search('http')['cache']['hit']
    # Expired records are never represented as fresh observations.
    files=list((Path(os.environ['XDG_CACHE_HOME'])/'n8n-agent/nodes').rglob('*.json'))
    for path in files:
        data=json.loads(path.read_text());data['stored_at']=0;path.write_text(json.dumps(data))
    with NodeCatalog(project,native=True,client=Native()) as cat:assert not cat.search('http')['cache']['hit']


def test_absent_or_broken_node_does_not_trust_false_positive_validator(project):
    native=Native();native.loaded=False
    with NodeCatalog(project,native=True,client=native) as cat:
        result=scaffold(cat,'demo',HTTP,apply=True,validate_native=True)
        assert not result['ready'] and not result['applied']
        assert not any(name in ('get_node_types','validate_node_config') for name,_,_ in native.calls)
        native.loaded=True
        good=scaffold(cat,'demo',HTTP,parameters={'url':'https://example.test'},validate_native=True)
        assert good['local_ready'] and good['remote_validation']['status']=='valid_parameters_only'
        assert good['node_added']['typeVersion']==4.5
        assert good['node_added']['name']=='HTTP Request'
    assert json.loads((project/'flows/demo.json').read_text())['nodes']==[]


def test_snapshot_scaffold_dry_run_defaults_names_refs_and_conditionals(project,snapshot):
    before=(project/'flows/demo.json').read_bytes()
    with NodeCatalog(project,catalog_file=snapshot) as cat:
        missing=scaffold(cat,'demo',HTTP)
        assert not missing['local_ready'] and any('url' in p for p in missing['pending'])
        good=scaffold(cat,'demo',HTTP,parameters={'url':'https://example.test'},apply=False)
        uuid.UUID(good['node_added']['id'])
        assert good['node_added']['typeVersion']==4.5
        assert good['node_added']['name']=='HTTP Request' and good['node_added']['parameters']['method']=='GET'
        assert good['local_ready'] and not good['ready'] # snapshot never claims live verification
        assert (project/'flows/demo.json').read_bytes()==before
        scaffold(cat,'demo',HTTP,parameters={'url':'https://example.test'},apply=True)
        duplicate=scaffold(cat,'demo',HTTP,parameters={'url':'https://example.test'},apply=True)
        assert duplicate['node_added']['name']=='HTTP Request 2'
        assert duplicate['node_added']['position'][0]>good['node_added']['position'][0]
        conditional=scaffold(cat,'demo',HTTP,parameters={'url':'https://example.test','sendBody':True})
        assert any('body' in p for p in conditional['pending'])
        credentials={'globalConstantsApi':{'id':'local-fixture-ref','name':'Fixture Globals'}}
        global_node=scaffold(cat,'demo',GLOBALS,credentials=credentials)
        assert global_node['node_added']['credentials']==credentials
        with pytest.raises(CatalogError,match='somente referência'):
            scaffold(cat,'demo',GLOBALS,credentials={'globalConstantsApi':{'id':'x','name':'X','data':{'token':'no'}}})


def test_manual_globals_http_graph_via_existing_editors_preserves_nodes(project,snapshot):
    with NodeCatalog(project,catalog_file=snapshot) as cat:
        manual=scaffold(cat,'demo',MANUAL,apply=True)
        globals_node=scaffold(cat,'demo',GLOBALS,credentials={'globalConstantsApi':{'id':'fixture','name':'Fixture'}},apply=True)
        http=scaffold(cat,'demo',HTTP,parameters={'url':'={{ $json.endpoint }}'},apply=True)
    original_nodes=json.loads((project/'flows/demo.json').read_text())['nodes']
    def args(module,argv):return module.build_parser().parse_args(['--root',str(project),*argv])
    for a,b in [('Manual Trigger','Globals'),('Globals','HTTP Request')]:
        data=connect.collect_payload(args(connect,['demo','--from',a,'--to',b,'--apply']))
        assert data['validation']['ok']
    before=json.loads((project/'flows/demo.json').read_text())
    preview=remove_node.collect_payload(args(remove_node,['demo','--name','Globals']))
    assert not preview['applied'] and json.loads((project/'flows/demo.json').read_text())==before
    remove_node.collect_payload(args(remove_node,['demo','--name','Globals','--apply']))
    after=json.loads((project/'flows/demo.json').read_text())
    assert after['nodes']==[original_nodes[0],original_nodes[2]]
    assert all(t['node']!='Globals' for block in after['connections'].values() for groups in block.values() for group in groups for t in group)
    local_format.collect_payload(args(local_format,['demo','--apply']))
    assert json.loads((project/'flows/demo.json').read_text())['settings']=={}


def test_native_options_real_annotation_and_same_connection_credential(project):
    native=Native();native.text=TEXT.replace('url: string', 'url: string').replace('/** URL to contact */','/** URL to contact\n * @loadOptionsMethod findEndpoints\n */')
    with NodeCatalog(project,native=True,client=native) as cat:
        output=cat.options(HTTP,version=4.5,property_name='url',credential_type='demoApi',credential_id='native-credential')
        assert not output['complete'] and output['paginationToken']=='next-page'
        call=next(a for n,a,_ in native.calls if n=='explore_node_resources')
        assert call['methodName']=='findEndpoints' and call['methodType']=='loadOptions'
        with pytest.raises(CatalogError,match='não confirmada'):
            cat.options(HTTP,version=4.5,property_name='url',credential_type='demoApi',credential_id='rest-only-id')
        with pytest.raises(NativeMCPError,match='identity'):
            cat.options(HTTP,version=4.5,property_name='url',credential_type='demoApi',credential_id='native-credential',cross_connection_ids=True)


def test_local_only_blocks_real_native_bridge_before_network_and_toon_fallback(project):
    write_mode(project,local_only=True)
    with pytest.raises(SystemExit,match='local-only'):NodeCatalog(project,native=True)
    with NodeCatalog(project) as cat:
        fallback=cat.search('http')
        assert not fallback['complete'] and fallback['source']=='local_toon'
        assert 'REST' in fallback['diagnostic']


def test_snapshot_requires_provenance_and_reports_failed_package_and_staleness(project,snapshot):
    data=json.loads(snapshot.read_text());data['nodes'][1]['package']['state']='failed_to_load'
    data['provenance']['capturedAt']='2000-01-01T00:00:00+00:00';snapshot.write_text(json.dumps(data))
    with NodeCatalog(project,catalog_file=snapshot) as cat:
        assert cat.search()['snapshot_stale']
        result=scaffold(cat,'demo',GLOBALS,apply=True)
        assert not result['applied'] and result['availability']=='failed_to_load'
    data.pop('provenance');snapshot.write_text(json.dumps(data))
    with pytest.raises(CatalogError,match='proveniência'):NodeCatalog(project,catalog_file=snapshot)


def test_snapshot_read_errors_are_uniform_and_relative_to_the_current_directory(project,snapshot,monkeypatch):
    (project/'flows'/'notes.txt').write_text('conteudo-privado-123')
    for value,message in (('ausente.json','não encontrado ou ilegível'),('flows','não encontrado ou ilegível'),('flows/notes.txt','não é JSON')):
        with pytest.raises(CatalogError,match=message) as error:NodeCatalog(project,catalog_file=str(project/value))
        assert 'Errno' not in str(error.value) and 'conteudo-privado-123' not in str(error.value)
    monkeypatch.chdir(project/'flows')
    with NodeCatalog(project,catalog_file='../catalog.json') as cat:assert cat.search()['source']=='authorized_snapshot'


def test_cli_mcp_equivalence_and_structural_tool_registration(project,snapshot):
    env=os.environ.copy();env['N8N_AGENT_ROOT']=str(project)
    cli=subprocess.run([sys.executable,'-m','n8n_agent.cli','nodes','describe',HTTP,'--root',str(project),'--catalog-file',str(snapshot),'--format','json'],env=env,cwd=project,text=True,capture_output=True,timeout=20)
    assert cli.returncode==0,cli.stderr
    requests=[{'jsonrpc':'2.0','id':1,'method':'tools/list'}, {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'n8n_nodes_describe','arguments':{'target':HTTP,'catalog_file':str(snapshot)}}}]
    mcp=subprocess.run([sys.executable,'-m','mcp_server'],input='\n'.join(json.dumps(r) for r in requests)+'\n',env=env,cwd=project,text=True,capture_output=True,timeout=20)
    assert mcp.returncode==0,mcp.stderr
    replies=[json.loads(x) for x in mcp.stdout.splitlines()]
    tools={t['name'] for t in replies[0]['result']['tools']}
    assert {'n8n_local_add_node','n8n_local_remove_node','n8n_local_connect','n8n_local_format','n8n_nodes_scaffold'}<=tools
    right=json.loads(replies[1]['result']['content'][0]['text'])
    assert json.loads(cli.stdout)==right


def test_native_unavailable_has_toon_fallback_and_safe_diagnostic(project):
    with NodeCatalog(project,native=True) as cat:
        result=cat.search('http')
        assert result['source']=='local_toon'
        assert result['native_status']['status']=='not_configured'
        assert 'Settings' in result['diagnostic']


def test_missing_required_stays_draft_even_when_native_validator_says_valid(project):
    with NodeCatalog(project,native=True,client=Native()) as cat:
        result=scaffold(cat,'demo',HTTP,validate_native=True,apply=True)
        assert result['applied'] and result['state']=='local_draft'
        assert not result['ready'] and not result['local_ready']
        assert result['remote_validation']['status']=='valid_parameters_only'
        assert any('url' in item for item in result['pending'])


def test_integer_major_version_uses_authoritative_search_number_not_v10_heading(project):
    native=Native();native.node_version=10;native.text=TEXT.replace('(v45)','(v10)')
    with NodeCatalog(project,native=True,client=native) as cat:
        schema=cat.describe(HTTP)
        assert schema['version']==10
    request=next(args for name,args,_ in native.calls if name=='get_node_types')
    assert request['nodeIds']==[{'nodeId':HTTP,'version':'10'}]


def test_native_local_only_cannot_bypass_guards_with_cache(project,monkeypatch):
    from common.native_mcp import NativeMCPClient
    with NodeCatalog(project,native=True,client=Native()) as cat:cat.search('http')
    write_mode(project,local_only=True)
    with pytest.raises(SystemExit,match='local-only'):NodeCatalog(project,native=True)


def test_structural_mcp_tools_apply_and_error_does_not_kill_session(project):
    env=os.environ.copy();env['N8N_AGENT_ROOT']=str(project)
    commands=[
      ('n8n_nodes_scaffold',{}), # rejected input is an MCP error, not process exit
      ('n8n_local_add_node',{'workflow':'demo','name':'Manual','type':MANUAL,'typeVersion':1,'apply':True,'format':'json'}),
      ('n8n_local_add_node',{'workflow':'demo','name':'HTTP','type':HTTP,'typeVersion':4.5,'apply':True,'format':'json'}),
      ('n8n_local_connect',{'workflow':'demo','from':'Manual','to':'HTTP','apply':True,'format':'json'}),
      ('n8n_local_format',{'workflow':'demo','apply':True,'format':'json'}),
      ('n8n_local_remove_node',{'workflow':'demo','name':'HTTP','apply':True,'format':'json'}),
    ]
    messages=[{'jsonrpc':'2.0','id':i,'method':'tools/call','params':{'name':name,'arguments':args}} for i,(name,args) in enumerate(commands,1)]
    result=subprocess.run([sys.executable,'-m','mcp_server'],input='\n'.join(json.dumps(m) for m in messages)+'\n',cwd=project,env=env,text=True,capture_output=True,timeout=20)
    assert result.returncode==0,result.stderr
    responses=[json.loads(x) for x in result.stdout.splitlines()]
    assert len(responses)==len(messages)
    assert responses[0]['result']['isError'] is True
    assert all(not response['result'].get('isError') for response in responses[1:])
    data=json.loads((project/'flows/demo.json').read_text())
    assert [n['name'] for n in data['nodes']]==['Manual']
    assert data['connections'].get('Manual',{}).get('main',[[]])[0]==[]


def test_snapshot_provenance_does_not_echo_extra_secret_fields(project,snapshot):
    data=json.loads(snapshot.read_text());data['provenance']['token']='synthetic-never-echo'
    data['provenance']['instance']='https://user:synthetic-never-echo@fixture.test/?token=hidden'
    snapshot.write_text(json.dumps(data))
    with NodeCatalog(project,catalog_file=snapshot) as cat:output=cat.describe(HTTP)
    assert 'synthetic-never-echo' not in json.dumps(output)
    assert output['provenance']['instance']=='https://fixture.test/'


@pytest.mark.parametrize('kind',['fixedCollection','resourceLocator','json','resourceMapper','unknownCustomType'])
def test_unsupported_snapshot_types_cannot_be_declared_ready(kind):
    _,pending=resolve_parameters({'properties':[{'name':'complex','type':kind,'default':{},'required':False}]},{})
    assert any('Tipo complexo' in item for item in pending)


def test_duplicate_conditional_properties_and_nested_required_default_are_resolved():
    schema={'properties':[
       {'name':'mode','type':'options','default':'first','options':[{'value':'first'},{'value':'second'}]},
       {'name':'value','type':'string','default':'one','displayOptions':{'show':{'mode':['first']}}},
       {'name':'value','type':'number','default':2,'displayOptions':{'show':{'mode':['second']}}},
       {'name':'options','type':'collection','default':{},'options':[{'name':'requiredChild','type':'string','required':True,'default':''}]}
    ]}
    params,pending=resolve_parameters(schema,{})
    assert params['value']=='one'
    assert any('requiredChild' in item for item in pending)
    params,pending=resolve_parameters(schema,{'mode':'second','options':{'requiredChild':'real input'}})
    assert params['value']==2 and not pending


def test_unknown_credential_condition_remains_pending(project,snapshot):
    data=json.loads(snapshot.read_text());data['nodes'][1]['credentials'][0]['displayOptions']={'show':{'mode':[{'_cnd':{'exists':True}}]}}
    snapshot.write_text(json.dumps(data))
    with NodeCatalog(project,catalog_file=snapshot) as cat:
        result=scaffold(cat,'demo',GLOBALS,credentials={'globalConstantsApi':{'id':'fixture','name':'Fixture'}})
    assert not result['local_ready'] and any('Condição de credencial' in p for p in result['pending'])


def test_cached_search_never_claims_a_fresh_loaded_observation(project):
    with NodeCatalog(project,native=True,client=Native()) as cat:
        cat.search('http')
        cached=cat.search('http')
        assert cached['nodes'][0]['availability']=='loaded_cached'
        assert cached['nodes'][0]['evidence']['cached'] is True
        assert cached['nodes'][0]['live_verified'] is False


def test_duplicate_conditional_credential_requirements_are_not_overwritten(project,snapshot):
    data=json.loads(snapshot.read_text())
    data['nodes'][1]['properties']=[{'name':'mode','type':'options','default':'first','options':[{'value':'first'},{'value':'second'}]}]
    data['nodes'][1]['credentials']=[{'name':'globalConstantsApi','required':True,'displayOptions':{'show':{'mode':['first']}}}, {'name':'globalConstantsApi','required':True,'displayOptions':{'show':{'mode':['second']}}}]
    snapshot.write_text(json.dumps(data))
    with NodeCatalog(project,catalog_file=snapshot) as cat:
        result=scaffold(cat,'demo',GLOBALS)
    assert not result['local_ready']
    assert any('Credencial obrigatória' in p for p in result['pending'])


def test_repeated_typescript_condition_annotations_are_not_silently_collapsed():
    text='''export interface DemoParams {
    /**
     * @displayOptions.show { mode: ["one"] }
     * @displayOptions.show { mode: ["two"] }
     * @required when visible
     */
    input?: string;
    mode: string;
    }'''
    schema=parse_typescript(text,'demo.node',version=1)
    _,pending=resolve_parameters(schema,{'mode':'two'})
    assert any('Condição dinâmica não resolvida' in p for p in pending)
