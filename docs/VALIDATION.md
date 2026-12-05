# Validação reproduzível

Execute os comandos na raiz do repositório, com Python 3.11 ou superior e `uv`.
Use `.venv` próprio do checkout. Nenhum comando abaixo precisa de conta n8n,
API key, token MCP, configuração global ou recursos pessoais.

```bash
uv sync --group dev
uv run --group dev pytest -q
uv run python -m compileall -q tools prompts tests scripts
uv build --sdist --wheel
python3 scripts/smoke_installed_wheel.py dist/n8n_agent_mcp-0.1.0-py3-none-any.whl --report /tmp/n8n-wheel-report.json
git diff --check
```

O `pytest` padrão usa fixtures sanitizadas, fakes de cliente e servidores HTTP
loopback. Não constrói nem instala um wheel pela rede. A instalação de dependências
por `uv sync`, o build isolado e o smoke são passos explícitos. O CI executa o smoke
depois do build, usando o `uv` configurado no job. Nenhuma credencial de produção
deve entrar no CI.

O smoke cria e remove seu próprio venv, HOME, XDG e diretório consumidor temporário
fora do checkout. Remove da herança as variáveis de credenciais, root, clientes,
`PYTHONPATH` e `PYTHONHOME`; usa `python -I` e exige origens em `site-packages` do
novo venv. Não usa instalação editável. Confere os dois entrypoints, help, imports,
JSON do plugin/MCP, YAML da skill, templates, registro dos quatro formatos com merge
e idempotência, dry-run e edição local, initialize/tools/prompts/resources MCP,
erros recuperáveis, notificação de cancelamento, modo local-only de sessão e doctor
offline. Também sobe seu próprio servidor HTTP loopback para exercitar o bridge
MCP nativo com respostas textuais e montar Manual → Globals → HTTP em JSON local;
valida setup local em repositório existente, preservação de README/MCP alheio,
dry-run e retomada idempotente. O relatório mantém `execution=not_validated`.
O servidor síncrono ignora a
notificação de cancelamento; o teste comprova
recuperação do stream, sem prometer interrupção de uma operação já em execução.

Apenas a instalação das dependências declaradas pelo wheel pode acessar o índice
de pacotes. Para uma execução inteiramente sem rede, prepare previamente um
diretório com **todos** os wheels transitivos compatíveis com o Python/plataforma:

```bash
python3 scripts/smoke_installed_wheel.py dist/n8n_agent_mcp-0.1.0-py3-none-any.whl --offline --wheelhouse /caminho/wheelhouse
```

O cache uv do smoke também é temporário. `--offline` sem wheelhouse não reutiliza
implicitamente o cache/configuração pessoal. O relatório inclui SHA256 do wheel,
Python e origens de importação; os caminhos temporários já terão sido removidos.
Use o wheel reconstruído após qualquer alteração de produto. `TMPDIR` deve ficar
fora do checkout.

## Cobertura dos contratos

| Área | Regressões offline |
| --- | --- |
| Discovery, schema público, paginação | `test_capabilities_pagination.py`: descoberta incompleta, estados HTTP, cache isolado, cursor/skip e truncamento |
| Workflow read/write, save/publicação | `test_workflow_write_contracts.py`: GET não ecoado no PUT, settings, null, draft, erro parcial e reconciliação sem retry de mutação |
| Seleção da origem em publicação/tags | `test_publication_scope.py`: bloqueio por projeto/pasta/arquivamento antes de qualquer mutação, catálogo→GET e identidade divergentes, profiles/overrides CLI/MCP, list-active completo, reconciliação sem retry, push parcialmente salvo e create com destino explícito fora da origem |
| Hash/diff | `test_canonical_diff_regressions.py`: projeção versionável e contêineres vazios |
| Export versionável e identidade de sync | `test_export_safety.py`: bloqueio de segredos inline reconhecidos antes de arquivo/estado/output, preflight de bulk/remote-tree e recusa de mapeamento pertencente a outro profile/conexão |
| Tags | `test_cloud_tags.py`: payloads, relações, renderização, paginação e limite |
| Registro e distribuição | `test_registration.py` + smoke do wheel: YAML, assets, merge, dry-run, conflito, recuperação parcial e identidade do projeto |
| REST/MCP nativo/doctor | `test_native_mcp_doctor.py`, `test_mcp_session_guards.py`: transporte, identidade não comprovada, guard antes de rede e sessão recuperável |
| Credenciais | `test_cloud_credentials.py`: schema, atualizações parciais e redação de valores |
| Data Tables | `test_data_tables.py`: CRUD, preview, schemas separados de dados e dependências incompletas |
| Catálogo e edição estrutural | `test_node_catalog_scaffold.py`: respostas nativas textuais, subset TypeScript, pendências, parâmetros, referência de credencial e grafo local |
| Organização e sync remoto | `test_remote_organization_sync.py`: seleção por projeto/pasta/archive, migração, colisões, renomeações, identidade, falhas e cancelamento sem exclusões remotas; push respeita profile mesmo com `--force`, mutações dedicadas revalidam fonte após catálogo e transfer explícito preserva destino |
| Lifecycle | `test_lifecycle.py`: run sem retry, histórico/versões, rollback de conteúdo com settings atuais preservados quando omitidos, dependências, escopo de origem, dados operacionais e dry-run sem output/rede |
| Setup | `test_project_setup.py`: CLI/MCP, segredo via env/store/stdin, dry-run sem escrita/rede, local-only, merge de projeto existente, journal/lock, retomada sem repetir POST incerto, identidade da conexão e bootstrap pull com `ExportSafetyError` real sem alterar export/estado nem expor conteúdo secreto |
| Plano e inventário live | `test_live_validation_inventory.py`: cancelamento/falha com intent pendente, IDs preservados, archive distinto de delete e recusa de adoção |

