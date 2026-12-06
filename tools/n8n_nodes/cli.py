"""nodes CLI: explicit native reads or offline authorized catalogue snapshots."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from typing import Any
from common.cli import add_common_output_args, emit_result
from common.native_mcp import NativeMCPError
from common.runtime import resolve_root
from n8n_nodes.catalog import CatalogError,NodeCatalog
from n8n_nodes.scaffold import scaffold


def _value(text):
    try:return json.loads(text)
    except ValueError:return text


def build_parser():
    parser=argparse.ArgumentParser(description='Catálogo por instância e scaffold local; nunca instala community packages.')
    parser.add_argument('operation',choices=('list','search','describe','scaffold','options'))
    parser.add_argument('target',nargs='?',help='Tipo para describe/options/scaffold ou consulta para search.')
    add_common_output_args(parser,include_max_results=True)
    parser.add_argument('--workflow')
    parser.add_argument('--query')
    parser.add_argument('--catalog-file',help='Snapshot autorizado (JSON) dentro do projeto, fora da área de segredos; relativo ao diretório atual.')
    parser.add_argument('--native',action='store_true')
    parser.add_argument('--profile')
    parser.add_argument('--allow-cloud',action='store_true')
    parser.add_argument('--timeout',type=float,default=15)
    parser.add_argument('--refresh',action='store_true')
    parser.add_argument('--ttl',type=int,default=300)
    parser.add_argument('--version',type=float)
    parser.add_argument('--resource');parser.add_argument('--operation',dest='node_operation');parser.add_argument('--mode')
    parser.add_argument('--param',action='append',default=[],metavar='NAME=JSON_OR_TEXT')
    parser.add_argument('--credential-ref',action='append',default=[],metavar='TYPE=ID:NAME')
    parser.add_argument('--name');parser.add_argument('--position')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--validate-native',action='store_true')
    parser.add_argument('--property',dest='property_name');parser.add_argument('--credential-type');parser.add_argument('--credential-id')
    parser.add_argument('--filter',dest='filter_text');parser.add_argument('--pagination-token')
    parser.add_argument('--cross-connection-ids',action='store_true')
    return parser


def collect_payload(args):
    if args.max_results<1:raise CatalogError('max-results deve ser positivo.')
    selectors={k:v for k,v in {'resource':args.resource,'operation':args.node_operation,'mode':args.mode}.items() if v is not None}
    params={}
    for pair in args.param:
        if '=' not in pair:raise CatalogError('--param espera NAME=JSON_OR_TEXT.')
        key,value=pair.split('=',1);params[key]=_value(value)
    references={}
    for pair in args.credential_ref:
        if '=' not in pair or ':' not in pair.split('=',1)[1]:raise CatalogError('--credential-ref espera TYPE=ID:NAME.')
        kind,value=pair.split('=',1);identifier,name=value.split(':',1);references[kind]={'id':identifier,'name':name}
    with NodeCatalog(resolve_root(args.root),profile=args.profile,native=args.native,catalog_file=args.catalog_file,refresh=args.refresh,ttl=args.ttl,allow_cloud=args.allow_cloud,timeout=args.timeout) as catalog:
        if args.operation in ('list','search'):
            result=catalog.search(args.query or args.target or '')
            count=len(result['nodes']);result['nodes']=result['nodes'][:args.max_results]
            result.update(collected=count,shown=len(result['nodes']),presentation_truncated=count>args.max_results)
            return result
        if not args.target:raise CatalogError('Informe o tipo de node.')
        if args.operation=='describe':return catalog.describe(args.target,version=args.version,selectors=selectors)
        if args.operation=='scaffold':
            if not args.workflow:raise CatalogError('scaffold exige --workflow local.')
            position=[float(v) for v in args.position.split(',')] if args.position else None
            return scaffold(catalog,args.workflow,args.target,version=args.version,selectors=selectors,parameters=params,credentials=references,
                            name=args.name,position=position,apply=args.apply and not args.dry_run,validate_native=args.validate_native)
        if args.operation=='options':
            if args.version is None or not all((args.property_name,args.credential_type,args.credential_id)):
                raise CatalogError('options exige --version --property --credential-type --credential-id (obtido por list_credentials nativo).')
            return catalog.options(args.target,version=args.version,property_name=args.property_name,credential_type=args.credential_type,credential_id=args.credential_id,
                                   parameters=params,filter_text=args.filter_text,pagination_token=args.pagination_token,cross_connection_ids=args.cross_connection_ids,selectors=selectors)
        raise CatalogError('Operação desconhecida.')


def main():
    args=build_parser().parse_args()
    try:result=collect_payload(args)
    except (CatalogError,NativeMCPError,ValueError,OSError) as exc:raise SystemExit(str(exc)) from None
    emit_result(args,result,lambda payload:json.dumps(payload,default=str,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
