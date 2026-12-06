# Configurando Múltiplas Instâncias e Empresas

Cada projeto tem `activeProfile` em `n8n-agent.json`. O profile pode representar `dev`, `staging`, `prod` ou uma empresa/instância.

## Profiles do projeto

```bash
n8n-agent project profile list
n8n-agent project profile set-active prod --host https://n8n.example.com
```

`N8N_AGENT_PROFILE` continua funcionando como override:

```bash
N8N_AGENT_PROFILE=staging n8n-agent cloud status --scope
```

## Credenciais fora do repo

```bash
printf '%s' "$CHAVE_PROD" | n8n-agent project credentials set --profile prod --host https://n8n.example.com --api-key-stdin
n8n-agent project credentials list
n8n-agent project credentials test --profile prod
```

O store fica em:

```text
~/.config/n8n-agent/credentials.json
```

Para o store não conter a chave, salve uma referência por comando (`--api-key-command "op read op://Cofre/item/credential"`). O gerenciador de segredos pede aprovação quando uma conexão precisa da chave. Receitas, limites e a proteção contra leitura por agentes estão em [Segurança de chaves e credenciais](SEGURANCA_CREDENCIAIS.md).

## Instâncias globais reutilizáveis

Cada instância n8n pode ser salva uma única vez no store pessoal e servir a qualquer repositório. Cada profile de cada repositório escolhe a sua instância; a conexão direta, com host e chave só daquele repositório, continua disponível.

Para evitar duplicar API key quando vários projetos usam a mesma instância:

```bash
printf '%s' "$CHAVE_PROD" | n8n-agent project credentials set \
  --profile prod \
  --instance acme-prod \
  --host https://n8n.acme.example \
  --api-key-stdin
```

Outro projeto pode referenciar a mesma instância local:

```bash
n8n-agent project credentials set --profile prod --credential-ref acme-prod
```

`credentialRef` salvo no credentials store local não expõe segredo no repo. `--credential-ref` e `--instance` trocam a conexão direta do profile pela instância: host, chave e comando próprios do profile no store saem (a saída informa `direct_connection_replaced`), e os segredos extras ficam. Assim uma rotação da instância chega a este repositório. `--credential-ref` de instância inexistente é recusado. `project credentials list --instances` lista as instâncias sem valores.

Para alterar só a instância (por exemplo, girar a chave ou vincular o host de uma instância legada) sem vincular nem alterar o profile do repositório atual, use `--no-link`:

```bash
printf '%s' "$NOVA_CHAVE" | n8n-agent project credentials --root /caminho/do/repo set \
  --instance acme-prod --host https://n8n.acme.example --api-key-stdin --no-link
```

A mudança vale para todos os repositórios vinculados à instância. Em `project credentials`, o `--root` vem antes do subcomando.

### Escolha no setup

`project setup --instance NOME` escolhe a instância global do profile:

```bash
# Cria a instância, se ainda não existir, e vincula o profile deste repositório.
read -rs CHAVE_N8N   # entrada oculta, variável não exportada
printf '%s' "$CHAVE_N8N" | n8n-agent project setup --non-interactive --connected \
  --profile prod --instance acme-prod --host https://n8n.acme.example --api-key-stdin \
  --remote-project-id ID_REAL
unset CHAVE_N8N

# Em outro repositório: só vincula; host e chave vêm da instância.
n8n-agent project setup --non-interactive --connected --profile prod \
  --instance acme-prod --remote-project-id ID_REAL
```

No assistente, a pergunta **Conexão** mostra as instâncias salvas apenas com nome e host, nunca chaves. Responda com o nome de uma instância existente, com um nome novo (o setup pede host e a chave com entrada oculta) ou `direta`, para host e chave somente deste repositório. A ferramenta MCP `project_setup` aceita `instance` para escolher uma instância existente; o argumento `host` só confirma o host já salvo, porque o agente não escolhe para onde a chave vai. Criar instância nova ou trocar de host é pela CLI (ou com `N8N_HOST` e `N8N_API_KEY` no ambiente do servidor MCP).

