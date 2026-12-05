"""Conservative parser for the SDK's generated Params/Config TypeScript subset.

This is data extraction, never TypeScript execution. Unsupported constructs stay
explicit; administrator-exported NodeTypeDescription snapshots support full data.
"""
from __future__ import annotations
import copy
import json
import math
import re
from typing import Any


def _block(text: str, start: int) -> tuple[str, int]:
    depth, quote, comment, escaped = 0, None, None, False
    for index in range(start, len(text)):
        char = text[index]
        following = text[index:index+2]
        if comment:
            if comment == 'line' and char == '\n': comment = None
            elif comment == 'block' and text[index-1:index+1] == '*/': comment = None
            continue
        if quote:
            if escaped: escaped = False
            elif char == '\\': escaped = True
            elif char == quote: quote = None
            continue
        if following == '//': comment = 'line'; continue
        if following == '/*': comment = 'block'; continue
        if char in "'\"`": quote = char; continue
        if char == '{': depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0: return text[start+1:index], index+1
    raise ValueError('Definição TypeScript truncada; não inferir schema completo.')


def _members(body: str) -> list[tuple[str, str, bool, str]]:
    """Split semicolon-terminated top-level members while preserving JSDoc."""
    output, start, depth, quote, comment, escaped = [], 0, 0, None, None, False
    for index,char in enumerate(body):
        if comment:
            if comment == 'line' and char == '\n': comment=None
            elif comment == 'block' and body[index-1:index+1]=='*/': comment=None
            continue
        if quote:
            if escaped: escaped=False
            elif char=='\\': escaped=True
            elif char==quote: quote=None
            continue
        if body[index:index+2]=='//': comment='line';continue
        if body[index:index+2]=='/*': comment='block';continue
        if char in "'\"`": quote=char;continue
        if char in '{[(': depth+=1
        elif char in '}])': depth-=1
        if char==';' and depth==0:
            member=body[start:index].strip();start=index+1
            prefix=re.match(r'^(?:\s*(?:/\*[\s\S]*?\*/|//[^\n]*))*',member).group(0)
            docs='\n'.join(re.findall(r'/\*\*([\s\S]*?)\*/',prefix))
            declaration=member[len(prefix):].strip()
            match=re.fullmatch(r"(?:readonly\s+)?(?:([A-Za-z_$][\w$]*)|'([^']+)'|\"([^\"]+)\")(\?)?\s*:\s*([\s\S]+)",declaration)
            if not match:
                if declaration: output.append(('__unparsed__',declaration,False,docs))
            else: output.append((match.group(1) or match.group(2) or match.group(3),match.group(5).strip(),not bool(match.group(4)),docs))
    if body[start:].strip(): output.append(('__unparsed__',body[start:].strip(),False,''))
    return output


def _literal(text: str, escapes: bool=False) -> Any:
    text=text.strip()
    try: return json.loads(text)
    except (ValueError,TypeError):
        if re.fullmatch(r"'[^'\\]*'",text):return text[1:-1]
        # O gerador do n8n escapa em literais de options só \\ \' \n \r \t; outro escape continua inseguro (unknown).
        if escapes and re.fullmatch(r"'(?:[^'\\]|\\[\\'nrt])*'",text):
            return re.sub(r"\\([\\'nrt])",lambda m:{'n':'\n','r':'\r','t':'\t'}.get(m.group(1),m.group(1)),text[1:-1])
        raise ValueError('Not a safe literal')


def _scan(ts: str):
    """Gera (índice, caractere, profundidade) fora de aspas/comentários; '=>' não abre nem fecha."""
    depth,quote,comment,escaped=0,None,None,False
    for index,char in enumerate(ts):
        if comment:
            if comment=='line' and char=='\n':comment=None
            elif comment=='block' and ts[index-1:index+1]=='*/':comment=None
            continue
        if quote:
            if escaped:escaped=False
            elif char=='\\':escaped=True
            elif char==quote:quote=None
            continue
        if ts[index:index+2]=='//':comment='line';continue
        if ts[index:index+2]=='/*':comment='block';continue
        if char in "'\"`":quote=char;continue
        if char in '{[(<':depth+=1
        elif char in '}])>' and ts[index-1:index]!='=':depth-=1
        yield index,char,depth


