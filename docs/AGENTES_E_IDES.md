# Usando com Codex, Claude, Gemini, Copilot e IDEs

Para preparar o projeto e registrar os clientes pelo assistente, use `n8n-agent project setup`. Ele preserva configurações existentes e permite retomar etapas; [opções, autorização remota e recuperação](SETUP.md). Registro concluído ainda exige recarregar e aprovar o servidor no cliente.

O comando MCP é sempre:

```bash
n8n-agent mcp
```

Em projetos inicializados com `--with-mcp`, o arquivo `.mcp.json` já aponta para esse comando. Esse formato é usado pelo Claude Code; outros clientes precisam de sua configuração própria. Instalar a CLI com `uv tool install` não registra automaticamente o MCP nem instala a skill em cada agente.

Use [o registro explícito por cliente](REGISTRO_CLIENTES.md): `n8n-agent project register --client codex --scope project` mostra o plano; acrescente `--apply` após revisá-lo. O comando instala a skill e mescla a configuração MCP, preservando outras entradas. O registro portátil confere o ID do projeto; os snippets manuais abaixo exigem cuidado com cwd.

## Conectar o MCP local ao agente

Execute o agente dentro do projeto inicializado com `n8n-agent.json`. `N8N_AGENT_ROOT=.` é relativo ao diretório em que o servidor começa; em configurações globais/pessoais, use o caminho absoluto do projeto. Confira também se o processo do agente consegue encontrar o executável `n8n-agent` no PATH.

| Cliente | Configuração do MCP local | Local comum de skills do projeto |
| --- | --- | --- |
| Codex | `.codex/config.toml`, em projeto confiável, ou `~/.codex/config.toml` | `.agents/skills/<nome>/SKILL.md` |
| Claude Code | `.mcp.json`, com aprovação do servidor no cliente | `.claude/skills/<nome>/SKILL.md` |
| Gemini CLI | `.gemini/settings.json`, chave `mcpServers` | `.gemini/skills/<nome>/SKILL.md` |
| Copilot CLI | `.github/mcp.json` ou `~/.copilot/mcp-config.json` | `.github/skills/<nome>/SKILL.md` |

Exemplo para Codex, em `.codex/config.toml` do projeto:

```toml
[mcp_servers.n8n-agent]
command = "n8n-agent"
args = ["mcp"]

[mcp_servers.n8n-agent.env]
N8N_AGENT_ROOT = "."
```

Mescle essa entrada com a configuração existente. Depois, confira o servidor com `/mcp` no agente. O plugin em `plugins/n8n-agent-mcp` também precisa ser instalado pelo mecanismo de plugins do cliente; sua presença neste checkout não o ativa.

## Conectar também o MCP nativo do n8n

Há duas conexões diferentes:

| Conexão | Como inicia | Credencial | Para que serve |
| --- | --- | --- | --- |
| MCP local deste projeto | `n8n-agent mcp`, via stdio | Profiles/credential store para operações cloud | Edição local, índices, diffs, exemplos TOON e sync pela API pública |
| MCP nativo da instância | URL terminada em `/mcp-server/http`, via HTTP | OAuth ou token próprio do MCP nativo | Buscar tipos de nodes, obter schemas, validar parâmetros e usar ferramentas nativas de workflows/Data Tables |

O MCP nativo é um complemento opcional. A CLI e o MCP local continuam funcionando com a API pública sem habilitá-lo. Para construir nodes com os tipos da própria instância, conecte também o nativo. As ferramentas locais `n8n_nodes_*` oferecem uma bridge de leitura quando `native=true` é solicitado; não reexportam automaticamente todas as tools anunciadas pela instância.

### Qual conexão usar para cada tarefa

A comparação abaixo registra o que foi observado em **n8n 2.50.6**, em 02/12/2026. O contrato e as ferramentas anunciadas pela instância têm precedência sobre uma lista fixa de recursos.

