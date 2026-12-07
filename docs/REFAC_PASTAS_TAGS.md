# Investigação de instalação, bootstrap e API n8n

Atualização de 02/12/2026. O comportamento remoto foi testado em uma instância **n8n 2.50.6**, usando API key REST e, depois, uma conexão autenticada ao MCP nativo. Foram criados recursos de auditoria; recursos anteriores à investigação não foram alterados pelo agente. O administrador habilitou o MCP nativo e reinstalou o pacote Globals que estava com falha de carregamento.

Este documento preserva a investigação anterior ao roadmap, realizada sobre a base `227cd92`. As afirmações sobre comandos ausentes e as propostas abaixo descrevem aquela base, não o estado atual do cliente. Consulte o README e os guias de uso atuais para as funcionalidades entregues. As evidências live registradas aqui são da investigação original; não equivalem a validação live das mudanças da feature. O histórico original está preservado ao final.

## 1. Por que funcionar em bash não implica descoberta como skill/MCP

Foram encontradas causas independentes:

1. **Frontmatter inválido na skill.** Em `plugins/n8n-agent-mcp/skills/n8n-agent/SKILL.md`, `description` contém `n8n-agent-mcp: inspect...` em um valor YAML sem aspas. Um parser YAML rejeita a linha com `mapping values are not allowed here`. Corrigir com aspas ou um bloco `description: >-` é necessário antes de distribuir a skill.
2. **O pacote Python não instala a skill/plugin.** O wheel gerado contém os módulos, prompts e templates de contexto, mas nenhum `SKILL.md`, manifest de plugin ou `.mcp.json`. Os entrypoints em `pyproject.toml` instalam comandos de shell. Falta um caminho explícito para distribuir/instalar os recursos dos agentes.
3. **A configuração MCP depende do cliente.** `project init --with-mcp` só gera `.mcp.json`. Codex lê sua configuração MCP em `config.toml`; Gemini usa `settings.json`. Não há adaptadores de registro para esses clientes no bootstrap.
4. **A skill está em um plugin não ativado automaticamente.** A pasta `plugins/n8n-agent-mcp/skills` não é um diretório comum de descoberta de skills do projeto. Instalar o plugin ou copiar/instalar a skill em um diretório aceito pelo cliente são ações separadas da instalação Python. O manifest `.codex-plugin/plugin.json` continua sendo um formato de compatibilidade aceito; seu formato, sozinho, não comprova a causa da falha.
5. **O binário global pode ser outra instalação.** Na máquina auditada, `n8n-agent` apontava para um ZIP antigo do pacote `n8n-agent-tools`, com 22 ferramentas MCP; o checkout atual, `n8n-agent-mcp`, anunciou 23, incluindo `n8n_cloud_api`. Ambos responderam ao handshake de teste. Falta diagnóstico de versão/origem da instalação.
6. **PATH e diretório inicial precisam ser verificáveis.** O MCP resolve `N8N_AGENT_ROOT` a partir de seu processo e exige projeto inicializado, com uma exceção para o checkout de desenvolvimento. `.` depende do diretório de inicialização; um MCP global sem projeto definido pode encerrar antes de anunciar ferramentas.

O [guia de agentes](AGENTES_E_IDES.md) agora distingue instalação da CLI, registro MCP, instalação da skill/plugin e conexão ao MCP nativo.

## 2. Novo comando de preparação, preservando `project init`

O `init` atual é um gerador não interativo. Já existem componentes reaproveitáveis para configuração, profiles, credential store, teste de credenciais, escopo, pull e exemplos. Falta uma orquestração que conduza essas etapas e verifique o resultado.

Proposta de interface: `n8n-agent project setup`, com um possível alias `n8n-agent start`. Manter `project init` disponível com o comportamento atual.

Fluxo proposto:

1. Detectar o repositório/root, configuração existente e diretórios; preparar um projeto novo ou retomar o setup sem usar `--force` indiscriminadamente.
2. Perguntar nome, diretório de workflows, profile e modo local-only ou conectado.
3. Reutilizar uma instância do credential store ou pedir host e API key com entrada oculta. Guardar segredos fora do repo. Uma URL de tela, como `/settings/api`, precisa ser identificada antes de compor `/api/v1`; preservar subpaths legítimos de reverse proxy.
4. Testar a autenticação e descobrir capacidades com `GET /api/v1/discover`, quando disponível. Não deduzir a versão do n8n pelo `info.version` do OpenAPI. Tratar separadamente recurso ausente, falta de scope, permissão de conta e licença.
5. Selecionar projeto pessoal/de equipe, pasta existente/nova e escopo. Quando projetos de equipe não estiverem habilitados, oferecer o projeto pessoal. IDs de projeto remoto não devem ser confundidos com o `id` local de `n8n-agent.json`.
6. Perguntar quais agentes conectar; instalar a skill com YAML válido e gerar/mesclar o formato de configuração de cada cliente, preservando outros MCPs.
7. Oferecer conexão opcional ao MCP nativo, explicar habilitação na UI e OAuth/token. Confirmar que REST e MCP resolvem a mesma conta/projeto antes de cruzar IDs. Apenas habilitar o botão no n8n não autentica o agente.
8. Oferecer projeto vazio ou pull inicial do escopo escolhido, seguido de validação, índices e biblioteca de exemplos.
9. Exibir um relatório de prontidão: CLI e origem, root, arquivos, credenciais presentes sem valores, capacidade API, handshake MCP local, autenticação nativa e catálogo disponível.

O setup deve poder retomar após uma interrupção, mesclar configurações e ter uma variante não interativa para automação. Credenciais por stdin/ambiente devem continuar disponíveis. Ações remotas escolhidas no assistente precisam constar no plano apresentado ao usuário.

Um futuro `doctor` deve diagnosticar esses estados também em projetos já existentes. O aviso após instalação pode apontar para o setup e para o guia de conexão; esse aviso ainda não foi acrescentado ao código da CLI nesta investigação.

## 3. Organização remota já disponível na versão testada

Os caminhos abaixo são relativos a `/api/v1`. A organização inicial de pastas/workflows e a tabela foram conferidas na interface pelo usuário.

| Operação | API / comportamento confirmado |
| --- | --- |
| Criar/listar pastas | `POST/GET /projects/{projectId}/folders`; o alias `personal` funcionou |
| Criar subpasta | Corpo da criação com `parentFolderId` |
| Renomear/mover pasta | `PATCH /projects/{projectId}/folders/{folderId}` com `name`/`parentFolderId` |
| Voltar pasta à raiz | `parentFolderId: "0"` no PATCH de pasta |
| Criar workflow dentro da pasta | `POST /workflows` com `parentFolderId`; `projectId` seleciona o projeto quando aplicável |
| Renomear/mover workflow | `PUT /workflows/{id}` com o payload aceito e `parentFolderId` |
| Voltar workflow à raiz | `parentFolderId: null`; omitir o campo preserva a pasta |
| Ler pasta do workflow | GET do workflow; na listagem, usar `includeParentFolder=true` |
| Arquivar/desarquivar | `POST /workflows/{id}/archive` e `/unarchive` |
| Duplicar workflow | Criar outro workflow a partir do payload gravável; cópias temporárias foram testadas |
| Criar/renomear tag | `POST /tags` e `PUT /tags/{id}` |
| Aplicar/remover tags | `PUT /workflows/{id}/tags` com `[{"id":"..."}]`; `[]` remove as associações |
| Excluir pasta vazia | DELETE da pasta, seguido de GET retornando `404` |
| Excluir pasta transferindo conteúdo | DELETE com `transferToFolderId`; workflows e subpastas foram transferidos |
| Excluir pasta sem destino | Workflows foram arquivados na raiz do projeto; subpastas foram excluídas |
| Criar projeto de equipe | Bloqueado nesta instância: GET/POST `/projects` retornaram `403`; MCP confirmou `teamProjectsEnabled=false` |
| Transferir workflow entre projetos | Há `PUT /workflows/{id}/transfer` com `destinationProjectId`; a transferência entre dois projetos não foi testada pela limitação acima |

Não há equivalência completa com todos os controles da UI. No contrato consultado, não há DELETE público de tag, atualização de tags de pasta, nem um endpoint único para qualquer operação em massa. Esses casos precisam ser identificados como indisponíveis ou orquestrados a partir das operações suportadas, conforme a capacidade real da instância.