_MAX_PARENS=32  # TS gerado usa poucos níveis; além disso o membro fica opaco (unknown), sem recursão profunda


def _union(ts: str, level: int=0) -> list[str]:
    """Membros da união no nível superior: 'a|b' segue um literal; parênteses externos saem."""
    cuts=[index for index,char,depth in _scan(ts) if char=='|' and depth==0]
    members=[ts[a+1:b].strip() for a,b in zip([-1,*cuts],[*cuts,len(ts)])]
    if len(members)>1 and not members[0]:members=members[1:]  # '|' inicial de uniões multilinha
    output=[]
    for member in members:
        wrapped=level<_MAX_PARENS and member[:1]=='(' and member[-1:]==')' and all(depth>0 for index,_,depth in _scan(member) if index<len(member)-1)
        output.extend(_union(member[1:-1],level+1) if wrapped else [member])
    return output


_SCALARS={'string':str,'number':(int,float),'boolean':bool}


def _type(ts: str) -> dict[str,Any]:
    """Aceita só formas comprovadas: escalar, Expression<escalar>, literais seguros e suas uniões.

    Arrays, genéricos/records, tuplas, uniões mistas, interseções, funções, template literals
    e nomes opacos ficam 'unknown' (pendência quando visíveis), nunca viram escalar.
    """
    members=_union(ts);scalars=set();literals=[];expression=False
    for member in members:
        scalar=re.fullmatch(r'(string|number|boolean)|Expression<\s*(string|number|boolean)\s*>',member)
        if scalar:
            scalars.add(scalar.group(1) or scalar.group(2));expression=expression or bool(scalar.group(2));continue
        if member=='undefined':continue
        try:value=_literal(member,escapes=True)
        except ValueError:return {'type':'unknown'}
        if not isinstance(value,(str,int,float,bool)) or isinstance(value,float) and not math.isfinite(value):return {'type':'unknown'}
        literals.append(value)
    if len(scalars)>1 or not scalars and not literals:return {'type':'unknown'}
    kind=next(iter(scalars),'options')
    if kind!='options' and any(not isinstance(v,_SCALARS[kind]) or isinstance(v,bool)!=(kind=='boolean') for v in literals):
        return {'type':'unknown'}
    found: dict[str,Any]={'type':kind}
    # União só de literais (discriminadores, noDataExpression): o tipo não admite expressão, que nunca vira prontidão.
    if kind=='options':found['expression']=expression
    if literals:found['options']=[{'name':str(v),'value':v} for v in literals]
    if len(literals)==1 and len(members)==1:found['literal']=literals[0]
    return found


def _property(name: str, ts: str, required: bool, docs: str) -> dict[str, Any]:
    prop: dict[str,Any]={'name':name,'required':required or '@required ' in docs,'typescript':ts,'type':'unknown'}
    if re.match(r'^\{',ts):
        body,end=_block(ts,0)
        if ts[end:].strip() in ('','| undefined'):
            prop.update(type='collection', options=[_property(*member) for member in _members(body)])
    else:prop.update(_type(ts))
    default=re.search(r'@default\s+([^\r\n]+)',docs)
    if default:
        raw=default.group(1).strip().removesuffix('*/').strip()
        try:
            parsed=_literal(raw)
            prop['default']=raw if prop['type']=='string' and not isinstance(parsed,str) else parsed
        except ValueError:
            if prop['type'] in ('string','options'):prop['default']=raw
    elif 'literal' in prop:prop['default']=prop['literal']
    for key in ('show','hide'):
        condition_tags=re.findall(r'@displayOptions\.'+key+r'\s+({[^\n]+})',docs)
        if len(condition_tags)>1:prop['conditions_unparsed']=True
        found=re.search(r'@displayOptions\.'+key+r'\s+({[^\n]+})',docs)
        if found:
            data=re.sub(r'([{,]\s*)([\w/@.]+)\s*:',r'\1"\2":',found.group(1))
            try:prop.setdefault('displayOptions',{})[key]=json.loads(data)
            except ValueError:prop['conditions_unparsed']=True
    for tag,key in [('searchListMethod','searchListMethod'),('loadOptionsMethod','loadOptionsMethod')]:
        found=re.search('@'+tag+r'\s+([\w]+)',docs)
        if found:prop[key]=found.group(1)
    return prop


