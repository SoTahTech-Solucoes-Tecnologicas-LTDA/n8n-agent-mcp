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
namespace inclui profile exato e conexão/projeto; hosts diferentes, projetos
homônimos e profiles que diferem só em caixa não compartilham arquivos. O digest
previne colisões de slug e de caixa e evita nomes reservados de filesystem. Com o
host salvo no namespace, chave nova ou pasta do repositório movida no mesmo host
não gera árvore paralela: o sync bloqueia com `rebind_required` (veja abaixo).
Namespace sem host salvo, gravado por versão anterior, tem o limite descrito no
rebind.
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
de conexão não são adotados silenciosamente: rode `cloud sync rebaseline` (abaixo)
ou faça pull explícito na conexão correta antes de trocar o layout. Se o layout for
trocado antes, o plano mostra cada arquivo legado ainda existente sem base desta
conexão como `conflict` (`legacy_unproven`), com o caminho em `from` e o comando de
rebaseline no `diagnostic`, e o `sync pull --write` fica bloqueado: antes ele criava
a cópia da árvore e deixava o arquivo legado, com a edição pendente, fora do estado.
Para abandonar o arquivo legado depois de revisar o plano, `sync pull --write
--force` cria a cópia da árvore; o arquivo antigo fica no disco, sem registro.

Conflitos locais ou catálogo incompleto não escrevem arquivos. Falha de disco ou
persistência durante aplicação retorna `partial=true` por recurso, preserva o
caminho anterior quando possível e mantém o resultado verificável. O arquivo de
estado é gravado de forma atômica (temporário e rename). Uma execução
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

## Chave girada ou pasta movida: rebind

A identidade da conexão (fingerprint de host, caminho do root, profile e chave)
continua separando contas e caches. Por isso, girar a chave de uma instância ou
mover a pasta do repositório muda a identidade. No primeiro sync, o namespace
grava o host normalizado (sem chave nem credenciais da URL) e o prefixo de caminho
(`path_prefix`, relativo a workflowsDir); os syncs seguintes reutilizam o prefixo
salvo. Namespace gravado por versão anterior recebe os dois campos no próximo sync
da mesma identidade.

Se o namespace da identidade atual não existe e há outro do mesmo profile, host e
projeto (identidade diferente), sync, pull, status e diff em remote_tree informam
`rebind_required` com os candidatos e os comandos, sem gravar arquivos nem estado
(`complete=false`; `sync pull --write` fica `blocked`). O push desses arquivos
continua bloqueado por falta de base, com `next_step` apontando o rebind.

```bash
n8n-agent cloud sync rebind --profile dev            # plano: lê o remoto, não grava
n8n-agent cloud sync rebind --profile dev --write    # vincula à identidade atual
```

O rebind confirma que a conexão atual vê o mesmo projeto, lista os workflows
gerenciados que sumiram da seleção (`missing`; registros e arquivos ficam retidos,
como `out_of_scope` no sync) e troca a chave do namespace para a identidade atual.
Ele atualiza `connection_identity` no namespace e nos registros legados que o
espelham (mesmo arquivo e identidade anterior). Caminhos, hashes e pastas são
mantidos, e nenhum arquivo de workflow é gravado. Se um `push --force` confirmado
depois da troca já gravou, no registro legado do mesmo arquivo, a base da
identidade atual, o namespace adota essa base mais nova (`advanced_bases` no plano)
em vez de manter os hashes de antes do push. O sync seguinte sai `unchanged` e o
push volta a funcionar com a base existente.

O rebind recusa, sem alterar nada:

- namespace de outro host ou de outro projeto;
- namespace da identidade atual que já tem registros (árvore paralela de versão
  anterior), por ser ambíguo, mesmo sem `--from-namespace`. O erro lista os pares
  de arquivos duplicados e o rebaseline mostra os órfãos como `parallel_tree`:
  mantenha a árvore da conexão atual e remova manualmente as cópias órfãs e o
  namespace órfão do estado;
- namespace sem host salvo (gravado por versão anterior) sem `--from-namespace
  CHAVE` explícito. Nesse caso, a conexão atual precisa ver ao menos um workflow
  gerenciado;
- mais de um candidato; escolha com `--from-namespace`.

Limite conhecido do namespace sem host salvo: ele só bloqueia o sync quando algum
workflow que ele gerencia aparece na seleção do sync. Um sync restrito a outra pasta
(`--remote-folder-id`, `--archived only`) ou com esses workflows arquivados grava o
namespace da identidade atual; quando eles voltam à seleção, o sync seguinte os cria
de novo sob o prefixo atual. Depois de girar a chave ou mover a pasta, rode o
rebind com `--from-namespace` antes de qualquer sync parcial.

Mudança de URL da instância (outro domínio, http→https) conta como outro host: o
sync cria namespace próprio e o rebind não atravessa hosts. Para manter árvores
separadas para outra conta no mesmo host, ou para outra instância com os mesmos
IDs (banco clonado), use outro profile.

## Bases de versões anteriores: rebaseline

Registros gravados por versões anteriores (sem `connection_identity`, ou com hashes
de outra canonicalização) bloqueiam todo push (`missing_sync_base_for_connection`,
com `next_step` que já traz `--id`). O rebaseline registra a base sem pull e, nos
arquivos, só remove pinData/staticData (abaixo):

```bash
n8n-agent cloud sync rebaseline --profile default            # plano
n8n-agent cloud sync rebaseline --profile default --write    # registra as bases
n8n-agent cloud sync rebaseline --profile default --id <id>  # um workflow rastreado
```

