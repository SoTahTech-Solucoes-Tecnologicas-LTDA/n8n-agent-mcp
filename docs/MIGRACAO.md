# Migração de projetos de versões anteriores

`n8n-agent project migrate` confere se um projeto criado ou usado por uma versão anterior do n8n-agent está no formato atual e, quando pedido, aplica as migrações locais seguras. Ele nunca acessa a rede nem a instância n8n e nunca executa comandos de segredo. Nenhuma saída, log ou backup, dentro ou fora do repositório, contém valores de chaves ou segredos.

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

`--scan` procura `n8n-agent.json`, `n8n-agent.config.json` ou `.n8n-agent.json` e não entra em `.n8n-agent` (estado e backups da migração, que guardam cópias do config), `.git`, `node_modules`, `.venv`, `venv`, `dist` nem `build`. Links simbólicos não são seguidos. Uma pasta dentro de `.n8n-agent` informada em `--root` aparece como `blocked`. A saída segue `--format toon|json|text` e traz um resumo por projeto e um bloco global (store pessoal e caches).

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
| `ok` | Nada a fazer. Uma limpeza opcional, quando existe, aparece como `applicable: true` e é feita pelo `--apply`. |
| `migrate` | `--apply` resolve (no store pessoal, com `--include-personal-store`). |
| `manual` | Exige decisão sua; a dica traz o comando. Uma parte automática, quando existe, aparece como `applicable: true` e também é aplicada. |
| `blocked` | Não foi possível verificar ou aplicar; a causa vem na mensagem. |

Código de saída: `0` quando tudo está `ok`; `1` quando resta algo pendente, tanto na verificação quanto depois do `--apply`; `2` para uso inválido (`--root` com `--scan`, pasta inexistente ou nenhum `n8n-agent.json` acima da pasta atual). Uma pasta existente sem config aparece como `blocked`.

Em CI, num clone limpo de um projeto já migrado, o resultado é `0`: o carimbo de formato fica em `.n8n-agent/state/` (fora do Git), e a falta dele só conta como pendência quando outra verificação também pende.

```bash
n8n-agent project migrate --root . --format text
```

## O que é verificado

"Segredo no config versionado" segue uma definição única, a mesma do tempo de execução e do doctor: `api_key`, `apiKey`, `N8N_API_KEY`, `api_key_command` e os valores literais de `secrets`. Referências a variáveis de ambiente (`{"env": "NOME"}` ou o nome da variável em maiúsculas) não são segredo e ficam no arquivo.

