# Organização remota por API pública

Os comandos exigem um projeto local inicializado e a conexão do profile. Não
resolvem nomes como identidade: informe IDs de projeto, pasta e workflow. Assim,
projetos de mesmo nome e pastas homônimas não são confundidos. Todos respeitam
root e local-only antes da rede. O MCP usa os mesmos módulos e contratos.

```bash
n8n-agent cloud projects list --profile dev
n8n-agent cloud projects capabilities --profile dev --refresh-discovery
n8n-agent cloud projects create --name 'Marketing' --profile dev            # plano
n8n-agent cloud projects create --name 'Marketing' --profile dev --write
n8n-agent cloud projects rename PROJECT_ID --name 'Campanhas' --profile dev --write

n8n-agent cloud folders list --project-id personal --profile dev
n8n-agent cloud folders tree --project-id PROJECT_ID --profile dev
n8n-agent cloud folders create --project-id personal --name 'Campanhas' --write
n8n-agent cloud folders create --project-id PROJECT_ID --name '2027' --parent-folder-id PARENT_ID --write
n8n-agent cloud folders rename FOLDER_ID --project-id PROJECT_ID --name 'Arquivo' --write
n8n-agent cloud folders move FOLDER_ID --project-id PROJECT_ID --parent-folder-id DEST_ID --write
n8n-agent cloud folders move FOLDER_ID --project-id PROJECT_ID --parent-folder-id 0 --write
```

Mutações dedicadas são planos por padrão, com leituras remotas para confirmar
identidade, hierarquia e capacidade. `--write` aplica a intenção; `--dry-run` deixa
essa escolha explícita. Não confunda com modo offline: `local-only` continua
bloqueando essas leituras sem override solicitado pelo usuário. Discovery precisa
anunciar a operação; sem essa evidência, o comando bloqueia a mutação e orienta
para o gateway público com contrato explícito da versão. Nenhuma rota privada é
usada como fallback.

A listagem de projetos usa cursor. Pastas usam skip/take/count, com limite
`--max-pages` e completude explícita. `--max-results` limita apresentação da
listagem; `tree` apresenta a hierarquia completa somente quando o catálogo foi
coletado integralmente. A implementação evita `select` de parentFolder, que
falhou na versão de referência. Ciclos e ancestrais ausentes bloqueiam operações
que precisam da árvore.

`projects list` distingue 401, 403 e 404. Em 403/404 oferece o alias `personal`
para **rotas de pastas**, sem apresentar esse alias como projeto listado e sem
afirmar causa de licença. Scopes, autorização de projeto e licença são verificações
independentes. O alias não substitui um ID real em rename de projeto ou no filtro
público de workflows.

Nomes de pastas seguem o contrato público investigado: 1–128 caracteres após
trim, sem início com ponto e sem `[]^\\/:*?"<>|`. IDs são explícitos e restritos a
caracteres seguros de caminho; nomes são transmitidos como valores, inclusive
quando começam com hífen.

## Exclusão de pasta

É obrigatória uma escolha explícita; somente `--write` não basta:

```bash
n8n-agent cloud folders delete FOLDER_ID --project-id PROJECT_ID \
  --delete-policy transfer --transfer-to DEST_ID --write
n8n-agent cloud folders delete FOLDER_ID --project-id PROJECT_ID \
  --delete-policy transfer --transfer-to 0 --write
n8n-agent cloud folders delete FOLDER_ID --project-id PROJECT_ID \
  --delete-policy archive --write
```

`transfer` move workflows diretos e pastas filhas para o destino antes de excluir
a pasta. Os descendentes continuam dentro dessas pastas filhas. `archive` arquiva
os workflows da subárvore, move-os para a raiz e remove as subpastas. Arquivar
pode despublicar workflows: esse efeito faz parte da escolha destrutiva explícita.
Não há exclusão em lote implícita.

