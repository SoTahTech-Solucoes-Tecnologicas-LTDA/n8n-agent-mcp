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
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --api-key-stdin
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

Use `.mcp.json` gerado pelo `project init` ou configure manualmente:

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
