"""Regressões do subset TypeScript: tipos compostos nunca viram escalares nem prontidão local falsa."""
from __future__ import annotations
import json
import os
import re
import pytest

from n8n_nodes.catalog import NodeCatalog
from n8n_nodes.schema import parse_typescript,resolve_parameters
from n8n_nodes.scaffold import scaffold
# Reutiliza o MCP nativo falso e o projeto isolado (tmp_path, XDG_* e N8N_* removidos).
from test_node_catalog_scaffold import Native,project  # noqa: F401 (fixture)

DEMO='n8n-nodes-demo.demo'
# Arrays, genéricos/records, tuplas, uniões mistas, interseções, funções, template literals
# e identificadores opacos: nenhum é comprovadamente escalar no subset interpretado.
COMPOSITES=['string[]','number[]','boolean[]','Array<string>','Array<number>','ReadonlyArray<string>','readonly string[]',
            '(string)[]','Expression<string[]>','string[] | Expression<string[]>','Record<string, number>','Record<string, string>',
            'Map<string, number>','Partial<{ a: string }>','IDataObject','IDataObject | string | Expression<string>','unknown','any',
            '[string, number]','string | number','string | string[]','number | Expression<string>','string | null',"'a' | number",
            "1 | 'b' | boolean",'A & B','string & { brand: true }','{ a: string } & { b: number }','(value: string) => number',
            '`prefix-${string}`','Array<{ name?: string }>','Expression<string> | ResourceLocatorValue','Expression<"a" | "b">',
            "'a' | 'b' | string[]",'Expression<string> | Expression<number>','Infinity']


@pytest.fixture
def isolated(project,tmp_path,monkeypatch):
    monkeypatch.setenv('HOME',str(tmp_path/'home'))
    for key in [k for k in os.environ if k.startswith('N8N_')]:monkeypatch.delenv(key)
    return project


def definition(ts: str,*,optional: bool=False,docs: str='') -> str:
    return 'export interface DemoParams {\n  '+docs+'value'+('?' if optional else '')+': '+ts+';\n}'


def prop(ts: str,**kwargs) -> dict:
    return next(p for p in parse_typescript(definition(ts,**kwargs),DEMO,version=1)['properties'] if p['name']=='value')


def typed_pending(pending: list[str],name: str) -> bool:
    return any(f': {name}' in item and re.search(r'Tipo (inválido|complexo)|não resolvid',item) for item in pending)


def native_scaffold(root,text: str,parameters: dict,*,apply: bool=False) -> dict:
    native=Native();native.search_node=DEMO;native.node_version=1;native.text=text
    with NodeCatalog(root,native=True,client=native) as cat:
        return scaffold(cat,'demo',DEMO,parameters=parameters,apply=apply)


def test_reviewer_string_array_rejects_scalar_and_never_declares_local_ready(isolated):
    # Review da PR #20 (achado 4): no commit base gravava applied=True, local_ready=True e pending=[].
    result=native_scaffold(isolated,'interface DemoParams { values: string[]; }',{'values':'not-an-array'},apply=True)
    assert result['applied'] and result['state']=='local_draft'
    assert result['local_ready'] is False and result['ready'] is False
    assert result['readiness']['parameter_configuration']=='pending'
    assert result['pending'] and typed_pending(result['pending'],'values')
    # O rascunho fica explícito no arquivo local; a pendência nunca é escondida pelo apply.
    assert [n['type'] for n in json.loads((isolated/'flows/demo.json').read_text())['nodes']]==[DEMO]


@pytest.mark.parametrize('ts',COMPOSITES)
def test_composite_typescript_types_are_never_classified_as_scalars(ts):
    found=prop(ts)
    assert found['type']=='unknown' and 'options' not in found and 'literal' not in found


@pytest.mark.parametrize('ts',COMPOSITES)
def test_unresolved_types_stay_pending_for_any_value_or_absence(ts):
    schema=parse_typescript(definition(ts,optional=True),DEMO,version=1)
    for supplied in ({'value':'text'},{'value':['text']},{'value':{'key':1}},{'value':1},{'value':True},{}):
        _,pending=resolve_parameters(schema,supplied)
        assert typed_pending(pending,'value'),(ts,supplied,pending)


@pytest.mark.parametrize('ts,value',[('string[]','not-an-array'),('Array<number>',5),('ReadonlyArray<string>','a'),('number[]',['1']),
                                     ('Record<string, number>','text'),('Record<string, number>',{'a':'x'}),('Map<string, number>',[1]),
                                     ('string | number',{'x':1}),('string | string[]','text'),('Expression<string[]>','={{ $json.items }}'),
                                     ('[string, number]','a'),('IDataObject','text'),('Array<{ name?: string }>',[{'name':1}])])