Antes da mutação, a ferramenta inventaria a árvore e os workflows do projeto,
recusando destino descendente ou inventário incompleto. Depois lê a pasta, a
árvore e cada workflow afetado para confirmar ausência, destinos e arquivamento.
Se a pasta sumiu mas efeitos de filhos não puderam ser confirmados, retorna
`partial=true` e `child_effects=unknown|different`; não a apresenta como operação
integralmente verificada. Em `personal`, essa verificação precisa do ID real
obtido em homeProject da árvore; se indisponível, pede ID explícito.

## Organização de workflows

```bash
n8n-agent cloud workflow rename WORKFLOW_ID --name 'Novo nome' --write
n8n-agent cloud workflow move WORKFLOW_ID --folder-id DEST_ID --write
n8n-agent cloud workflow move WORKFLOW_ID --to-root --write
n8n-agent cloud workflow duplicate WORKFLOW_ID --name 'Cópia' --write
n8n-agent cloud workflow duplicate WORKFLOW_ID --name 'Cópia' --project-id PROJECT_ID --folder-id FOLDER_ID --write
n8n-agent cloud workflow archive WORKFLOW_ID --write
n8n-agent cloud workflow unarchive WORKFLOW_ID --archived only --write
n8n-agent cloud workflow transfer WORKFLOW_ID --project-id DEST_PROJECT_ID --write
n8n-agent cloud create workflows/novo.json --project-id PROJECT_ID --parent-folder-id FOLDER_ID
```

`cloud create` mantém sua semântica preexistente de criação explícita por arquivo;
os novos flags selecionam destino e a leitura GET confirma a relação, mesmo se
POST/PUT não a retornarem. `workflow move --to-root` envia `parentFolderId=null`;
rename omite esse campo e preserva localização. A organização usa os DTOs
públicos, nunca o GET bruto como corpo, e envia `publishIfActive=false` quando
comprovado pela especificação. Sem contrato de rascunho seguro, bloqueia rename e
move de workflow publicado. Publicar continua sendo uma ação separada.

Duplicate cria um novo ID como rascunho, preservando referências de credenciais,
sem copiar pinData/staticData. Sem destino explícito, preserva projeto proprietário
quando conhecido e pasta do original. Transfer usa somente o endpoint público
anunciado com destinationProjectId e verifica a relação de propriedade por GET.
Archive/unarchive também exigem anúncio e leitura do campo isArchived.

Os seletores `profiles.<profile>.remote` restringem a origem também no push e nas operações dedicadas; `--force` não os amplia. A família `cloud workflow` aceita `--remote-project-id`, `--remote-folder-id`, `--recursive`/`--no-recursive` e `--archived` para escolher a fonte explicitamente. No MCP, use `remote_project_id`, `remote_folder_id`, `recursive` e `archived`. `--project-id` continua sendo destino em duplicate/transfer. Para desarquivar, inclua a origem com `--archived only` ou `include`; a ação não muda esse filtro implicitamente.

Mutações nunca são repetidas automaticamente. Uma falha após persistência pode
retornar confirmação por leitura com `partial=true`; falha de reconciliação mantém
estado desconhecido e requer inspeção antes de nova tentativa.

Tools MCP correspondentes: `n8n_cloud_projects`, `n8n_cloud_folders`,
`n8n_cloud_workflow`; a tool `n8n_cloud_create` aceita project_id/parent_folder_id.
Flags usam snake_case; `resource_id` é o ID posicional da operação.

## Compatibilidade e evidência

Contratos consultados em fontes oficiais **n8n@2.50.6**:
[projects controller](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/projects.public.controller.ts),
[folders controller](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/folders.public.controller.ts),
[workflows controller](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/workflows.public.controller.ts),
[folder service](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/services/folder.service.ts).
Regressões offline usam servidor público simulado com estado e contratos reais.
Nenhuma instância real ou UI foi acessada. Validação live/UI, licença efetiva e
transferência entre projetos reais permanecem pendentes de ambiente autorizado.
Não há promessa de paridade total com a UI: tags de pasta, DELETE público de tag
e operações bulk nativas não são presumidos.
