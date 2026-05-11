# Tools Package

Código Python usado pelo comando global `n8n-agent` e pelo servidor MCP.

Para usar o produto, prefira a raiz do repo:

```bash
uv run --project . n8n-agent --help
uv run --project . n8n-agent mcp
```

Depois de instalado globalmente:

```bash
n8n-agent --help
n8n-agent mcp
```

## Módulos

- `n8n_agent/`: dispatcher CLI e templates de contexto.
- `n8n_local/`: leitura, busca, validação e edição de workflows JSON locais.
- `n8n_cloud/`: list/status/diff/pull/push/create/activate via API pública `/api/v1`.
- `n8n_examples/`: ingest/search/read de exemplos TOON de nodes.
- `n8n_project/`: bootstrap, config, profiles, credenciais, escopo cloud, contexto e modo local-only.
- `paths/`: utilitários genéricos de filesystem.
- `common/`: infraestrutura compartilhada.
- `mcp_server.py`: servidor MCP stdio.

## Desenvolvimento

```bash
uv run --project . n8n-agent local list --root examples/cs-pipeline
uv run --project . n8n-agent project config --root examples/cs-pipeline show
```

Os scripts internos continuam executáveis como módulos Python, mas isso é detalhe de desenvolvimento. A interface pública é `n8n-agent`.
