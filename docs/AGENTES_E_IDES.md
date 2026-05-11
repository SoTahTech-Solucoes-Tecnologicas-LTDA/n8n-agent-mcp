# Usando com Codex, Claude, Gemini, Copilot e IDEs

O comando MCP é sempre:

```bash
n8n-agent mcp
```

Em projetos inicializados com `--with-mcp`, o arquivo `.mcp.json` já aponta para esse comando.

## Fluxo esperado do agente

1. Ler `project_config_read` e `project_scope_read`.
2. Rodar `n8n_local_list` ou `n8n_local_search`.
3. Indexar o workflow alvo com `n8n_local_index`.
4. Ler só nodes necessários com `n8n_local_get_node` e conexões com `n8n_local_get_connections`.
5. Editar localmente com dry-run antes de `apply=true`.
6. Validar com `n8n_local_validate`.
7. Usar cloud apenas quando o usuário pedir sync/pull/push/diff.

## Local-only por sessão MCP

Quando o usuário pedir trabalho só local neste chat, o agente deve chamar:

```text
project_mode_set scope=session mode=local-only
```

Isso bloqueia wrappers `n8n_cloud_*` na sessão MCP.
