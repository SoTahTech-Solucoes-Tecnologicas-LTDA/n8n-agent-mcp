# Instalar a skill e registrar o MCP

Instalar o wheel disponibiliza a **CLI** `n8n-agent` e o **servidor MCP local** `n8n-agent mcp`. A **skill** é um conjunto de instruções em `SKILL.md`; ela precisa ser descoberta pelo cliente. Um **plugin** agrupa assets e configuração, mas sua presença no checkout ou no wheel não o ativa. Não existe post-install hook que registre esses componentes automaticamente.

O wheel inclui a skill, o manifest de compatibilidade Codex e o template MCP via `importlib.resources`, diretamente da mesma origem usada em `plugins/n8n-agent-mcp`. O frontmatter é validado com PyYAML antes de instalar. O nome do diretório de manifest não é usado como prova de validade ou invalidade.

Dentro de um projeto inicializado:

```bash
n8n-agent project register --client codex --scope project --format json
# Confira destinos, ações e conflitos; o primeiro comando só planeja.
n8n-agent project register --client codex --scope project --apply
```

Substitua `codex` por `claude`, `gemini` ou `copilot` (GitHub Copilot **CLI**). Para instalar somente um componente, use `--components skill` ou `--components mcp`. `--dry-run` prevalece sobre `--apply` e não cria diretórios. A ferramenta MCP `project_register` usa a mesma implementação e só grava com `apply=true`.

| Cliente | MCP de projeto | MCP pessoal | Skill de projeto / pessoal |
| --- | --- | --- | --- |
| Codex | `.codex/config.toml` | `~/.codex/config.toml` | `.agents/skills/n8n-agent/` / `~/.agents/skills/n8n-agent/` |
| Claude Code | `.mcp.json` | `~/.claude.json` | `.claude/skills/n8n-agent/` / `~/.claude/skills/n8n-agent/` |
| Gemini CLI | `.gemini/settings.json` | `~/.gemini/settings.json` | `.gemini/skills/n8n-agent/` / `~/.gemini/skills/n8n-agent/` |
| GitHub Copilot CLI | `.github/mcp.json` | `~/.copilot/mcp-config.json` | `.github/skills/n8n-agent/` / `~/.copilot/skills/n8n-agent/` |

Configuração Codex usa `mcp_servers`; os outros adaptadores usam `mcpServers`. Copilot CLI recebe `type: local` e `tools: ["*"]`. Isso não configura VS Code/Copilot, que usa outro contrato. Em Copilot CLI, uma `.mcp.json` existente tem precedência sobre `.github/mcp.json`: confira `/mcp` se ambos existirem. Não removemos arquivos existentes para mudar precedência.

Exemplo Codex produzido pelo comando (o ID vem de `n8n-agent.json`):

```toml
[mcp_servers.n8n-agent]
command = "n8n-agent"
args = ["mcp", "--project-id", "ID_DO_PROJETO"]
```

Claude/Gemini recebem a mesma entrada `command`/`args` dentro de `mcpServers.n8n-agent`. O registro de projeto não fixa o caminho do checkout: ao iniciar, procura `n8n-agent.json` no diretório atual e ancestrais e confere o ID. Ele funciona após mover/clonar o projeto, inclusive a partir de uma subpasta, e recusa outro projeto. Inicie o cliente dentro do projeto, não de uma pasta externa. Esse ID é identidade de projeto local; não prova identidade da conta REST/MCP remota.

Para registro pessoal:

```bash
n8n-agent project register --client gemini --scope user --apply
```

O root fica **absoluto**, junto do ID do projeto, nos argumentos MCP. Um registro pessoal aponta explicitamente para aquele projeto, mesmo se o cliente iniciar em outro diretório. Se mover o projeto, registre novamente: o caminho antigo falha em vez de operar em outro repo. O comando respeita `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `GEMINI_CLI_HOME` e `COPILOT_HOME` para configuração pessoal; testes e automações devem usar diretórios isolados.

O merge preserva outros servidores e chaves; TOML mantém comentários. JSON é reformatado preservando dados. Conflitos com a entrada `n8n-agent` ou com sua skill exigem `--replace`, que substitui somente esse componente. Outros servidores e skills continuam presentes. Configuração inválida é recusada. Uma aplicação que falhe após escrever algum arquivo informa `state: partial` e `written`; corrija a causa e execute novamente. Planos conferem hashes antes de escrever e recusam alterações concorrentes detectadas. A operação usa arquivos temporários e substituição por arquivo; não promete transação atômica de todos os destinos.

Antes de ler ou gravar, cada destino (config do cliente, skill, `settings.json` e `settings.local.json` do Claude Code) tem os links simbólicos resolvidos e é conferido. Destino que leve à área de segredos (store pessoal, `*.local.json`, `.env`, `.n8n-agent/state`), por link simbólico, hardlink ou pasta linkada, é recusado sem ser lido: nada de lá é copiado para o arquivo do cliente. Também é recusado destino fora do escopo: em `--scope project`, fora do projeto (para configuração pessoal, use `--scope user`); em `--scope user`, fora do HOME e da pasta pessoal do cliente (`CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `GEMINI_CLI_HOME`, `COPILOT_HOME`). Links dentro do escopo continuam aceitos; ao gravar, o arquivo novo substitui o link e o destino original fica intacto. `.claude/settings.local.json` só vale como arquivo comum, sem link de nenhum tipo. O `--apply` confere de novo que nenhum destino mudou de lugar desde o plano, e a leitura confere o arquivo efetivamente aberto, contra link trocado no meio do caminho. Na CLI e na ferramenta MCP `project_register`, a recusa diz qual caminho e o que fazer, sem gravar nada; `doctor` e `migrate` apontam a configuração como inválida e não a alteram.

