"""Build draft nodes from observed catalogue metadata using existing local edits."""
from __future__ import annotations
import argparse
import copy
import math
from pathlib import Path
import uuid
from typing import Any

from common.native_mcp import NativeMCPError, structured_result
from n8n_cloud.credentials import credential_reference, CredentialOperationError
from n8n_local.add_node import add_node_data
from n8n_local._shared import read_workflow_json, resolve_workflow_file
from n8n_nodes.catalog import CatalogError, NodeCatalog
from n8n_nodes.schema import resolve_parameters, visible


def scaffold(catalog: NodeCatalog,workflow: str,node_type: str,*,version: float|None=None,selectors: dict[str,Any]|None=None,
             parameters: dict[str,Any]|None=None,credentials: dict[str,Any]|None=None,name: str|None=None,position: list[float]|None=None,
             apply: bool=False,validate_native: bool=False) -> dict[str,Any]:
    options=argparse.Namespace(root=str(catalog.root),workflow=workflow,include=[],exclude=[],include_all=False,no_default_excludes=False,excludes_file=None,apply=apply)
    path=resolve_workflow_file(catalog.root,workflow,options)
    before=read_workflow_json(path)
    # Every native scaffold refreshes existence+schema, including after package reload.
    schema=catalog.describe(node_type,version=version,selectors=selectors,refresh=True)
    availability=schema.get('availability')
    if availability not in ('loaded_observed','snapshot_claimed'):
        return {'applied':False,'ready':False,'local_ready':False,'availability':availability,'pending':schema.get('pending',['Tipo não confirmado carregado.']),'node_type':node_type}
    version=schema.get('version')
    if not isinstance(version,(int,float)) or isinstance(version,bool) or not math.isfinite(version) or version<=0:raise CatalogError('Tipo sem versão numérica confirmada; não adivinhar typeVersion.')
    params,pending=resolve_parameters(schema,parameters or {},selectors)
    if schema.get('snapshot_stale'):pending.append('Snapshot fora do TTL; reexporte/atualize a fonte autorizada.')
    if schema.get('credential_schema_complete') is False:pending.append('Schema de credenciais importado/condicional não resolvido; forneça snapshot autorizado.')
    refs={}
    credential_defs={}
    for definition in schema.get('credentials',[]):
        if isinstance(definition,dict) and isinstance(definition.get('name'),str):credential_defs.setdefault(definition['name'],[]).append(definition)
    for kind,reference in (credentials or {}).items():
        if not isinstance(reference,dict) or set(reference)-{'id','name'}:raise CatalogError('Credenciais do node aceitam somente referência {id,name}; nunca data/token/valores.')
        try:refs[kind]=credential_reference(reference)
        except CredentialOperationError:raise CatalogError('Referência de credencial exige id não vazio e name textual.') from None
        if kind not in credential_defs:pending.append(f'Tipo de credencial não comprovado no schema: {kind}')
    for kind,definitions in credential_defs.items():
        for definition in definitions:
            if visible(definition,params,version) is None:pending.append(f'Condição de credencial não resolvida: {kind}')
            if definition.get('required') and visible(definition,params,version) is not False and kind not in refs:
                pending.append(f'Credencial obrigatória por referência: {kind}')
    existing={n.get('name') for n in before.get('nodes',[]) if isinstance(n,dict)}
    base=name or schema.get('displayName') or node_type.rsplit('.',1)[-1]
    chosen=base;counter=2
    while chosen in existing:chosen=f'{base} {counter}';counter+=1
    if position is None:
        positions=[n.get('position',[0,0]) for n in before.get('nodes',[]) if isinstance(n,dict)]
        position=[max((p[0] for p in positions if isinstance(p,list) and len(p)==2 and isinstance(p[0],(int,float))),default=-260)+260,0]
    if len(position)!=2 or not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in position):raise CatalogError('Posição exige dois números.')
    node={'id':str(uuid.uuid4()),'name':chosen,'type':node_type,'typeVersion':int(version) if float(version).is_integer() else version,
          'position':position,'parameters':params}
    if refs:node['credentials']=refs
    remote={'status':'not_requested','execution_validated':False}
    if validate_native:
        if not catalog.client:remote['status']='native_unavailable';pending.append('Validação nativa solicitada sem conexão nativa.')
        else:
            try:
                result=structured_result(catalog.client.call_tool('validate_node_config',{'nodes':[{k:node[k] for k in ('name','type','typeVersion','parameters')}]}))
                if not result or result.get('valid') is not True:
                    remote['status']='invalid';pending.append('Validador nativo não confirmou configuração; corrija parâmetros.')
                else:remote['status']='valid_parameters_only'
            except NativeMCPError as exc:remote['status']=exc.status;pending.append('Validação nativa indisponível; prontidão externa pendente.')
    # Insert incomplete drafts only as LOCAL drafts; pending is never hidden by apply.
    result=add_node_data(options,node)
    pending=list(dict.fromkeys(pending))
    local_ready=not pending and bool(result['validation']['ok'])
    result.update(state='local_ready' if local_ready else 'local_draft',local_ready=local_ready,ready=False,pending=pending,
                  readiness={'local_structure':'valid' if result['validation']['ok'] else 'invalid','parameter_configuration':'complete_for_supported_schema' if local_ready else 'pending',
                             'presence':'native_observed' if schema.get('live_verified') else availability,'native_parameters':remote['status'],
                             'credential_references':'not_verified_remotely' if refs else 'not_supplied','execution':'not_validated'},
                  availability=availability,source=schema.get('schema_source') or schema.get('source'),provenance=schema.get('provenance'),
                  schema_digest=schema.get('schema_digest'),remote_validation=remote,remote_written=False,
                  compatibility='native_presence_observed' if schema.get('live_verified') else 'snapshot_requires_external_validation')
    return result