def test_incompatible_composite_values_never_reach_local_ready(isolated,ts,value):
    result=native_scaffold(isolated,definition(ts),{'value':value})
    assert result['local_ready'] is False and result['state']=='local_draft'
    assert typed_pending(result['pending'],'value'),result['pending']


def test_unresolved_optional_property_without_value_or_default_still_blocks_readiness(isolated):
    # Decisão: não afrouxar. Tipo não interpretado visível bloqueia local_ready mesmo omitido.
    result=native_scaffold(isolated,definition('Record<string, number>',optional=True),{})
    assert not result['local_ready'] and typed_pending(result['pending'],'value')
    for text,supplied in [(definition('string[]'),{}),(definition('string[]',optional=True),{'value':['a']}),
                          (definition('string[]',optional=True,docs='/** @default [] */\n  '),{})]:
        assert typed_pending(resolve_parameters(parse_typescript(text,DEMO,version=1),supplied)[1],'value')


def test_unresolved_type_inside_collection_stays_pending():
    schema=parse_typescript('export interface DemoParams {\n  /** @default {} */\n  options?: { tags?: string[]; limit?: number; };\n}',DEMO,version=1)
    assert typed_pending(resolve_parameters(schema,{'options':{'tags':'not-an-array'}})[1],'tags')
    assert typed_pending(resolve_parameters(schema,{})[1],'tags')


@pytest.mark.parametrize('ts,kind,good,bad',[('string','string','text',2),('number','number',2.5,'2'),('boolean','boolean',True,'true'),
                                             ('Expression<string>','string','={{ $json.x }}',False),('Expression<number>','number',3,'x'),
                                             ('Expression<boolean>','boolean',False,0),('string | Expression<string>','string','={{ $json.url }}',2),
                                             ('number | Expression<number>','number',0,True),('boolean | Expression<boolean>','boolean',True,'yes'),
                                             ('(string | Expression<string>)','string','text',2),('string | undefined','string','text',2)])
def test_scalar_and_expression_forms_are_preserved(ts,kind,good,bad):
    found=prop(ts)
    assert found['type']==kind and 'options' not in found
    schema=parse_typescript(definition(ts),DEMO,version=1)
    assert resolve_parameters(schema,{'value':good})==({'value':good},[])
    assert 'Tipo inválido: value' in resolve_parameters(schema,{'value':bad})[1]
    if kind!='string':assert 'Expressão dinâmica não avaliada: value' in resolve_parameters(schema,{'value':'={{ 1 }}'})[1]


def test_literal_unions_keep_options_expressions_and_special_characters(isolated):
    method="'GET' | 'POST' | Expression<string>"
    found=prop(method)
    assert found['type']=='string' and [o['value'] for o in found['options']]==['GET','POST']
    schema=parse_typescript(definition(method),DEMO,version=1)
    assert resolve_parameters(schema,{'value':'POST'})[1]==[] and resolve_parameters(schema,{'value':'={{ $json.m }}'})[1]==[]
    assert 'Opção inválida: value' in resolve_parameters(schema,{'value':'PUT'})[1]
    special="'a|b' | 'x[]' | 'Record<x>' | \"c|d\" | 'string'"
    found=prop(special)
    assert found['type']=='options' and [o['value'] for o in found['options']]==['a|b','x[]','Record<x>','c|d','string']
    schema=parse_typescript(definition(special),DEMO,version=1)
    assert resolve_parameters(schema,{'value':'a|b'})[1]==[]
    assert 'Opção inválida: value' in resolve_parameters(schema,{'value':'a'})[1]
    assert prop(special+' | Expression<string>')['type']=='string'
    multiline=prop("\n    | 'one'\n    | 'two'")
    assert multiline['type']=='options' and [o['value'] for o in multiline['options']]==['one','two']
    assert prop("'row'")['literal']=='row' and 'literal' not in prop("'row' | 'column'")
    ready=native_scaffold(isolated,definition(method),{'value':'GET'})
    assert ready['local_ready'] and ready['pending']==[]


def test_collections_defaults_and_display_options_are_preserved():
    text='''export interface DemoParams {
  /** Mode
   * @default first
   */
  mode?: 'first' | 'second' | Expression<string>;
  /** Shown only for second
   * @displayOptions.show { mode: ["second"] }
   * @required when the displayOptions conditions above match
   */
  extra?: string | Expression<string>;
  /** @default {} */
  options?: {
    /** Don't wait forever
     * @default 10
     */
    timeout?: number;
  } | undefined;
}'''
    schema=parse_typescript(text,DEMO,version=1)
    props={p['name']:p for p in schema['properties']}
    assert props['options']['type']=='collection' and props['options']['options'][0]['type']=='number'
    assert props['extra']['displayOptions']=={'show':{'mode':['second']}}
    assert resolve_parameters(schema,{})==({'mode':'first','options':{'timeout':10}},[])
    assert 'Obrigatório: extra' in resolve_parameters(schema,{'mode':'second'})[1]
    params,pending=resolve_parameters(schema,{'mode':'second','extra':'={{ $json.x }}'})
    assert not pending and params['extra']=='={{ $json.x }}'


