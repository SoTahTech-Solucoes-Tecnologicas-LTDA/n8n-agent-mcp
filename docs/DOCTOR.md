# Diagnóstico da instalação e das conexões

`n8n-agent doctor` (também `project doctor`) produz diagnóstico humano ou estruturado, sem instalar pacotes nem modificar a instância. O padrão é offline: inspeciona instalação, executáveis no PATH, projeto, assets e registros dos clientes; executa somente handshake `initialize`/`tools/list` do MCP **local**. Não invoca tools cloud durante esse handshake.

```bash
n8n-agent doctor --root /caminho/do/projeto --format json
n8n-agent doctor --root /caminho/do/projeto --project-id ID_ESPERADO --format text
```

A saída inclui runtime Python, pacote/versão/origem, entrypoints, intérpretes dos scripts e caminhos resolvidos de `n8n-agent`/`n8n-agent-mcp`. Origem `direct_url.json` perde credenciais embutidas, query e fragmento. Uma instalação antiga `n8n-agent-tools`, outro ambiente nos entrypoints, tools diferentes ou handshake inválido geram divergência e ação de correção. O doctor **não** reinstala automaticamente. Uma ferramenta faltante não é inferida apenas pelo número: nomes e quantidade são comparados com o servidor do runtime atual.

Root sem projeto inicializado ou ID diferente do esperado é recusado antes das consultas remotas. O diagnóstico mostra cwd/root, configuração e local-only. Para detectar root que contém outro projeto válido, informe `--project-id`; não há como adivinhar qual projeto o usuário pretendia.

Os assets do wheel são verificados com parser YAML real. Registros Codex, Claude Code, Gemini CLI e Copilot CLI são lidos nos dois escopos, preservando seu conteúdo e sem executar instalação. Campos faltantes/divergentes e skill instalada com YAML inválido são reportados. Asset incluído no wheel, registro em arquivo, handshake e descoberta da skill pelo cliente são verificações distintas. O doctor deixa descoberta/ativação do plugin pendentes de confirmação no próprio cliente; consulte [registro de clientes](REGISTRO_CLIENTES.md).

Cada handshake tem prazo. O conjunto de probes locais também tem orçamento: se ele acaba, os probes restantes ficam `not_run_budget` e a saída marca `partial`. Um processo local que excede prazo é encerrado. Nenhum erro bruto de subprocesso, resposta HTTP, token ou header é incluído no diagnóstico.

## Conexão e exposição de segredos (offline)

`connection` mostra a presença e a origem da chave (`api_key_source`: `env`, `local_config`, `store`, `instance`, `command` ou `versioned_config`) e o vínculo da chave ao host (`host_binding`: `bound`, ou `pending` para registro legado sem host que será vinculado no primeiro uso a um host do próprio store pessoal; com host do repositório ou do ambiente, o registro legado fica `blocked` até `project migrate --apply --include-personal-store`, `project setup --host URL` ou `project credentials set --host URL`). Mostra também `status: blocked` com a ação quando o profile está bloqueado: segredo em config versionado, host recusado pela validação estrita (usuário, senha, query, fragmento, barra invertida, espaços ou caracteres de controle) ou chave sem vínculo com o host efetivo (host divergente do registro do store, chave do `n8n-agent.local.json` sem o host do mesmo arquivo, chave do ambiente com host que nenhum registro pessoal vincula a ela). Com host recusado, `host` vem vazio, nunca o servidor que um parser leria num host forjado. `native_status: blocked` e `native_action` aparecem quando o token salvo do MCP nativo não seria enviado à `nativeMcpUrl` do próprio registro. O modo offline não executa comandos de segredo e não grava no store. `--host` e `--api-key` só valem com `--online` e juntos, como nos comandos `cloud`; o diagnóstico offline não os usa.

`secret_exposure` lista achados com nível, identificador, detalhe e ação. Os achados citam só nomes de arquivos, profiles, campos, instâncias e caminhos de backup, nunca valores. As ações trazem o comando exato, com o `--root` antes do subcomando em `project credentials` (`n8n-agent project credentials --root <repo> set ...`). O `status` é `error`, `warning` ou `ok`; recomendações não mudam o status.

