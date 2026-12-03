# Data Tables: estrutura, dados e preview

`n8n-agent cloud data-tables` e a ferramenta MCP local `n8n_cloud_data_tables`
usam a API pública. O conjunto disponível depende dos endpoints anunciados,
scopes, projeto, versão e licença. O cliente não usa rotas privadas do editor.
Com discovery indisponível, os comandos explícitos usam os contratos públicos
conhecidos e informam capacidade `unknown`; um 403 não prova restrição de licença.
Os guards de root, profile e local-only também valem para previews remotos.

```bash
n8n-agent cloud data-tables list --profile dev --format json
n8n-agent cloud data-tables create --name 'Teste' \
  --columns-json '[{"name":"externalId","type":"string"},{"name":"score","type":"number"}]' --write
n8n-agent cloud data-tables get --table-id TABLE_ID
n8n-agent cloud data-tables rename --table-id TABLE_ID --name 'Novo nome' --write
n8n-agent cloud data-tables columns --table-id TABLE_ID
n8n-agent cloud data-tables column-create --table-id TABLE_ID --name enabled --type boolean --write
n8n-agent cloud data-tables column-update --table-id TABLE_ID --column-id COLUMN_ID --name active --index 0 --write
n8n-agent cloud data-tables dependencies --table-id TABLE_ID
```

Os tipos de coluna são `string`, `number`, `boolean` e `date`. PATCH de coluna
aceita apenas nome/índice; **não troca type**. Nomes de coluna têm até 63 caracteres,
começam com letra e usam letras, números e underscore. Tabelas têm nomes não vazios
com até 128 caracteres. `id`, `createdAt` e `updatedAt` são colunas de sistema,
não campos graváveis de linhas/colunas.

Para excluir uma tabela ou coluna, use `delete` ou `column-delete` com os IDs,
`--write --confirm-destructive`. Excluir a tabela remove suas linhas; excluir a
coluna remove seus valores. Sem essas confirmações a mutação não é enviada.

## Dados operacionais e seed explícito

```bash
n8n-agent cloud data-tables rows --table-id TABLE_ID --limit 100 \
  --sort-by score:desc --search exemplo --include-data
n8n-agent cloud data-tables rows-insert --table-id TABLE_ID \
  --data-file seed.json --return-type count --write
```

`--data-file` recebe JSON dentro do projeto, `--data-stdin` lê JSON de stdin e
`--data-env VAR_NAME` lê JSON da variável indicada. São entradas explícitas: não há
coleta de dados de produção nem inserção de seed durante sync. Insert recebe array
de objetos; update/upsert recebem um objeto. `--return-type count|id|all` controla
o contrato de insert; `id` mostra somente IDs, e `all` requer `--include-data` para
mostrar valores. Os dados de teste/seed não devem conter segredos ou dados pessoais.

Sem `--include-data`, a apresentação de linhas/previews omite valores. Por padrão,
somente o formato primitivo do DTO é validado (string, número finito, boolean/null,
nomes válidos); a instância valida os tipos das colunas reais. Fornecer
`--schema-file schema.json` a insert/update/upsert também valida os tipos localmente,
incluindo datas ISO com timezone. Isso não prova que o schema local esteja atualizado.

`--output` em ações de linhas requer `--export-data` e destino **fora do projeto**.
Esse arquivo operacional não é um schema versionável. Nunca inclua valores secretos
em argumentos, exemplos TOON ou exports de estrutura.

## Preview remoto e dry-run local

```bash
n8n-agent cloud data-tables rows-update --table-id TABLE_ID \
  --filter-json '{"type":"and","filters":[{"columnName":"externalId","condition":"eq","value":"exemplo-001"}]}' \
  --data-file update.json --include-data
n8n-agent cloud data-tables rows-upsert --table-id TABLE_ID \
  --filter-json '{"filters":[{"columnName":"externalId","condition":"eq","value":"exemplo-001"}]}' \
  --data-file upsert.json --preview --include-data
```

