# Setup guiado e retomável

`n8n-agent project setup` prepara o repositório, configura a conexão REST, escolhe o projeto/pasta e registra MCP e skill nos clientes escolhidos. `n8n-agent start` é um alias. `project init` continua disponível com seu comportamento não interativo anterior.

```bash
cd meu-projeto
n8n-agent project setup
```

Em terminal interativo, o assistente usa seletores interativos (`↑`/`↓`, filtro `/`, `Espaço` para seleção múltipla e atalhos numéricos) e exibe dicas de onde localizar cada dado no n8n (`Settings → n8n API` para a API key REST, `Settings → Instance-level MCP → Connect` para a URL e o Access Token do MCP nativo — separado de OAuth no cliente — e `.../projects/<ID>/workflows` / `.../folders/<ID>` na URL ou `cloud api GET /workflows --param limit=5` para IDs). No passo de **Profile**, lista os profiles existentes do projeto e permite criar outro; após **Conteúdo inicial**, também permite configurar diretamente o `.n8n-agent/cloud-scope.json` (tags, regex, IDs ou `mode=all`). Nome e diretório mostram os valores atuais do config, e só uma resposta diferente os altera. No modo conectado, pergunta a conexão: uma instância global salva, listada só com nome e host (nunca chaves), um nome novo para criar outra, ou `direta` (`0`), para host e chave somente deste repositório. Na conexão direta, reutiliza o store pessoal ou pede host e API key com entrada oculta. A chave salva só é reutilizada com o host salvo junto dela: se você responder outro host, ou aceitar como padrão um `--host` diferente do salvo, o assistente pede a chave de novo, também com entrada oculta, e um comando de segredo salvo não é executado. Aceita URLs como `https://exemplo.com/automacao/settings/api`, normalizando para `https://exemplo.com/automacao`. URLs com usuário, senha, query ou fragmento são recusadas.

O setup lista projetos e pastas visíveis em árvore numerada e aceita seleção por número, ID ou criação explícita (`novo:NOME` / `nova:NOME`). Antes das criações e do pull, mostra o plano resumido e pede autorização. Nenhuma criação é feita apenas para descobrir identidade.

Um 403 na listagem de projetos pode indicar licença, scopes ou permissão: a resposta não permite determinar a causa. Se não quiser restringir o repositório a um único projeto, escolha `todos` (ou omita `--remote-project-id` em `--bootstrap empty` / layout `flat`) para listar, puxar e enviar workflows de qualquer projeto acessível sem filtro de pasta. Quando precisar restringir a um projeto ou filtrar pastas, escolha um ID real ou `personal` (se suportado para pastas). Workflows filtrados por pasta/árvore `remote_tree` exigem o ID real do projeto: o setup tenta extraí-lo de `homeProject` das pastas existentes. Com árvore vazia, informe o ID real ou escolha explicitamente a criação de uma pasta e autorize o plano; a criação pode fornecer `resolved_project_id`. Se a identidade continuar incerta, o pull fica pendente. Em versões do n8n em que `GET /projects/personal/folders` retorna `404` (não aceita o alias `personal` na listagem de pastas), o assistente permite informar o ID real do projeto (da URL `/projects/<ID>`) ou prosseguir com `personal` sem seleção de pasta (`--bootstrap empty`).

## Uso sem perguntas

Preparação local, com registro de dois clientes no projeto:

```bash
n8n-agent project setup --non-interactive --local-only \
  --name MeuProjeto --client codex --client claude
```

Conexão REST usando variáveis de ambiente já definidas ou credenciais já salvas:

```bash
n8n-agent project setup --non-interactive --connected --profile dev \
  --remote-project-id ID_REAL --bootstrap empty --client codex
```

Para ler somente a chave de stdin, use `--api-key-stdin`. Para ler um objeto JSON de stdin, use `--stdin-config`. Um exemplo de objeto sem segredos:

```json
{
  "local_only": false,
  "profile": "dev",
  "remote_project_id": "ID_REAL",
  "remote_folder_id": "ID_PASTA",
  "bootstrap": "pull",
  "tags": ["MeuProjeto"],
  "clients": ["codex", "claude"],
  "indices": true,
  "examples": true
}
```

