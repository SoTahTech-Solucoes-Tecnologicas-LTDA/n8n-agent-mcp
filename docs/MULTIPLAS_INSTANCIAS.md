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
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --api-key-stdin
n8n-agent project credentials list
n8n-agent project credentials test --profile prod
```

O store fica em:

```text
~/.config/n8n-agent/credentials.json
```

## Instâncias globais reutilizáveis

Cada instância n8n pode ser salva uma única vez no store pessoal e servir a qualquer repositório. Cada profile de cada repositório escolhe a sua instância; a conexão direta, com host e chave só daquele repositório, continua disponível.

Para evitar duplicar API key quando vários projetos usam a mesma instância:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set \
  --profile prod \
  --instance acme-prod \
  --host https://n8n.acme.example \
  --api-key-stdin
```

Outro projeto pode referenciar a mesma instância local:

```bash
n8n-agent project credentials set --profile prod --credential-ref acme-prod
```

`credentialRef` salvo no credentials store local não expõe segredo no repo. `project credentials list --instances` lista as instâncias sem valores.

### Escolha no setup

`project setup --instance NOME` escolhe a instância global do profile:

```bash
# Cria a instância, se ainda não existir, e vincula o profile deste repositório.
printf '%s' "$N8N_API_KEY" | n8n-agent project setup --non-interactive --connected \
  --profile prod --instance acme-prod --host https://n8n.acme.example --api-key-stdin \
  --remote-project-id ID_REAL

# Em outro repositório: só vincula; host e chave vêm da instância.
n8n-agent project setup --non-interactive --connected --profile prod \
  --instance acme-prod --remote-project-id ID_REAL
```

No assistente, a pergunta **Conexão** mostra as instâncias salvas apenas com nome e host, nunca chaves. Responda com o nome de uma instância existente, com um nome novo (o setup pede host e a chave com entrada oculta) ou `direta`, para host e chave somente deste repositório. A ferramenta MCP `project_setup` aceita `instance`; para criar uma instância por ela, o host vem de `host` e a chave de `N8N_API_KEY`.

- O setup nunca altera uma instância existente. Host ou chave informados (opção ou ambiente) diferentes dos dela geram erro, sem gravar credenciais. Opção e ambiente também precisam concordar entre si, porque o ambiente prevaleceria em tempo de execução. Para atualizar a instância conscientemente, use `project credentials set --instance NOME --host URL --api-key-stdin`: a mudança vale para todos os repositórios vinculados e também vincula o profile atual.
- O host salvo na instância precisa estar na forma base (por exemplo, sem `/settings/api`). A execução usa o valor salvo como está, então o setup recusa uma instância cujo host apontaria para outra URL e indica como corrigi-la. A mesma regra vale para hosts do config do repositório e do store.
- Uma instância inexistente só é criada com host e chave desta execução. Sem eles, o setup para com erro acionável. `direta` é nome reservado.
- O vínculo é o `credentialRef` do profile no store pessoal, nunca em arquivo versionado. Host e chave próprios do profile no store prevalecem sobre a instância. Por isso, ao vincular, o setup os remove quando são iguais aos da instância, e uma rotação feita na instância passa a valer neste repositório. Se forem diferentes, o setup recusa: use outro profile. `project credentials set --credential-ref` não remove esses valores.
- O setup também recusa quando o config do repositório (`n8n-agent.json` ou `n8n-agent.local.json`) define, para o profile, outro `credentialRef`, um host diferente do da instância ou qualquer chave, porque eles prevaleceriam em tempo de execução e uma rotação da instância não chegaria a este repositório. Um host igual no config é aceito (é o host público gravado por `project init --host` ou `profile set-active --host`), mas uma mudança de host da instância não alcança o repositório enquanto ele estiver lá.
- O journal do setup guarda só o nome da instância e o fingerprint não reversível de host e chave, gravados depois de validar a conexão e concluir o vínculo; uma recusa antes disso não prende o profile. Trocar o profile para uma instância com outro host ou chave é recusado: use outro profile. Isso inclui a rotação da chave de uma instância: os repositórios vinculados passam a usar a nova chave em tempo de execução, mas um novo setup desses profiles é recusado e exige outro profile.

## Precedência

### Profile

`--profile` (ou o argumento `profile` das ferramentas MCP) > `N8N_AGENT_PROFILE` > `activeProfile` (`n8n-agent.local.json` sobrepõe `n8n-agent.json`) > `default`. O assistente do setup pergunta o profile e usa essa ordem como resposta padrão.

### Credenciais em tempo de execução

Os comandos `cloud`, `project credentials test`, `doctor --online` e as ferramentas MCP resolvem cada campo separadamente. A primeira fonte presente vence:

