# Configurando Múltiplas Instâncias e Empresas

Cada projeto tem `activeProfile` em `n8n-agent.json`. O profile pode representar `dev`, `staging`, `prod` ou uma empresa/instância.

## Profiles do projeto

```bash
n8n-agent project profile list
n8n-agent project profile set-active prod --host https://n8n.example.com
```

`N8N_AGENT_PROFILE` continua funcionando como override:

```bash
N8N_AGENT_PROFILE=staging n8n-agent cloud status --scope
```

## Credenciais fora do repo

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --api-key-stdin
n8n-agent project credentials list
n8n-agent project credentials test --profile prod
```

O store fica em:

```text
~/.config/n8n-agent/credentials.json
```

## Instâncias globais reutilizáveis

Para evitar duplicar API key quando vários projetos usam a mesma instância:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set \
  --profile prod \
  --instance acme-prod \
  --host https://n8n.acme.example \
  --api-key-stdin
```

Outro projeto pode referenciar a mesma instância local:

```bash
n8n-agent project credentials set --profile prod --credential-ref acme-prod
```

`credentialRef` salvo no credentials store local não expõe segredo no repo.