| `check` | Nível | Quando |
| --- | --- | --- |
| `versioned_config_secret` | erro | `api_key`, `apiKey`, `N8N_API_KEY`, `api_key_command`, valor literal em `secrets` ou `host` com usuário, senha, query ou fragmento num config versionado, em profiles ou no nível raiz. A ação indica `project migrate --apply --include-personal-store`. |
| `local_config_secret` | aviso | Os mesmos campos em `n8n-agent.local.json`, que é aceito (a chave só com o host do mesmo arquivo) mas fica ao alcance de agentes na pasta do repositório. |
| `store_permissions` | erro | `credentials.json` com permissão para grupo/outros, ou diretório do store gravável por eles (POSIX). |
| `store_inside_repository` | erro | O store pessoal resolve para dentro do repositório. |
| `store_plaintext_key` | recomendação | Profile deste repositório, ou instância usada por ele, com chave em texto em vez de `--api-key-command`. A ação traz o comando por registro (`--instance NOME ... --no-link` para instâncias). |
| `store_unbound_key` | recomendação | Registro legado com chave (em texto ou por comando) e sem host: a chave não é enviada até ser vinculada por decisão sua, porque o host do config do repositório ou do ambiente não a vincula sozinho. A ação é `--host URL` (ou `project migrate --apply --include-personal-store`, que usa o host do config), mantendo a chave ou o comando salvos. |
| `store_backup_plaintext_key` | recomendação | Backup do store pessoal (pasta `backups/` ao lado do `credentials.json`) com chave em texto, inclusive depois da troca por referência por comando. A ação é conferir a conexão e apagar esses backups. |
| `claude_unprotected` | aviso | n8n-agent registrado no Claude Code (skill ou MCP, projeto ou pessoal) sem todas as regras de `project register --client claude --protect-secrets`, somando `.claude/settings.json`, `.claude/settings.local.json` e o settings pessoal. Com o store em link simbólico, exige as regras do caminho do link e do destino real. |
| `gitignore_local_config` | aviso | `.gitignore` sem `n8n-agent.local.json` (ou `*.local.json`). |
| `local_config_tracked` | erro | `n8n-agent.local.json` rastreado pelo Git (`git add -f` ou commit anterior à regra do `.gitignore`). A execução o trata como config versionado: segredo nele nunca é usado, e host e `apiKeyEnv` dele não vinculam chave. A ação é `git rm --cached`, e uma chave que esteve nele precisa ser gerada de novo. |
| `env_file_api_key` | aviso | `N8N_API_KEY` com valor em `.env` ou `tools/.env` do repositório. Esta versão não lê esses arquivos, que ficam ao alcance de agentes. A ação é mover a chave para o store (`project migrate --apply --include-personal-store`) e apagar a linha. Só o nome da variável aparece. |

Detalhes e o modelo de ameaça estão em [Segurança de chaves e credenciais](SEGURANCA_CREDENCIAIS.md).

## REST e MCP nativo são conexões independentes

Consultas remotas exigem flags explícitas:

```bash
n8n-agent doctor --root /caminho/do/projeto --profile dev --online
n8n-agent doctor --root /caminho/do/projeto --profile dev --native
n8n-agent doctor --root /caminho/do/projeto --profile dev --online --native --format json
```

`--online` usa o mesmo `build_client` das operações cloud e consulta `/discover` com cache desativado. Com ele, uma chave por referência de comando é obtida do gerenciador (que pode pedir aprovação), e um registro legado sem host só é vinculado quando o host vem do próprio store pessoal (com host do repositório ou do ambiente, a conexão fica bloqueada até o vínculo explícito). Também pode ler **uma pasta preexistente** de `/projects/personal/folders`, selecionando `id` e `project`, para obter o projeto pessoal do ator REST. Não cria pasta ou recurso para verificar identidade. Se não houver pasta, relação `homeProject` na resposta ou permissão/licença/endpoint, a evidência fica indisponível. A lista geral `/projects` não prova a identidade de quem possui a API key.

`--native` usa Streamable HTTP com autenticação própria. Configure `N8N_MCP_URL` com a **Server URL** de **Settings → Instance-level MCP → Connect** e `N8N_MCP_TOKEN` com o token do MCP. Alternativamente, armazene os valores nos segredos pessoais do profile, chaves `nativeMcpUrl` e `nativeMcpToken`. Esse armazenamento fica fora do repositório; referências `{ "env": "NOME_DA_VARIAVEL" }` são aceitas no secret store. O token também pode ser uma referência por comando (`project credentials set --native-token-command "..."`), executada só quando `--native` conecta. Um token salvo só é enviado à `nativeMcpUrl` do mesmo registro (profile ou instância): `N8N_MCP_URL` diferente sem `N8N_MCP_TOKEN` no ambiente resulta em `host_binding`, sem executar o comando. `N8N_MCP_TOKEN` sem `N8N_MCP_URL` só vai a uma `nativeMcpUrl` salva junto do mesmo token; defina os dois juntos. Segredos do config versionado e a API key REST **não** servem como fallback para autenticação MCP.

A conexão nativa é opcional. Sua ausência/falha não impede REST suportado. OAuth deve ser concluído em um cliente oficial compatível; esta bridge não implementa fluxo OAuth nem converte a API key REST em token MCP. O doctor orienta o caminho de conexão, sem habilitar recursos globais.

| Resposta nativa | Diagnóstico |
| --- | --- |
| 401 | Autenticação MCP própria recusada; confira token ou OAuth no cliente |
| 403 | Scope, permissão ou licença podem restringir; não prova falta de licença |
| 404 | Rota/proxy, módulo desabilitado ou versão sem suporte |
| Redirect | Recusado; bearer nunca é encaminhado para outro destino |
| Timeout/conexão interrompida | Sem retry automático; não apresenta resultado como completo |

