# Execução, histórico e rollback

`cloud lifecycle` e a ferramenta MCP `n8n_cloud_lifecycle` usam a API pública REST do profile selecionado. Execução manual, histórico, versões e dependências exigem que a rota correspondente esteja anunciada no discovery. Uma rota ausente ou discovery indisponível produz um diagnóstico de capacidade; isso não comprova ausência de licença ou de permissão. O MCP nativo opcional continua com seu transporte e autenticação próprios e não é usado como alternativa mutável.

`run` e `rollback` respeitam os seletores `profiles.<profile>.remote` de projeto, pasta e arquivamento. O ID explícito precisa pertencer à seleção antes da leitura de seu conteúdo; o detalhe também é conferido contra o catálogo antes da mutação. A versão esperada não amplia essa seleção. Sem esses seletores, mantém-se o comportamento por ID explícito.

## Executar e acompanhar

```bash
n8n-agent cloud lifecycle run --workflow-id WORKFLOW_ID \
  --destination-node 'Último node' --mode inclusive --write --wait \
  --wait-timeout 60 --profile dev
```

Essa ação pode produzir efeitos nos serviços conectados ao workflow. Ela executa a **versão salva mais recente no servidor**, que pode ser um rascunho diferente da versão publicada; não executa o arquivo local. A saída distingue `observed_draft_version_id` e `publication.published_version_id`. `--expected-version-id VERSION_ID` verifica a versão editada antes da execução quando o usuário quer vincular sua intenção à versão observada. A API não oferece uma precondição atômica para a versão executada: uma alteração concorrente após a leitura ainda é possível.

`destinationNode` é enviado com `nodeName` e `mode`: `inclusive` inclui o destino; `exclusive` para antes dele. Sem `runData`, envia-se `{}`. O contrato investigado permite iniciar um Manual Trigger assim; triggers que precisam de um evento externo podem retornar HTTP 409. A conclusão histórica de que todo Manual Trigger depende da UI não é universal.

Para reutilizar resultados, passe um objeto `runData`, sem o envelope completo de uma execução, por uma fonte explícita:

```bash
n8n-agent cloud lifecycle run --workflow-id WORKFLOW_ID \
  --destination-node 'Último node' --run-data-file /tmp/run-data.json \
  --dirty-node 'Node alterado' --write
# Alternativas: --run-data-stdin ou --run-data-env NOME_DA_VARIAVEL
```

A ferramenta MCP aceita `run_data_file` ou `run_data_env`; valores operacionais não são argumentos inline do contrato MCP. Os dados não são impressos no resultado ou no plano local. `--dry-run` valida a entrada e produz somente um plano local, sem rede, escrita ou alegação de prontidão remota. O plano é emitido em stdout mesmo com `--output`: o dry-run não cria o arquivo nem seus diretórios, inclusive com `--include-data --export-data`. As restrições de exportação continuam sendo validadas. Sem `--write`, run/rollback são bloqueados antes de construir a conexão. O modo local-only bloqueia as chamadas remotas pelas mesmas regras dos demais comandos cloud.

Uma execução iniciada retorna `executionId` não vazio. O acompanhamento só aceita uma observação cujo `id` corresponda ao solicitado; uma resposta sem essa correlação não confirma sucesso. Para retomar somente a observação:

```bash
n8n-agent cloud lifecycle watch --execution-id EXECUTION_ID --wait-timeout 60
n8n-agent cloud executions --detail EXECUTION_ID
n8n-agent cloud executions --workflow-id WORKFLOW_ID --status waiting
```

Timeout e Ctrl+C interrompem **apenas a observação local**. Não cancelam o workflow remoto, nem disparam outro POST. O acompanhamento retorna o ID e o último estado observado; uma leitura em andamento pode terminar depois do prazo local. Estados novos são preservados na apresentação e nos filtros, sem um enum local antigo. Estados terminais conhecidos, `finished=true` e timestamps de término são observáveis; um estado terminal desconhecido não é declarado sucesso.

Não há retry automático de execução ou rollback. Um timeout/HTTP 5xx no POST pode ocorrer depois de a execução começar. Sem um ID recebido não existe correlação segura por nome/horário: o resultado informa estado `unknown` e exige inspecionar o histórico antes de qualquer repetição deliberada. HTTP 401/403/409 são apresentados sem expor o corpo potencialmente sensível.

## Histórico e versões

```bash
n8n-agent cloud lifecycle history --workflow-id WORKFLOW_ID --limit 100
n8n-agent cloud lifecycle version --workflow-id WORKFLOW_ID --version-id VERSION_ID
n8n-agent cloud lifecycle version --workflow-id WORKFLOW_ID --version-id VERSION_ID --include-data
```

Por padrão, histórico e detalhes de versão apresentam metadados, não parâmetros de nodes, autores ou dados operacionais. `named_version_name` e `named_version_description` identificam o rótulo e a descrição da versão nomeada; não são o nome e a descrição do workflow. `publication` identifica a versão editada, a publicada e diferenças entre elas. `version --include-data` inclui os campos de conteúdo retornados pelo endpoint, separadamente desses metadados.