def parse_typescript(definitions: str, node_type: str, *, version: float | None = None, selectors: dict[str,Any] | None = None) -> dict[str,Any]:
    selectors=selectors or {}
    # v45/v10 headings are generator labels, not authoritative numeric versions.
    # Callers must provide the version observed in search or an explicit request.
    candidates=[]
    for match in re.finditer(r'(?:export\s+)?(?:interface|type)\s+(\w+(?:Params|Config))\s*(?:=\s*)?{',definitions):
        body,_=_block(definitions,match.end()-1)
        props=[_property(*member) for member in _members(body)]
        literals={p['name']:p['literal'] for p in props if 'literal' in p and p['name'] in ('resource','operation','mode','authentication')}
        if any(k in selectors and selectors[k]!=v for k,v in literals.items()):continue
        candidates.append((match.group(1),props,literals))
    # An explicitly selected split definition should contain one parameter declaration.
    compatible=[c for c in candidates if all(k not in c[2] or c[2][k]==v for k,v in selectors.items())]
    if len(compatible)!=1:
        return {'name':node_type,'version':version,'properties':[], 'schema_complete':False,
                'pending':['Selecione resource/operation/mode ou importe snapshot autorizado; definição contém variantes/imports não resolvidos.'],
                'variants':[{'name':n,'selectors':d} for n,_,d in compatible]}
    _,props,literals=compatible[0]
    credential_defs=[]
    for match in re.finditer(r'(?:export\s+)?interface\s+(\w*Credentials)\s*{',definitions):
        body,_=_block(definitions,match.end()-1)
        for name,ts,required,docs in _members(body):
            if ts=='CredentialReference':credential_defs.append({'name':name,'required':required})
    # Imports/extends and opaque required members cannot be silently considered resolved.
    pending=[]
    if any(p['name']=='__unparsed__' for p in props):pending.append('TypeScript contém propriedades não interpretadas.')
    return {'name':node_type,'version':version,'properties':props,'schema_complete':not pending,'pending':pending,
            'credentials':credential_defs, 'credential_schema_complete':bool(credential_defs) or not bool(re.search(r'\bCredentials\b|CredentialReference',definitions)),
            'selectors':{**literals,**selectors},'schema_source':'generated_typescript_subset'}


def visible(prop: dict[str,Any], params: dict[str,Any], version: float) -> bool | None:
    if prop.get('conditions_unparsed'):return None
    opts=prop.get('displayOptions') or {}
    if not isinstance(opts,dict) or any(not isinstance(opts.get(k,{}),dict) for k in ('show','hide')):return None
    def match(key, values):
        if not isinstance(values,list):return None
        value=version if key=='@version' else params.get(key.lstrip('/'))
        if any(isinstance(v,dict) for v in values):return None
        return value in values
    for key,values in opts.get('show',{}).items():
        state=match(key,values)
        if state is None:return None
        if not state:return False
    for key,values in opts.get('hide',{}).items():
        state=match(key,values)
        if state is None:return None
        if state:return False
    return True


def _chosen(value: Any, choices: list[Any]) -> bool:
    """Pertinência sem a igualdade Python True == 1 / 0.0 == False (o n8n compara valores JSON); 1 e 1.0 casam."""
    return any(isinstance(value,bool)==isinstance(choice,bool) and value==choice for choice in choices)