O mesmo objeto pode vir de `--config /caminho/config.json`. Se contiver `api_key` ou `native_token`, o arquivo deve ficar fora do root e ter permissão 0600 em POSIX. Prefira store pessoal, ambiente ou stdin para segredos. `--api-key` inline é recusado pelo setup; `--api-key-stdin`, `--stdin-config` e `--native-token-stdin` não podem compartilhar uma execução. Nunca coloque segredos em comandos salvos no histórico.

Profile ou instância com chave por comando (`project credentials set --host URL --api-key-command "..."`) também serve ao setup. O comando roda uma vez, ao validar a conexão, e só depois de todas as recusas do setup; o `doctor --online` do fim do setup reaproveita essa conexão, então o gerenciador de segredos pede uma única aprovação. A chave obtida fica só na memória: o store continua só com o comando. Veja [Segurança de chaves e credenciais](SEGURANCA_CREDENCIAIS.md#referência-por-comando).

O destino do store pessoal também deve ficar fora do repositório. Se `XDG_CONFIG_HOME` resolver para uma pasta dentro do root, o setup recusa a conexão antes de acessar a rede ou gravar credenciais. Com o store ilegível (JSON inválido, conteúdo que não é objeto ou arquivo sem permissão de leitura), o setup conectado para com erro acionável, sem mostrar o conteúdo; `--local-only` não lê o store.

## Instâncias globais e conexão direta

Várias instâncias n8n podem ficar salvas uma vez no store pessoal e servir a qualquer repositório. `--instance NOME` vincula o profile deste repositório a uma delas pelo `credentialRef` no store pessoal, sem copiar a chave e sem gravar nada versionado; o teste REST usa o host e a chave da instância:

```bash
n8n-agent project setup --non-interactive --connected --profile prod \
  --instance acme-prod --remote-project-id ID_REAL
```

Se a instância ainda não existir, informe `--host` e a chave por `--api-key-stdin` ou `N8N_API_KEY` para criá-la; sem eles, o setup para com erro acionável. Uma instância existente nunca é alterada pelo setup: host ou chave informados (opção ou ambiente) diferentes dos dela, ou opção e ambiente divergentes entre si, geram erro sem gravar credenciais, e a atualização consciente é feita com `project credentials set --instance NOME`. O host salvo na instância precisa estar na forma base: o setup recusa uma instância cujo host a execução usaria sem normalizar (por exemplo, a URL da tela Settings/API). Sem `--instance`, o profile mantém sua conexão atual: chave própria no config do repositório, host e chave próprios no store, ou o `credentialRef` já vinculado a uma instância existente com host e chave. A conexão direta por repositório continua disponível. Sem perguntas (`--non-interactive` ou ferramenta MCP), essas validações rodam antes de qualquer escrita, inclusive no `--dry-run`, que mostra a instância escolhida no plano. Em `--local-only`, o vínculo fica pendente e o store não é alterado.

Na conexão direta, a chave salva (no profile do store pessoal, na instância global vinculada ou no config do repositório), em texto ou por comando, só é enviada ao host que a execução usa com ela: o host salvo no mesmo registro, comparado na forma que a execução usa. Um registro só com a chave, como o deixado por `project init --host` seguido de `project credentials set --api-key-stdin`, ainda não tem host vinculado. O setup só o vincula por decisão sua nesta execução: `--host` (ou `N8N_HOST`), igual ao host do config do repositório quando ele define um, ou, no assistente, "sim" na pergunta de vínculo. O mesmo vale para uma chave ou um comando salvos sem host em fonte nenhuma. `project credentials set` não grava mais chave nem comando num registro sem host: informe `--host` na mesma chamada. Pelo MCP, ou sem host explícito, ele recusa e mostra o comando de vínculo (`project migrate --apply --include-personal-store` ou `project credentials set --host URL`). Para outro host, vindo de `--host`, de `--config`/`--stdin-config`, de `N8N_HOST`/`N8N_API_URL`, da resposta do assistente ou de outro registro, o assistente pede a chave de novo com entrada oculta. Sem perguntas, o setup recusa antes de qualquer requisição. Em nenhum dos dois casos o comando de segredo é executado. Informe então a chave desse host por `--api-key-stdin` ou `N8N_API_KEY`: ela é gravada em texto no store pessoal, junto com o host.

A chave do ambiente (`N8N_API_KEY` ou a variável de `apiKeyEnv`) segue a regra da execução: só vai para o host de `N8N_HOST`/`N8N_API_URL`, para o `--host` digitado no terminal ou para um host que um registro pessoal já vincula a ela. Com um host vindo do config do repositório, do store ou da instância, o setup recusa sem rede; o assistente pergunta antes de enviá-la. Ela também não substitui a chave (ou o comando) já salva no profile sem `--host` no terminal ou essa confirmação. Se o profile usava chave por comando, a pergunta avisa que a chave nova fica em texto; para manter a referência por comando no host novo, cancele e use `project credentials set --host URL --api-key-command "COMANDO"` antes do setup.

Um registro sem host em nenhuma fonte (store, config do repositório ou ambiente) não recebe o host desta execução, porque ele não ficaria salvo com a chave. O setup recusa e mostra o comando de vínculo: `n8n-agent project credentials --root R set --profile P --host URL`, que mantém a chave salva. Para chave por comando, acrescente `--api-key-command "COMANDO"`: o store continua só com o comando. No assistente, uma chave em texto sem host é pedida de novo. A chave por comando sem host é recusada mesmo assim, porque pedir a chave trocaria o comando por chave em texto no store. O setup direto também recusa, antes da rede e sem gravar credenciais, quando um valor que prevalece em tempo de execução difere do validado: host ou chave do ambiente diferentes da opção ou da resposta, ou host ou chave definidos para o profile no config do repositório (`n8n-agent.json` ou `n8n-agent.local.json`). Valores iguais no config são aceitos; um host fora da forma base, como a URL da tela Settings/API, é recusado, porque a execução o usaria sem normalizar.

A precedência entre ambiente, config do repositório, profile no store pessoal e instância global, e o isolamento de estado e cache por conexão e profile, estão em [múltiplas instâncias](MULTIPLAS_INSTANCIAS.md#precedência).

Um pull exige manifesto existente com filtros, `--tag`, `--workflow-id` ou `--name-regex`. Para selecionar todo o universo do projeto/pasta, use `--allow-all-scope` explicitamente. O setup não amplia um escopo vazio silenciosamente.

Em um profile já configurado, o setup preserva pasta, recursividade e filtro de arquivados do mesmo projeto. No assistente, o projeto é perguntado a cada execução, com a escolha atual como padrão; `novo:NOME` substitui o projeto anterior. Escolher `todas` remove explicitamente o filtro de pasta, `nova:NOME` substitui a seleção anterior pela pasta criada, e um ID de pasta ou `todas` cancela uma criação de pasta pendente. Um projeto a criar ainda não tem pastas, então a pergunta passa a ser **Pasta no projeto novo**, que aceita `nova:NOME` (pasta na raiz do projeto novo) ou `0` (raiz); vazio mantém o profile sem filtro de pasta.

```bash
# Exibe plano remoto e prepara arquivos locais; sem autorização não cria/puxa.
n8n-agent project setup --non-interactive --connected --profile dev \
  --remote-project-id ID_REAL --remote-folder-id ID_PASTA \
  --bootstrap pull --tag MeuProjeto --indices --examples --client codex

# Após revisar, retoma a mesma intenção e autoriza as ações escolhidas.
n8n-agent project setup --non-interactive --profile dev --apply-remote
```

`--new-project NOME`, `--new-folder NOME` e `--parent-folder-id ID` solicitam criações explícitas. Elas exigem operação anunciada pelo discovery e autorização do plano. `--apply-remote` autoriza apenas as ações selecionadas; o setup não publica ou executa workflows, cria credenciais operacionais nem habilita recursos da instância.

Opções informadas na execução têm precedência sobre as escolhas restauradas do journal e sobre a seleção salva no profile. `--new-project NOME` é uma nova intenção: o projeto é criado e `--new-folder` fica dentro dele, sem reaproveitar o projeto ou a pasta escolhidos antes. Até a autorização, o plano mostra `project_id: null` e o nome do projeto pendente. `--new-folder NOME` substitui a pasta anterior no projeto selecionado. Trocar o projeto descarta a pasta escolhida ou a criação de pasta pendente do projeto anterior, inclusive quando o alias `personal` resolve para outro projeto real; o resultado registra essa troca em `pending`. Combinar `--remote-project-id` com `--new-project`, `--remote-folder-id` com `--new-folder`, ou `--new-project` com pasta existente ou `--parent-folder-id` diferentes de `0` é recusado antes de qualquer escrita. `--remote-project-id personal` com `--new-folder` continua válido. Nomes são comparados como o n8n os grava (sem espaços nas pontas): `New team ` é a mesma intenção que `New team`.

Cada autorização vale para um destino concreto. Um ID criado pelo setup só reaproveita a autorização da própria intenção que o criou. Outro projeto ou pasta criado antes, ou o ID que você informou para resolver uma criação incerta, exige nova autorização (`--apply-remote` ou confirmação no assistente). Depois de uma criação de projeto incerta, informar `--remote-project-id` com o ID real conferido no n8n retoma o mesmo plano: a pasta pendente continua no plano e exige autorização. Um plano com projeto e pasta é validado inteiro antes do primeiro POST: nome da pasta, pai na raiz e ausência de criação de pasta incerta no profile.

O pull usa os helpers de planejamento/sync por IDs, exporta sem `pinData`/`staticData` e preserva arquivos locais com modificações ou ocupações conflitantes. Índices e exemplos opcionais contêm apenas referências de tipos e metadados dos exports selecionados, sem valores de parâmetros. Referências já existentes são preservadas. Elas não constituem validação de configuração ou de execução do node.

## Cancelamento, retomada e concorrência

Ctrl+C preserva arquivos, credenciais já salvas e registros de clientes concluídos. Execute novamente no mesmo root/profile, sem `--force`. As escolhas públicas ficam em `.n8n-agent/state/setup/<hash-do-profile>.json`, ignorado pelo Git. O journal contém intenção antes das mutações, status e IDs confirmados; não contém chaves ou tokens.

Uma criação com resposta incerta, parcial ou interrompida não é repetida automaticamente. Confira o recurso no n8n e informe `--remote-project-id`/`--remote-folder-id` do recurso criado para prosseguir, ou descarte a incerteza se ele não foi criado (veja abaixo). Não apague o journal para tentar novamente sem verificar o estado remoto. Uma criação confirmada é reutilizada na retomada: retomar sem novas opções, ou repetir a mesma intenção, não envia outro POST. Uma criação confirmada com outro nome não bloqueia a nova intenção; o setup cria o novo recurso e mantém o anterior no journal, de modo que voltar a ele não gera duplicata. Se uma pasta de mesmo nome já foi criada pelo alias `personal` sem ID real comprovado, a nova criação é recusada até você informar o ID existente. Autorizações permanecem válidas para a mesma intenção; alterações no plano exigem nova autorização.

Uma criação incerta bloqueia qualquer POST da mesma etapa até você decidir. Se o recurso existe no n8n, informe o ID dele. Para projeto, use `--remote-project-id` de um projeto visível na listagem com o mesmo nome da intenção. Para pasta, use `--remote-folder-id` da pasta com o mesmo nome e o mesmo pai, no projeto da criação incerta. Numa criação pelo alias `personal`, vale também o ID real do projeto pessoal, comprovado pelo `homeProject` da pasta. A resposta do assistente com o ID também vale. Informar esse ID resolve a incerteza por decisão sua: o journal marca a etapa como `resolved_by_user`, guarda a intenção original para auditoria e registra o ID informado como resultado, e o resultado do setup avisa a resolução em `pending`. Repetir a mesma intenção passa a usar esse ID, sem repetir o POST, e novas criações voltam a ser permitidas. A autorização do plano original não se estende a esse ID. Um recurso com outro nome, a raiz (`0`), uma pasta de outro projeto ou um projeto ausente da listagem (por exemplo, com 403 em `/projects`) valem só como seleção: a incerteza continua e `pending` explica como resolvê-la.

Se você conferiu no n8n que o recurso não foi criado, descarte a incerteza no terminal com `n8n-agent project setup --discard-uncertain create_project` ou `--discard-uncertain create_folder`. O registro vai para `discarded` no journal, para auditoria, e uma nova criação volta a ser permitida, ainda com autorização do plano. Sem criação incerta na etapa, a opção não muda nada e avisa em `pending`. A ferramenta MCP recusa essa opção: a decisão é do usuário.

O journal vincula IDs e autorizações ao host REST normalizado e a um fingerprint não reversível da credencial; um segundo fingerprint registra só o host. Trocar de host exige outro profile. Trocar a chave também é recusado, porque o setup não presume que credenciais diferentes representam a mesma conta. Na rotação da chave no mesmo host e na mesma conta, inclusive quando o gerenciador de segredos passa a devolver outra chave, confirme no terminal com `n8n-agent project setup --rotated-key`. Com o host igual ao registrado no journal, IDs e autorizações seguem valendo e a identidade nova fica registrada. Com outro host, ou num journal gravado antes do registro do host, a recusa continua e o caminho é outro profile. A ferramenta MCP recusa `--rotated-key`. A recusa preserva o segredo anterior no store. Com instância global, o journal guarda apenas o nome dela. O fingerprint e o nome são registrados depois de validar a conexão e concluir o vínculo, então uma recusa nesse ponto (por exemplo, outra execução criou a mesma instância) não prende o profile. A mesma regra vale para trocar para uma instância com outro host ou chave.

Um lock não bloqueante por root/profile impede duas execuções simultâneas do mesmo profile de repetirem o mesmo POST: a segunda é recusada antes de alterar estado, com instrução para aguardar e retomar. Profiles diferentes podem rodar ao mesmo tempo. Os arquivos do root compartilhados entre profiles (`n8n-agent.json`, `.n8n-agent/cloud-scope.json`, `.n8n-agent/mode.json`, contexto e registros de clientes) são relidos e gravados sob um lock do root (`.n8n-agent/state/root.lock`), em seções curtas, sem rede nem perguntas. O diretório `.n8n-agent/state/` recebe um `.gitignore` próprio (`*`), então locks, journal e estado de sync não aparecem no Git nem em repositórios sem as entradas padrão. Cada execução altera só o próprio profile e preserva o restante do arquivo. `project init`, `project register`, `project profile set-active` e `project scope init|add|remove` usam o mesmo lock. A espera por ele é limitada a 10 s: se outro processo o mantiver por mais tempo, o comando para com erro acionável, sem gravar a etapa, e o setup pode ser retomado. Em sistema de arquivos sem suporte a lock (por exemplo, certas montagens de rede), os comandos param na hora com erro acionável, sem esperar nem culpar outra execução. `project credentials set` com o store ocupado também termina com a mensagem acionável, sem traceback.

Nome do projeto e `workflowsDir` ficam no config do root, compartilhado entre profiles. O setup só os altera quando informados nesta execução (`--name`, `--workflows-dir` ou resposta diferente do padrão no assistente). Sem isso, valem os do config atual, relido sob o lock do root, então o setup de outro profile ou uma retomada não revertem um nome mais novo nem travam o profile depois de uma mudança de `workflowsDir` no config. As escolhas do journal nunca substituem esses campos; elas só retomam uma inicialização interrompida antes de o config existir. Um `--workflows-dir` diferente do config continua recusado: altere o config explicitamente.

O store pessoal é compartilhado por todos os repositórios e tem lock próprio ao lado do arquivo, fora do repositório. Toda gravação de credenciais, de qualquer repositório, profile ou instância global, relê o store dentro desse lock e altera só as próprias chaves. O store é substituído por um temporário único criado já com permissão 0600, sem janela com a permissão padrão. Os demais arquivos também são gravados por temporário único no mesmo diretório e `os.replace`, de modo que um leitor concorrente nunca vê conteúdo parcial. O adapter usa `fcntl` em POSIX e `msvcrt` no Windows; Windows tem teste do adapter simulado, sem validação em máquina Windows nesta entrega.

`--dry-run` produz apenas plano local: nenhuma escrita, cache ou rede. Não combina com `--output`. Ele não descobre capacidades nem comprova acesso remoto.

## Local-only e prontidão

`--local-only` prepara arquivos e clientes sem qualquer chamada remota, incluindo discovery e MCP nativo. Um bloqueio existente no projeto, em `N8N_AGENT_LOCAL_ONLY` ou na sessão MCP permanece efetivo ao escolher conectado. O setup não remove esse bloqueio com `--allow-cloud`; a mudança explícita de modo é feita por `project mode cloud-ok`, quando autorizada, e não remove um bloqueio de ambiente/sessão.

O resultado distingue `status: prepared`, `local_ready` e `ready`. Preparar arquivos/registrar clientes não comprova ativação da skill no cliente, catálogo de nodes ou execução. Essas pendências aparecem em `readiness`, `pending` e `next_commands`; `ready` continua falso enquanto não foram comprovadas. O doctor acompanha a saída e usa o profile escolhido. Falha de autenticação retorna erro acionável e mantém a preparação para retomada.

Os registros usam merge seguro por adapter e preservam outros servidores e configurações. Recarregue o cliente, aprove o projeto/MCP e confirme a descoberta da skill.

## MCP nativo opcional

Habilitar MCP no n8n também exige conectar o agente no cliente. Em **Settings → Instance-level MCP → Connect**, copie a Server URL. A URL do MCP nativo pode diferir do host REST. Seu token é separado da API key REST e fica no store pessoal/ambiente; `--native-token-stdin` lê o token sem colocá-lo no comando. OAuth ocorre no cliente oficial.

```bash
n8n-agent project setup --non-interactive --connected --profile dev \
  --remote-project-id ID_REAL --native
```

Defina `N8N_MCP_URL`/`N8N_MCP_TOKEN` no ambiente pessoal ou use `--native-url` e stdin para token. O token salvo fica preso à URL do mesmo registro: uma `--native-url` diferente (ou outra Server URL no assistente) sem token novo na mesma execução remove o token antigo do profile, e o pendente explica como informar o desta URL. O doctor compara evidências REST/MCP. Mesmo host, projeto acessível ou `identity: unverified` não comprovam mesma conta; o setup não cruza IDs entre conexões.

A ferramenta MCP `project_setup` usa o mesmo engine, sem perguntas e com `local_only` explícito. Segredos vêm somente do ambiente/store pessoal; argumentos `api_key` e `native_token` são recusados para evitar persistência no histórico da ferramenta. Como quem escolhe os argumentos é o agente, `host` só confirma o host já salvo do profile: config do repositório, store pessoal, instância global ou `N8N_HOST` do ambiente do servidor MCP. Do mesmo modo, `native_url` só confirma a URL do MCP nativo que a execução já usaria (`N8N_MCP_URL` do servidor ou a `nativeMcpUrl` salva), e o argumento `host` nunca leva a chave do ambiente a um host que não a vincula. Outro host é recusado antes de qualquer requisição ou escrita, inclusive no `dry_run`, para que o agente não escolha para onde vai a chave. Host novo é configurado pelo usuário na CLI, com `n8n-agent project setup --host URL` (a chave é pedida oculta) ou `n8n-agent project credentials --root R set --profile P --host URL --api-key-command "COMANDO"`. `instance` escolhe a instância global como `--instance`. Para criar uma instância pelo MCP, host e chave vêm de `N8N_HOST` e `N8N_API_KEY` do ambiente do servidor MCP; `host`, se informado, precisa ser o mesmo. `rotated_key` e `discard_uncertain` são recusados: rotação de chave e descarte de criação incerta são decisões do usuário, na CLI. `dry_run: true` é o plano sem escrita/rede e `apply_remote: true` autoriza as ações explicitamente selecionadas. O modo local-only da sessão continua sendo propagado pelo dispatcher compartilhado.
