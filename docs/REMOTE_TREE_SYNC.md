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
previne colisões de slug e de caixa e evita nomes reservados de filesystem. Chave
nova ou pasta do repositório movida, no mesmo host, nunca gera árvore paralela:
o sync bloqueia com `rebind_required` (veja abaixo).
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
ou faça pull explícito na conexão correta antes de trocar o layout.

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
mantidos, e nenhum arquivo de workflow é gravado. O sync seguinte sai `unchanged` e
o push volta a funcionar com a base existente.

O rebind recusa, sem alterar nada:

- namespace de outro host ou de outro projeto;
- namespace da identidade atual que já tem registros (árvore paralela de versão
  anterior), por ser ambíguo; revise os arquivos duplicados manualmente;
- namespace sem host salvo (gravado por versão anterior) sem `--from-namespace
  CHAVE` explícito. Nesse caso, a conexão atual precisa ver ao menos um workflow
  gerenciado. Um namespace assim, sem nenhum workflow visível, também não bloqueia
  o sync, porque nada seria duplicado;
- mais de um candidato; escolha com `--from-namespace`.

Mudança de URL da instância (outro domínio, http→https) conta como outro host: o
sync cria namespace próprio e o rebind não atravessa hosts. Para manter árvores
separadas para outra conta no mesmo host, ou para outra instância com os mesmos
IDs (banco clonado), use outro profile.

## Bases de versões anteriores: rebaseline

Registros gravados por versões anteriores (sem `connection_identity`, ou com hashes
de outra canonicalização) bloqueiam todo push (`missing_sync_base_for_connection`).
Antes, só um pull destravava o push, e o pull sobrescreve edições locais. O
rebaseline registra a base sem tocar nos arquivos:

```bash
n8n-agent cloud sync rebaseline --profile default            # plano
n8n-agent cloud sync rebaseline --profile default --write    # registra as bases
n8n-agent cloud sync rebaseline --profile default --id <id>  # um workflow rastreado
```

Para cada workflow rastreado no estado do profile (layout legado e remote_tree), o
rebaseline lê o remoto só com GET e compara o arquivo local com o export que o
código atual gravaria, na mesma canonicalização do hash de sync. No layout legado,
`pinData`/`staticData` só entram na comparação quando o arquivo os mantém, como em
`pull --include-operational-data`. Se forem iguais, `--write` grava
`connection_identity`, `remote_hash`, `local_hash`, `ignored_operational_fields` e
`remote_updatedAt`, numa única escrita atômica do estado. Se forem diferentes, o
workflow aparece como `needs_review` e nada muda; `reason` distingue
`content_differs` de `operational_data_differs` (snapshot operacional antigo no
arquivo). Nunca há mutação remota nem escrita de arquivo de workflow.

As guardas são as do pull. Em lote, valem cloudScope não vazio, `--allow-all-scope`
para mode=all e a seleção remota do profile (`out_of_scope` e `out_of_selection`
não são lidos). Com `--id`, vale a guarda de seleção do pull unitário. Bases já
válidas não são reapresentadas. Namespace órfão aparece como `rebind_required`.
Registro legado de outra identidade (`other_identity`) só entra com
`--adopt-other-identity`, depois de confirmar que a chave foi girada ou a pasta
movida, e ainda exige arquivo igual ao remoto. `needs_review` produz exit code 1
e `next_steps` com o comando de revisão (`cloud diff --against`), além de
`push --force` (mantém a edição local) ou `pull --path` (descarta). Depois do
rebaseline, trocar para remote_tree adota e move os arquivos legados sem duplicar.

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