O comando genérico `cloud api` presente no checkout já permite caminhos sob `/projects`, incluindo pastas. Faltam comandos/tools dedicados, paginação de pastas e integração do modelo remoto com o layout local. Tags e `pathRules` podem continuar como alternativas para instâncias antigas.

Para evoluir o sync, mapear explicitamente projeto, pasta, hierarquia e IDs remotos por profile; manter ID estável ao renomear/mover e detectar colisões de slugs. O layout atual usa nome/tag/profile, não a árvore remota. O escopo atual filtra depois de buscar workflows; filtros de projeto disponíveis na API devem ser usados antes de varrer a instância.

### Diferenças de contrato e bugs reproduzidos

| Achado | Evidência / efeito | Mudança necessária |
| --- | --- | --- |
| Limpeza de payload desatualizada | GET → `clean_workflow_payload` → PUT retornou `400: activeVersionId is read-only` | Separar representação de leitura, comparação e payload gravável; usar schemas/campos por operação |
| `settings` vazio é removido | PUT retornou `400: must have required property 'settings'` | Preservar `settings: {}` quando obrigatório |
| `description: null` não pode ser ecoado | PUT retornou `400: Expected string, received null` | Normalizar conforme o contrato de escrita, sem reenviar toda a resposta do GET |
| Tags enviadas como objetos completos | API rejeitou `name`, `createdAt` e `updatedAt`; somente IDs funcionaram | Corrigir `tags.py` para enviar `[{"id": ...}]` e paginar a consulta de tags |
| Render de tags também falha | `render_text` trata o campo `created`, que é uma lista no apply, como um dict | Distinguir resultado de criação de tag e aplicação de tags |
| Nome de tag longo parece duplicado | Nome acima de 24 caracteres recebeu `409: Tag already exists`; nome curto funcionou | Validar limite de 24 caracteres; o controller do n8n converte falhas de save em conflito genérico |
| PUT e GET têm respostas diferentes | O PUT de mover workflow não trouxe `parentFolder`; o GET confirmou a mudança | Não inferir que a movimentação falhou por ausência do campo no PUT |
| Projeção de pastas pode falhar | `select=["id","name","parentFolder"]` retornou `500`; listagem padrão, `path` e contagens funcionaram | Evitar essa projeção na versão testada e manter fallback |
| Publicação implícita no update | PUT sem `publishIfActive=false` mudou a saída do webhook publicado | Tornar explícita a intenção de salvar rascunho ou publicar |

### Publicação, rascunho e execução

Foi testada a sequência: publicar v1 → salvar v2 com `publishIfActive=false` → verificar que o webhook continuava em v1 → publicar a versão v2 → verificar nova saída → PUT comum → verificar republicação automática → despublicar o workflow de teste.

`--activate-after` não controla esse comportamento implícito do PUT atual de `push.py`. O cliente deve oferecer uma intenção clara de rascunho/publicação, adotar `/publish` e `/unpublish` onde disponíveis e preservar compatibilidade por capacidades com `/activate` e `/deactivate`. O campo `active` está depreciado no contrato consultado; `versionId` e `activeVersionId` têm funções diferentes.

Há execução manual pública em `POST /workflows/{id}/run`, usando `runData` e `destinationNode`; o teste com Manual Trigger terminou com sucesso. O MCP nativo também executou manualmente um workflow de auditoria. Histórico, versões e dependências estão disponíveis e podem melhorar diagnóstico, rollback e bootstrap de projetos.

O cliente também precisa controlar concorrência e falhas parciais: o controller público consultado faz save com `forceSave=true`, e uma falha de republicação pode ocorrer depois de salvar um rascunho. Não assumir que qualquer `403`/`409` de update significa que nada mudou. Retries de POST precisam considerar suporte a idempotência; não basta repetir a mesma criação após um erro de servidor.

## 4. Data Tables

