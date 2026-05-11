# Biblioteca de Exemplos de Nodes

A biblioteca de exemplos existe para reduzir alucinação ao criar nodes n8n, principalmente community nodes e nodes com parâmetros pouco documentados.

## Fluxo recomendado

1. Ingerir workflows de referência:

```bash
n8n-agent examples ingest --all
```

2. Buscar exemplo antes de criar ou editar node desconhecido:

```bash
n8n-agent examples search --type httpRequest
n8n-agent examples search --full-type n8n-nodes-globals.globalConstants
n8n-agent examples search --credential rabbitmq
```

3. Ler exemplo completo:

```bash
n8n-agent examples read <example-id>
```

## O que o exemplo preserva

- `full_type`
- `typeVersion`
- `parameters`
- tipos de credenciais
- conexões de entrada e saída
- workflow/node de origem

## O que o exemplo remove ou mascara

- IDs reais de credenciais
- nomes reais de credenciais por padrão
- campos com chave sensível (`token`, `secret`, `password`, `api_key`, etc.)
- valores longos que parecem segredo

## Regra para agentes

Quando houver exemplo local, ele tem prioridade sobre memória geral do modelo. n8n muda rápido, community nodes variam muito, e configuração real do projeto costuma ser mais confiável que conhecimento pré-treinado.
