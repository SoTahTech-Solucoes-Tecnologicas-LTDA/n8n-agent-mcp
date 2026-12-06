# Matriz de compatibilidade e evidência

O suporte é decidido pelas capacidades anunciadas, scopes, schema e resposta da
conexão atual. **n8n 2.50.6 é referência de contrato e fixtures**, não garantia
universal para toda instalação dessa versão. `info.version` de OpenAPI não é
interpretado como versão do servidor. Não há intervalo de versões n8n certificado
por teste live desta feature.

| Capacidade | Referência 2.50.6 / conexão com discovery | Legado / discovery ausente | Evidência e limite |
| --- | --- | --- | --- |
| Discovery/OpenAPI público | Recursos, métodos, scopes e schemas anunciados | 404 classificado como unsupported; fallback conservador para contratos conhecidos | Offline: `test_capabilities_pagination.py`; não habilita recurso novo por palpite de versão |
| Paginação | Cursor ou skip/take conforme endpoint | Helpers conhecidos; erro/limite preserva `complete=false` | Offline: cursor final, falha, limite e apresentação separada da coleta |
| Workflow create/update | DTO de escrita explícito, settings, metadados GET removidos | Não ecoa representação GET; ausência de capacidade impede promessa de publicação segura | Offline: `test_workflow_write_contracts.py`; timeout/5xx não dispara retry automático de mutação |
| Save/publicação | Save de rascunho e publicação são ações separadas | Verificar contrato suportado; sem publicação implícita | Execução live de rascunho/ativo desta feature pendente; [contratos](PUBLISH_PULL_PUSH_SEGURO.md) |
| Tags | Operações dedicadas e relações de workflow; nomes até limite conservador | Respeita contrato e paginação conhecidos | Offline: `test_cloud_tags.py`; renderização na UI não validada nesta feature |
| Projetos/pastas/sync remoto | Usar capacidade e prova de escopo da resposta; push revalida seleção do profile antes de escrever | Sem endpoint privado/fallback que amplie escopo; `--force` não ignora seleção remota | `test_remote_organization_sync.py`; equipe/cross-project externos não validados |
| Data Tables | Schemas, colunas, linhas e preview conforme método anunciado | Operação não anunciada permanece limitada/indisponível | Offline: `test_data_tables.py`; dados operacionais não entram no export versionável padrão |
| Credenciais públicas | Schema e DTO dedicado, referências `{id,name}` no workflow | Não extrai segredos de GET nem inventa schema faltante | Offline: `test_cloud_credentials.py`; OAuth real não validado |
| Export versionável | Bloqueia formatos reconhecidos de headers/tokens literais e `credentials.*.data` antes de persistir export/estado | Referências de credenciais/ambiente permanecem; sem detector universal de segredo em texto livre | `test_export_safety.py` e bootstrap pull CLI/MCP em `test_project_setup.py`; revisão humana do conteúdo continua necessária |
| Catálogo MCP nativo | `search_nodes.results` e `get_node_types.definitions` textuais | Snapshot local autorizado com proveniência ou pendência explícita | TypeScript é subset; tipos/condições desconhecidos não viram prontidão falsa |
| Scaffold/local nodes | Gera UUID, parâmetros e conexões locais; dry-run padrão | Edição explícita disponível sem conexão nativa | Offline: Manual → Globals → HTTP por fixture; `local_ready` separado de execução |
| Execução/versões/dependências | Capacidade, escopo e contrato da operação atual | Sem pressupor run/histórico em toda versão | Implementação e testes por módulo; execução real n8n não validada nesta feature |
| Identidade REST × MCP | Conexões e tokens separados; cruzamento de IDs exige prova | Mesmo host/lista de projetos não prova ator comum | Doctor reporta `unverified` quando falta evidência; não expande permissão |
| Setup guiado | Descoberta/capacidades da conexão atual; journal vincula escolhas e IDs à identidade REST | Local-only e dry-run permitem preparação local; mutação incerta exige reconciliação explícita | `test_project_setup.py`; registro no cliente não confirma ativação, licença, catálogo nem execução |

401 significa falta de autenticação válida; 403 significa acesso negado no escopo
atual. Um 403 isolado **não distingue** licença, papel, scope ou política e não é
prova de que a instalação não suporta o recurso. Falhas de descoberta permanecem
distintas de endpoint não anunciado e de ausência de credenciais. Veja
[API_CAPABILITIES.md](API_CAPABILITIES.md) e [DOCTOR.md](DOCTOR.md).