Funcionaram criação/consulta/renomeação de tabela; adição, renomeação, reordenação e exclusão de colunas; inserção, filtros, ordenação e paginação de linhas; atualização por filtro; upsert de linha existente e nova; preview com `dryRun`; exclusão filtrada; limpeza total de uma tabela descartável e exclusão dessa tabela. O usuário confirmou as colunas e os valores finais na UI.

| Recurso | Caminhos principais |
| --- | --- |
| Tabelas | `GET/POST /data-tables`, `GET/PATCH/DELETE /data-tables/{id}` |
| Colunas | `GET/POST /data-tables/{id}/columns`, `PATCH/DELETE .../columns/{columnId}` |
| Linhas | `GET/POST .../rows`, `PATCH .../rows/update`, `POST .../rows/upsert`, `DELETE .../rows/delete` |
| Limpeza e dependências | `DELETE .../rows/clear`, `GET /data-tables/{id}/dependencies` |

A atualização de coluna permite nome e posição, não troca de tipo; tentar `type` no PATCH recebeu `400`. Os tipos consultados são `string`, `number`, `boolean` e `date`. As operações de update/upsert usam filtros estruturados; delete filtrado envia o filtro por query. Há diferenças entre `returnType` na inserção e `returnData` em outras operações. Importação via `fileId` pressupõe upload autenticado por sessão na UI; não é um upload geral por API key.

O n8n-agent ainda bloqueia `/data-tables` na allowlist do comando genérico e não tem módulos/tools dedicados. É preciso acrescentar a família, tratar paginação e filtros, e distinguir schema versionável de dados de produção. O MCP nativo oferece operações de Data Tables, mas a API REST cobre também operações de linhas que não constavam entre as tools nativas anunciadas nessa sessão.

### Exemplo de contrato para implementar Data Tables

Estes exemplos descrevem requisições REST relativas a `/api/v1`; **ainda não são comandos executáveis pelo `cloud api` atual**, cuja allowlist bloqueia essa família. Usar o cliente REST autorizado com `X-N8N-API-KEY`, sem versionar a chave.

Criar uma tabela: `POST /data-tables`, guardando o ID da resposta:

```json
{
  "name": "Exemplo de integracao",
  "columns": [
    {"name": "externalId", "type": "string"},
    {"name": "score", "type": "number"},
    {"name": "ativo", "type": "boolean"}
  ]
}
```

Inserir uma linha: `POST /data-tables/{id}/rows`:

```json
{"data":[{"externalId":"exemplo-001","score":10,"ativo":true}],"returnType":"all"}
```

Simular atualização: `PATCH /data-tables/{id}/rows/update`:

```json
{
  "filter": {"type":"and","filters":[{"columnName":"externalId","condition":"eq","value":"exemplo-001"}]},
  "data": {"score":15},
  "dryRun": true,
  "returnData": true
}
```

Conferir o preview e, para aplicar, reenviar com `dryRun: false`. Para upsert, usar `/rows/upsert` com POST e incluir na propriedade `data` os valores necessários para a eventual inserção. Ler depois por GET para verificar persistência; percorrer `nextCursor` quando houver. O DELETE filtrado usa o mesmo objeto de filtro, serializado em JSON e codificado na query, não no body. Nunca substituir uma exclusão filtrada pelo endpoint `/rows/clear`.

Para renomear/reordenar coluna, usar `PATCH /data-tables/{id}/columns/{columnId}` com `{"name":"nota","index":1}`; consultar as colunas para obter IDs e conferir a posição. Não enviar `type` nessa atualização.

## 5. Credenciais, Globals e catálogo de nodes

Criou-se uma credencial HTTP fictícia, com atualização de nome e dados, update parcial e uso por um HTTP Request. Um webhook temporário confirmou que o header atualizado foi aplicado; depois foi despublicado e removido. Uma credencial descartável também foi excluída. Nenhum valor de credencial anterior foi consultado.

O MCP `list_credentials` retorna metadados. A API REST permite criar, atualizar e excluir credenciais conforme seus scopes; a chave usada não tinha leitura de credenciais (`GET` retornou `403`), embora permitisse as escritas testadas. A API key REST e o token MCP não são intercambiáveis.

