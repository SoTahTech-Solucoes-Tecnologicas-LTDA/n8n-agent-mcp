# Segurança de chaves e credenciais

Este guia cobre dois pedidos: chaves nunca vão para o GitHub, e agentes não leem chaves sem permissão do usuário. Para o primeiro, a ferramenta nunca grava segredo em arquivo do repositório, nunca usa segredo de arquivo versionado e avisa quando o `n8n-agent.local.json` não está no `.gitignore`; o que entra num commit continua sendo decidido pelo Git. O segundo depende também do cliente (Claude Code, Codex, Gemini CLI, Copilot CLI) e do gerenciador de segredos. A seção [Modelo de ameaça](#modelo-de-ameaça) separa o que é garantido do que não é.

## Resumo

| Proteção | Como funciona |
| --- | --- |
| Nada de segredo do Git | Chave ou segredo em config versionado (`n8n-agent.json`, `n8n-agent.config.json`, `.n8n-agent.json`) nunca é usado. O profile fica bloqueado até a migração. |
| Chave presa ao host | Uma chave só é enviada a um host que a vincula: a do store pessoal, ao host do mesmo registro; a do `n8n-agent.local.json`, ao host do mesmo arquivo; a do ambiente, ao host do ambiente ou a um host que um registro pessoal vincula a ela. O token do MCP nativo segue a mesma regra com a `nativeMcpUrl`. O host do config versionado nunca escolhe sozinho o destino de uma chave, nem vincula uma chave antiga sem host. Qualquer outro host é recusado antes de qualquer requisição. |
| Agente sem escolha de destino | Pelo MCP, `project_setup` só confirma o host e a `native_url` já salvos, ignora o host do repositório para a chave do ambiente e nunca substitui a chave salva. Um `n8n-agent.local.json` rastreado pelo Git é tratado como versionado. |
| Host validado | Host com usuário, senha, query, fragmento, barra invertida, espaço ou caractere de controle é recusado na gravação e na conexão. A URL da requisição é montada a partir do esquema, servidor, porta e caminho validados. |
| `--host` e `--api-key` | Nos comandos `cloud`, só valem juntos. Um deles sozinho é recusado. |
| Chave por comando | `project credentials set --api-key-command "op read ..."`: o store guarda o comando, não a chave. O gerenciador pede aprovação quando uma conexão precisa da chave. |
| Proteção no cliente | `project register --client claude --protect-secrets` nega ao agente, pela ferramenta Read e pelos comandos Bash que o Claude Code reconhece, a leitura do store pessoal, dos arquivos locais e de arquivos `.env`. Para negar também scripts arbitrários, é preciso o sandbox estrito (`--strict-sandbox`). |
| Diagnóstico | `n8n-agent doctor` mostra a seção `secret_exposure`, sem valores. |

## Onde cada segredo pode ficar

| Local | Aceito? | Observação |
| --- | --- | --- |
| `n8n-agent.json`, `n8n-agent.config.json`, `.n8n-agent.json` (versionados) | Não. O profile fica bloqueado. | Use `n8n-agent project migrate --apply --include-personal-store` ou `project credentials set --host URL --api-key-stdin` e remova o campo. Se o arquivo já foi publicado, gere outra chave no n8n. |
| `n8n-agent.local.json` (ignorado pelo Git) | Sim, com aviso do doctor, e só com o host no mesmo arquivo. | Fica na pasta do repositório, ao alcance de qualquer agente que trabalhe nela. Sem host no arquivo, a chave só vale com o host salvo junto da mesma chave no store pessoal. Se o arquivo estiver rastreado pelo Git (`git add -f` ou commit anterior à regra do `.gitignore`), ele conta como versionado: segredo nele nunca é usado, host e `apiKeyEnv` dele não vinculam chave, e o doctor mostra erro (`local_config_tracked`). |
| Store pessoal `~/.config/n8n-agent/credentials.json`, chave em texto | Sim, com recomendação do doctor. | Arquivo 0600 fora do repositório. Qualquer processo do mesmo usuário consegue lê-lo. |
| Store pessoal, referência por comando | Recomendado. | O store não contém a chave. Backups antigos do store podem conter: veja [Referência por comando](#referência-por-comando). |
| `N8N_API_KEY` ou a variável de `apiKeyEnv` | Sim, com o host do ambiente ou com um host que um registro pessoal vincula a ela. | Veja [Vínculo da chave ao host](#vínculo-da-chave-ao-host). |

Em config de repositório, contam como segredo `api_key`, `apiKey`, `N8N_API_KEY`, `api_key_command`, os valores de `secrets` e um `host` com usuário, senha, query ou fragmento, tanto nos profiles quanto no nível raiz do arquivo. Referências a variáveis de ambiente não contam: `{"env": "NOME"}` ou o nome da variável em maiúsculas. No config versionado elas só são lidas do ambiente; o texto nunca vira valor. Comandos de segredo só são aceitos no store pessoal e nunca são executados a partir de arquivos do repositório. `project config show`, `project profile list` e a ferramenta MCP `project_config_read` mostram esse host como `<redacted>`.

Os gravadores do n8n-agent não colocam segredo em arquivos do repositório. `project config init --host`, `project profile set-active --host` e `project credentials set --host` recusam host fora da validação estrita (usuário, senha, query, fragmento, barra invertida, espaços ou caracteres de controle). `project credentials set` também recusa gravar quando o store pessoal fica dentro do repositório (por exemplo, `HOME` ou `XDG_CONFIG_HOME` apontando para a pasta do projeto). O journal do setup guarda só escolhas públicas e um fingerprint.

## Vínculo da chave ao host

O host salvo no mesmo registro do store pessoal é o host da chave daquele registro. Um registro pode ser o profile do repositório (`projects.<id>.profiles.<profile>`) ou uma instância global (`instances.<nome>`).

- Se o host efetivo for diferente do host do registro na forma normalizada, a conexão é recusada sem rede. O host efetivo pode vir de `N8N_HOST`/`N8N_API_URL`, de `profiles.<p>.host` no `n8n-agent.json` ou no `n8n-agent.local.json`, ou do host próprio do profile quando a chave é da instância. A forma normalizada ignora maiúsculas, barra final, porta padrão, `/api/v1` e `/settings/api`. Isso impede, por exemplo, que um PR com `credentialRef` e `host` no `n8n-agent.json` envie a chave de uma instância global para outro servidor.
- Antes da comparação, o host efetivo passa pela validação estrita. Uma forma como `https://outro.example\@legitimo.example`, que um parser lê como `legitimo.example` e o cliente HTTP conecta em `outro.example`, é recusada em qualquer fonte (ambiente, configs do repositório, store).
- Um registro legado, com chave e sem host (o formato que versões anteriores gravavam com `credentials set --api-key-stdin` sem `--host`; esta versão exige `--host` ao salvar uma chave num registro sem host), não é enviado a um host vindo do config do repositório ou do ambiente: um agente pode editar o `n8n-agent.json`, e um `N8N_HOST` exportado pode ser de outra instância. O vínculo é feito por decisão sua, no terminal: `n8n-agent project migrate --apply --include-personal-store` (usa o host do config do repositório), `n8n-agent project setup --host URL` (ou `N8N_HOST` na mesma execução; no assistente, a resposta "sim" à pergunta de vínculo) ou `n8n-agent project credentials --root <repo> set --profile P --host URL`, que mantém a chave ou o comando salvos. Comandos `cloud` e ferramentas MCP nunca vinculam como efeito colateral. A única exceção automática (TOFU) é um host do próprio store pessoal, por exemplo o da instância referenciada pelo `credentialRef` salvo no profile do store (a instância escolhida pelo `credentialRef` do `n8n-agent.json` não conta); a primeira conexão grava esse host no registro e avisa no stderr. Uma instância global legada (chave sem host) nunca é vinculada no primeiro uso, porque serve a vários repositórios: use `--instance NOME --host URL --no-link`.
- Para trocar o host de um registro que já tem chave, informe a chave na mesma chamada (`--api-key-stdin` ou `--api-key-command`). Assim a chave não migra de host sem confirmação.
- A chave do `n8n-agent.local.json` só vale com o host do mesmo arquivo (`profiles.<p>.host`). Sem host nele, só vale com o host salvo junto da mesma chave no store pessoal (é o que o setup grava). Host do ambiente diferente do host do arquivo é recusado.
- A chave do ambiente (`N8N_API_KEY` ou a variável de `apiKeyEnv`) segue com o host do ambiente (`N8N_HOST`/`N8N_API_URL`) ou com um host que um registro pessoal vincula a ela: a mesma chave salva junto do host no store pessoal ou no `n8n-agent.local.json`, ou `apiKeyEnv` junto do host no `n8n-agent.local.json`. Assim, um `N8N_API_KEY` exportado no shell para outra instância não vai para o host deste repositório, e o host do `n8n-agent.json` sozinho nunca recebe a chave do ambiente. Para usar a chave do ambiente com o host do repositório, defina também `N8N_HOST`. O `project setup` aplica a mesma regra (uma instância só conta como conexão salva quando está completa e é ela que conecta o profile): além desses hosts, só aceita o host informado por você no terminal (`--host`, ou `host` num arquivo de `--config`/`--stdin-config`, que equivale a digitar as opções: não use um arquivo vindo de PR sem revisá-lo) ou a confirmação no assistente. Com `N8N_HOST` definido e outra conexão salva no profile, a troca exige `--host` (ou `--rotated-key`, no mesmo host do journal). Pelo MCP, o argumento `host` não conta. A chave do ambiente também não substitui a chave (ou o comando) já salva no profile sem essa decisão sua.
- O par `--host` + `--api-key` da linha de comando é explícito da execução e não passa por vínculo; o host passa pela validação estrita.
- O token do MCP nativo salvo (profile ou instância) só vai para a `nativeMcpUrl` do mesmo registro. `N8N_MCP_URL` diferente, ou a URL de outro registro, é recusada antes de executar o comando de segredo, a menos que `N8N_MCP_TOKEN` também venha do ambiente. Trocar a `nativeMcpUrl` de um registro com token exige reinformar o token na mesma chamada (`--native-token-command` ou `--secret nativeMcpToken=...`); um token salvo sem URL (receita "token primeiro") é vinculado pela primeira URL informada. `N8N_MCP_TOKEN` do ambiente segue a regra da chave REST do ambiente: só vai à `N8N_MCP_URL` ou a uma `nativeMcpUrl` salva junto do mesmo token; com `--native-url` digitada no terminal, o setup salva os dois juntos. No setup, uma URL nova sem token novo remove o token antigo. Pelo MCP, `native_url` só confirma a URL que a execução já usaria. A requisição vai para a URL montada a partir das partes validadas, como no REST.

Atenção: `apiKeyEnv` no config versionado escolhe qual variável do seu ambiente vira a chave. Ela só segue para os hosts descritos acima, mas revise mudanças em `apiKeyEnv`, `host` e `credentialRef` como revisaria uma credencial.

## Referência por comando

```bash
n8n-agent project credentials set --profile prod --host https://n8n.acme.example \
  --api-key-command "op read op://Cofre/n8n-prod/credential"

# Instância global, compartilhada pelos repositórios vinculados:
n8n-agent project credentials set --instance acme-prod --host https://n8n.acme.example \
  --api-key-command "op read op://Cofre/n8n-prod/credential"

# Token do MCP nativo:
n8n-agent project credentials set --profile prod --native-token-command "op read op://Cofre/n8n-mcp/credential"
```

| Gerenciador | Comando | Aprovação |
| --- | --- | --- |
| 1Password CLI | `op read op://Cofre/item/credential` | Desbloqueio do app (biometria) ou sessão do `op`. |
| Keychain do macOS | `security find-generic-password -s n8n-agent -a prod -w` | Diálogo do Keychain por aplicativo. "Sempre permitir" dispensa as próximas aprovações. Crie o item com `security add-generic-password -s n8n-agent -a prod -w`. |
| Secret Service (GNOME Keyring, KWallet) | `secret-tool lookup service n8n-agent account prod` | Desbloqueio do chaveiro. Crie o item com `secret-tool store --label "n8n prod" service n8n-agent account prod`. |
| pass | `pass show n8n/prod` | Pinentry do GPG, conforme o cache do `gpg-agent`. |
| Bitwarden CLI | `bw get password n8n-prod` | Exige `BW_SESSION` desbloqueada no ambiente. Sem ela, o comando falha com erro acionável. |

Contrato da execução:

- Sem shell. Pipes, `$VAR` e `~` não são expandidos: use caminho absoluto ou um executável do PATH. O comando roda no diretório pessoal, nunca na pasta do repositório, e com stdin vazio. Ele não lê o canal do MCP.
- A execução só acontece quando uma conexão precisa da chave: comandos `cloud`, `project credentials test`, `project setup` conectado, `doctor --online`/`--native` e ferramentas MCP cloud. `project credentials list`, `project profile list`, `project config show --with-secrets-status` e o `doctor` offline mostram `api_key_source: command` sem executar nada.
- Vale a primeira linha do stdout. O prazo padrão é 120 s, para dar tempo à aprovação; mude com `N8N_AGENT_SECRET_COMMAND_TIMEOUT`.
- Código de saída diferente de zero, prazo esgotado, executável ausente ou saída vazia geram erro acionável. A saída e o stderr do comando nunca aparecem em mensagens, logs ou arquivos.
- A chave obtida fica só na memória do processo que abriu a conexão. Nunca é gravada em disco.
- Salvar uma chave em texto remove o comando do registro, e salvar um comando remove a chave em texto.

`project setup` não tem opção de comando e não cria a referência: crie-a antes com `project credentials set --api-key-command` (profile) ou `--instance NOME --api-key-command` (instância). O setup conectado usa a referência já salva para abrir a conexão e não grava a chave obtida; o doctor do fim do setup reaproveita essa conexão, então o gerenciador pede uma única aprovação. A referência só é executada para o host do próprio registro e depois de todas as recusas do setup: um `--host` diferente, um host divergente no config do repositório ou um profile com conexão própria são recusados sem executar o comando, e um registro por comando sem host pede `project credentials set --host URL` junto com o comando.

O `project migrate --include-personal-store` desta versão grava em `~/.config/n8n-agent/backups/` uma cópia redigida do store (`credentials.redigido.json`, com `<redigido>` no lugar de chaves, comandos e segredos). Backups gravados por versões anteriores e cópias manuais podem guardar o store como estava. Depois de trocar chaves em texto por referência por comando, confira que a conexão funciona e apague esses backups antigos. O `doctor` aponta backups com chave em texto (`store_backup_plaintext_key`).

## Modelo de ameaça

### O que a ferramenta garante

1. Segredo em config versionado nunca é usado, e o doctor o aponta como erro, inclusive no nível raiz do arquivo e num host com usuário, senha ou token.
2. Uma chave só é enviada a um host que a vincula (o do mesmo registro do store, o do mesmo `n8n-agent.local.json` não rastreado pelo Git, o do ambiente para a chave do ambiente, ou o salvo junto da mesma chave), e o token do MCP nativo só à `nativeMcpUrl` do mesmo registro. Uma mudança de host em arquivo do repositório ou no ambiente não redireciona a chave salva nem vincula uma chave antiga sem host, e um host forjado é recusado antes da rede. O setup segue a mesma regra.
3. Valor da linha de comando nunca é combinado com valor salvo.
4. Com referência por comando, o store não contém a chave. O comando roda sem shell e sua saída nunca é ecoada.
5. `--protect-secrets` grava as regras do Claude Code com merge idempotente, cobre o caminho do store e o destino real quando ele é link simbólico, e preserva o resto da configuração.
6. O MCP do n8n-agent, que roda fora do sandbox do cliente, não serve de atalho para ler segredos: as ferramentas locais (`n8n_local_*`, `n8n_examples_*`, `paths`) e os argumentos de arquivo dos comandos `cloud` só leem e gravam dentro do projeto, links simbólicos são resolvidos antes da verificação e a área de segredos (store pessoal, `*.local.json`, `.env`, `.n8n-agent/state`) é recusada mesmo dentro do projeto. `prompts.master`, `.n8n-agent/mode.json`, `.n8n-agent/cloud-scope.json` e o `catalog_file` das ferramentas `n8n_nodes_*` seguem a mesma regra, e um argumento posicional iniciado por `-` nunca vira opção da CLI. `project_register` não lê nem grava configs de cliente por link simbólico, hardlink ou pasta ligada para fora do lugar esperado, então não copia o store para um arquivo do projeto. Os subprocessos Python que o MCP e o doctor iniciam com a pasta do projeto como diretório atual rodam com `PYTHONSAFEPATH` (e `-P`), então um pacote plantado na raiz do projeto (por exemplo `n8n_agent/`) nunca é importado no lugar do real; e as consultas ao Git desligam `core.fsmonitor`, hooks e textconv, então o `.git/config` do projeto não executa programas.
7. A ferramenta MCP `project_setup` não escolhe o host para onde a chave ou o token vão: `host` e `native_url` só confirmam os já salvos, a chave do ambiente não segue o host do repositório, a chave salva não é substituída nem desvinculada, e uma instância nova não é criada com o host do agente. Host novo, URL nova do MCP nativo, vínculo de chave antiga, rotação de chave e descarte de criação incerta são feitos pela CLI.
8. `project migrate` nunca executa comandos de segredo nem leva para o store comandos ou URLs vindos do config versionado (eles são removidos do arquivo), e seus backups não guardam valores de segredos.

### O que ela não garante

- A ferramenta não impede um `git add` do `n8n-agent.local.json`: quem o mantém fora do commit é o `.gitignore` (o `project init` grava a entrada e o doctor avisa quando ela falta).
- Um processo do mesmo usuário com shell irrestrito consegue ler qualquer arquivo desse usuário, inclusive o store 0600. Agentes de IA rodam como o seu usuário.
- As regras de deny do Claude Code cobrem a ferramenta Read e os comandos Bash que ele reconhece (`cat`, `head`, `tail`, `sed`, `tee`, redirecionamentos). Não cobrem `python -c "open(...)"`, `grep -r` a partir do diretório pai e outros scripts. Para esses casos é preciso o sandbox estrito.
- O sandbox do Claude Code funciona no macOS (Seatbelt), no Linux e no WSL2 (bubblewrap). No Windows nativo, os comandos rodam sem sandbox.
- Servidores MCP stdio, como o `n8n-agent mcp`, rodam fora do sandbox com o acesso do usuário. É assim que o MCP do n8n-agent lê o store.
- Modos que pulam permissões (`bypassPermissions`, `--dangerously-skip-permissions`) desfazem a proteção do cliente.
- Um agente autorizado a executar `n8n-agent project credentials set` consegue alterar o store. Aprove esse comando manualmente.
- TOFU confia no host do store pessoal no primeiro uso de um registro legado sem host (o host do repositório ou do ambiente não vincula sozinho).
- Durante a operação, a chave fica na memória do processo do n8n-agent.

A garantia real de que um agente não lê a chave sem permissão vem de três camadas juntas:

1. Um gerenciador de segredos que exige aprovação a cada acesso ou sessão, usado por referência de comando. Exemplos: 1Password com desbloqueio, Keychain com ACL, pass com pinentry.
2. Sandbox e deny no cliente.
3. Não usar modos que pulam permissões.

## Claude Code

```bash
# Plano (nada é gravado):
n8n-agent project register --client claude --components none --protect-secrets
# Aplicar no .claude/settings.json do projeto:
n8n-agent project register --client claude --components none --protect-secrets --apply
# Ou no ~/.claude/settings.json pessoal, com o sandbox estrito:
n8n-agent project register --client claude --scope user --components none --protect-secrets --strict-sandbox --apply
```

Sem `--components none`, o comando também registra skill e MCP, como o `register` normal. O merge acrescenta só as regras ausentes e preserva as demais chaves e regras. JSON inválido ou `permissions.deny` que não seja lista é recusado sem alterar o arquivo. O sandbox (`enabled`, `failIfUnavailable`, `allowUnsandboxedCommands`) só é alterado com `--strict-sandbox`.

Com o store no local padrão, o resultado é:

```json
{
  "permissions": {
    "deny": [
      "Read(~/.config/n8n-agent/**)",
      "Edit(~/.config/n8n-agent/**)",
      "Read(//**/n8n-agent.local.json)",
      "Edit(//**/n8n-agent.local.json)",
      "Read(//**/.n8n-agent.local.json)",
      "Edit(//**/.n8n-agent.local.json)",
      "Read(//**/.n8n-agent/state/**)",
      "Edit(//**/.n8n-agent/state/**)",
      "Read(//**/.env)",
      "Edit(//**/.env)"
    ]
  },
  "sandbox": {
    "filesystem": {
      "denyRead": ["~/.config/n8n-agent"]
    }
  }
}
```

- Nas regras de permissão, `~/` é relativo ao HOME, `//` é absoluto e `/caminho` é relativo à origem do settings, não à raiz do disco. Com `XDG_CONFIG_HOME` fora do HOME, o store aparece como `//caminho/absoluto/**`. No sandbox, o caminho absoluto usa uma barra só.
- Se o diretório do store for um link simbólico (por exemplo, `~/.config/n8n-agent` apontando para um cofre em outro disco), as regras cobrem o caminho do link e o destino real, porque o destino também pode ser lido diretamente. O `doctor` exige as duas formas.
- No escopo de projeto, regras com caminho absoluto pessoal (store fora do HOME ou destino real de link) vão para `.claude/settings.local.json`, que é pessoal, e não para o `.claude/settings.json` versionável. O `.gitignore` do `project init` já ignora `*.local.json`. Para valer em todos os projetos, prefira `--scope user`.
- `//**/` cobre qualquer pasta, inclusive quando o Claude Code é iniciado numa subpasta do projeto.
- Regras de deny de projeto valem sem trust da pasta e se acumulam entre escopos. Um `allow` de outro escopo não desfaz um deny.
- No macOS e no Linux, a partir do Claude Code 2.1.268, regras de deny também se aplicam ao destino real de links simbólicos.

Configuração estrita recomendada (`--strict-sandbox` grava as três chaves de `sandbox`):

```json
{
  "permissions": {
    "disableBypassPermissionsMode": "disable"
  },
  "sandbox": {
    "enabled": true,
    "failIfUnavailable": true,
    "allowUnsandboxedCommands": false
  }
}
```

Sem `allowUnsandboxedCommands: false`, o Claude Code pode repetir um comando fora do sandbox com aprovação. Sem `failIfUnavailable`, ele roda sem sandbox quando a plataforma não oferece um. `disableBypassPermissionsMode` funciona em qualquer escopo e não é gravado pelo n8n-agent. O `denyRead` do sandbox não cobre a ferramenta Read, por isso as duas listas são gravadas. O `doctor` avisa quando o n8n-agent está registrado no Claude Code sem essas regras.

Fontes lidas em 05/12/2026: [permissions](https://code.claude.com/docs/en/permissions), [settings](https://code.claude.com/docs/en/settings), [sandboxing](https://code.claude.com/docs/en/sandboxing), [MCP](https://code.claude.com/docs/en/mcp).

## Outros clientes

`--protect-secrets` recusa `codex`, `gemini` e `copilot`. Nenhum dos três tem hoje um mecanismo oficial, estável e baseado em arquivo para negar ao agente a leitura de um caminho sem afetar o MCP local. A configuração abaixo é manual. Faça-a só depois de conferir a documentação da sua versão.

### Codex

Os perfis de permissão (`[permissions.<nome>]` com `filesystem` e valor `deny`) negam leitura por caminho ou glob e aceitam `~/`. A documentação os marca como beta. Eles exigem `default_permissions`, não podem ser usados junto com `sandbox_mode`/`sandbox_workspace_write` (se `sandbox_mode` aparecer em qualquer config carregado, o Codex usa o modelo antigo) e substituem o modelo de sandbox do usuário inteiro. A documentação não diz se servidores MCP locais herdam essas restrições. Um exemplo pessoal em `~/.codex/config.toml`, a validar na sua versão:

```toml
default_permissions = "n8n-agent"

[permissions.n8n-agent]
extends = ":workspace"

[permissions.n8n-agent.filesystem]
"~/.config/n8n-agent" = "deny"

[permissions.n8n-agent.filesystem.":workspace_roots"]
"**/n8n-agent.local.json" = "deny"
"**/.n8n-agent/state" = "deny"
```

Fonte, lida em 05/12/2026: [Codex permissions](https://developers.openai.com/codex/permissions).

### Gemini CLI

O policy engine aceita regras TOML em `~/.gemini/policies/*.toml` (`[[rule]]`, `toolName`, `decision = "deny"`, `argsPattern`, `commandRegex`). Políticas em `.gemini/policies` do workspace não têm efeito. `argsPattern` é uma expressão regular sobre os argumentos em JSON, não uma regra por caminho: caminhos relativos, links e expansões do shell escapam dela. O sandbox (`"tools": {"sandbox": "docker"}` em `settings.json`) monta só o diretório do projeto. O perfil Seatbelt padrão do macOS (`permissive-open`) restringe escrita, mas não leitura. Ligar o sandbox muda o ambiente de todas as ferramentas e não é feito pelo n8n-agent.

Fontes, lidas em 05/12/2026: [policy engine](https://geminicli.com/docs/reference/policy-engine), [sandbox](https://geminicli.com/docs/cli/sandbox).

### GitHub Copilot CLI

O sandbox local nega por padrão. Caminhos negados são configurados em `/sandbox` (aba Filesystem), e a documentação não publica chaves JSON para eles. Servidores MCP locais rodam dentro do sandbox por padrão. Negar o store quebraria o `n8n-agent mcp`, a menos que **Sandbox MCP servers** seja desligado em `/sandbox`. As restrições de caminho fora do sandbox são heurísticas, segundo a própria documentação.

Fontes, lidas em 05/12/2026: [local sandboxing](https://docs.github.com/en/copilot/concepts/security-governance-and-network-settings/understanding-local-sandboxing), [configuring local sandbox settings](https://docs.github.com/en/copilot/how-tos/cloud-and-local-sandboxes/configuring-local-sandbox-settings), [configure Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/configure-copilot-cli).

## Projetos existentes

1. Rode `n8n-agent doctor --root <repo>` e leia `secret_exposure` e `connection`.
2. Segredo em config versionado: `n8n-agent project migrate --apply --include-personal-store`, ou `project credentials set --profile P --host URL --api-key-stdin` e remoção do campo. Num host com usuário, senha ou token, deixe só `esquema://servidor[:porta]/caminho`. Se o arquivo já foi publicado, gere outra chave (ou senha).
3. `connection.status: blocked`: a ação mostra o comando exato. Por host divergente, remova o host divergente ou atualize o registro com `n8n-agent project credentials --root <repo> set --profile P --host URL --api-key-stdin` (numa instância, `--instance NOME ... --no-link`, que não reaponta o profile deste repositório). Por chave do ambiente ou do `n8n-agent.local.json` sem host que a vincule, defina `N8N_HOST`, ponha o host no mesmo `n8n-agent.local.json` ou salve a chave com o host no store.
4. Chave legada sem host (em texto ou por comando): ela não é enviada até ser vinculada. Rode `n8n-agent project migrate --apply --include-personal-store` (usa o host do config do repositório) ou `n8n-agent project credentials --root <repo> set --profile P --host URL`, que mantém a chave ou o comando.
5. Troque chaves em texto por referência de comando, apague os backups antigos do store e aplique `--protect-secrets` no Claude Code.