Sem `--write`, update/upsert/delete-rows fazem **preview remoto**: consultam a API
com `dryRun: true`, sem persistir. `--preview` força isso mesmo com `--write`.
A resposta indica `mode: remote_preview`, contagem de entradas `before`/`after` e,
quando solicitado, os valores. Uma linha alterada pode gerar duas entradas no
preview; `preview_entries` não é quantidade de linhas persistidas. Preview pode
exigir permissão adicional de leitura de linhas.

`--dry-run` é diferente: valida e mostra plano **local**, sem instanciar cliente,
descobrir capacidades, acessar rede ou criar arquivo `--output`. Não valida suporte
real nem permissões da instância. Para aplicar update/upsert, acrescente `--write`.

Filtros de linhas usam `type: and|or` (padrão and), `filters` e registros com
`columnName`, `condition`, `value`. Update/upsert aceitam `eq`, `neq`, `like`,
`ilike`, `gt`, `gte`, `lt`, `lte`; busca/delete aceitam também `isEmpty` e
`isNotEmpty`, com `value` explícito, por exemplo null. Filtros vazios são proibidos
em mutações. `--search` é exclusivo de leitura; ele não restringe uma mutação.

```bash
n8n-agent cloud data-tables rows-delete --table-id TABLE_ID \
  --filter-json '{"filters":[{"columnName":"externalId","condition":"eq","value":"exemplo-001"}]}' --preview
n8n-agent cloud data-tables rows-delete --table-id TABLE_ID \
  --filter-json '{"filters":[{"columnName":"externalId","condition":"eq","value":"exemplo-001"}]}' \
  --write --confirm-destructive
n8n-agent cloud data-tables rows-clear --table-id TABLE_ID --write --confirm-destructive
```

Delete filtrado envia `filter` como JSON na **query**, junto a `dryRun`/`returnData`,
sem body. Nunca se transforma em clear. `rows-clear` é uma ação separada sem filtro,
remove todas as linhas e mantém a estrutura. As mutações afetam **todas** as linhas
que correspondam ao filtro; limites de apresentação/paginação não limitam escrita.
Falha/interrupção durante escrita informa estado desconhecido e não afirma rollback.
O transporte comum não repete mutações automaticamente.

## Paginação e schema reutilizável

List e rows percorrem cursor com `--limit` (1–250 por página), `--cursor` opcional e
`--max-pages`. `--max-results` limita só a apresentação. `complete`, `collected`,
`truncated` e `pagination` distinguem coleta de exibição; `coverage: from_cursor`
explicita a coleta iniciada após a primeira página. Coleta incompleta termina exit 1.
List aceita filtro JSON por id/name/projectId e ordenação name/createdAt/updatedAt/size.

Dependencies preserva `inaccessibleCount`: `accessible_complete` informa se todas as
páginas visíveis foram lidas; `complete` só é true com nenhuma dependência inacessível.
Metadata de acesso ausente também impede declarar cobertura completa.

```bash
n8n-agent cloud data-tables schema-export --table-id TABLE_ID --output schema.json
n8n-agent cloud data-tables create --schema-file schema.json --project-id PROJECT_ID --write
```

O arquivo exportado é JSON direto `{name, columns:[{name,type}]}`, na ordem das
colunas, sem IDs, timestamps, projeto, tamanho ou linhas. Pode ser versionado e usado
no bootstrap. Não altera uma tabela existente nem copia dados/seed implicitamente.
`versionable_schema(table)` e `create_table_dto(schema, project_id=...)` compartilham
essa representação. O MCP retorna o mesmo schema no resultado, sem criar arquivo.

A sessão nativa investigada com 79 ferramentas não anunciava todas as mutações REST
de linhas; esta ferramenta local não promete paridade com o MCP nativo. Importar
CSV via `fileId` depende de upload autenticado da UI e não é oferecido como upload
REST geral.

Fontes: [contratos públicos oficiais](https://docs.n8n.io/connect/n8n-api/build-and-run/data-tables.md)
e [investigação n8n 2.50.6](REFAC_PASTAS_TAGS.md). Esta feature foi validada offline
com fixtures e servidor HTTP local; não houve validação live em instância n8n real.
