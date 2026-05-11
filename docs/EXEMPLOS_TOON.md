# Biblioteca TOON de Exemplos

A biblioteca de exemplos reduz alucinação em nodes n8n, principalmente community nodes e nodes com parâmetros pouco documentados.

## Gerar

```bash
n8n-agent examples ingest --all
```

Os exemplos são salvos em:

```text
.n8n-agent/examples
```

## Buscar

```bash
n8n-agent examples search --type httpRequest
n8n-agent examples search --full-type n8n-nodes-globals.globalConstants
n8n-agent examples search --credential rabbitmq
```

## Ler

```bash
n8n-agent examples read <example-id>
```

Por padrão, IDs e nomes reais de credenciais são mascarados. Use exemplos locais como fonte preferencial antes de criar nodes novos.
