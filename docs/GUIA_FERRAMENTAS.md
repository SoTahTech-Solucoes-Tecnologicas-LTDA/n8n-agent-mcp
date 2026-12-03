# Guia rapido: MCP n8n-agent em ferramentas de IA

Este guia explica como deixar o MCP ativo de forma global (instalar 1x) e usar por projeto apenas as credenciais. Cada tipo de ferramenta abaixo tem um passo a passo simples, o que esperar e os erros comuns.

## Pre-requisitos (uma vez)

1) Instalar o CLI global:

```bash
uv tool install git+https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp.git
```

2) Confirmar que o comando existe:

```bash
n8n-agent --help
```

3) Em cada projeto, salvar credencial fora do repo:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set \
  --profile prod \
  --host https://n8n.example.com \
  --api-key-stdin
```

O MCP usa as credenciais guardadas em `~/.config/n8n-agent/credentials.json` e o root do projeto (pasta atual ou N8N_AGENT_ROOT).

## Como o MCP encontra o projeto (root)

O MCP precisa do root correto do projeto para:

- ler `n8n-agent.json`
- localizar `n8n-workflows/` (ou o diretorio configurado)
- usar o escopo cloud do projeto (`.n8n-agent/cloud-scope.json`)
- resolver a credencial correta

Se o root estiver errado, o MCP vai ler outro projeto ou ficar vazio.

Regras praticas:

- Se a CLI inicia o MCP no root do repo, tudo funciona.
- Se a CLI inicia fora do repo, use `N8N_AGENT_ROOT`.

Exemplo (setar root por ambiente):

```bash
N8N_AGENT_ROOT=/caminho/do/projeto gemini
```

## Wrapper universal (para qualquer CLI)

Use quando a CLI nao respeita o root do repo ou voce abre de outra pasta.

1) Crie o script (exemplo em `~/bin/n8n-agent-mcp`):

```bash
#!/usr/bin/env bash
set -euo pipefail
root="$(git -C "$PWD" rev-parse --show-toplevel 2>/dev/null || pwd)"
N8N_AGENT_ROOT="$root" exec n8n-agent mcp
```

2) Torne executavel:

```bash
chmod +x ~/bin/n8n-agent-mcp
```

3) Registre o wrapper na CLI:

```bash
<cli> mcp add --scope user n8n-agent ~/bin/n8n-agent-mcp
```

O wrapper serve para todas as CLIs porque ele so seta `N8N_AGENT_ROOT` e delega para `n8n-agent mcp`.

## Multiplos projetos e multiplas credenciais

O `n8n-agent` identifica cada projeto pelo caminho (hash do root). Por isso:

- projetos em pastas diferentes sao projetos diferentes
- cada projeto pode ter profiles diferentes (dev, prod)
- as credenciais ficam fora do repo e sao associadas ao projeto

### Fluxo simples (um projeto, um profile)

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set \
  --profile prod \
  --host https://n8n.example.com \
  --api-key-stdin
```

### Fluxo com multiplas instancias (reaproveitar a mesma credencial)

1) Salve a credencial uma vez como instancia global:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set \
  --profile prod \
  --instance acme-prod \
  --host https://n8n.acme.example \
  --api-key-stdin
