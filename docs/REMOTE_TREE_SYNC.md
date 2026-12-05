# Sync por árvore remota, projeto e profile

A árvore é opcional. `flat`, `by_tag`, `by_profile`, `by_tag_or_flat` e pathRules
continuam disponíveis. Para usar a árvore, configure IDs remotos no profile;
o `id` local de n8n-agent.json continua identificando o projeto consumidor.

```json
{
  "id": "meu-projeto-local",
  "activeProfile": "dev",
  "profiles": {
    "dev": {
      "remote": {
        "projectId": "REMOTE_PROJECT_ID",
        "folderId": "REMOTE_FOLDER_ID",
        "recursive": true,
        "archived": "exclude"
      }
    }
  },
  "sync": { "layout": "remote_tree" },
  "cloudScope": { "mode": "manifest", "tags": ["meu-projeto"] }
}
```

`folderId` omitido ou null significa **sem filtro de pasta**, dentro do projeto
remoto selecionado. `folderId="0"` seleciona a raiz. `recursive=false` seleciona
somente a pasta indicada; true inclui descendentes. Sem folderId, recursive não
aplica filtro adicional. `archived` aceita exclude (padrão), include ou only;
ausência remota de isArchived bloqueia políticas explícitas include/only que o
servidor não comprova. Invisibilidade/arquivamento nunca implica exclusão local.

Overrides CLI: `--remote-project-id`, `--remote-folder-id`,
`--recursive`/`--no-recursive`, `--archived exclude|include|only`.
A seleção de projeto é enviada ao servidor **antes** da coleta de workflows,
com includeParentFolder=true. Não resolvemos projetos ou pastas por nomes.
O alias `personal` pode ser resolvido para um ID real via homeProject da árvore;
se não houver evidência única (por exemplo, árvore vazia), o sync pede o ID real
em vez de percorrer workflows de outras contas. As pastas continuam aceitando
`personal` diretamente nos comandos dedicados.

Os seletores remotos restringem o universo; tags, regex, manifest e includeInactive
continuam aplicados dentro dele. Manifest vazio permanece protegido; mode=all
exige `--allow-all-scope` nos planos/aplicações de sync e pulls por escopo.

```bash
n8n-agent cloud sync plan --profile dev
n8n-agent cloud sync pull --profile dev                    # plano, sem escrita
n8n-agent cloud sync pull --profile dev --write            # aplica localmente
n8n-agent cloud pull --scope --profile dev --dry-run       # mesmo plano em remote_tree
n8n-agent cloud pull --scope --profile dev                 # aplica no fluxo existente
n8n-agent cloud status --scope --profile dev               # plano com scope
n8n-agent cloud diff --scope --profile dev                 # plano com scope
```

Sem `--scope`, status considera o projeto/pasta selecionados. Diff unitário e pull
unitário aceitam o ID visível nessa seleção. Em remote_tree, `--path`, `--keep-meta`
e `--include-operational-data` são recusados com diagnóstico: a árvore usa caminhos
gerenciados e export sanitizado. Para comparar nodes ou arquivos específicos, use
`local diff`. List/status/diff/pull legados também aplicam os seletores de profile
e os filtros remotos de projeto, preservando suas alternativas de layout.

O plano mostra create, update, rename, move, unchanged, conflict, unknown e
out_of_scope. Nesta última situação o arquivo é **retido**. Rename/move usa ID
estável para reconciliar o caminho, grava o novo arquivo e remove somente o
caminho anterior gerenciado e ainda inalterado. Nunca faz exclusões de recursos
remotos nem apaga arquivos por ausência no catálogo.

Nomes de pastas e workflows viram slugs com sufixo digest de seus IDs. A raiz do
namespace inclui profile exato e conexão/projeto; host/chave diferentes, projetos
homônimos e profiles que diferem só em caixa não compartilham arquivos. O digest
previne colisões de slug e de caixa e evita nomes reservados de filesystem.
PathRules mantêm precedência, sempre relativas **dentro** desse namespace e sem
atravessar a raiz. Colisão com arquivo alheio, ancestral ausente, ciclo ou edição
local bloqueia a aplicação do conjunto antes da escrita. `--force` em sync permite
sobrescrever edição local gerenciada, sem autorizar ocupação por outro arquivo.

