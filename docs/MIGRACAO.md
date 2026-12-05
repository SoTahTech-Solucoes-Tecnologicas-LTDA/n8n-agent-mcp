# Migração de projetos de versões anteriores

`n8n-agent project migrate` confere se um projeto criado ou usado por uma versão anterior do n8n-agent está no formato atual e, quando pedido, aplica as migrações locais seguras. Ele nunca acessa a rede nem a instância n8n, e nenhuma saída, log ou backup do repositório contém valores de chaves ou segredos.

## Quando rodar

- Depois de atualizar o n8n-agent, em cada projeto que já existia.
- Antes do primeiro pull, push ou sync depois da atualização.
- Em CI, para falhar enquanto houver migração ou ação manual pendente.

Sem `--apply`, o comando só verifica e não grava nada: nem lock, nem pasta de estado.

```bash
n8n-agent project migrate                          # projeto da pasta atual (sobe até achar n8n-agent.json)
n8n-agent project migrate --root ~/repos/projeto-a
n8n-agent project migrate --scan ~/repos           # todos os projetos até 4 níveis abaixo
n8n-agent project migrate --scan ~/repos --max-depth 6 --format text
```

`--scan` procura `n8n-agent.json`, `n8n-agent.config.json` ou `.n8n-agent.json` e não entra em `.git`, `node_modules`, `.venv`, `venv`, `dist` nem `build`. Links simbólicos não são seguidos. A saída segue `--format toon|json|text` e traz um resumo por projeto e um bloco global (store pessoal e caches).

Depois de revisar o resultado:

```bash
n8n-agent project migrate --scan ~/repos --apply
n8n-agent project migrate --root ~/repos/projeto-a --apply --include-personal-store
```

| Opção | Efeito |
| --- | --- |
| `--root PASTA` | Um projeto. Sem `--root` nem `--scan`, usa `N8N_AGENT_ROOT` ou a pasta atual e sobe até achar o config. |
| `--scan DIR` | Vários projetos abaixo de `DIR`; `--max-depth N` muda a profundidade (padrão 4). Não combina com `--root`. |
| `--apply` | Executa as migrações locais seguras, com backup. |
| `--include-personal-store` | Permite alterar o store pessoal (`~/.config/n8n-agent/credentials.json`), sob o lock dele. Sem essa opção, o store só é lido. |

## Resultado

Cada verificação tem um status:

| Status | Significado |
| --- | --- |
| `ok` | Nada a fazer. |
| `migrate` | `--apply` resolve (no store pessoal, com `--include-personal-store`). |
| `manual` | Exige decisão sua; a dica traz o comando. Uma parte automática, quando existe, aparece como `applicable: true` e também é aplicada. |
| `blocked` | Não foi possível verificar ou aplicar; a causa vem na mensagem. |

Código de saída: `0` quando tudo está `ok`; `1` quando resta algo pendente, tanto na verificação quanto depois do `--apply`; `2` para uso inválido (`--root` com `--scan`, pasta inexistente ou nenhum `n8n-agent.json` acima da pasta atual). Uma pasta existente sem config aparece como `blocked`. Em CI:

```bash
n8n-agent project migrate --root . --format text
```

## O que é verificado