`profiles.<profile>.remote` restringe o workflow **de origem** em push, publish,
activate, tags apply/clear e nas operações dedicadas
rename/move/archive/unarchive/duplicate/transfer. O catálogo
selecionado deve conter o ID e o GET seguinte é revalidado antes da escrita;
um registro antigo de sync e `push --force` não ampliam essa seleção. Para
desarquivar, selecione explicitamente `--archived include` ou `--archived only`,
ou configure `remote.archived` no profile. As famílias `cloud workflow`,
`cloud publish`, `cloud activate` e `cloud tags` aceitam
`--remote-project-id`, `--remote-folder-id`, `--recursive`/`--no-recursive` e
`--archived` para a origem; no MCP, os campos equivalentes são
`remote_project_id`, `remote_folder_id`, `recursive` e `archived`. Destinos
explícitos de create, duplicate/move/transfer continuam sendo
a intenção do comando: uma transferência autorizada de origem p1 selecionada
para destino p2 continua permitida. Esses seletores não são uma ACL global do
gateway genérico `cloud api`, cujo método/endpoint/escopo são pedidos explícitos.

```bash
n8n-agent cloud workflow unarchive WORKFLOW_ID --archived only --write
n8n-agent cloud workflow transfer WORKFLOW_ID --remote-project-id SOURCE_PROJECT_ID --project-id DESTINATION_PROJECT_ID --write
```

`--project-id` é destino; não substitui o seletor `--remote-project-id` da origem.
As operações não aplicam override de archive implicitamente pelo nome da ação.
`activate --list-active` usa a mesma seleção de origem e exige catálogo completo.
Em tags apply/clear, a origem é validada antes de criar tags ausentes ou substituir
associações. A publicação separada de `push --activate-after` revalida a origem;
se ela sair da seleção após save, o resultado preserva o rascunho salvo e relata
publicação não tentada como parcial. `create --activate-after` continua publicando
somente o novo ID confirmado no destino explícito, mesmo fora da seleção de origem.

## Artefatos e clientes

| Camada | Verificado | O que ainda depende do ambiente externo |
| --- | --- | --- |
| Wheel instalado | Imports em venv novo com `python -I`, entrypoints, templates e assets JSON/YAML, consumidor fora do checkout | Instalação global, política da máquina e outros sistemas operacionais |
| Sistemas operacionais | Suíte e instalação isolada executadas em Linux; adapter de lock Windows simulado | Windows/macOS reais e integração com os clientes nesses sistemas não validados |
| Codex, Claude, Gemini, Copilot | Quatro formatos de registro, merge sem remover servidor/skill alheios e idempotência | Descoberta/aprovação real por cada cliente e versão |
| Descoberta real da skill | Gemini foi exercitado na investigação de distribuição com HOME temporário e wheel instalado | Codex/Claude/Copilot não foram demonstrados por esse teste; parse/handshake não equivale a descoberta |
| MCP local | initialize, tools esperadas, prompts/resources, erro recuperável e local-only de sessão | Interrupção de operação em andamento; servidor atual despacha sincronamente |
| MCP nativo | Fixtures do transporte Streamable HTTP e respostas textuais sanitizadas | Habilitação, OAuth/Bearer reais, catálogo instalado e identidade da conta |
| Grafo Manual → Globals → HTTP | Construção/validação local e fixture textual via HTTP loopback na revisão integrada | Execução no runtime n8n, community node carregado e efeitos do HTTP externo |

`ready=false` com `readiness.execution=not_validated` é esperado mesmo quando o
scaffold tem `local_ready=true`. Uma resposta positiva de `validate_node_config`
não prova que um pacote está instalado/carregado ou que o workflow executará.
Snapshots exigem proveniência; estruturas TypeScript não interpretadas e condições
não demonstradas permanecem pendências. Veja [NODE_CATALOG.md](NODE_CATALOG.md).

As fontes oficiais e versões dos contratos estão registradas em
[API_CAPABILITIES.md](API_CAPABILITIES.md),
[PUBLISH_PULL_PUSH_SEGURO.md](PUBLISH_PULL_PUSH_SEGURO.md),
[DATA_TABLES.md](DATA_TABLES.md), [REMOTE_CREDENTIALS.md](REMOTE_CREDENTIALS.md) e
[NODE_CATALOG.md](NODE_CATALOG.md). Os procedimentos reproduzíveis e o protocolo
live opt-in estão em [VALIDATION.md](VALIDATION.md).