O rebaseline processa só workflows já rastreados no estado do profile (layout
legado e remote_tree) e não depende do cloudScope: manifest vazio (o padrão do
`project init` antigo), parcial ou mode=all não bloqueiam nem filtram o lote, e
`--allow-all-scope` é aceito sem efeito. A seleção remota do profile continua
valendo: em lote, `out_of_selection` não é lido; com `--id`, vale a guarda do pull
unitário. O remoto é lido só com GET, e o `next_step` do plano repete os seletores
usados (`--id`, `--remote-*`, `--adopt-other-identity`), para o `--write` gravar
exatamente o que foi revisado.

O conteúdo editável do arquivo é comparado com o export que o código atual
gravaria, na canonicalização do hash de sync. `pinData`/`staticData` (snapshot de
execução) nunca entram na base, nem quando o arquivo os mantém: a base os registra
em `ignored_operational_fields`, e mudanças de runtime não viram `remote_diverged`.
A 227cd92 gravava `"pinData": {}` e `"staticData": null` em todo arquivo puxado: o
plano mostra esses campos vazios em `strip_operational` e o `--write` os remove do
arquivo (nada mais muda nele; o remoto mantém os dele). Valores não vazios aparecem
em `operational_fields` e o push bloqueia com
`operational_field_requires_explicit_sync_base` enquanto o arquivo os mantiver:
remova-os à mão ou, depois de revisar o plano, rode `cloud sync rebaseline
--strip-operational --write`, que também os remove. Reenviar o snapshot antigo
reverteria o estado de execução dos triggers. Arquivos sem edição também ficam
normalizados com `cloud pull <id>` depois do rebaseline.

Quando o arquivo difere do export, a base anterior (no hash atual ou no da versão
anterior, 227cd92) comprova qual lado mudou:

- só o arquivo (o remoto bate com a base anterior): a base passa a ser o remoto
  atual, com `local_edit`; a edição segue pendente e o push normal a envia,
  bloqueando com `remote_diverged` se o remoto mudar antes. O hash da 227cd92
  cobria também runtime e publicação (`staticData`, `activeVersionId`,
  `triggerCount`, `isArchived`...), que o arquivo guarda com os valores do último
  pull; com eles no lugar dos atuais, poller ou publicação na UI não contam como
  mudança do remoto;
- só o remoto (arquivo intocado desde o último pull/push, layout legado): a base
  passa a ser o remoto daquele sync, que o próprio arquivo reproduz, com
  `remote_changed`; `cloud pull <id>` atualiza o arquivo no lugar;
- os dois, ou sem prova: `needs_review` (`content_differs`) e nada muda. Compare
  com `cloud diff <id> --against <arquivo>`; para manter a edição com proteção,
  guarde-a (o arquivo é versionado no Git), rode `cloud pull <id> --path <arquivo>`,
  reaplique a edição e faça push normal. O rebaseline não recomenda `push --force`.

Bases já válidas não são reapresentadas. Registro de outra identidade
(`other_identity`) só entra com `--adopt-other-identity`, depois de confirmar que a
chave foi girada ou a pasta movida, com as mesmas regras: edição local pendente
mantém a proteção quando o remoto ainda bate com a base registrada. Registro com
outro host salvo (`other_host`) nunca é adotado. Namespace órfão aparece como
`rebind_required`, ou como `parallel_tree` quando o namespace da conexão atual já
gerencia o mesmo projeto. `needs_review` produz exit code 1.

Na 227cd92 o arquivo não tinha `id`: dois workflows cujo nome vira o mesmo slug
(`Relatório Diário` e `Relatorio Diario`, ou o mesmo nome em dois projetos)
gravavam o mesmo arquivo, e o segundo pull sobrescrevia o primeiro. Arquivo
rastreado por mais de um ID aparece como `shared_file`, com os outros IDs em
`shared_with`, conta em `needs_review` e nunca recebe base nem vira `local_edit`.
O push sem `--force` recusa (`shared_file`) e o pull sem `--path` não grava no
lugar. O `next_step` traz um `cloud pull <id> --path <arquivo novo>` para cada ID
ainda ligado ao arquivo; separe todos, compare o arquivo antigo com cada cópia
(`local diff <antigo> --against <novo>`), leve a edição ao workflow certo e remova o
antigo, que fica sem registro. Em remote_tree, onde `pull --path` não vale, o
`next_step` indica `cloud sync pull --write --force` (revise o plano antes), que
grava na árvore um arquivo por ID visível no projeto do profile. Se só um ID sair,
o estado marca os que ficaram (`shared_file_with`) até o pull explícito de cada um.

Base gravada por `cloud create` de versão anterior cobria pinData/staticData que o
arquivo não tem (`ignored_operational_fields: []`): o rebaseline a refaz
(`operational_in_base`) quando a base comprovada é diferente; o create atual já
grava a base como o pull, sem esses campos.

No layout legado, `cloud pull <id>` (e `pull --scope`) sem `--path` de um workflow
rastreado cuja base não tem a identidade atual (versão anterior, chave girada ou
pasta movida) é recusado sem gravar nada, com o comando de rebaseline; antes ele
gravava uma cópia paralela `nome--<hash>.json` e deixava o arquivo rastreado para
trás. Registro com outro host salvo segue com caminho próprio por conexão. Com
`--path`, o pull sobrescreve o arquivo indicado e descarta edições locais.

Depois do rebaseline, `cloud status`/`cloud diff` ignoram o arquivo de estado com
nome da versão anterior (sem digest do profile) quando o atual já existe, como o
próprio estado faz. Trocar para remote_tree adota e move sem duplicar só os
arquivos com base desta conexão: resolva antes os `needs_review` (o plano os mostra
como `legacy_unproven`) e envie as edições `local_edit` pendentes (o sync as protege
como `local_modified`).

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