- O setup nunca altera uma instância existente. Host ou chave informados (opção ou ambiente) diferentes dos dela geram erro, sem gravar credenciais. Opção e ambiente também precisam concordar entre si, porque o ambiente prevaleceria em tempo de execução. Para atualizar a instância conscientemente, use `project credentials set --instance NOME --host URL --api-key-stdin`: a mudança vale para todos os repositórios vinculados e também vincula o profile atual. Com `--no-link`, só a instância muda.
- O host salvo na instância precisa estar na forma base (por exemplo, sem `/settings/api`). A execução usa o valor salvo como está, então o setup recusa uma instância cujo host apontaria para outra URL e indica como corrigi-la. A mesma regra vale para hosts do config do repositório e do store.
- Uma instância inexistente só é criada com host e chave desta execução. Sem eles, o setup para com erro acionável. `direta` é nome reservado.
- O vínculo é o `credentialRef` do profile no store pessoal, nunca em arquivo versionado. Host e chave próprios do profile no store prevalecem sobre a instância. Por isso, ao vincular, o setup os remove quando são iguais aos da instância, e uma rotação feita na instância passa a valer neste repositório. Se forem diferentes, o setup recusa: use outro profile. `project credentials set --credential-ref` também os remove, como escolha explícita do usuário. Stores gravados por versões anteriores podem ter os dois; nesse caso a conexão direta continua valendo.
- O setup também recusa quando o config do repositório (`n8n-agent.json` ou `n8n-agent.local.json`) define, para o profile, outro `credentialRef`, um host diferente do da instância ou qualquer chave, porque eles prevaleceriam em tempo de execução e uma rotação da instância não chegaria a este repositório. Um host igual no config é aceito (é o host público gravado por `project init --host` ou `profile set-active --host`), mas uma mudança de host da instância não alcança o repositório enquanto ele estiver lá.
- O journal do setup guarda só o nome da instância e o fingerprint não reversível de host e chave, gravados depois de validar a conexão e concluir o vínculo; uma recusa antes disso não prende o profile. Trocar o profile para uma instância com outro host ou chave é recusado: use outro profile. Isso inclui a rotação da chave de uma instância: os repositórios vinculados passam a usar a nova chave em tempo de execução, mas um novo setup desses profiles é recusado e exige outro profile.

## Precedência

### Profile

`--profile` (ou o argumento `profile` das ferramentas MCP) > `N8N_AGENT_PROFILE` > `activeProfile` (`n8n-agent.local.json` sobrepõe `n8n-agent.json`) > `default`. O assistente do setup pergunta o profile e usa essa ordem como resposta padrão.

### Credenciais em tempo de execução

Os comandos `cloud`, `project credentials test`, `doctor --online` e as ferramentas MCP resolvem cada campo separadamente. A primeira fonte presente vence:

| Campo | Ordem |
|---|---|
| host | `N8N_HOST`, `N8N_API_URL` → `profiles.<p>.host` no config do repositório (`n8n-agent.local.json` sobrepõe `n8n-agent.json`) → host próprio do profile no store pessoal → instância global do `credentialRef` |
| chave | `N8N_API_KEY`, variável nomeada em `profiles.<p>.apiKeyEnv` → chave em `profiles.<p>` do `n8n-agent.local.json` → chave ou comando (`api_key_command`) próprios do profile no store pessoal → instância global do `credentialRef` |
| `credentialRef` | config do repositório → store pessoal |
| segredos extras | profile no store pessoal → config do repositório → instância global |

O ambiente explícito prevalece como fonte, inclusive sobre a instância vinculada, mas cada chave só segue para um host que a vincula. Esse é o vínculo da chave ao host:

- Chave do store pessoal: só com o host salvo no mesmo registro, o profile ou a instância quando a chave vem dela. Um registro legado, com chave e sem host, só é vinculado por decisão sua (`project migrate --apply --include-personal-store`, `project setup --host URL` ou `project credentials set --host URL`); o host do `n8n-agent.json` ou do ambiente não o vincula sozinho, e uma instância global legada (chave sem host) nunca é vinculada no primeiro uso: use `credentials set --instance NOME --host URL --no-link`. A exceção automática é o host da instância referenciada pelo `credentialRef` salvo no profile do store pessoal, vinculado no primeiro uso com aviso no stderr; o `credentialRef` do `n8n-agent.json` não vale para isso.
- Chave do `n8n-agent.local.json`: só com o host do mesmo arquivo; sem host nele, só com o host salvo junto da mesma chave no store pessoal.
- Chave do ambiente (`N8N_API_KEY` ou a variável de `apiKeyEnv`): com o host do ambiente (`N8N_HOST`/`N8N_API_URL`) ou com um host que um registro pessoal vincula a ela (a mesma chave salva junto do host no store ou no `n8n-agent.local.json`, ou `apiKeyEnv` junto do host no `n8n-agent.local.json`). Por isso, `N8N_API_KEY` no ambiente com o host da instância ou do `n8n-agent.json` é recusado, a menos que a mesma chave esteja salva com esse host; defina também `N8N_HOST`. O `project setup` segue a mesma regra (no terminal, aceita também o `--host` digitado), e um `n8n-agent.local.json` rastreado pelo Git não vincula chave. Nos exemplos, a chave vem de uma variável qualquer do shell, não de um `N8N_API_KEY` exportado.

Fora disso, a conexão é recusada antes de qualquer requisição, com uma mensagem que indica a fonte do host e o comando de correção. Por exemplo, um `credentialRef` com `host` no `n8n-agent.json` não envia a chave da instância global a outro servidor, e um host do `n8n-agent.json` nunca escolhe sozinho o destino de uma chave. Todo host passa pela validação estrita (sem usuário, senha, query, fragmento, barra invertida, espaços ou caracteres de controle), em qualquer fonte.