`--online` e `--native` respeitam local-only antes da rede. `--allow-cloud` é uma exceção somente quando o usuário autoriza expressamente aquela consulta. Sem essa exceção, o doctor retorna `blocked_local_only`; o diagnóstico offline continua disponível.

## Identidade e referências

Mesmo host não prova mesma conta. Um projeto compartilhado ou um projeto pessoal **visível** também não prova propriedade do ator MCP.

Quando o probe REST encontra `homeProject.id` pelo alias pessoal e `search_projects(type=personal)` devolve um conjunto completo, a ausência daquele ID no MCP detecta **contexto de projeto incompatível**: `identity.status=mismatch`, `kind=project_context`. Isso pode refletir conta ou grant/escopo diferente; o diagnóstico não afirma uma causa sem evidência. A presença do projeto continua `unverified`, pois visibilidade não prova identidade. Listagem incompleta/negada, ausência de evidência e contrato desconhecido também ficam `unverified`.

Reutilização de IDs entre REST/MCP fica bloqueada enquanto não houver identidade confiável verificada. Isso não bloqueia operações REST independentes: resolva IDs pela própria conexão utilizada. O doctor retorna `rest.personal_project_id` quando houver evidência do alias pessoal, distinto do ID local de `n8n-agent.json`.

Para integrações internas, `common.native_mcp.compare_identity(rest, native)` compara evidências explícitas vinculadas ao ator (`actor_bound=true`), uma autoridade confiável e `subject` e/ou `personal_project_id`. Analisa todos os campos disponíveis e prioriza qualquer divergência. `require_matching_identity(report)` recusa tanto mismatch quanto unverified. Dados recebidos de `search_projects` ou texto de `get_instance_context` não devem ser transformados em evidência actor-bound apenas porque contêm um ID.

## Contratos para setup e catálogo

- `n8n_project.doctor.diagnose(root, profile=..., online=False, native=False, ...)` é o diagnóstico compartilhado por CLI e MCP `project_doctor`.
- `NativeMCPClient.from_profile(root, profile=..., allow_cloud=False, timeout=...)` faz guards de root/local-only e lê URL/token pessoais. `native_connection` fornece namespace SHA-256 que inclui root/profile/URL/autenticação; não use somente host como chave de cache.
- `initialize()`, `list_tools()` e `call_tool(name, arguments)` usam JSON-RPC Streamable HTTP, JSON ou SSE, sessão/protocolo, limite de resposta e timeout. A bridge não segue redirects nem repete chamadas. `list_tools()` percorre cursores e falha explicitamente se houver truncamento/repetição, sem apresentar lista parcial como catálogo completo.
- `call_tool(..., cross_connection_ids=True)` exige `client.identity` verificada. Catálogo/schema sem IDs de recursos não exige identidade cruzada. Quando houver IDs de credencial/workflow/projeto obtidos pela outra conexão, o chamador deve marcar esse argumento ou chamar `require_matching_identity` antes da operação.
- A allowlist de leitura inclui `search_nodes`, `get_node_types`, `explore_node_resources`, `validate_node_config`, `list_credentials`, `search_projects` e `get_instance_context`, além das leituras de workflows/SDK/uso. Uma tool precisa ser anunciada; `readOnlyHint=false` a bloqueia. Execução e mutações são recusadas antes de enviar requisição, mesmo que o servidor as anuncie.
- `structured_result` lê conteúdo estruturado ou JSON textual. Não converte TypeScript/texto livre em schema ou identidade inventados. `get_node_types` pode devolver `definitions` textual.

Os testes usam fixtures e um servidor HTTP descartável em loopback, incluindo JSON/SSE, sessão, paginação, erros 401/403/404, redirects, cancelamento, timeout, stream sem newline, identidade e isolamento de profiles. O handshake local é real. **Nenhuma instância n8n nem autenticação OAuth real foi validada nesta entrega.**

Fontes oficiais consultadas em 03/12/2026: [transporte MCP](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports), [conexão MCP n8n](https://docs.n8n.io/connect/connect-to-n8n-mcp-server), [tools nativas](https://docs.n8n.io/connect/connect-to-n8n-mcp-server/mcp-server-tools-reference), [controller público de pastas](https://github.com/n8n-io/n8n/blob/master/packages/cli/src/public-api/v1/controllers/folders.public.controller.ts), [DTO/select de pastas](https://github.com/n8n-io/n8n/blob/master/packages/@n8n/api-types/src/dto/folders/list-folder-query.dto.ts), [search_projects](https://github.com/n8n-io/n8n/blob/master/packages/cli/src/modules/mcp/tools/search-projects.tool.ts). Contratos anunciados pela instância têm precedência sobre suporte presumido pela versão.
