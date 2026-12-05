# Credenciais e Profiles

O projeto pode ter múltiplos profiles, como `dev`, `staging` e `prod`.

## Arquivos

- `n8n-agent.json`: config versionável do projeto.
- `n8n-agent.local.json`: overrides locais opcionais, não deve ser versionado.
- `~/.config/n8n-agent/credentials.json`: segredos locais por projeto/profile, com permissão privada quando o sistema permite.

## Comandos

Salvar host no config versionável:

```bash
n8n-agent project config init --profile prod --host https://n8n.exemplo.com
```

Salvar API key fora do repo:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --api-key-stdin
```

Ver status sem revelar segredo:

```bash
n8n-agent project config show --profile prod --with-secrets-status
n8n-agent project credentials list
```

Usar profile em cloud tools:

```bash
n8n-agent cloud status --scope --profile prod
```

Trocar profile ativo do projeto:

```bash
n8n-agent project profile set-active staging --host https://staging-n8n.exemplo.com
```

Reutilizar uma instância local entre projetos:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --instance acme-prod --host https://n8n.acme.example --api-key-stdin
n8n-agent project credentials set --profile prod --credential-ref acme-prod
```

## Regras

- Não commitar API key, token, cookie, senha ou JSON de credencial real.
- Não colar segredo em resposta final do agente.
- `--host` e `--api-key` diretos são override de emergência; prefira profile.
- `N8N_AGENT_PROFILE` pode sobrescrever o profile ativo só para o processo atual.
- IDs de credenciais n8n podem mudar por ambiente. Ao criar exemplos, use tipo de credential e placeholder.

## Instâncias globais

Várias instâncias n8n podem ficar salvas uma vez no store pessoal e servir a qualquer repositório, sem segredo versionado:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --instance acme-prod --host https://n8n.acme.example --api-key-stdin
n8n-agent project setup --non-interactive --connected --profile prod --instance acme-prod --remote-project-id ID_REAL
```

Em tempo de execução, cada campo vem da primeira fonte presente: ambiente (`N8N_HOST`/`N8N_API_KEY`) → config do repositório → profile do repositório no store pessoal → instância global (`credentialRef`). Não coloque chaves no `n8n-agent.json` versionado.