| Tarefa | API pública REST | MCP nativo | Situação neste cliente |
| --- | --- | --- | --- |
| Editar arquivos locais, diff, índice e exemplos TOON | Não trabalha nos arquivos do repo | Não trabalha nos arquivos do repo | CLI e MCP local |
| Pastas, mover/renomear e arquivar workflows | Operações públicas na referência 2.50.6 | Depende das ferramentas anunciadas | `cloud projects/folders/workflow/sync` e MCP equivalentes; árvore por IDs e seletores por profile |
| Criar projetos de equipe | Depende de licença, conta e scopes | Depende da capacidade da instância | Bloqueado na instância testada; não foi validada criação de projeto de equipe |
| Data Tables: tabelas, colunas e linhas | CRUD, filtros, upsert e dry-run na referência 2.50.6 | Sem todas as operações REST de linhas na sessão histórica | `cloud data-tables` e `n8n_cloud_data_tables`; preview remoto e schema separado dos dados |
| Credenciais usadas pelos nodes | Schema, criação, atualização parcial e exclusão conforme scopes | Listagem de metadados e alteração de descrição; sem CRUD geral anunciado | `cloud credentials` e `n8n_cloud_credentials`; entrada segura e referências sem valores |
| Catálogo e defaults dos nodes | Sem enumeração pública completa confirmada | Busca, definições e opções dinâmicas | `nodes list/search/describe/scaffold/options` e `n8n_nodes_*`; bridge opcional, snapshots autorizados e fallback TOON |
| Executar workflow manualmente | `/workflows/{id}/run` na referência 2.50.6 | Depende das tools anunciadas | `cloud lifecycle run/watch` e `n8n_cloud_lifecycle`; intenção de escrita explícita e acompanhamento sem repetir execução |
| Rascunho e publicação | `publishIfActive`, `/publish`, `/unpublish` na versão testada | Usar o contrato de cada ferramenta | Push salva rascunho; publicação exige ação explícita. Sem contrato seguro, salvar workflow publicado é bloqueado |

O token MCP não dá acesso equivalente à API key REST. São autenticações e superfícies de operações distintas, sujeitas também à conta, ao projeto, à licença e aos scopes. A mesma URL de host não garante a mesma identidade.

`cloud lifecycle` também oferece history/version/dependencies e rollback para rascunho. Executar pode produzir efeitos nos serviços conectados e usa a última versão salva no servidor, que pode diferir da publicada e do arquivo local. Timeout/cancelamento só interrompe a observação local. Rótulos da versão histórica não renomeiam o workflow durante rollback; publicação continua separada. Consulte [contratos, acompanhamento e limites da restauração](LIFECYCLE.md).

### Operações REST já acessíveis pelo comando genérico

Depois de inicializar o projeto, salvar/testar as credenciais e escolher o profile, é possível consultar pastas e criar uma pasta pela API pública:

```bash
n8n-agent project credentials test --profile prod
n8n-agent cloud api GET /projects/personal/folders --profile prod --format json
n8n-agent cloud api POST /projects/personal/folders \
  --body-json '{"name":"Meu projeto"}' --write --profile prod --format json
```

Copie o ID retornado para criar uma subpasta, trocando `ID_DA_PASTA` abaixo pelo valor real:

```bash
n8n-agent cloud api POST /projects/personal/folders \
  --body-json '{"name":"Workflows","parentFolderId":"ID_DA_PASTA"}' \
  --write --profile prod --format json
```

Para consultar o schema de uma credencial, sem ler seus valores:

```bash
n8n-agent cloud api GET /credentials/schema/httpHeaderAuth \
  --allow-sensitive --profile prod --format json
```

Esses exemplos fazem consultas e criações reais no profile escolhido. Se o projeto estiver em `local-only`, use `--allow-cloud` apenas quando quiser liberar aquela operação. O gateway coleta cursores com `--paginate` e usa `skip`/`take`/`count` para pastas. `--max-pages` limita a coleta; `--max-results` limita a apresentação. Confira `complete` e os metadados de paginação antes de tratar o resultado como completo.

`/data-tables` e `/discover` são permitidos no gateway. `cloud discover --refresh` consulta as capacidades da conexão; `doctor` verifica instalação e registros offline, com `--online` e `--native` para diagnóstico remoto explícito. Veja [capacidades e gateway](API_CAPABILITIES.md) e [doctor e identidade](DOCTOR.md).

### 1. Habilitar na instância