| Verificação | O que confere | O que `--apply` faz |
| --- | --- | --- |
| `config` | `n8n-agent.json` e `n8n-agent.local.json` legíveis e no formato (objeto JSON) | Nada; se estiverem inválidos, as demais verificações ficam suspensas |
| `id_projeto` | Config versionado com `id` (vazio conta como ausente) | Grava o id que o projeto já usa (derivado do caminho), mantendo o vínculo com o store pessoal |
| `segredos_config_versionado` | Segredos no config versionado, pela definição acima | Remove do arquivo, sem executar nem copiar para o store, os comandos (`api_key_command`, `secrets.X` com `command`) e `secrets.nativeMcpUrl`: comando do repositório nunca roda, e a URL decidiria para onde vai o token. Com `--include-personal-store`, move chave e segredos literais para o profile do repositório no store pessoal, grava no mesmo registro o host mostrado (a chave fica vinculada a ele) e os remove do arquivo. Fica `manual` sem a opção, com campos fora de `profiles`, quando o store já tem outra chave ou um comando para o profile, quando o profile usa uma instância com chave ou quando não há host conhecido |
| `gitignore` | `.n8n-agent/state/`, `.n8n-agent/tmp/`, `.n8n-agent/mode.json`, `n8n-agent.local.json`, `.n8n-agent.local.json` e `.env` ignorados pelas regras do repositório (pelo Git, quando há repositório) | Acrescenta as entradas que faltam ao `.gitignore`. Exclusões pessoais e o marcador local `.n8n-agent/state/.gitignore` não contam. Uma entrada que já está no `.gitignore` mas é anulada por uma negação (`!`) fica `manual`: acrescentá-la de novo não adianta |
| `arquivos_rastreados` | Esses arquivos já rastreados pelo Git (`git ls-files`) | Nada: mostra o `git rm --cached` para você rodar e fazer commit |
| `estado_sync_nome_legado` | Estado de sync com nome antigo, sem o digest do profile (inclusive o do profile `format`) | Renomeia para o nome atual quando o profile registrado no arquivo bate exatamente; um legado obsoleto (registros já no estado atual) vai para o backup |
| `estado_sync_identidade` | Registros de sync sem identidade de conexão ou hash remoto | Nada: rode `n8n-agent cloud sync rebaseline --write --root R --profile P`, que refaz a base sem sobrescrever edições locais |
| `registro_clientes` | Registro de MCP e skill (Codex, Claude, Gemini, Copilot) no escopo do projeto, comparado com o que esta versão gera | Completa o registro (por exemplo, skill ausente) e atualiza o que foi gerado por uma versão anterior e não foi editado: a entrada `n8n-agent mcp` com `N8N_AGENT_ROOT` do `project init --with-mcp` antigo, uma entrada desta versão com outro `--project-id` (cópia de template) e uma `SKILL.md` idêntica a uma versão publicada. Entrada ou skill editada fica `manual`: revise com `project register` e use `--replace --apply`. O registro exige o config com o nome `n8n-agent.json`; sem `id` nele, é conferido depois que o `--apply` grava o id, na mesma execução |
| `store_pessoal_projeto` | Registros deste projeto no store pessoal | Com `--include-personal-store`: grava o host efetivo do profile (mostrado na verificação) em chave ou comando sem host e normaliza host (por exemplo, URL de Settings/API). Ficam `manual`: chave vinculada a um host diferente do host do config (esta versão recusa a conexão), `credentialRef` para instância inexistente e host do config diferente do da instância vinculada |
| `credenciais_legadas` | Profile sem chave nesta versão quando existe `.env` (ou `tools/.env`) com `N8N_HOST`/`N8N_API_KEY` ou `~/.config/n8nac-nodejs/credentials.json`, que a versão 227cd92 lia; também o profile ativo cujo host difere do par do `.env` (a versão anterior, sem `--profile`, usava o `.env` antes do profile) | Com `--include-personal-store`: copia a chave do `.env` para o profile ativo no store pessoal, vinculada ao host do mesmo `.env`. O `.env` fica como está. Credenciais do n8nac, outros profiles e hosts divergentes ficam `manual`, com o comando para salvar a chave |
| `journal_setup` | Journal do setup com criação pendente junto com o ID de outro recurso (gravado por versão anterior) | Nada: retome o setup informando a escolha explicitamente ou remova o journal |
| `segredos_em_workflows` | Workflows locais com segredo literal (exportados antes da proteção atual de pull) | Nada: mostra arquivo e caminho, sem valores |
| `exemplos_redacao` | Exemplos TOON com valor de header/parâmetro sensível sem redação | Nada: remova os arquivos e regenere com `n8n-agent examples ingest --all` |
| `backups_redacao` | Backup de config em `.n8n-agent/state/backups/` com chave ou segredo (gravado por uma execução anterior do migrate) | Tira desses backups os campos de segredo |
| `carimbo_formato` | `.n8n-agent/state/.format.json` (local, fora do Git) | Grava formato, versão do pacote e data, mesmo com itens `manual` pendentes (eles continuam sendo conferidos a cada execução); não grava se outra migração do projeto falhou. Sem nada pendente, a falta do carimbo é `ok`. O carimbo antigo `.n8n-agent/state/format.json` vai para o backup. Um formato mais novo que o desta versão bloqueia qualquer gravação no projeto |
| `id_duplicado` (só com `--scan`) | O mesmo id em mais de um projeto (comum em projetos criados de um template) | Nada: defina um id único em cada cópia |
| `store_pessoal` (global) | Permissão do store diferente de `0600` ou pasta dele gravável por grupo/outros (umask `002` das versões anteriores); instância com host não normalizado ou chave sem host; backup antigo do store com valores | Com `--include-personal-store`: ajusta as permissões (`0600` e `0700`), normaliza o host e redige os backups antigos. A correção de uma instância vale para todos os repositórios vinculados a ela. Instância com chave sem host fica `manual`: `n8n-agent project credentials set --instance NOME --host URL --no-link` grava o host só na instância, sem mexer no profile de nenhum repositório |
| `caches` (global) | Caches de catálogo e capacidades em `$XDG_CACHE_HOME/n8n-agent` | Nunca deixa o resultado pendente: as chaves de cache incluem o formato e a identidade. Sem o carimbo do cache, `--apply` apaga os arquivos (recriados sob demanda) e grava o carimbo; um carimbo de versão mais nova é mantido |