O Globals estava com **This package failed to load**. Antes da reinstalação feita pelo administrador: busca sem resultado, definição do node ausente, schema de `globalConstantsApi` com `404` e criação de credencial rejeitada como tipo desconhecido. Depois: catálogo e schema disponíveis, credencial fictícia criada e atualizada, node adicionado e execução bem-sucedida. Esse caso deve ser diagnosticado como pacote não carregado, em vez de tentar inventar os parâmetros ou regravar credenciais antigas.

O MCP nativo correto anunciou 79 ferramentas durante o teste. Para construir nodes, `search_nodes` resolveu HTTP Request v4.5, Data Table v1.1 e, após reinstalação, Global Constants v1. `get_node_types` trouxe definições, defaults, variantes e referências de credenciais. Foi criado um workflow novo na pasta de auditoria e adicionados nodes com `update_workflow`/`addNode`, deixando o servidor gerar UUID e estrutura. O teste final foi `Manual Trigger → Globals → HTTP Request`, executado com sucesso e conferido na interface pelo usuário.

Limitação importante: `validate_node_config` rejeitou HTTP Request sem URL, mas aceitou um tipo de node inventado. Portanto, validação de parâmetros não comprova existência/instalação/carregamento. Checar a disponibilidade antes e testar execução quando apropriado.

### Proposta de catálogo para o n8n-agent

Uma família futura `nodes list/search/describe/scaffold`, com ferramentas MCP equivalentes, deve:

- Resolver tipo e versão na instância alvo; distinguir instalado/carregado de oferecido pelo registro, ainda não instalado.
- Usar MCP nativo como fonte preferencial de definições e manter cache por instância, versão e pacote. Não carregar todas as definições no contexto da IA para cada edição.
- Gerar ID, nome único, versão, posição e parâmetros iniciais a partir dos defaults e variantes aplicáveis; mostrar os campos obrigatórios que continuam pendentes.
- Respeitar `displayOptions`, resource/operation/mode e opções carregadas dinamicamente. Campos específicos do n8n, como `type: json` em schemas de credencial, exigem tratamento próprio.
- Selecionar referências de credenciais sem copiar valores secretos para workflows/templates.
- Reaproveitar `local add-node`, acrescentando geração pelo catálogo e exposição MCP. O comando atual exige tipo, versão e parâmetros fornecidos pelo chamador.
- Manter exemplos TOON como exemplos de configuração e fallback para nodes sem schema, com indicação da procedência e compatibilidade.

As ferramentas nativas testadas oferecem busca e tipos sob demanda, não um endpoint público de enumeração exaustiva de todos os nodes carregados. `get_node_usage` representa uso em workflows, não o catálogo inteiro. `/types/nodes.json` retornou `401` com API key REST. Um futuro `nodes list --all` precisa definir uma fonte de enumeração autorizada/exportação; não pode apresentar resultados parciais de busca como uma lista completa.

## 6. Ordem sugerida de implementação

1. Corrigir YAML e distribuição/descoberta; diagnosticar instalação antiga e registrar MCP por cliente.
2. Corrigir contratos de push/tags, preservar campos obrigatórios e separar rascunho de publicação.
3. Implementar `project setup`/`start` e `doctor`, com identidade REST/MCP e descoberta de capacidades.
4. Integrar pastas/projetos/arquivamento ao sync e ao escopo, mantendo tags/manifest como fallback.
5. Adicionar Data Tables e gestão de credenciais com operações dedicadas.
6. Adicionar catálogo/scaffold de nodes com validação, cache e exemplos por versão.

Essas etapas ainda são recomendações. Nesta investigação foram alteradas a documentação de conexão e as afirmações antigas sobre a API; as mudanças funcionais do cliente não foram implementadas.

## Backlog no GitHub