Nos comandos `cloud`, `--host` e `--api-key` só valem juntos e, então, substituem todas as fontes da tabela. Um deles sozinho é recusado: valor da linha de comando nunca se combina com valor salvo. Segredo em config versionado (`api_key`, `apiKey`, `N8N_API_KEY`, `api_key_command`, valor literal em `secrets` ou host com usuário, senha ou token) nunca é usado. O profile fica bloqueado até a migração com `n8n-agent project migrate --apply --include-personal-store` ou `project credentials set --api-key-stdin`. `n8n-agent.local.json` continua aceito, com aviso do doctor. `project credentials list` mostra o `credentialRef` efetivo, a origem da chave (`api_key_source`), o vínculo (`host_binding`) e o motivo de um bloqueio. URL e token do MCP nativo seguem `N8N_MCP_URL`/`N8N_MCP_TOKEN` → profile no store pessoal → instância global, e o token salvo só vai para a `nativeMcpUrl` do mesmo registro (com `N8N_MCP_TOKEN` no ambiente, vale a URL efetiva). O token também aceita referência por comando (`--native-token-command`). Detalhes em [Segurança de chaves e credenciais](SEGURANCA_CREDENCIAIS.md).

Revise mudanças de `host`, `credentialRef` e `apiKeyEnv` em `n8n-agent.json` como revisaria uma credencial. Um host divergente é recusado; `apiKeyEnv` escolhe qual variável do seu ambiente vira a chave, que só segue para os hosts acima.

### No setup

1. `--instance NOME`, `instance` na ferramenta MCP ou a resposta **Conexão** do assistente.
2. Sem essa escolha, um profile com chave própria no config do repositório, ou com host ou chave próprios no store, continua com conexão direta, como em tempo de execução.
3. Senão, vale o `credentialRef` do profile: primeiro o do config do repositório, depois o do store pessoal.
4. Senão, a instância registrada no journal por uma execução anterior deste root e profile.

Nos itens 3 e 4, só uma instância existente com host e chave define a conexão. Uma referência pendente ou uma instância só de segredos extras (por exemplo, o MCP nativo compartilhado) mantém a conexão direta.
5. Sem instância, a conexão é direta. Host e chave vêm da opção (`--host`, `--api-key-stdin`, `--stdin-config` ou `--config`), do ambiente ou do assistente; na falta deles, dos valores já salvos. Eles são gravados somente no profile deste repositório no store pessoal. Uma chave salva só segue para o host do próprio registro: para outro host, o assistente pede a chave de novo e o modo não interativo recusa. Host ou chave do config do repositório diferentes dos validados também são recusados, e uma chave obtida por comando (gerenciador de segredos) é usada só na conexão, nunca gravada em texto. Segredo no config versionado bloqueia o setup conectado até `n8n-agent project migrate --apply --include-personal-store`.

Com uma instância escolhida, host e chave informados só servem para conferir uma instância existente ou criar uma ausente.

## Onde cada dado fica

| Local | Conteúdo |
|---|---|
| `n8n-agent.json` (versionado) | nome, `workflowsDir`, `activeProfile` e dados públicos dos profiles: seletores remotos, `host` opcional e, se a equipe quiser, `credentialRef`, que é um nome e não um segredo. Segredo aqui bloqueia o profile. |
| `n8n-agent.local.json` (ignorado pelo Git) | ajustes pessoais do repositório que sobrepõem o config versionado; chave aqui é aceita, com aviso do doctor, e só vale com o host do mesmo arquivo |
| `~/.config/n8n-agent/credentials.json` (fora do repo, permissão 0600) | instâncias globais (host, chave ou comando de segredo e segredos extras) e, por repositório e profile, host e chave ou comando próprios, segredos e `credentialRef` |
| `.n8n-agent/state/` (ignorado pelo Git) | journal do setup (escolhas públicas, nome da instância e fingerprint da conexão) e estado de sync |
| `$XDG_CACHE_HOME/n8n-agent/` (fora do repo) | caches de capacidades e do catálogo de nodes |

## Isolamento por conexão e profile

- Journal do setup: um arquivo por root e profile.
- Estado de sync: `.n8n-agent/state/<profile>-<hash>.json`, por root e profile. Os namespaces da árvore remota usam a identidade da conexão (root, profile, host e chave) e o projeto remoto. No sync da árvore (`cloud sync` e pull do setup), os arquivos ficam em `<workflowsDir>/<profile>--<hash>/<projeto>--<hash>/`; o prefixo é salvo no primeiro sync e reutilizado. Depois de girar a chave ou mover a pasta do repositório, o sync avisa `rebind_required` em vez de criar outra árvore, e `n8n-agent cloud sync rebind --write` reassocia o namespace à conexão atual (mesmo host e projeto, com conferência dos workflows).
- Cache de capacidades: um arquivo por root, profile, host e chave.
- Catálogo do MCP nativo: namespace por root, profile, URL e token.

Dois repositórios que usam a mesma instância global não compartilham estado nem cache. Um repositório com dois profiles, com instâncias iguais ou diferentes, mantém cada profile separado. O escopo cloud (`.n8n-agent/cloud-scope.json`) e o modo local-only pertencem ao repositório e valem para todos os profiles.
