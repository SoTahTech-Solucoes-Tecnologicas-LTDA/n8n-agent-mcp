"""Scoped native node catalogue, snapshots and TOON provenance fallback."""
from __future__ import annotations
import copy
from datetime import datetime,timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from common.fs import ProtectedPathError, confined_path, read_confined_text
from common.native_mcp import NativeMCPClient, NativeMCPError, native_connection, structured_result, safe_url
from common.project_config import require_project_root
from common.project_mode import assert_cloud_allowed
from n8n_examples._shared import example_root, load_manifest
from n8n_nodes.schema import parse_typescript

# Aumente quando a saída de parse_typescript/parse_search mudar: invalida o cache gravado por versões anteriores.
SCHEMA_CACHE_FORMAT = 2


class CatalogError(ValueError): pass


def parse_search(text: str) -> list[dict[str,Any]]:
    nodes=[]
    heading=text.find('## Verified community nodes (not installed on this instance)')
    matches=list(re.finditer(r'(?m)^-\s+([^\s]+)([^\n]*)\n\s+Display Name:\s*([^\n]+)\n\s+Version:\s*([\d.]+)',text))
    for index,found in enumerate(matches):
        node_type=found.group(1)
        if '.' not in node_type:continue
        registry=heading>=0 and found.start()>heading
        end=matches[index+1].start() if index+1<len(matches) else len(text)
        if heading>found.end() and heading<end:end=heading
        nodes.append({'name':node_type,'displayName':found.group(3),'version':float(found.group(4)),
                      'availability':'registry_available' if registry else 'loaded_observed',
                      'source':'native_search_text','details':text[found.start():end].strip()})
    return list({(n['name'],n['version']):n for n in reversed(nodes)}.values())


def _snapshot(root: Path,value: str|Path) -> dict[str,Any]:
    # Só arquivo do projeto, fora da área de segredos (relativo parte do diretório atual); erros não revelam o conteúdo.
    path=confined_path(root,value,label='catalog-file',base=Path.cwd())
    try:data=json.loads(read_confined_text(root,path))
    except ProtectedPathError:raise
    except OSError:raise CatalogError(f'Snapshot não encontrado ou ilegível: {value}. Informe o arquivo JSON do snapshot, dentro do projeto.') from None
    except ValueError:raise CatalogError(f'Snapshot não é JSON UTF-8 válido: {value}. Use exportação autorizada pelo administrador.') from None
    if not isinstance(data,dict):raise CatalogError('Snapshot precisa ser objeto com proveniência.')
    provenance=data.get('provenance')
    if data.get('format')!='n8n-agent-node-catalog/v1' or not isinstance(provenance,dict) or not all(isinstance(provenance.get(k),str) and provenance[k] for k in ('source','capturedAt','instance')) or not isinstance(data.get('nodes'),list):
        raise CatalogError('Snapshot exige formato v1, nodes e proveniência source/capturedAt/instance; use exportação autorizada pelo administrador.')
    try:captured=datetime.fromisoformat(provenance['capturedAt'].replace('Z','+00:00')).timestamp()
    except (ValueError,TypeError):raise CatalogError('capturedAt do snapshot inválido.') from None
    if captured>time.time()+300:raise CatalogError('Snapshot com data futura; proveniência inválida.')
    # Whitelist schema metadata; never import workflow credentials/data or API keys.
    allowed=('name','displayName','version','properties','credentials','inputs','outputs','package','description')
    nodes=[]
    for item in data['nodes']:
        if not isinstance(item,dict) or not isinstance(item.get('name'),str) or not isinstance(item.get('properties'),list):
            raise CatalogError('Snapshot contém node sem name/properties.')
        node={k:copy.deepcopy(item[k]) for k in allowed if k in item}
        for credential in node.get('credentials',[]):
            if not isinstance(credential,dict) or set(credential)-{'name','required','displayOptions'}:
                raise CatalogError('Snapshot aceita schemas de credenciais, nunca referências, data ou valores.')
        if isinstance(node.get('package'),dict):node['package']={key:value for key,value in node['package'].items() if key in ('name','version','state','revision')}
        node.update(availability='snapshot_claimed',schema_complete=True,credential_schema_complete=True,schema_source='authorized_snapshot',source=provenance['source'],observed_at=captured)
        nodes.append(node)
    provenance={key:value for key,value in provenance.items() if key in ('source','capturedAt','instance','serverVersion','packageVersions','revision')}
    for key in ('source','instance'):
        if str(provenance[key]).startswith(('http://','https://')):provenance[key]=safe_url(provenance[key])
    return {'nodes':nodes,'provenance':provenance,'captured_at':captured,'complete':data.get('complete') is True}


