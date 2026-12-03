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

**Comportamento confirmado em n8n 2.50.6:** o PUT usado pelo push atual pode republicar um workflow já publicado mesmo sem `--activate-after`, pois não envia `publishIfActive=false`. Portanto, o comando abaixo ainda não oferece garantia de salvar somente rascunho. A [issue #8](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/8) trata essa separação; a [investigação](REFAC_PASTAS_TAGS.md#publicação-rascunho-e-execução) registra o teste e as rotas `/publish`/`/unpublish`.

```bash
n8n-agent local validate <workflow>
n8n-agent cloud diff <workflow-id> --against <arquivo-local> --profile prod
n8n-agent cloud push <arquivo-local> --profile prod
```

`push` é explícito por arquivo. `activate` também é comando separado e não deve ser usado sem pedido direto. A existência desse comando separado não elimina a republicação implícita do PUT na versão testada. O round-trip de payload também tem correção pendente na [issue #7](https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp/issues/7): campos somente leitura, `settings` vazio e `description: null` podem fazer o push falhar.

## Regras

- Use `--scope` para operações em lote.
- Não use API key em argumentos se puder usar `project credentials set`.
- Não faça push quando `status` indicar `remote-newer` sem revisar.
- Não ative workflow como efeito colateral de edição local.
