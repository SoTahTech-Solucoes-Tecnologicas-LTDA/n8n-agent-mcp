# Cloud Scope, Tags e pathRules

Este cliente declara o escopo por tags, regex e manifesto de IDs. A API pública do n8n **2.50.6** já expõe pastas e permite organizar workflows nelas; falta integrar projeto/pasta remota ao modelo de escopo e ao sync local. A evolução está na [issue #12](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/12), com os contratos registrados na [investigação](REFAC_PASTAS_TAGS.md). `pathRules` continua sendo uma regra de caminho local, não uma associação com pasta remota.

## Arquivo versionável

```json
{
  "version": 1,
  "mode": "manifest",
  "tags": ["Projeto X"],
  "nameRegex": "^\\[Projeto X\\]",
  "workflowIds": [],
  "includeInactive": true
}
```

O caminho padrão é:

```text
.n8n-agent/cloud-scope.json
```

Esse arquivo pode ser versionado. Não confunda com `.n8n-agent/state/` ou `.n8n-agent/mode.json`, que são runtime/local.

## Comandos

```bash
n8n-agent project scope init --tag "Projeto X"
n8n-agent project scope show
n8n-agent project scope add --workflow-id abc123
n8n-agent project scope remove --workflow-id abc123
```

## Uso em cloud

```bash
n8n-agent cloud list --scope
n8n-agent cloud status --scope
n8n-agent cloud diff --scope
n8n-agent cloud pull --scope
```

Sem `--scope`, a saída deixa explícito `scope: all_remote`.

O pull em massa exige escopo preenchido. Quando `mode=all`, é necessário declarar essa intenção com `--allow-all-scope`. O filtro atual ainda é aplicado depois da busca de workflows; não equivale a isolamento ou filtro de projeto executado pelo servidor.

## pathRules locais

`sync.pathRules` só decide caminho local. Ele não filtra API remota.

```json
{
  "sync": {
    "layout": "flat",
    "pathRules": [
      {
        "match": "Funil 1",
        "path": "cs-pipeline-de-sucesso-do-cliente-funil-1"
      }
    ]
  }
}
```