class NodeCatalog:
    def __init__(self,root: Path,*,profile: str|None=None,native: bool=False,catalog_file: str|Path|None=None,refresh: bool=False,ttl: int=300,allow_cloud: bool=False,timeout: float=15,client: Any=None):
        self.root=require_project_root(Path(root),operation='nodes')
        if ttl<0:raise CatalogError('TTL deve ser não negativo.')
        if native and catalog_file:raise CatalogError('Escolha native ou snapshot por chamada para manter proveniência inequívoca.')
        self.profile,self.refresh,self.ttl=profile,refresh,ttl
        self.snapshot=_snapshot(self.root,catalog_file) if catalog_file else None
        self.client=None;self.context={};self.namespace=None
        self.native_error=None
        if native:
            assert_cloud_allowed(self.root,allow_cloud=allow_cloud,operation='nodes native')
            try:
                self.client=client or NativeMCPClient.from_profile(self.root,profile=profile,allow_cloud=allow_cloud,timeout=timeout)
                self.namespace=getattr(self.client,'namespace',None) or native_connection(self.root,profile).namespace
                init=self.client.initialize()
                self.context={'mcp_server':init.get('serverInfo',{}),'protocol':init.get('protocolVersion'),'package_version':'not_exposed_by_native_contract'}
            except NativeMCPError as exc:
                self.native_error={'status':exc.status,'diagnostic':str(exc)}
                if self.client:self.client.close()
                self.client=None

    def close(self):
        if self.client:self.client.close()
    def __enter__(self):return self
    def __exit__(self,*_):self.close()

    def _cache(self,method: str,arguments: dict[str,Any],fetch,*,refresh: bool=False):
        # O formato do schema parseado faz parte da chave: entradas de um parser anterior nunca são reaproveitadas.
        key=hashlib.sha256(json.dumps([SCHEMA_CACHE_FORMAT,self.namespace,self.context,method,arguments],sort_keys=True).encode()).hexdigest()
        base=Path(os.environ.get('XDG_CACHE_HOME') or Path.home()/'.cache')/'n8n-agent'/'nodes'/str(self.namespace)
        path=base/(key+'.json')
        if self.ttl and not (refresh or self.refresh):
            try:
                cached=json.loads(path.read_text())
                if cached['namespace']==self.namespace and cached['context']==self.context and 0<=time.time()-cached['stored_at']<self.ttl:
                    payload=cached['payload']
                    if isinstance(payload.get('nodes'),list):
                        payload['nodes']=[{**n,**({'availability':'loaded_cached','live_verified':False} if n.get('availability')=='loaded_observed' else {}),'evidence':{'cached':True,'observed_at':cached['stored_at']}} for n in payload['nodes']]
                    return {**payload,**({'live_verified':False,'availability':'loaded_cached'} if payload.get('availability')=='loaded_observed' else {}),'cache':{'hit':True,'observed_at':cached['stored_at'],'ttl':self.ttl}}
            except (OSError,ValueError,KeyError,TypeError):pass
        value=fetch()
        stamp=time.time()
        # Cache successful schema/search observations only, outside the repository.
        if self.ttl and value.get('status','ok')=='ok':
            base.mkdir(parents=True,exist_ok=True,mode=0o700)
            fd,temporary=tempfile.mkstemp(prefix='.catalog-',dir=base)
            try:
                with os.fdopen(fd,'w',encoding='utf-8') as handle:json.dump({'namespace':self.namespace,'context':self.context,'stored_at':stamp,'payload':value},handle)
                os.replace(temporary,path)
            finally:
                if os.path.exists(temporary):os.unlink(temporary)
        return {**value,'cache':{'hit':False,'observed_at':stamp,'ttl':self.ttl}}

    def search(self,query: str='',*,refresh: bool=False) -> dict[str,Any]:
        if self.snapshot:
            nodes=[n for n in self.snapshot['nodes'] if query.lower() in (n['name']+' '+n.get('displayName','')).lower()]
            stale=time.time()-self.snapshot['captured_at']>self.ttl if self.ttl else True
            return {'status':'ok','nodes':[{k:copy.deepcopy(n[k]) for k in ('name','displayName','version','availability','source','package') if k in n} for n in nodes],'complete':False,'snapshot_complete_declared':self.snapshot['complete'],'instance_catalog_complete':False,
                    'source':'authorized_snapshot','provenance':self.snapshot['provenance'],'snapshot_stale':stale,'live_verified':False}
        if self.client:
            if not query:raise CatalogError('Busca nativa exige termo; não há enumeração exaustiva pública confirmada. Use list offline/snapshot ou search --query.')
            arguments={'queries':[query]}
            def fetch():
                result=structured_result(self.client.call_tool('search_nodes',arguments))
                if not result or not isinstance(result.get('results'),str):raise CatalogError('search_nodes não retornou results textual reconhecível.')
                nodes=parse_search(result['results'])
                return {'status':'ok','nodes':nodes,'complete':False,'instance_catalog_complete':False,'source':'native_search_text',
                        'context':self.context,'diagnostic':'Busca limitada, incluindo relacionados; ausência não prova pacote não instalado. Registry disponível não é carregado.'}
            return self._cache('search_nodes',arguments,fetch,refresh=refresh)
        manifest=load_manifest(example_root(self.root))
        nodes=[]
        for item in manifest.get('examples',[]):
            node_type=item.get('full_type') or item.get('node_type','')
            if query.lower() not in (str(node_type)+' '+str(item.get('source_node',''))).lower():continue
            nodes.append({'name':node_type,'version':item.get('type_version'),'availability':'example_only','source':'local_toon',
                          'provenance':{k:item.get(k) for k in ('source_workflow','source_node','ref','type_version')},'compatibility':'not_verified_on_selected_instance'})
        return {'status':'fallback','nodes':nodes,'complete':False,'instance_catalog_complete':False,'source':'local_toon','native_status':self.native_error,
                'diagnostic':'MCP opcional ausente/não solicitado. Exemplos não provam carregamento/schema. Use snapshot autorizado ou Settings → Instance-level MCP → Connect; REST permanece disponível.'}

    def describe(self,node_type: str,*,version: float|None=None,selectors: dict[str,Any]|None=None,refresh: bool=False) -> dict[str,Any]:
        selectors=selectors or {}
        if self.snapshot:
            candidates=[n for n in self.snapshot['nodes'] if n['name']==node_type]
            if version is not None:candidates=[n for n in candidates if version in (n.get('version') if isinstance(n.get('version'),list) else [n.get('version')])]
            if not candidates:raise CatalogError('Tipo/versão ausente do snapshot; não inventar schema ou presumir pacote carregado.')
            node=copy.deepcopy(candidates[0])
            versions=node.get('version') if isinstance(node.get('version'),list) else [node.get('version')]
            if not versions or not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>0 for v in versions):raise CatalogError('Snapshot sem versão numérica válida.')
            node['version']=version if version is not None else max(versions)
            node.update(provenance=self.snapshot['provenance'],live_verified=False,snapshot_stale=time.time()-self.snapshot['captured_at']>self.ttl if self.ttl else True)
            package=node.get('package') or {}
            if package.get('state') in ('failed_to_load','not_installed'):
                node.update(availability=package['state'],pending=['Pacote ausente/falhou ao carregar; administrador deve investigar. Não reinstalar automaticamente.'])
            return node
        if not self.client:
            return {'name':node_type,'version':version,'availability':'unverified','schema_complete':False,'properties':[],
                    'pending':['Somente exemplos TOON disponíveis; forneça snapshot autorizado ou conecte MCP nativo opcional.'],'fallback':self.search(node_type)}
        # Independently establish current existence before consuming definitions or validator.
        presence=self.search(node_type,refresh=refresh)
        hits=[n for n in presence['nodes'] if n['name']==node_type and n['availability'] in ('loaded_observed','loaded_cached')]
        if version is not None:hits=[n for n in hits if n['version']==version]
        if not hits:
            registry=any(n['name']==node_type and n['availability']=='registry_available' for n in presence['nodes'])
            return {'name':node_type,'version':version,'availability':'registry_available' if registry else 'not_found_or_not_loaded','schema_complete':False,'properties':[],
                    'pending':['Tipo/versão não confirmado carregado; pode haver package failed to load. Não confiar em validate_node_config nem reinstalar automaticamente.']}
        observed=hits[0];version=version if version is not None else observed['version']
        request={'nodeId':node_type,'version':str(int(version)) if float(version).is_integer() else str(version),**selectors}
        arguments={'nodeIds':[request]}
        def fetch():
            result=structured_result(self.client.call_tool('get_node_types',arguments))
            if not result or not isinstance(result.get('definitions'),str):raise CatalogError('get_node_types não retornou definitions TypeScript textual.')
            definitions=result['definitions']
            schema=parse_typescript(definitions,node_type,version=version,selectors=selectors)
            schema.update(displayName=observed.get('displayName'),availability='loaded_cached' if presence.get('cache',{}).get('hit') else 'loaded_observed',source='native_typescript',observed_at=time.time(),live_verified=not presence.get('cache',{}).get('hit',False),
                          schema_digest=hashlib.sha256(definitions.encode()).hexdigest(),package_version='not_exposed',context=self.context)
            if '# Errors' in definitions or re.search(r'(?m)^Error:',definitions):
                schema.update(schema_complete=False,pending=schema.get('pending',[])+['Servidor retornou erro/variante não resolvida na definição.'])
            return schema
        return self._cache('get_node_types',arguments,fetch,refresh=refresh)

    def options(self,node_type: str,*,version: float,property_name: str,credential_type: str,credential_id: str,parameters: dict[str,Any]|None=None,filter_text: str|None=None,pagination_token: str|None=None,cross_connection_ids: bool=False,selectors: dict[str,Any]|None=None):
        if not self.client:raise CatalogError('Opções dinâmicas exigem MCP nativo autenticado e referência obtida na mesma conexão.')
        schema=self.describe(node_type,version=version,selectors=selectors,refresh=True)
        if schema.get('availability')!='loaded_observed':raise CatalogError('Tipo não confirmado carregado; lookup dinâmico bloqueado.')
        prop=next((p for p in schema['properties'] if p.get('name')==property_name),None)
        if not prop:raise CatalogError('Propriedade não encontrada na definição selecionada.')
        method=prop.get('searchListMethod') or prop.get('loadOptionsMethod')
        if not method:raise CatalogError('Método dinâmico não consta das anotações reais; não adivinhar.')
        # Verify credential metadata through the SAME native connection before lookup.
        result=structured_result(self.client.call_tool('list_credentials',{'type':credential_type,'limit':200}))
        rows=(result or {}).get('data') or (result or {}).get('credentials') or []
        if not any(isinstance(c,dict) and c.get('id')==credential_id and c.get('type')==credential_type for c in rows):
            raise CatalogError('Referência de credencial não confirmada por list_credentials nativo; não reutilizar ID REST sem identidade verificada.')
        arguments={'nodeType':node_type,'version':version,'methodName':method,'methodType':'listSearch' if prop.get('searchListMethod') else 'loadOptions',
                   'credentialType':credential_type,'credentialId':credential_id,'currentNodeParameters':parameters or {}}
        if filter_text is not None:arguments['filter']=filter_text
        if pagination_token is not None:arguments['paginationToken']=pagination_token
        output=structured_result(self.client.call_tool('explore_node_resources',arguments,cross_connection_ids=cross_connection_ids))
        if not output:raise CatalogError('Resposta de opções inválida.')
        if output.get('error'):raise CatalogError('Lookup nativo falhou; confira permissão/credencial/dependências. Detalhe operacional omitido.')
        # Operational options are not persisted in catalogue caches/exports.
        return {'source':'native_explore','results':output.get('results',[]),'paginationToken':output.get('paginationToken'),
                'complete':not bool(output.get('paginationToken')),'version':version,'node_type':node_type}