O [roadmap de acompanhamento](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/19) reúne as issues com escopo, implementação sugerida, critérios de aceite, testes e dependências. Todas estão atribuídas a `Heitor-Tasso` e têm labels de tipo (`bug`, `fix` ou `feat`), área e prioridade. A [issue #1](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/1) mantém o histórico das alterações locais já existentes da API genérica e das proteções de projeto/pull.

| Issue | Trabalho | Prioridade |
| --- | --- | --- |
| [#2](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/2) | corrigir frontmatter YAML da skill e validar sua descoberta | P1 |
| [#3](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/3) | instalar skills e registrar MCP por cliente com merge seguro | P1 |
| [#4](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/4) | descobrir capacidades da API e ampliar o gateway cloud api | P1 |
| [#5](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/5) | adicionar doctor para instalação, root, API e identidade REST/MCP | P1 |
| [#6](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/6) | criar project setup interativo e retomável preservando project init | P1 |
| [#7](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/7) | separar payloads de leitura e escrita dos workflows no sync | P0 |
| [#8](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/8) | impedir republicação implícita no push e separar rascunho/publicação | P0 |
| [#9](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/9) | corrigir payload, renderização, paginação e limite de nomes das tags | P1 |
| [#10](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/10) | controlar retries, concorrência e reconciliação de escritas parciais | P1 |
| [#11](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/11) | gerenciar projetos, pastas e organização de workflows pela API pública | P1 |
| [#12](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/12) | sincronizar árvore remota de pastas e escopo por projeto/profile | P1 |
| [#13](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/13) | oferecer CRUD de Data Tables, colunas e linhas com filtros e preview | P1 |
| [#14](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/14) | gerenciar credenciais remotas por schema sem expor valores secretos | P1 |
| [#15](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/15) | adicionar catálogo de nodes por instância com schemas e diagnóstico de community nodes | P1 |
| [#16](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/16) | gerar nodes a partir do catálogo e expor edição estrutural no MCP local | P2 |
| [#17](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/17) | executar workflows e consultar histórico, versões e dependências | P2 |
| [#18](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/18) | adicionar regressões de contrato e smoke tests dos artefatos instalados | P1 |

P0 cobre os erros de payload e de publicação implícita antes de expandir o sync. P1 cobre correções e fundamentos; P2 depende dessas bases. As dependências de integração estão no corpo das issues. Este índice registra trabalho futuro; não indica que as funcionalidades foram implementadas.

## Validação e referências

- A suíte existente passou com 9 testes; o wheel foi gerado e inspecionado. Essa suíte não cobria os contratos remotos que falharam nos testes reais.
- Houve troca de token MCP durante a investigação: o primeiro pertencia a outra conta. Seu único workflow novo foi arquivado; a exclusão definitiva ficou para o usuário, pois o MCP só anunciava arquivamento e a chave REST correta não tinha acesso àquele recurso. Nenhuma configuração global de cliente foi gravada. O teste foi repetido com o token correto, confirmando que REST e MCP resolviam o mesmo projeto pessoal.
- Segredos de teste não foram adicionados a arquivos do repositório. Os IDs, respostas de auditoria e scripts temporários foram mantidos fora dele.
- [Guia de habilitação/autenticação e diagnóstico](AGENTES_E_IDES.md).
- [API pública e referência](https://docs.n8n.io/connect/n8n-api/api-reference.md).
- [Controller de pastas na versão 2.50.6](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/folders.public.controller.ts).
- [Controller de workflows na versão 2.50.6](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/workflows.public.controller.ts).
- [Controller de Data Tables na versão 2.50.6](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/data-tables.public.controller.ts).
- [MCP nativo: conexão](https://docs.n8n.io/connect/connect-to-n8n-mcp-server.md) e [tools](https://docs.n8n.io/connect/connect-to-n8n-mcp-server/mcp-server-tools-reference.md).
- [CLI oficial n8n](https://docs.n8n.io/connect/n8n-cli.md), que hoje também oferece gestão via API e instalação de skill; avaliar interoperabilidade, preservando os diferenciais locais/TOON/escopo deste projeto.
- [Workflow SDK](https://docs.n8n.io/connect/workflow-sdk).
- [Fonte do community node Globals](https://github.com/umanamente/n8n-nodes-globals).
- [Skills no Codex](https://developers.openai.com/codex/skills) e [configuração MCP](https://developers.openai.com/codex/mcp).

## Histórico anterior — conclusões dependentes da versão da época

Os textos abaixo são registros antigos. Afirmações de que pastas não existem na API ou de que o Manual Trigger só executa pela UI não descrevem o comportamento confirmado em 2.50.6. Os diagnósticos antigos de tags também devem ser lidos à luz dos testes acima.

---

Interessante! Analisei a diferença entre o JSON antes e depois de você mover o workflow para a pasta e o resultado
  foi surpreendente: o ID da pasta não aparece no corpo do JSON do workflow.

  O que mudou no JSON:
   1. Metadados de Projeto: Surgiu um campo shared que detalha o projectId (ex.: `proj_exemplo`), que é o ID do projeto
      que você enviou na URL.
   2. Campos de Auditoria: Campos como updatedAt, createdAt e versionCounter foram atualizados.
   3. Tags: Curiosamente, a tag que eu havia colocado (meu-projeto-n8n) não retornou no pull remoto, o que pode
      indicar que tags e pastas são tratadas como camadas externas ao "corpo" do workflow na API pública atual.

  Conclusão Técnica:
  Infelizmente, mudar apenas o arquivo JSON não parece ser suficiente para definir a pasta. O n8n trata a organização
  em pastas (Folders) e Projetos como uma associação feita via banco de dados/API de gerenciamento, e não como uma
  propriedade interna do nó ou do workflow (como são as settings).

  Para automatizarmos isso no futuro via MCP, precisaríamos de uma das duas coisas:
   1. Um endpoint específico na API do n8n que aceite o folderId durante a criação/migração (que a API pública atual
      ainda é limitada nisso).
   2. Uma atualização no n8n-agent (CLI) que suporte esse parâmetro extra, caso ele descubra um endpoint "escondido"
      ou use a API interna.

  Por enquanto, o fluxo de "Criar via CLI -> Mover via UI" parece ser o único caminho, mas já sabemos que o projectId
  fica vinculado corretamente após a movimentação!

---

✦ Consegui identificar e corrigir os dois pontos!

  1. Correção do nó de Set (Schema v3.2)
  O nó de Set estava aparecendo vazio porque eu usei um formato antigo de JSON. Na versão 3.2+ do n8n, a estrutura
  mudou de values para assignments.
   - Ação: Atualizei o arquivo local teste-funcionamento.json com o esquema correto e dei um push para o servidor.
   - Status: Agora, se você abrir o workflow no n8n, o nó "Set Result" deve mostrar o campo resultado preenchido com
     "MCP Funcionando!".

  2. Teste de Tags
   - Criação: Criei com sucesso uma nova tag chamada outra-tag-teste-gemini via CLI.
   - Observação: Tentei aplicar a tag diretamente pelo comando --apply, mas recebi um erro de validação da API do n8n.
     Isso confirma que as tags são entidades separadas e o n8n é bem rígido sobre como elas são associadas via API. O
     fato de eu ter conseguido criar a tag prova que a comunicação com o MCP está funcionando, mas a associação parece
     exigir um formato de payload que a CLI ainda está ajustando.

  3. Teste de Execução
  Eu não executei o workflow anteriormente porque o nó Manual Trigger só pode ser disparado manualmente pela interface
  do usuário ou por um webhook (que não configuramos).
   - Ação: Por favor, clique em "Execute Workflow" novamente no seu n8n.
   - Próximo passo: Assim que você clicar, eu rodarei o comando para ler a nova execução e validar que o dado "MCP
     Funcionando!" agora aparece corretamente.

  Estou aguardando o seu "OK" após a execução!

---

 Analisei o log da sua execução (ID 1400) e descobri algo curioso: o n8n ainda estava usando uma versão interna
  "fantasma" do nó que estava vazia, possivelmente por uma incompatibilidade entre a versão 3.2 que eu usei e o que o
  servidor esperava.

  O que eu fiz agora:
   1. Upgrade do Nó: Atualizei o nó de Set para a versão 3.4 (que é a mesma que vi funcionando em outros workflows
      seus).
   2. Push Forçado: Reenviei o workflow para garantir que o servidor "esqueça" a versão antiga e use a nova estrutura
      de assignments.
   3. Tags: Removi a tag de teste e deixei apenas a meu-projeto-n8n.

  Por favor, rode o workflow mais uma vez no n8n.
  Agora deve funcionar sem erro e o campo resultado deve finalmente aparecer. Assim que você rodar, eu leio o
  resultado aqui!

  ---