Listagens usam paginação compartilhada: `--limit` é o tamanho da página, `--max-pages` limita a coleta e `--max-results` limita a apresentação. `complete`, `collected`, `pagination` e `presentation_truncated` distinguem coleta e exibição; iniciar com `--cursor` indica cobertura a partir daquele cursor, não a história anterior. Falha/página ausente/limite atingido não são relatados como coleta completa.

## Rollback salva um novo rascunho

```bash
# Consulte history/publication para obter a versão editada atual antes desta chamada.
n8n-agent cloud lifecycle rollback --workflow-id WORKFLOW_ID \
  --version-id VERSAO_HISTORICA --expected-version-id VERSAO_EDITADA_ATUAL --write
# Publicar exige outra ação explícita, após revisar o rascunho resultante:
n8n-agent cloud publish WORKFLOW_ID
```

O rollback restaura somente os campos de conteúdo efetivamente retornados pelo endpoint de versão e salva um **novo rascunho**. O DTO histórico investigado fornece nodes, connections e nodeGroups; seus campos name e description são metadados da versão nomeada. O nome e a descrição atuais do workflow são preservados mesmo quando o rótulo histórico é diferente, vazio ou nulo. `selected_version` apresenta esses metadados como `named_version_name` e `named_version_description`.

O endpoint público investigado omite settings, embora a entidade interna do n8n armazene configurações da versão. O rollback mantém as configurações atuais quando ausentes ou nulas na resposta, inclusive o objeto obrigatório `settings: {}`; somente restaura settings quando o endpoint efetivamente os fornece. A saída lista `restored_fields` e `preserved_current_fields`. Pin data, static data e organização atual são preservados; não são importados do histórico. Não se promete a restauração integral de um snapshot histórico que a API não forneceu.

O comando verifica a versão esperada, relê conteúdo/publicação antes da escrita e usa o DTO de atualização compartilhado. Metadados readonly do GET não são ecoados no PUT. Para workflow publicado, salvar só é permitido quando o contrato comprova `publishIfActive=false`. Nenhuma ação de publish/activate é chamada por rollback. A janela concorrente após a última leitura continua existindo, porque a API não oferece CAS atômico. A reconciliação por GET informa `saved`, `different` ou `unknown`, a versão editada resultante e se a publicação permaneceu igual. Uma resposta de escrita perdida pode resultar em `partial=true` mesmo quando o rascunho foi confirmado salvo.

## Dependências e dados operacionais

```bash
n8n-agent cloud lifecycle dependencies --workflow-id WORKFLOW_ID
n8n-agent cloud data-tables schema-export --table-id TABELA_ID --output schema.json
```

Dependências retornam somente referências públicas (`type`, `id`, `name`, `projectId`) para credenciais, tabelas e workflows/agents relacionados. `reference_diagnostics` compara IDs explícitos de credenciais, subworkflows, error workflow e Data Tables dos nodes padrão com a lista acessível, sem avaliar expressões. IDs não resolvidos permanecem pendentes: podem estar ausentes, inacessíveis ou fora de uma coleta incompleta. `schema_export_candidates` identifica tabelas acessíveis para um export de estrutura deliberado. Essas referências orientam bootstrap e export de schema; não copiam valores de credenciais, linhas de tabelas ou workflows dependentes automaticamente. `inaccessibleCount > 0` é uma pendência explícita de acesso. A ausência dessa metadata também torna `complete=false`; `accessible_complete` informa separadamente se as páginas acessíveis terminaram. Um resultado incompleto não demonstra ausência de referências.

`cloud executions --detail` e `lifecycle watch` solicitam `includeData=false` por padrão e exibem só metadados, status e indicador de erro. Para inspecionar explicitamente dados operacionais, use `--include-data`. Para gravá-los, também são necessários `--export-data` e um destino **fora do projeto**; o arquivo é criado com permissão 0600:

```bash
n8n-agent cloud executions --detail EXECUTION_ID --include-data \
  --export-data --output /tmp/execution-private.json --format json
```

Dados operacionais podem conter dados pessoais e segredos de serviços; não pertencem aos exports versionáveis. O MCP permite a leitura opt-in, mas não expõe um parâmetro de export para arquivo.

## Contrato e validação

Os campos históricos name/description são metadados da versão: o [serviço oficial de histórico](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/workflows/workflow-history/workflow-history.service.ts) os grava de `versionMetadata` e distingue `workflowName`, `versionName` e `versionDescription` ao atualizar rótulos. A [entidade WorkflowHistory](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/%40n8n/db/src/entities/workflow-history.ts) mantém esses campos separadamente do workflow relacionado. A documentação de [histórico de versões](https://docs.n8n.io/workflows/history/) descreve a ação **Name version** como atribuir nome e descrição à versão.

Referência de implementação: fontes oficiais [controller público de workflows](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/workflows.public.controller.ts), [DTO de execução](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/%40n8n/api-types/src/dto/workflows/run-workflow-public.dto.ts) e [DTO de dependências](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/%40n8n/api-types/src/dto/dependencies/dependency-public.dto.ts), n8n 2.50.6. Isso não garante que toda versão, licença ou profile anuncie as mesmas rotas. Os testes desta feature usam clientes falsos e servidor HTTP local com estado para execução assíncrona, falhas, timeouts, cancelamento local, status novos, histórico, rollback e paridade CLI/MCP. Nenhum workflow real foi executado; efeitos em serviços conectados, licenças e permissões da instância continuam sem validação live nesta feature.