```

2) Em cada projeto, apenas referencie a instancia:

```bash
n8n-agent project credentials set --profile prod --credential-ref acme-prod
```

### Alternar profile ativo

```bash
n8n-agent project profile list
n8n-agent project profile set-active staging --host https://staging-n8n.example.com
```

Override por processo:

```bash
N8N_AGENT_PROFILE=staging n8n-agent cloud status --scope
```

### Checar status de credenciais

```bash
n8n-agent project credentials list
n8n-agent project config show --with-secrets-status
```

## Tipo 1: CLI com gerenciador MCP (Gemini CLI)

### Passo a passo

1) Registrar global (escopo user):

```bash
gemini mcp add --scope user n8n-agent n8n-agent mcp
```

2) Ativar:

```bash
gemini mcp enable n8n-agent
```

3) Verificar:

```bash
gemini mcp list
```

### O que esperar

- O servidor aparece na lista como enabled.
- Ao rodar `gemini` dentro do repo do projeto, o MCP fica disponivel.
- O root do projeto vem do diretoria atual (cwd). Use N8N_AGENT_ROOT se quiser apontar manualmente.

### Problemas comuns

- **Server not found**: voce adicionou no escopo project. Refaça com `--scope user`.
- **Credenciais nao encontradas**: rode `n8n-agent project credentials set ...`.
- **Root errado**: inicie o Gemini dentro do repo ou defina `N8N_AGENT_ROOT`.
- **Erros de extensoes**: desative extensao com problema:

```bash
gemini extensions disable <nome-da-extensao>
```

## Tipo 1B: Codex CLI

### Passo a passo

1) Registrar o MCP:

```bash
codex mcp add n8n-agent -- n8n-agent mcp
```

2) Verificar:

```bash
codex mcp list
```

### O que esperar

- O servidor aparece na lista do Codex.
- Rodando `codex` no root do repo, o MCP funciona sem instalar nada por repo.

### Problemas comuns

- **Root errado**: rode `codex` no root do repo ou defina `N8N_AGENT_ROOT` no ambiente.
- **Credenciais nao encontradas**: rode `n8n-agent project credentials set ...`.

## Tipo 1C: Claude Code CLI

### Passo a passo

1) Registrar global (escopo user):

```bash
claude mcp add --scope user n8n-agent -- n8n-agent mcp
```

2) Verificar:

```bash
claude mcp list
```

### O que esperar

- O servidor aparece na lista do Claude.
- Rodando `claude` no root do repo, o MCP funciona sem instalar nada por repo.

### Problemas comuns

- **Server not found**: voce adicionou com `--scope local` (default). Refaça com `--scope user`.
- **Root errado**: rode `claude` no root do repo ou defina `N8N_AGENT_ROOT` no ambiente.
- **Credenciais nao encontradas**: rode `n8n-agent project credentials set ...`.

## Tipo 1D: GitHub Copilot CLI (gh copilot / copilot)

### Passo a passo

1) Confirmar o comando:

```bash
gh copilot --help
# ou
copilot --help
```

2) Se nao existir subcomando `mcp`, esta CLI nao suporta MCP.

### O que esperar

- O Copilot CLI ajuda com comandos e prompts, mas nao registra MCP.
- Para MCP, use o Tipo 2 (.mcp.json) ou Tipo 3 (plugin), ou outra CLI com gerenciador MCP.

### Problemas comuns

- **Comando nao encontrado**: instale a extensao do GitHub CLI e tente de novo.

```bash
gh extension install github/gh-copilot
```

## Tipo 1E: Outras CLIs com gerenciador MCP

### Passo a passo

1) Descobrir o comando MCP da sua CLI:

```bash
<cli> mcp --help
```

2) Registrar global (se tiver opcao de escopo):

```bash
<cli> mcp add --scope user n8n-agent n8n-agent mcp
```

3) Ativar:

```bash
<cli> mcp enable n8n-agent
```

4) Verificar:

```bash
<cli> mcp list
```

### O que esperar

- O servidor aparece como enabled.
- Rodando a CLI dentro do repo do projeto, o MCP funciona sem instalar nada por repo.

### Problemas comuns

- **CLI sem comando MCP**: use o Tipo 2 (.mcp.json) ou Tipo 3 (plugin).
- **Root errado**: rode a CLI no root do repo ou defina `N8N_AGENT_ROOT`.

## Tipo 2: IDE/CLI que le .mcp.json do projeto

### Passo a passo

1) Gerar o arquivo no projeto:

```bash
n8n-agent project init --with-mcp
```

2) Ou criar manualmente um .mcp.json com este conteudo:

```json
{
  "mcpServers": {
    "n8n-agent": {
      "command": "n8n-agent",
      "args": ["mcp"],
      "env": {
        "N8N_AGENT_ROOT": "."
      }
    }
  }
}
```

3) Abrir o repo na IDE/CLI e iniciar o agente. Para `.mcp.json` versionado em equipe, mantenha `N8N_AGENT_ROOT` relativo. Use caminho absoluto só em configuração global/pessoal fora do repo.

### O que esperar

- Clientes que suportam esse formato podem detectar o MCP, sujeito à autorização no cliente. Para outros formatos, siga o [guia por agente](AGENTES_E_IDES.md).
- As ferramentas aparecem depois que o cliente registra e inicia o servidor com sucesso.
- O MCP falha cedo se o root resolvido não apontar para uma pasta com `n8n-agent.json`.

### Problemas comuns

- **MCP nao aparece**: o arquivo .mcp.json nao esta no root do repo.
- **Root errado**: a IDE abriu uma subpasta, nao o repo inteiro.
- **Permissoes**: confirme que a IDE permite executar comandos locais.

## Tipo 3: Marketplace/Extension (plugin)

### Passo a passo

1) Empacotar/instalar o plugin uma vez na ferramenta.
2) O plugin registra o MCP com o comando `n8n-agent mcp`.

Opcoes comuns de instalacao:

- instalar via zip do plugin
- instalar via path local do plugin

Neste repo, o plugin fica em `plugins/n8n-agent-mcp` e pode ser usado por ferramentas que aceitam instalação por path local ou pacote compatível. A skill tem um erro de frontmatter identificado na [investigação](REFAC_PASTAS_TAGS.md); a correção e a distribuição automática estão no backlog. Instalar o pacote Python não instala esse plugin automaticamente.

### O que esperar

- O plugin nao inicia daemon; ele so registra o MCP.
- O servidor MCP sobe quando a ferramenta precisa usar as tools.

### Problemas comuns

- **Comando nao encontrado**: `n8n-agent` nao esta no PATH.
- **Plugin nao carrega**: verifique permissao e caminho do plugin.

## Checagens rapidas

```bash
n8n-agent project config show --with-secrets-status
n8n-agent local list
```

Se precisar rodar o MCP manualmente, use `n8n-agent mcp`. Ele abre em stdio e fica aguardando conexoes; use Ctrl+C para sair.