O plano público não inclui corpos dos workflows, dados operacionais ou valores
de credenciais. `--max-results` limita apenas as ações apresentadas; actions_total,
returned e truncated distinguem o total planejado da saída. A coleta e aplicação
continuam completas independentemente desse limite.

## Estado, recuperação e migração

O estado existente por profile preserva seus filenames com digest e sua migração
legada, que exige correspondência exata do profile registrado. O novo campo
`tree_namespaces` separa conexão (fingerprint irreversível), projeto remoto e
mapeamentos de IDs de pasta/workflow. Nenhum segredo ou snapshot operacional é
gravado nesse estado. Os registros de workflows continuam disponíveis para push
por caminho/ID e carregam connection_identity e remote_project_id.

Push confirmado (`draft_state: saved`) e pull legado gravam a nova base numa
única escrita do estado: o registro de `workflows` e o registro do namespace da
mesma conexão + projeto que gerencia exatamente aquele arquivo avançam juntos,
preservando pasta e projeto do namespace. O sync, o pull, o status e o diff
seguintes não tratam a alteração já enviada como `local_modified`. Se o push
renomeou o workflow, a base já guarda o nome confirmado e o plano realinha o
caminho gerenciado como `update` com `from`/`to`, sem segunda cópia. Save incerto
(`unknown` ou `different`) não avança nenhum registro; namespaces de outro
profile, conexão ou projeto não são alterados. A base do push é a do arquivo
enviado: quando o mesmo workflow é gerenciado em mais de um namespace (por
exemplo, dois projetos sincronizados com `--remote-project-id`), uma cópia
defasada é comparada com a base do próprio namespace, não com o último registro
do profile. Divergência remota real em relação a essa base continua bloqueando o
push (`remote_diverged`) e, com edição local não enviada, o sync.

A adoção de arquivo legado exige ID e connection_identity compatíveis; não usa
nome. A troca para remote_tree é opt-in e o plano permite revisar as realocações.
Manter layout antigo não exige renomear o repositório inteiro. Registros sem prova
de conexão não são adotados silenciosamente; faça pull explícito na conexão correta.

Conflitos locais ou catálogo incompleto não escrevem arquivos. Falha de disco ou
persistência durante aplicação retorna `partial=true` por recurso, preserva o
caminho anterior quando possível e mantém o resultado verificável. Uma execução
posterior pode reconhecer um arquivo de destino já escrito antes da falha de
estado, sem inferir identidade por nome. Inspecione o plano antes de retomar.
Não há transação única para todos os arquivos e estado: não execute dois syncs
simultâneos no mesmo profile/projeto consumidor.

Pull padrão omite pinData/staticData. O estado registra somente os campos
operacionais omitidos e calcula remote_hash com essa projeção. Mudança exclusiva
nesses dados por execução não produz falso remote_diverged no push seguinte.
Campos operacionais explicitamente presentes no arquivo não são ignorados:
introduzir um campo previamente omitido exige nova base com
`pull --include-operational-data` em layout legado ou `push --force` após revisão.
Um push forçado que introduz esse campo passa a incluí-lo na base comparável.
Registros legados sem política mantêm sua comparação anterior; um novo pull migra
para a projeção. Nenhum snapshot secreto é necessário para essa decisão.

## Limites de comprovação

O planner exige GET detalhado para identidade e parentFolder. Se projectId,
homeProject ou compartilhamento comprovarem outro projeto, ou se a pasta divergir
entre listagem e GET, bloqueia a exportação naquele namespace. A API não oferece
snapshot transacional: alterações posteriores à leitura podem ocorrer, e uma
nova execução replaneja. Não há promessa de sincronização instantânea da UI.

Os contratos foram investigados no código oficial de
[workflows](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/workflows.public.controller.ts)
e [folders](https://github.com/n8n-io/n8n/blob/n8n%402.50.6/packages/cli/src/public-api/v1/controllers/folders.public.controller.ts),
na versão 2.50.6. Testes são offline, com catálogo paginado, hierarquia e mutações
simulados; leitura da UI e alterações numa instância descartável real continuam
pendentes de autorização específica. Nenhuma instalação pessoal foi alterada.