def resolve_parameters(schema: dict[str,Any], supplied: dict[str,Any], selectors: dict[str,Any] | None = None) -> tuple[dict[str,Any],list[str]]:
    params=copy.deepcopy(supplied);params.update(selectors or {})
    pending=list(schema.get('pending') or [])
    version=schema.get('version') or 1
    groups: dict[str,list[dict[str,Any]]]={}
    for prop in schema.get('properties',[]):
        if not isinstance(prop,dict) or not isinstance(prop.get('name'),str):
            pending.append('Propriedade sem schema interpretável.');continue
        groups.setdefault(prop['name'],[]).append(prop)
    def variants(items):return [p for p in items if visible(p,params,version) is True]
    # Resolve selector defaults before applying conditional defaults; never choose
    # between conflicting variants or let an invisible duplicate erase one shown.
    for _ in range(3):
        for name,items in groups.items():
            defaults=[p['default'] for p in variants(items) if 'default' in p]
            if name not in params and defaults:
                if all(value==defaults[0] for value in defaults):params[name]=copy.deepcopy(defaults[0])
                else:pending.append(f'Defaults ambíguos na variante: {name}')
    for name in params:
        if name not in groups:pending.append(f'Parâmetro sem schema: {name}')
    supported={'string','number','boolean','options','multiOptions','collection'}
    for name,items in groups.items():
        active=variants(items)
        if any(visible(p,params,version) is None for p in items):pending.append(f'Condição dinâmica não resolvida: {name}')
        if not active:
            if name in supplied:pending.append(f'Parâmetro invisível ou não resolvido na variante: {name}')
            params.pop(name,None);continue
        types={p.get('type') for p in active}
        if len(types)!=1:
            pending.append(f'Variantes sobrepostas de tipo não resolvidas: {name}');continue
        kind=next(iter(types))
        if kind not in supported:
            pending.append(f'Tipo complexo requer schema/validação específica: {name} ({kind})')
        value=params.get(name)
        if any(p.get('required') for p in active) and (value is None or value=='' or value==[]):pending.append(f'Obrigatório: {name}')
        elif value is None and name in supplied and kind in ('string','number','boolean','options') and any('typescript' in p for p in active):
            # As formas TS aceitas nunca incluem null: null fornecido é valor incompatível, nunca prontidão.
            pending.append(f'Tipo inválido: {name}')
        if name not in params:continue
        if kind=='collection':
            if not isinstance(value,dict):pending.append(f'Coleção inválida: {name}')
            else:
                children=[option for p in active for option in p.get('options',[]) if isinstance(option,dict)]
                nested,missing=resolve_parameters({'properties':children,'version':version},value)
                params[name]=nested;pending.extend(f'{name}.{m}' for m in missing)
        choices=[o['value'] for p in active for o in p.get('options',[]) if isinstance(o,dict) and 'value' in o]
        expression=isinstance(value,str) and value.startswith('={{')
        if expression and not all(p.get('expression',True) for p in active):
            # Tipo TS sem Expression<…> (noDataExpression): expressão é valor incompatível, nunca prontidão.
            pending.append(f'Expressão não aceita pelo tipo: {name}');expression=False
        if kind=='multiOptions':
            if not isinstance(value,list) or choices and any(not _chosen(v,choices) for v in value):pending.append(f'Múltipla opção inválida: {name}')
        elif choices and not _chosen(value,choices) and not expression:pending.append(f'Opção inválida: {name}')
        expected={'string':str,'boolean':bool,'number':(int,float)}.get(kind)
        if expected and value is not None:
            if expression and kind in ('boolean','number'):
                pending.append(f'Expressão dinâmica não avaliada: {name}')
            elif not isinstance(value,expected) or kind=='number' and (isinstance(value,bool) or not math.isfinite(value)):
                pending.append(f'Tipo inválido: {name}')
    if not schema.get('schema_complete',True):pending.append('Schema incompleto; prontidão não comprovada.')
    return params,list(dict.fromkeys(pending))