A saída não contém o conteúdo da configuração existente, que pode incluir segredos de outros servidores. APIs internas `plan_registration`/`apply_registration_plan` contêm conteúdo completo para realizar o merge e **não devem ser logadas ou emitidas**. Doctor/setup/MCP devem usar `register_client`, que sanitiza o resultado. O registro nunca adiciona chave REST nem token MCP.

Confira `executable` no plano e o PATH visível ao processo do cliente antes do handshake. Recarregue o cliente e aceite as aprovações de projeto/servidor quando pedidas. Não há alteração automática de trust ou permissões. A descoberta da skill é uma verificação distinta:

- Gemini CLI: `gemini skills list` ou `/skills list`; a pasta de projeto precisa ser confiável. Para skill pessoal, confira a origem/caminho exibidos.
- Claude Code: confira `/n8n-agent` no menu de skills/comandos após reiniciar.
- Codex: confira a skill no seletor de skills da sessão, em projeto confiável.
- Copilot CLI: `copilot skill list` ou `/skills get n8n-agent`; use `/skills reload` em sessão existente.

O smoke de desenvolvimento desta entrega instalou o wheel em venv limpo, fora do checkout, registrou os quatro formatos e confirmou descoberta real pelo `gemini skills list` com skill pessoal em HOME temporário. Não usou modelos, credenciais ou rede n8n. Parse dos demais formatos e handshake MCP não equivalem à descoberta real nesses clientes; sua descoberta/aprovação continua sendo verificação manual de cliente.

Na validação final de 03/12/2026, o orquestrador repetiu o encadeamento com o mesmo wheel: instalação limpa em Python 3.11.14/Linux, `project setup --local-only --client gemini` em diretório existente, preservação de README e servidor MCP alheios, registro pessoal somente da skill em HOME isolado e `gemini skills list` no Gemini CLI 0.40.1. A saída mostrou `n8n-agent [Enabled]` no HOME temporário. A política de confiança do projeto permaneceu intacta; a descoberta demonstrada foi da skill pessoal temporária. Não houve chamada de modelo ou rede n8n. Os demais clientes continuam com formatos/merge/handshake comprovados e descoberta real pendente.

## Proteger segredos no Claude Code (`--protect-secrets`)

```bash
n8n-agent project register --client claude --components none --protect-secrets            # plano, nada gravado
n8n-agent project register --client claude --components none --protect-secrets --apply    # .claude/settings.json do projeto
n8n-agent project register --client claude --scope user --components none --protect-secrets --strict-sandbox --apply  # ~/.claude/settings.json
```

A flag acrescenta ao plano o `settings.json` do Claude Code, do projeto (`--scope project`) ou pessoal (`--scope user`, respeitando `CLAUDE_CONFIG_DIR`). O merge é seguro e idempotente:

- `permissions.deny` recebe `Read(...)` e `Edit(...)` para o diretório do store pessoal, para `n8n-agent.local.json`/`.n8n-agent.local.json`, para `.n8n-agent/state/**` e para arquivos `.env` (inclusive `tools/.env`, de onde a versão 227cd92 lia a chave). O store aparece como `~/...` quando fica sob o HOME e como `//caminho-absoluto` fora dele. Se o diretório do store for um link simbólico, entram o caminho do link e o destino real. Os arquivos locais usam `//**/`, que vale em qualquer pasta.
- `sandbox.filesystem.denyRead` recebe o diretório do store (e o destino real do link), porque o deny das permissões não cobre comandos arbitrários no Bash.
- No escopo de projeto, regras com caminho absoluto pessoal vão para `.claude/settings.local.json`, e não para o `.claude/settings.json` versionável; o plano avisa quando isso acontece. O `.gitignore` do `project init` ignora `*.local.json`.
- O sandbox só é ligado com `--strict-sandbox`, que grava `enabled: true`, `failIfUnavailable: true` e `allowUnsandboxedCommands: false`. Sem a flag, `enabled` e `allowUnsandboxedCommands` ficam como estão.
- Chaves e regras existentes são preservadas, e regras já presentes não se repetem. JSON inválido, ou `permissions.deny`/`denyRead` que não sejam listas, é recusado sem alterar o arquivo. Planos conferem o hash antes de gravar, como no registro normal.

Sem `--components none`, a skill e o MCP são registrados no mesmo plano; um conflito neles impede o `--apply`. O MCP do n8n-agent roda fora do sandbox e continua lendo o store. Codex, Gemini CLI e Copilot CLI são recusados com `--protect-secrets`, porque não têm mecanismo oficial, estável e baseado em arquivo para isso. As alternativas manuais e os limites desses clientes estão em [Segurança de chaves e credenciais](SEGURANCA_CREDENCIAIS.md), junto com o modelo de ameaça. O `doctor` avisa quando o n8n-agent está registrado no Claude Code sem essas regras.

O MCP nativo n8n é opcional, tem endpoint e autenticação próprios e não é ativado por este comando. Consulte [o guia de agentes](AGENTES_E_IDES.md) antes de conectar essa superfície.

Contratos oficiais consultados em 02/12/2026: [Codex MCP](https://developers.openai.com/codex/mcp), [skills Codex](https://developers.openai.com/codex/skills), [Claude MCP](https://code.claude.com/docs/en/mcp), [Claude skills](https://code.claude.com/docs/en/skills), [Gemini MCP](https://geminicli.com/docs/tools/mcp-server/), [Gemini skills](https://geminicli.com/docs/cli/skills/), [Copilot CLI MCP](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers), [Copilot CLI skills](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills).