# Regressões da verificação adversarial: escapes do gerador, profundidade, pertinência estrita, expressão em
# união só de literais e cache do parser anterior.


@pytest.mark.parametrize(('ts','options'),[
    ("'Don\\'t split' | 'split' | Expression<string>",["Don't split",'split']),
    ("'\\t' | ','",['\t',',']),
    ("'\\n' | ' ' | Expression<string>",['\n',' ']),
    ("'C:\\\\tmp' | '/tmp'",['C:\\tmp','/tmp']),
])
def test_option_literals_escaped_by_the_generator_stay_valid_options(ts,options):
    found=prop(ts,optional=True)
    assert [o['value'] for o in found['options']]==options and found['type']!='unknown'
    schema=parse_typescript(definition(ts,optional=True),DEMO,version=1)
    assert resolve_parameters(schema,{})[1]==[]
    assert resolve_parameters(schema,{'value':options[0]})[1]==[]


def test_unknown_escape_in_option_literal_stays_unresolved():
    assert prop("'\\x41' | 'b'")['type']=='unknown'


@pytest.mark.parametrize('depth',[40,1000,3000])
def test_deeply_nested_parentheses_are_opaque_without_recursion_error(depth):
    schema=parse_typescript(definition('('*depth+'string'+')'*depth),DEMO,version=1)
    assert schema['properties'][0]['type']=='unknown'
    assert typed_pending(resolve_parameters(schema,{'value':'x'})[1],'value')


@pytest.mark.parametrize(('ts','value'),[("1 | 2",True),("0 | 1",False),("true | false",1),("true | false",0.0),("'a' | 1",True)])
def test_literal_unions_compare_json_types_strictly(ts,value):
    schema=parse_typescript(definition(ts),DEMO,version=1)
    assert 'Opção inválida: value' in resolve_parameters(schema,{'value':value})[1]


def test_numbers_still_match_literal_unions_regardless_of_int_or_float():
    schema=parse_typescript(definition('1 | 2'),DEMO,version=1)
    assert resolve_parameters(schema,{'value':1.0})[1]==[]


def test_expression_is_refused_where_the_type_has_no_expression(isolated):
    schema=parse_typescript(definition("'a' | 'b'"),DEMO,version=1)
    assert 'Expressão não aceita pelo tipo: value' in resolve_parameters(schema,{'value':'={{ $json.x }}'})[1]
    with_expression=parse_typescript(definition("'a' | 'b' | Expression<string>"),DEMO,version=1)
    assert resolve_parameters(with_expression,{'value':'={{ $json.x }}'})[1]==[]
    result=native_scaffold(isolated,'interface DemoParams { mode: \'a\' | \'b\'; }',{'mode':'={{ $json.m }}'})
    assert not result['local_ready'] and 'Expressão não aceita pelo tipo: mode' in result['pending']


def test_cached_schema_from_previous_parser_format_is_not_reused(isolated,monkeypatch):
    from n8n_nodes import catalog
    native=Native();native.search_node=DEMO;native.node_version=1;native.text='interface DemoParams { values: string[]; }'
    monkeypatch.setattr(catalog,'SCHEMA_CACHE_FORMAT',1)
    with NodeCatalog(isolated,native=True,client=native) as cat:
        cat.describe(DEMO,version=1)
    monkeypatch.setattr(catalog,'SCHEMA_CACHE_FORMAT',2)
    with NodeCatalog(isolated,native=True,client=native) as cat:
        described=cat.describe(DEMO,version=1)
    assert described['availability']!='loaded_cached'


@pytest.mark.parametrize('ts',['string','number','boolean',"'a' | 'b'","string | Expression<string>"])
def test_null_for_typescript_scalar_is_an_incompatible_value(isolated,ts):
    schema=parse_typescript(definition(ts,optional=True),DEMO,version=1)
    assert 'Tipo inválido: value' in resolve_parameters(schema,{'value':None})[1]
    assert resolve_parameters(schema,{})[1]==[]  # omitir continua válido
    result=native_scaffold(isolated,'interface DemoParams { field?: string; }',{'field':None})
    assert not result['local_ready'] and 'Tipo inválido: field' in result['pending']