| Verificação | O que confere | O que `--apply` faz |
| --- | --- | --- |
| `config` | `n8n-agent.json` e `n8n-agent.local.json` legíveis | Nada; se estiverem inválidos, as demais verificações ficam suspensas |
| `id_projeto` | Config versionado com `id` | Grava o id que o projeto já usa (derivado do caminho), mantendo o vínculo com o store pessoal |
| `segredos_config_versionado` | `api_key`, `apiKey`, `N8N_API_KEY` ou `secrets` no config versionado | Com `--include-personal-store`, move os valores para o profile do repositório no store pessoal, grava o host do profile no mesmo registro (a chave fica vinculada a ele) e remove os campos do arquivo. Sem a opção, fica `manual` |
| `gitignore` | `.n8n-agent/state/`, `.n8n-agent/tmp/`, `.n8n-agent/mode.json`, `n8n-agent.local.json` e `.env` ignorados (pelo Git, quando há repositório) | Acrescenta as entradas que faltam ao `.gitignore` |
| `arquivos_rastreados` | Esses arquivos já rastreados pelo Git (`git ls-files`) | Nada: mostra o `git rm --cached` para você rodar e fazer commit |
| `estado_sync_nome_legado` | Estado de sync com nome antigo, sem o digest do profile | Renomeia para o nome atual quando o profile registrado no arquivo bate exatamente; um legado obsoleto (registros já no estado atual) vai para o backup |
| `estado_sync_identidade` | Registros de sync sem identidade de conexão ou hash remoto | Nada: rode `n8n-agent cloud sync rebaseline --write --profile P`, que refaz a base sem sobrescrever edições locais |
| `registro_clientes` | Registro de MCP e skill (Codex, Claude, Gemini, Copilot) no escopo do projeto, comparado com o que esta versão gera | Completa o registro quando não há conflito (por exemplo, skill ausente). Entrada divergente, como `n8n-agent mcp` sem `--project-id` ou raiz por `N8N_AGENT_ROOT`, fica `manual`: revise com `project register` e use `--replace --apply` |
| `store_pessoal_projeto` | Registros deste projeto no store pessoal | Com `--include-personal-store`: grava o host efetivo do profile em chave sem host e normaliza host (por exemplo, URL de Settings/API). `credentialRef` para instância inexistente e host do config diferente do da instância vinculada ficam `manual` |
| `journal_setup` | Journal do setup com criação pendente junto com o ID de outro recurso (gravado por versão anterior) | Nada: retome o setup informando a escolha explicitamente ou remova o journal |
| `segredos_em_workflows` | Workflows locais com segredo literal (exportados antes da proteção atual de pull) | Nada: mostra arquivo e caminho, sem valores |
| `exemplos_redacao` | Exemplos TOON com valor de header/parâmetro sensível sem redação | Nada: remova os arquivos e regenere com `n8n-agent examples ingest --all` |
| `carimbo_formato` | `.n8n-agent/state/format.json` | Grava formato, versão do pacote e data da migração, mesmo com itens `manual` pendentes (eles continuam sendo conferidos a cada execução); não grava se outra migração do projeto falhou. Um formato mais novo que o desta versão bloqueia qualquer gravação no projeto |
| `id_duplicado` (só com `--scan`) | O mesmo id em mais de um projeto (comum em projetos criados de um template) | Nada: defina um id único em cada cópia |
| `store_pessoal` (global) | Permissão do store diferente de `0600`; instância com host não normalizado ou chave sem host | Com `--include-personal-store`: ajusta a permissão e normaliza o host. A correção de uma instância vale para todos os repositórios vinculados a ela |
| `caches` (global) | Caches de catálogo e capacidades em `$XDG_CACHE_HOME/n8n-agent` sem carimbo do formato atual | Apaga esses arquivos (são recriados sob demanda) e grava o carimbo do cache |

Segredos em `n8n-agent.local.json` não mudam o status: o arquivo fica fora do Git, mas continua legível por agentes com acesso à pasta. O resultado traz uma nota sugerindo o store pessoal e `n8n-agent project register --protect-secrets`.

## Backups e segurança

- Todo arquivo do projeto alterado é copiado antes para `.n8n-agent/state/backups/<timestamp UTC>/`, com o mesmo caminho relativo. Essa pasta nunca é versionada.
- O backup do config de onde saíram segredos guarda `<movido para o store pessoal>` no lugar dos valores, que ficam só no store.
- O store pessoal é copiado uma vez por execução, antes da primeira alteração, para `~/.config/n8n-agent/backups/<timestamp UTC>/credentials.json` (permissão `0600`), nunca para dentro de um repositório.
- Caches apagados não têm backup.
- Gravações são atômicas. Os arquivos do projeto são alterados sob o lock do root e o store sob o lock dele; outra execução simultânea recebe uma mensagem para tentar de novo.
- Uma segunda execução não encontra nada a migrar e não grava nada.
- A migração nunca executa `git rm`, `--replace` em registros, rotação de chaves nem rebaseline.

Para desfazer, copie o arquivo do backup de volta para o mesmo caminho.

Se uma chave esteve no config versionado, ela continua no histórico do Git mesmo depois da migração. Gere uma nova chave no n8n e salve-a com `n8n-agent project credentials set --profile P --host URL --api-key-stdin`. Depois de girar a chave, use `n8n-agent cloud sync rebind` antes do próximo sync em árvore, para reassociar o estado à nova conexão em vez de criar uma árvore paralela.

## Ferramenta MCP

`project_migrate_check` faz a mesma verificação do projeto atual, sem `--scan` e somente leitura: ela não tem opção de aplicar. `include_personal_store=true` só mostra como `migrate` os itens do store que a opção corrigiria. Para aplicar, rode `n8n-agent project migrate --apply` no terminal.
