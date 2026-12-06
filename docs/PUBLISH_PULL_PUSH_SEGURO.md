# Pull, Push e Publicação com Segurança

## Pull e comparação

```bash
n8n-agent cloud status --scope --profile prod
n8n-agent cloud diff --scope --profile prod
n8n-agent cloud pull <workflow-id> --path n8n-workflows/demo.json --profile prod
n8n-agent local validate --all
```

Revise alterações locais antes de sobrescrevê-las com pull. `pull --dry-run` lê o remoto, apresenta a diferença e não escreve arquivo nem sync state. Operações em lote continuam sujeitas ao `cloudScope` do projeto; use `--scope`.

O pull separa conteúdo editável de metadados remotos. `settings: {}` é preservado; `description: null` vira ausência no DTO de escrita. IDs, versões, publicação, tags completas, timestamps e `parentFolder` de um GET nunca são ecoados no PUT. O ID permanece no sync state, associado ao caminho exato do arquivo e profile; por isso o push seguinte funciona sem `--id`. Um arquivo movido fora desse mapeamento não herda a base do caminho antigo, nem com `--id`: volte-o ao caminho rastreado ou faça novo pull com `--path`.

Por padrão, `pinData` e `staticData` não entram no arquivo exportado: a saída informa `excluded_operational_fields`. Esses dados podem conter informações operacionais. Para incluí-los deliberadamente no layout legado, use `pull --include-operational-data` e revise antes de versionar. `--keep-meta` não habilita dados operacionais; combine as duas flags se ambos forem necessários. Quando esses campos estão ausentes localmente, push/diff/status preservam seus valores remotos. O state registra quais foram omitidos, sem seus valores; mudanças de runtime nesses campos não geram divergência falsa no push. `cloud create` grava a base do mesmo jeito: pinData/staticData que o arquivo não traz ficam fora dela, e o poller de um workflow recém-criado não bloqueia o push seguinte. Acrescentar um campo antes omitido exige nova base explícita ou `--force` após revisão; sem isso, o push bloqueia (`operational_field_requires_explicit_sync_base`) e o `next_step` pede para remover esses campos do arquivo. Com essa base, alterações presentes são comparadas e enviadas, inclusive `null` explícito. Essa preservação não escreve os valores remotos no arquivo local. `remote_tree` mantém exports sanitizados; veja [sync da árvore](REMOTE_TREE_SYNC.md).

## Salvar rascunho

```bash
n8n-agent local validate n8n-workflows/demo.json
n8n-agent cloud diff <workflow-id> --against n8n-workflows/demo.json --profile prod
n8n-agent cloud push n8n-workflows/demo.json --profile prod
```

Push salva rascunho por padrão. Em APIs que anunciam o parâmetro no OpenAPI, o PUT envia `publishIfActive=false`. Se não for possível comprovar esse contrato, salvar um workflow publicado fica bloqueado (`safe_draft_save_not_proven`), inclusive com `--force`. Em API legada, um GET que confirma workflow não publicado permite o PUT; a publicação continua separada. Uma ativação concorrente entre leitura e PUT é uma janela de corrida conhecida sem CAS do servidor.

Antes do write, o remoto é comparado à base registrada pelo último pull/push confirmado, na mesma conexão. Divergência bloqueia o push (`remote_diverged`), com `next_step` para comparar com `cloud diff <id> --against <arquivo>`, guardar a edição, atualizar o arquivo e reaplicá-la. Arquivo rastreado por mais de um workflow (na 227cd92, workflows cujo nome vira o mesmo slug gravavam o mesmo arquivo) bloqueia o push sem `--force` (`shared_file`): o conteúdo pode ser de outro workflow, e o `next_step` separa um arquivo por ID com `cloud pull <id> --path <arquivo novo>`. A base é a do arquivo enviado: uma cópia antiga ou paralela de um workflow que o estado rastreia em outro arquivo não usa a base daquele; o push bloqueia (`missing_sync_base_for_connection`) e o `next_step` indica o arquivo rastreado e o `cloud diff <id> --against`. Se a intenção for sobrescrever após revisão, `--force` permite resolver a divergência ou ausência da base; ele não ignora requisitos de salvar rascunho. Nomes não são usados como prova de identidade. Não há CAS/ETag garantido pelo contrato consultado: a checagem prévia detecta concorrência já observável, mas não elimina a corrida entre GET e PUT.