O ambiente realmente executado é Linux. O adapter de lock Windows de setup é
simulado em teste; isso não valida instalação ou execução em Windows real.
Consulte também a
[matriz de compatibilidade](COMPATIBILITY.md). A contagem de testes e ferramentas
pode crescer: não é um contrato de compatibilidade por si só.

## Validação live opt-in

Este repositório fornece um **plano e journal offline**, sem runner que crie ou
apague recursos remotos automaticamente. Nenhum smoke ou teste padrão executa
live. A execução manual depende de ambiente **descartável explicitamente
autorizado**, credenciais por ambiente e escopo suficiente somente para os recursos
novos do teste. Produção e conta pessoal não são substitutos implícitos.

1. Registre a autorização e o destino descartável. Gere prefixo único por execução
   e journal fora do Git. Faça inventário inicial somente leitura e salve versão,
   discovery, capacidades e escopos sanitizados. Uma resposta 403 não prova licença.
2. Configure REST e MCP nativo separadamente com os mecanismos documentados. Não
   grave segredos no journal, fixture, stdout, log ou repositório. MCP nativo é
   opcional e usa token próprio. Mesmo host não comprova conta/projeto comum.
   O journal começa com identidades `unverified` e cruzamento de IDs desabilitado;
   ele não verifica identidade. Se a conexão não oferece evidência autoritativa de
   identidade, mantenha a restrição e teste cada conexão separadamente.
3. Antes de cada create, persista um intent. Registre imediatamente o ID retornado
   pela resposta da criação. Nunca adote IDs do inventário inicial nem recupere por
   nome/prefixo sem reconciliação e prova de que pertencem a essa criação.
4. Teste somente esses IDs: roundtrip GET→DTO→draft, settings, tags, paginação,
   associação a pasta/projeto autorizado, Data Table descartável e referência a
   credencial sintética. Publicação, execução e webhook precisam de autorização
   explícita adicional e destinos sem efeito externo; não são inferidos pelo save.
5. Falha, timeout ou cancelamento deve encerrar com o inventário persistido.
   Uma mutação de resultado desconhecido exige leitura de reconciliação antes de
   tentar novamente. Liste intents sem ID para investigar; não repita create
   cegamente. Não transforme uma listagem inacessível em prova de inexistência.
6. Limpe apenas IDs criados e registrados por esta execução, em ordem inversa das
   dependências. Confirme o ID e o destino antes de cada ação. Marque `deleted`
   somente após confirmação de exclusão; `archived` ainda requer limpeza. Se a API
   só permite archive, registre a pendência e forneça os IDs ao operador.

Exemplo de journal (os valores abaixo são sintéticos; os comandos só escrevem um
arquivo local):

```bash
python3 scripts/live_validation_inventory.py /tmp/n8n-audit-journal.json init --authorized-disposable --prefix audit-20261203-unique- --rest-url https://disposable.example.test
python3 scripts/live_validation_inventory.py /tmp/n8n-audit-journal.json intent --kind workflow --name audit-20261203-unique-workflow
# Copie o intent emitido; após o create manual autorizado, registre o ID da resposta:
python3 scripts/live_validation_inventory.py /tmp/n8n-audit-journal.json created --intent INTENT_EMITIDO --id ID_NOVO_DA_RESPOSTA
python3 scripts/live_validation_inventory.py /tmp/n8n-audit-journal.json show
# Somente após a exclusão manual confirmada:
python3 scripts/live_validation_inventory.py /tmp/n8n-audit-journal.json state --intent INTENT_EMITIDO --value deleted
```

`show` imprime `cleanup_candidates`, `reconcile_before_cleanup` e `deleted` e nunca
executa exclusões. A flag de autorização registra a declaração do operador;
não comprova autorização, propriedade dos IDs ou identidade remota por si só.
Não há opção de adotar recurso preexistente, trocar ID já registrado ou substituir
journal existente. A escrita de atualizações é atômica; um intent permanece visível
se o processo parar antes de registrar o resultado.

Resultados da investigação histórica da instância 2.50.6 são evidência separada
em [REFAC_PASTAS_TAGS.md](REFAC_PASTAS_TAGS.md), sem requisito de CI e sem equivaler
a uma execução live desta implementação. UI, OAuth real, webhook de produção,
projetos de equipe e transferência cross-project continuam externos não validados.
