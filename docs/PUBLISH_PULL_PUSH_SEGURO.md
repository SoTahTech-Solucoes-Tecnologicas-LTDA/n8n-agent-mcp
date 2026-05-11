# Pull, Push e Publicação com Segurança

## Antes de pull

```bash
n8n-agent cloud status --scope --profile prod
n8n-agent cloud diff --scope --profile prod
```

Se o remoto estiver mais novo, revise antes de sobrescrever arquivos locais.

## Pull inicial

```bash
n8n-agent cloud list --scope --profile prod
n8n-agent cloud pull --scope --profile prod
n8n-agent local validate --all
```

## Antes de push

```bash
n8n-agent local validate <workflow>
n8n-agent cloud diff <workflow-id> --against <arquivo-local> --profile prod
n8n-agent cloud push <arquivo-local> --profile prod
```

`push` é explícito por arquivo. `activate` também é comando separado e não deve ser usado sem pedido direto.

## Regras

- Use `--scope` para operações em lote.
- Não use API key em argumentos se puder usar `project credentials set`.
- Não faça push quando `status` indicar `remote-newer` sem revisar.
- Não ative workflow como efeito colateral de edição local.
