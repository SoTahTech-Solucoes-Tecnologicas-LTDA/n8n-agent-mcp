# Capacidades e gateway da API pública

Execute a partir de um projeto inicializado (`n8n-agent project init`) ou informe
`--root`. Os comandos abaixo usam somente a API pública `/api/v1`; nenhum deles
consulta rotas privadas do editor. Respeitam profile, credenciais externas e
`local-only` antes de qualquer rede, inclusive antes de retornar um cache.

```bash
n8n-agent cloud discover --profile dev --format json
n8n-agent cloud discover --profile dev --refresh --format json
n8n-agent cloud api GET /discover --param include=schemas --profile dev
n8n-agent cloud api GET /data-tables --paginate --profile dev --format json
n8n-agent cloud api GET /projects/personal/folders --paginate --param take=50 --profile dev
```

`cloud discover` consulta `GET /discover?include=schemas`. O relatório preserva
resources, operações, endpoints, scopes e requestSchema anunciados. O cache é
privado, fora do projeto (`$XDG_CACHE_HOME/n8n-agent/capabilities`, normalmente
`~/.cache/n8n-agent/capabilities`), separado por host normalizado, raiz, profile
efetivo e fingerprint da chave. Sua validade padrão é 300 segundos;
`--cache-ttl 0` desabilita leitura/escrita e `--refresh` força consulta e invalida
sucesso anterior se a consulta falhar. Mudança de permissões com a mesma chave
exige refresh ou expiração. O cache nunca contém a chave.

O estado `supported` indica que discovery respondeu com seu contrato reconhecido.
Um endpoint anunciado ainda pode falhar por acesso ao projeto ou licença. Ausência
no mapa significa `not_advertised`, sem concluir que a instalação não possui o
recurso. `unauthenticated` corresponde a 401; `forbidden` a 403 (não prova licença,
scope ou permissão específica); `unsupported` a 404. Este último permite usar o
gateway explicitamente com os contratos públicos da versão instalada. Outras
falhas são `unknown`. Não inferimos versão instalada pelo `info.version` do
OpenAPI e não fazemos fallback para endpoints privados.

O gateway genérico continua disponível para operações públicas sem módulo dedicado.
`cloud api GET /discover` é uma chamada direta, sem cache: filtros como
`--param resource=workflow` seguem para o servidor. `cloud discover` entrega o mapa
completo cacheado. A allowlist inclui workflows, executions, tags, variables,
projects, discover e data-tables. As famílias sensíveis preexistentes exigem
`--allow-sensitive`. URLs absolutas, escapes percentuais, fragmentos, query inline,
segmentos relativos e barras duplicadas são recusados; passe query via `--param`.
Os IDs nos caminhos precisam usar caracteres ASCII simples (`A-Za-z0-9_.~-`).

Escritas continuam exigindo `--write`. `--body-file` só lê JSON dentro da raiz,
inclusive quando há symlinks. GET não aceita corpo. Respostas de credenciais são
suprimidas, com exceção de schemas; a redaction por nome de campo permanece nas
demais respostas. Não exponha valores operacionais ou secretos em argumentos,
arquivos de saída ou exports versionáveis.

## Paginação e limites

`--paginate` coleta listas GET com cursor opaco, ou skip/take e count para
`/projects/{projectId}/folders`. `--pagination-mode cursor|offset` permite escolher
o contrato explicitamente. Uma resposta sem os metadados exigidos não é tratada
como catálogo completo; listas sem paginação, como colunas de Data Tables, devem
ser consultadas sem essa opção.

- `collected`: itens coletados; `returned`: itens exibidos.
- `truncated`: limite de apresentação `--max-results` ocultou itens já coletados.
- `complete`: coleta chegou ao fim conforme o contrato; false em limite de páginas,
  erro, cursor repetido, página inválida ou count inconsistente. Sem coleta de
  páginas o gateway deixa esse estado desconhecido (`null`) ou false se há cursor.
- `pagination`: modo, páginas consultadas, limite e motivo; `nextCursor` ou
  `nextSkip` indicam continuação quando conhecida. Uma consulta que começa com
  cursor/skip só coleta a partir dessa posição, identificada nos metadados.

`--max-pages` limita rede/coleta (padrão 1000); `--max-results` limita apenas saída
(padrão 10). As duas opções são independentes. Coleções mutáveis não oferecem
snapshot transacional; em offset uma mudança de count detectada interrompe a
coleta como incompleta. Falhas não imprimem bodies do servidor. Consumidores que
precisam do catálogo inteiro, como sync de workflows, recusam coleta incompleta.

## Validação de corpo por schema

```bash
n8n-agent cloud api PUT /workflows/ID --write --body-file payload.json \
  --validate-schema --refresh-discovery --profile dev
```

A opção é explícita: exige requestSchema para aquela operação no discovery da
conexão. JSON Schema é validado antes da mutação; valores enviados não aparecem
em erros de validação. Referências externas nunca são baixadas. Schema inválido,
ausente ou não resolvido bloqueia a operação, sem afirmar validação. O discovery
da versão de referência fornece schema de **corpo**, não schema de query: os
parâmetros continuam validados pelo endpoint público. Sem a opção, o gateway
continua genérico e o servidor valida o corpo. `--refresh-discovery` afeta o cache
usado por essa validação.

As mesmas opções existem nas tools MCP `n8n_cloud_api` e
`n8n_cloud_discover` (`snake_case`, como `max_pages`, `validate_schema`, `refresh`).

## Evidências e compatibilidade

Contratos consultados no código oficial, tag **n8n@2.50.6**:
[discovery controller](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/discover.public.controller.ts),
[discovery service](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/handlers/discover/discover.service.ts),
[folders controller](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/folders.public.controller.ts),
[pagination service](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/shared/services/pagination.service.ts).
A [referência oficial](https://docs.n8n.io/connect/n8n-api/api-reference) acompanha
releases e pode mudar. Esta implementação foi validada offline com fixtures dos
contratos; nenhuma instância live foi acessada. A presença de endpoint/schema não
garante disponibilidade em outra versão, licença ou conta.
