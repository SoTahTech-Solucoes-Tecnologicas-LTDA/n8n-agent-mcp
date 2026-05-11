# Cloud Scope, Tags e pathRules

A API pública do n8n não expõe folders da UI. A organização por projeto precisa ser declarada por escopo.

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