Segredos em `n8n-agent.local.json` não mudam o status: o arquivo fica fora do GitHub se estiver ignorado (a verificação `gitignore` confere), mas continua legível por agentes com acesso à pasta. O resultado traz uma nota sugerindo o store pessoal e `n8n-agent project register --root R --client claude --components none --protect-secrets` (revise e repita com `--apply`).

As dicas trazem o comando com `--root` na posição aceita: em `project credentials`, antes do subcomando (`n8n-agent project credentials --root R set --profile P ...`).

## Backups e segurança

- Todo arquivo do projeto alterado é copiado antes para `.n8n-agent/state/backups/<timestamp UTC>/`, com o mesmo caminho relativo. Essa pasta nunca é versionada. Numa execução, vale a primeira cópia de cada arquivo: o backup guarda o original, não um estado intermediário.
- O backup do config (`n8n-agent.json` e `n8n-agent.local.json`) sai sem os campos de segredo. Os valores movidos ficam só no store pessoal; comandos e URL removidos não são guardados.
- O backup de configs de clientes (por exemplo `.mcp.json`) traz `<redigido>` no lugar de tokens e senhas de outros servidores MCP; a entrada `n8n-agent` é copiada como estava.
- O store pessoal ganha, uma vez por execução e antes da primeira alteração, uma cópia redigida em `~/.config/n8n-agent/backups/<timestamp UTC>/credentials.redigido.json` (permissão `0600`): registros e hosts como estavam, com `<redigido>` no lugar de chaves, comandos e segredos. Nunca dentro de um repositório.
- Caches apagados não têm backup.
- Gravações são atômicas. Os arquivos do projeto são alterados sob o lock do root e o store sob o lock dele; outra execução simultânea recebe uma mensagem para tentar de novo. Um projeto cujo lock não pode ser criado fica `blocked`, e os demais do `--scan` seguem.
- Uma segunda execução não encontra nada a migrar e não grava nada.
- A migração nunca executa `git rm`, `--replace` em registros editados, rotação de chaves, comandos de segredo nem rebaseline.

Para desfazer:

- Arquivo do projeto: copie o arquivo do backup de volta para o mesmo caminho. No config, isso traz de volta tudo menos os segredos, que continuam no store pessoal.
- Config de cliente: restaure só a entrada `n8n-agent` a partir do backup; as demais entradas não foram alteradas.
- Store pessoal: compare o backup redigido com o store atual e refaça os hosts com `n8n-agent project credentials set`. Nunca copie o backup sobre o store: os valores redigidos substituiriam as chaves.

Se uma chave esteve no config versionado, ela continua no histórico do Git mesmo depois da migração. Gere uma nova chave no n8n e salve-a com `n8n-agent project credentials --root R set --profile P --host URL --api-key-stdin` (ou `--api-key-command`). Depois de girar a chave, no layout em árvore (`sync.layout=remote_tree`) use `n8n-agent cloud sync rebind` antes do próximo sync, para reassociar o estado à nova conexão em vez de criar uma árvore paralela. Nos layouts legados (flat, by_tag, by_profile), use `n8n-agent cloud sync rebaseline --profile P --adopt-other-identity` (plano) e depois com `--write`, antes de qualquer pull.

## Ferramenta MCP

`project_migrate_check` faz a mesma verificação do projeto atual, sem `--scan` e somente leitura: ela não tem opção de aplicar. `include_personal_store=true` só mostra como `migrate` os itens do store que a opção corrigiria. Para aplicar, rode `n8n-agent project migrate --apply` no terminal.