1. Abra **Settings → Instance-level MCP** no n8n.
2. Habilite **Enable MCP access** com uma conta owner/admin.
3. Em **Connect** / **Connect a client**, copie a **Server URL** e escolha OAuth ou API key. Os nomes e a disposição dos controles variam conforme a versão.
4. Use a URL completa mostrada ali, por exemplo `https://n8n.example.com/mcp-server/http`. A URL do editor ou de `/settings/api` não serve como endereço MCP.

Habilitar esse recurso altera uma configuração da instância: a instalação da CLI não faz isso automaticamente. O administrador deve realizar essa etapa.

### 2. Autenticar o cliente

OAuth é o caminho recomendado para uso habitual e evita copiar tokens. Use um nome diferente, como `n8n-native`, para manter as duas conexões identificáveis.

**Codex:**

```bash
codex mcp add n8n-native --url https://n8n.example.com/mcp-server/http
codex mcp login n8n-native
```

Conclua a autorização no navegador. Depois, confira `/mcp` na sessão do agente; reinicie/reconecte o cliente se a nova conexão ainda não aparecer.

**Claude Code:**

```bash
claude mcp add --transport http n8n-native https://n8n.example.com/mcp-server/http
```

No Claude Code, abra `/mcp`, escolha `n8n-native` e autentique.

**Gemini CLI:**

```bash
gemini mcp add --transport http n8n-native https://n8n.example.com/mcp-server/http
```

No Gemini CLI, abra `/mcp`, escolha o servidor e conclua o OAuth.

Para testes com token, use o token da aba **API key** em **Instance-level MCP → Connect**. Ele é diferente da API key criada em **Settings → n8n API**: REST usa `X-N8N-API-KEY`; MCP nativo usa `Authorization: Bearer`. Não coloque tokens em arquivos versionados. Um exemplo de configuração pessoal do Codex usando variável de ambiente:

```toml
[mcp_servers.n8n-native]
url = "https://n8n.example.com/mcp-server/http"
bearer_token_env_var = "N8N_MCP_TOKEN"
```

Disponibilize `N8N_MCP_TOKEN` ao processo que executa o cliente. Apps iniciados pela interface gráfica podem não herdar as variáveis do seu terminal.

### 3. Usar o catálogo de nodes

Depois de autenticar, peça ao agente para listar as ferramentas anunciadas pelo MCP nativo. Quando disponíveis, o fluxo para construir um node é:

1. `search_nodes` para resolver tipo, versão e variantes de recurso/operação.
2. `get_node_types` para ler os parâmetros reais. `nodeIds` recebe objetos, por exemplo `[{"nodeId":"n8n-nodes-base.httpRequest"}]`.
3. Preencher os parâmetros e usar `validate_node_config` antes de salvar o workflow.

Alguns campos são carregados dinamicamente; `explore_node_resources` pode consultar as opções usando uma credencial autorizada. A existência de um schema não preenche credenciais nem define as escolhas de negócio da automação.

Confirme também que o pacote está instalado e carregado. Na investigação da versão 2.50.6, `validate_node_config` retornou `valid=true` para um tipo de node inexistente; esse resultado, sozinho, não comprova que o node poderá executar. `search_nodes` também pode oferecer community nodes verificados **ainda não instalados**, em uma seção separada. Preserve essa distinção ao montar o workflow.

O [catálogo e scaffold local](NODE_CATALOG.md) oferecem essa seleção sem exigir o JSON inteiro do node:

```bash
n8n-agent nodes search --query 'http request' --native
n8n-agent nodes describe n8n-nodes-base.httpRequest --native --version 4.5
n8n-agent nodes scaffold n8n-nodes-base.httpRequest --native --version 4.5 \
  --workflow workflows/demo.json --param url=https://example.com --dry-run
```

Esses comandos consultam o MCP nativo explicitamente; o workflow local precisa existir. `--dry-run` impede alterar o arquivo, mas permite as leituras nativas solicitadas. Use `--catalog-file` com snapshot autorizado para trabalhar sem rede. O parser interpreta um subconjunto conservador das definições TypeScript; variantes, tipos e obrigatoriedades não resolvidos ficam em `pending`. `local_ready` descreve a estrutura local: execução e credenciais em runtime continuam `not_validated`. `--apply` insere somente no arquivo local; push/publicação são ações separadas.

`local add-node` continua disponível para inserção explícita. Add/remove/connect/format também têm ferramentas MCP locais com diff e aplicação deliberada. As rotas internas `/types/nodes.json` não são uma API pública de catálogo e não são usadas como fallback.

