# Quickstart

## 1. Instalar a ferramenta global

```bash
uv tool install git+https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp.git
```

Durante desenvolvimento deste repo, use:

```bash
uv run --project . n8n-agent --help
```

## 2. Criar o repo do projeto n8n

```bash
mkdir meu-projeto-n8n
cd meu-projeto-n8n

n8n-agent project init \
  --name "meu-projeto-n8n" \
  --profile prod \
  --host https://n8n.example.com \
  --with-readme \
  --with-mcp \
  --with-context
```

## 3. Salvar credencial fora do repo

```bash
printf '%s' "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --api-key-stdin
n8n-agent project credentials list
```

## 4. Definir escopo cloud do projeto

```bash
n8n-agent project scope init --tag "Projeto X"
n8n-agent project scope show
```

## 5. Pull inicial seguro

```bash
n8n-agent cloud list --scope --profile prod
n8n-agent cloud pull --scope --profile prod
n8n-agent local list
n8n-agent examples ingest --all
```

## 6. Abrir a IDE com MCP

No Claude Code, use `.mcp.json` gerado pelo `project init`. Codex usa `.codex/config.toml` e Gemini CLI usa `.gemini/settings.json`; veja os [passos de registro por agente](AGENTES_E_IDES.md#conectar-o-mcp-local-ao-agente). Instalar a CLI não registra o servidor nem instala a skill automaticamente.

Configuração no formato `mcpServers`:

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

Trabalhe local-first. Push remoto deve ser explícito.

## 7. Opcional: conectar o MCP nativo para construir nodes com schemas reais

Para usar o catálogo e a validação de nodes da própria instância, habilite **Settings → Instance-level MCP → Enable MCP access** no n8n. Em **Connect**, copie a **Server URL** e autentique o cliente; habilitar apenas o botão ainda não conecta o agente.

No Codex, por OAuth:

```bash
codex mcp add n8n-native --url https://n8n.example.com/mcp-server/http
codex mcp login n8n-native
```

Conclua a autorização no navegador e confira `/mcp`. Use a URL exibida pelo n8n. O token do MCP nativo é diferente da API key REST, caso escolha autenticação por token.

Essa conexão complementa `n8n-agent mcp`; ela é opcional para a CLI e para o sync pela API pública. Veja [habilitação, autenticação, catálogo de nodes e diagnóstico](AGENTES_E_IDES.md#conectar-também-o-mcp-nativo-do-n8n).