| Campo | Ordem |
|---|---|
| host | `N8N_HOST`, `N8N_API_URL` → `profiles.<p>.host` no config do repositório → host próprio do profile no store pessoal → instância global do `credentialRef` |
| chave | `N8N_API_KEY`, variável nomeada em `profiles.<p>.apiKeyEnv` → chave em `profiles.<p>` do config do repositório (`n8n-agent.local.json` sobrepõe `n8n-agent.json`) → chave própria do profile no store pessoal → instância global do `credentialRef` |
| `credentialRef` | config do repositório → store pessoal |
| segredos extras | profile no store pessoal → config do repositório → instância global |

O ambiente explícito sempre prevalece, inclusive sobre a instância vinculada. Nos comandos `cloud`, `--host` e `--api-key` só têm efeito juntos e, então, substituem todas as fontes da tabela; um deles sozinho é ignorado. Como os campos são independentes, o host de uma fonte pode se combinar com a chave de outra: por exemplo, só `N8N_API_KEY` no ambiente e o host da instância. Mantenha as fontes coerentes. Uma chave em `n8n-agent.json` é usada se existir, mas não a coloque no arquivo versionado: use o store pessoal, `n8n-agent.local.json` ou `apiKeyEnv`. `project credentials list` mostra o `credentialRef` efetivo de cada profile. URL e token do MCP nativo seguem `N8N_MCP_URL`/`N8N_MCP_TOKEN` → profile no store pessoal → instância global.

Atenção: um `credentialRef` combinado com um `host` no config versionado faz a chave da instância global ser enviada a esse host. Revise mudanças de `host` e `credentialRef` em `n8n-agent.json` como revisaria uma credencial.

### No setup

1. `--instance NOME`, `instance` na ferramenta MCP ou a resposta **Conexão** do assistente.
2. Sem essa escolha, um profile com chave própria no config do repositório, ou com host ou chave próprios no store, continua com conexão direta, como em tempo de execução.
3. Senão, vale o `credentialRef` do profile: primeiro o do config do repositório, depois o do store pessoal.
4. Senão, a instância registrada no journal por uma execução anterior deste root e profile.

Nos itens 3 e 4, só uma instância existente com host e chave define a conexão. Uma referência pendente ou uma instância só de segredos extras (por exemplo, o MCP nativo compartilhado) mantém a conexão direta.
5. Sem instância, a conexão é direta. Host e chave vêm da opção (`--host`, `--api-key-stdin`, `--stdin-config` ou `--config`), do ambiente ou do assistente; na falta deles, dos valores já salvos. Eles são gravados somente no profile deste repositório no store pessoal.

Com uma instância escolhida, host e chave informados só servem para conferir uma instância existente ou criar uma ausente.

## Onde cada dado fica

| Local | Conteúdo |
|---|---|
| `n8n-agent.json` (versionado) | nome, `workflowsDir`, `activeProfile` e dados públicos dos profiles: seletores remotos, `host` opcional e, se a equipe quiser, `credentialRef`, que é um nome e não um segredo |
| `n8n-agent.local.json` (ignorado pelo Git) | ajustes pessoais do repositório que sobrepõem o config versionado |
| `~/.config/n8n-agent/credentials.json` (fora do repo, permissão 0600) | instâncias globais (host, chave e segredos extras) e, por repositório e profile, host e chave próprios, segredos e `credentialRef` |
| `.n8n-agent/state/` (ignorado pelo Git) | journal do setup (escolhas públicas, nome da instância e fingerprint da conexão) e estado de sync |
| `$XDG_CACHE_HOME/n8n-agent/` (fora do repo) | caches de capacidades e do catálogo de nodes |

## Isolamento por conexão e profile

- Journal do setup: um arquivo por root e profile.
- Estado de sync: `.n8n-agent/state/<profile>-<hash>.json`, por root e profile. Os namespaces da árvore remota usam a identidade da conexão (root, profile, host e chave) e o projeto remoto. No sync da árvore (`cloud sync` e pull do setup), os arquivos ficam em `<workflowsDir>/<profile>--<hash>/<projeto>--<hash>/`.
- Cache de capacidades: um arquivo por root, profile, host e chave.
- Catálogo do MCP nativo: namespace por root, profile, URL e token.

Dois repositórios que usam a mesma instância global não compartilham estado nem cache. Um repositório com dois profiles, com instâncias iguais ou diferentes, mantém cada profile separado. O escopo cloud (`.n8n-agent/cloud-scope.json`) e o modo local-only pertencem ao repositório e valem para todos os profiles.