### Credenciais e community nodes

O MCP nativo oferece `list_credentials` com metadados, sem os valores secretos. A API pública pode criar, atualizar e remover credenciais conforme os scopes; o schema de um tipo é consultado em `GET /api/v1/credentials/schema/{credentialTypeName}`. Use `cloud credentials schema TIPO --allow-sensitive` e os [comandos dedicados de credenciais](REMOTE_CREDENTIALS.md) para entrada por stdin, referências de ambiente, arquivo pessoal protegido ou prompt oculto. Escritas exigem `--write --allow-sensitive`; a chave de conexão REST continua separada das credenciais usadas pelos nodes.

Mesmo usando o mesmo host, a API key REST e o token MCP podem pertencer a contas diferentes. Confira o projeto pessoal retornado por `search_projects` e os projetos/escopos resolvidos pela API antes de cruzar IDs de workflows, pastas e credenciais entre as conexões. O bootstrap deve verificar a identidade e o projeto de cada conexão.

Se **Settings → Community nodes** mostrar **This package failed to load**, a presença de uma credencial antiga desse pacote não significa que seu tipo ainda esteja carregado. No teste com `n8n-nodes-globals`, o catálogo não encontrou o node, o schema de `globalConstantsApi` retornou `404` e a criação de uma credencial nova retornou `type is not a known type`. Depois que o administrador reinstalou o pacote, busca e definições passaram a funcionar, o schema respondeu `200` e um workflow novo executou com uma credencial fictícia criada e atualizada pela API. Reinstalação ou atualização do pacote deve ser tratada como manutenção da instância, pois pode afetar workflows que já o utilizam.

### Diagnóstico rápido

| Sintoma | O que verificar |
| --- | --- |
| `n8n-agent` funciona em bash, mas não aparece no agente | Registro MCP no formato do cliente, instalação da skill/plugin, PATH e diretório inicial do servidor |
| `/mcp-server/http` retorna `404` | MCP nativo desabilitado, versão sem a rota ou proxy sem encaminhamento. Na instância 2.50.6 testada, habilitar MCP mudou a resposta de `404` para `401` |
| MCP nativo retorna `401` | Falta OAuth/token próprio do MCP; a chave REST não substitui essa autenticação |
| API retorna `403` mesmo com todas as opções de chave selecionadas | Verificar scopes efetivos, permissões da conta/projeto e recursos habilitados pela licença. `GET /api/v1/discover` ajuda a verificar as operações acessíveis na versão instalada |
| Workflow aparece na busca, mas o MCP nativo não consegue lê-lo/alterá-lo | Conferir **Available in MCP**, permissões e autenticação. Exposição e busca têm regras diferentes |

O modo `local-only` deste projeto bloqueia as ferramentas cloud do MCP local. Ele não controla uma conexão independente com `n8n-native`; o agente também deve respeitar o pedido de trabalho local ao decidir usar o servidor remoto.

Referências oficiais: [conexão ao MCP nativo](https://docs.n8n.io/connect/connect-to-n8n-mcp-server.md), [exemplos por cliente](https://docs.n8n.io/connect/connect-to-n8n-mcp-server/mcp-client-examples.md), [ferramentas nativas](https://docs.n8n.io/connect/connect-to-n8n-mcp-server/mcp-server-tools-reference.md), [MCP no Codex](https://developers.openai.com/codex/mcp) e [skills no Codex](https://developers.openai.com/codex/skills).

## Fluxo esperado do agente

1. Ler `project_config_read` e `project_scope_read`.
2. Rodar `n8n_local_list` ou `n8n_local_search`.
3. Indexar o workflow alvo com `n8n_local_index`.
4. Ler só nodes necessários com `n8n_local_get_node` e conexões com `n8n_local_get_connections`.
5. Editar localmente com dry-run antes de `apply=true`.
6. Validar com `n8n_local_validate`.
7. Usar cloud apenas quando o usuário pedir sync/pull/push/diff.

## Local-only por sessão MCP

Quando o usuário pedir trabalho só local neste chat, o agente deve chamar:

```text
project_mode_set scope=session mode=local-only
```

Isso bloqueia wrappers `n8n_cloud_*` na sessão MCP.
