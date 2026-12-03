# Tags pela API pública

```bash
n8n-agent cloud tags --root /projeto --profile dev --list --format text
n8n-agent cloud tags --root /projeto --profile dev --create 'Projeto X'
n8n-agent cloud tags --root /projeto --profile dev --apply WORKFLOW_ID 'Projeto X' 'Revisado'
n8n-agent cloud tags --root /projeto --profile dev --clear WORKFLOW_ID
```

`--apply` **substitui todas as associações** do workflow pelos nomes informados.
`--clear` faz a mesma operação com `[]`; não apaga as entidades tag da instância.
Nomes iniciados por hífen podem ser enviados com `--apply WORKFLOW_ID --tag-name=-nome`.
O cliente não inventa um endpoint DELETE de tag. Os guards de root, profile e
local-only continuam aplicados; `--allow-cloud` é um override explícito.

Apply/clear respeitam `profiles.<profile>.remote`: o ID deve estar no catálogo
selecionado, e o GET de detalhe deve confirmar ID, projeto, pasta e arquivamento
antes de criar tags ausentes ou alterar associações. Para uma seleção pontual,
use `--remote-project-id`, `--remote-folder-id`, `--recursive`/`--no-recursive`
e `--archived exclude|include|only`. List/create continuam operando sobre o recurso
tag global da conexão, sem restringi-lo pela origem de um workflow.

A consulta percorre a paginação antes de resolver nomes. `--max-results` limita
somente a apresentação de `--list`: `collected`, `complete`, `shown`, `truncated`
e `pagination` distinguem a coleta da exibição. Coleta incompleta não permite
criar/aplicar tags. Argumentos repetidos são deduplicados; tags novas são reutilizadas.
A associação envia exclusivamente `[{"id":"..."}]`, nunca os objetos completos
retornados em leituras/criações.

Os nomes são validados antes da rede: devem conter conteúdo e ter no máximo 24
caracteres. É um limite conservador do contrato investigado em n8n 2.50.6, não uma
garantia sobre toda versão. Um conflito 409 não comprova duplicação: pode refletir
outra falha de validação/persistência. O cliente não tenta recriar silenciosamente.

JSON/TOON incluem `operation` (`list`, `create`, `apply`, `clear`) e `ok`.
`created` é um objeto na criação e uma lista em apply/clear; `operation` distingue
os formatos. Texto usa o mesmo modelo sem confundir essas formas.
Falhas após criação parcial preservam as tags confirmadas em `created`; falhas
ambíguas são marcadas `unknown`, sem afirmar rollback. Uma falha de associação
tenta uma leitura e relata `reconciliation.state` e, quando possível, `observed`.
Nenhuma dessas falhas dispara nova mutação automática. A CLI imprime o resultado
e termina com status 1; o MCP devolve erro com o resultado para diagnóstico.

O MCP local expõe `n8n_cloud_tags` com `action`, `name`, `names`, `workflow_id`,
`profile`, `allow_cloud`, `max_results`, `summary_only` e `format`. As quatro ações
usam a mesma implementação da CLI. Apply/clear são mutações remotas explícitas.
Os seletores de origem equivalentes no MCP são `remote_project_id`,
`remote_folder_id`, `recursive` e `archived`.

Referências: [contratos investigados](REFAC_PASTAS_TAGS.md) e
[tags na API oficial](https://docs.n8n.io/connect/n8n-api/build-and-run/tags.md)
e [workflows na API oficial](https://docs.n8n.io/connect/n8n-api/build-and-run/workflows.md).
A validação desta feature usa fixtures offline; não houve acesso a instância live.