O modelo canônico usado no hash e nos comparadores ignora metadados de leitura, preserva parâmetros desconhecidos dos nodes e mantém conteúdo como `nodeGroups`. Os DTOs de create/update são distintos; `projectId` só é enviado no create. Movimentação exige `parentFolderId` explícito: omitir preserva a pasta, `null` pede raiz. O objeto `parentFolder` recebido por GET nunca implica uma movimentação. Extensões desconhecidas no topo exigem um schema de escrita anunciado, em vez de serem descartadas silenciosamente.

## Publicar ou despublicar deliberadamente

```bash
n8n-agent cloud publish <workflow-id> --profile prod
n8n-agent cloud publish <workflow-id> --version-id <version-id> --profile prod
n8n-agent cloud publish <workflow-id> --unpublish --profile prod
```

O cliente usa `/publish` e `/unpublish` quando anunciados; usa `/activate` e `/deactivate` como fallback público para uma ação explícita. Selecionar versão exige `versionId` no schema anunciado. `cloud activate --workflow <id> --on/--off` continua disponível com a mesma implementação e reconciliação. `--activate-after` em push/create está depreciado: significa salvar e depois tentar uma publicação explícita, com resultado parcial se a segunda etapa falhar. Prefira comandos separados.

Publish/unpublish e activate respeitam a seleção de origem de
`profiles.<profile>.remote`. Antes da mutação, o catálogo selecionado deve conter
o ID e o GET seguinte deve confirmar identidade, projeto, pasta e arquivamento.
As duas CLIs aceitam `--remote-project-id`, `--remote-folder-id`,
`--recursive`/`--no-recursive` e `--archived`; no MCP publish, os campos são
`remote_project_id`, `remote_folder_id`, `recursive` e `archived`. A seleção de
arquivados nunca é ampliada implicitamente. `activate --list-active` também usa
essa seleção e exige catálogo completo.

Push com `--activate-after` revalida a origem antes da publicação separada. Se
o workflow sair da seleção após save, `pushed=true` preserva o resultado confirmado
e `partial=true` informa que a publicação não foi tentada. Create com
`--activate-after` publica somente o novo ID cuja criação foi reconciliada; o
destino explícito pode ficar fora da seleção de origem do profile.

Status e diff informam `draft_version_id`, `published_version_id` e `has_unpublished_changes`. Uma resposta HTTP 2xx não prova que triggers/webhooks estão prontos. `readiness` é `unknown` quando o servidor não informa o estado do serviço de publicação; se `publicationStatus` estiver disponível, o cliente apresenta seu estado e contagens de triggers ativados/falhos, sem ecoar mensagens arbitrárias de erro. Nenhum webhook é executado automaticamente para testar prontidão.

As ferramentas MCP `n8n_cloud_push`, `n8n_cloud_create` e `n8n_cloud_publish` usam os mesmos comandos e garantias. `n8n_cloud_publish` recebe `unpublish=true` para despublicar. Local-only continua bloqueando rede antes de discovery ou write; `allow_cloud` só deve ser usado a pedido explícito do usuário.

## Erros, retries e migração

GET/HEAD/OPTIONS têm até três tentativas, com backoff limitado e `Retry-After` limitado a 30 segundos. POST/PUT/PATCH/DELETE têm uma única tentativa automática, inclusive após timeout, 429 ou 5xx. Uma criação que pode ter persistido é reportada como `state: unknown`; o cliente não repete nem procura apenas por nome para inventar uma identidade.

Após save/publicação, uma leitura tenta reconciliar os fatos. Falha de update 403/409 pode ocorrer depois do save; `draft_state: saved` com `partial: true` explicita que houve alteração, e falha na leitura deixa `draft_state: unknown`. O sync state só avança quando o conteúdo foi confirmado; em `remote_tree`, o mesmo save confirmado também avança o registro do namespace (conexão + projeto) que gerencia o arquivo enviado, e o sync seguinte não acusa a alteração já enviada como edição local. Revise o estado remoto antes de repetir qualquer mutação ambígua. Bloqueio, resultado parcial ou estado não confirmado produz exit code diferente de zero e `isError` no MCP.

