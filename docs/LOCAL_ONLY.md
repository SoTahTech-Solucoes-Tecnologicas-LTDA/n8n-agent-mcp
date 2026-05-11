# Local-only Mode

Use local-only quando o estado local deve ser protegido contra consultas e sync remoto.

```bash
n8n-agent project mode local-only --reason "trabalho local divergente do remoto"
n8n-agent project mode show
```

Enquanto ativo, comandos `n8n-agent cloud ...` falham antes de procurar credencial ou chamar a API.

Para liberar:

```bash
n8n-agent project mode cloud-ok
```

Override pontual existe, mas deve ser usado só com pedido explícito:

```bash
n8n-agent cloud status --scope --allow-cloud
```

No MCP, prefira `scope=session` para bloquear só o chat atual.