Logs verbosos vão para stderr sem URL/query, headers ou bodies de resposta. Erros incluem método/status e omitem o body. URLs absolutas são limitadas ao mesmo origin e prefixo de API; redirects e traversal são bloqueados para impedir envio da API key fora da conexão escolhida. Parâmetros de query devem ser enviados por `params`, não embutidos no endpoint.

O nome do arquivo de state agora inclui um digest do profile para evitar colisões (`a_b` versus `a-b`). State antigo só é lido quando seu profile registrado corresponde exatamente à seleção. Um profile selecionado incompleto não herda credenciais de outro profile/n8nac. Nenhum segredo é gravado no fingerprint da conexão.

Bases de versões anteriores, sem fingerprint da conexão, bloqueiam o push (`missing_sync_base_for_connection`, com `next_step` que traz o `--id`). Elas não exigem pull: use `n8n-agent cloud sync rebaseline --profile <p>` (ou `--id <id>`), que funciona com qualquer cloudScope, inclusive vazio, e lê o remoto só com GET. Com `--write`, ele registra a base de cada arquivo igual ao export atual, sem pinData/staticData na base, e remove do arquivo os `"pinData": {}` e `"staticData": null` que a 227cd92 gravava em todo pull (valores não vazios só com `--strip-operational`; senão, remova-os à mão antes do push). Se a base antiga comprova que só o arquivo mudou (runtime e publicação, como o staticData do poller, não contam), a base é o remoto e a edição local segue pendente para um push normal; se comprova que só o remoto mudou, `cloud pull <id>` atualiza o arquivo no lugar. O que não tem prova fica em `needs_review`, sem mudar nada: revise com `cloud diff <id> --against <arquivo>`, guarde a edição, rode `pull --path <arquivo>`, reaplique e faça push normal. Sem `--path`, o pull de um workflow rastreado sem a identidade atual é recusado em vez de gravar uma cópia paralela `nome--<hash>.json`; com `--path`, ele sobrescreve o arquivo e descarta edições locais. Arquivo de mais de um ID sai como `shared_file`, sem base, até que cada ID ganhe seu arquivo com `pull --path`. Veja [rebaseline](REMOTE_TREE_SYNC.md#bases-de-versões-anteriores-rebaseline).

Girar a chave ou mover a pasta do repositório muda o fingerprint. Em remote_tree, use `cloud sync rebind` (veja [sync da árvore](REMOTE_TREE_SYNC.md#chave-girada-ou-pasta-movida-rebind)). No layout legado, confirme a mudança e use `cloud sync rebaseline --adopt-other-identity` antes de qualquer pull: edição local pendente continua protegida quando o remoto ainda bate com a base registrada. Trocar de host exige nova base, com pull explícito nessa conexão; base de outro host salvo nunca é adotada.

O contrato foi conferido nos [DTOs públicos oficiais](https://github.com/n8n-io/n8n/tree/cd5d25baeedc2093e494ca3f59d9461950f6209c/packages/%40n8n/api-types/src/dto/workflows) e no [controller público](https://github.com/n8n-io/n8n/blob/cd5d25baeedc2093e494ca3f59d9461950f6209c/packages/cli/src/public-api/v1/controllers/workflows.public.controller.ts). O estado opcional de publicação consta na [referência oficial MCP](https://docs.n8n.io/connect/connect-to-n8n-mcp-server/mcp-server-tools-reference/). As regressões desta feature são offline, com fixtures e servidor simulado. Não houve validação live da feature nem execução em instância pessoal/produção; diferenças de versão, licença e permissão continuam dependendo da conexão real.

## Exportação e seleção da conexão

Pull e diff aplicam um guard específico aos formatos conhecidos de segredo antes de escrita/saída. Ele mantém referências de credenciais e runtime, sem substituir conteúdo editável por placeholders. Um lote inseguro é bloqueado antes de gravar exports ou estado; falhas de disco posteriores continuam podendo deixar progresso parcial. Status/diff não adotam automaticamente arquivos gerenciados por outro profile/host/credencial. `--against` mantém a comparação explícita, ainda sujeita à proteção de conteúdo. Veja [formatos, erros e limites](EXPORT_SAFETY.md).

Push revalida projeto/pasta/arquivados da fonte no profile antes da escrita; `--force` não ignora seleção remota. O gateway genérico continua uma operação avançada explicitamente solicitada, sem transformar esses seletores em uma ACL global.
