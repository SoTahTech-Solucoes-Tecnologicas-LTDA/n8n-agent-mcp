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

Salvar API key fora do repo, vinculada ao host:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --host https://n8n.exemplo.com --api-key-stdin
```

Melhor ainda, guardar só a referência ao gerenciador de segredos, que pede aprovação a cada uso:

```bash
n8n-agent project credentials set --profile prod --host https://n8n.exemplo.com --api-key-command "op read op://Cofre/n8n-prod/credential"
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

- Não commitar API key, token, cookie, senha ou JSON de credencial real. Segredo em `n8n-agent.json` nunca é usado: o profile fica bloqueado até `n8n-agent project migrate --apply --include-personal-store`.
- Não colar segredo em resposta final do agente.
- Não ler o store pessoal (`~/.config/n8n-agent/`), `n8n-agent.local.json` nem `.n8n-agent/state/`. Use `project credentials list` e `doctor`, que mostram só presença e origem.
- A chave do store só vai para o host salvo no mesmo registro. Host divergente (ambiente, config ou `--host`) é recusado sem rede. Não contorne a recusa: peça ao usuário para conferir o host.
- `--host` e `--api-key` diretos são override de emergência e só valem juntos; prefira profile.
- `N8N_AGENT_PROFILE` pode sobrescrever o profile ativo só para o processo atual.
- IDs de credenciais n8n podem mudar por ambiente. Ao criar exemplos, use tipo de credential e placeholder.

## Instâncias globais

Várias instâncias n8n podem ficar salvas uma vez no store pessoal e servir a qualquer repositório, sem segredo versionado:

```bash
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --instance acme-prod --host https://n8n.acme.example --api-key-stdin
n8n-agent project setup --non-interactive --connected --profile prod --instance acme-prod --remote-project-id ID_REAL
```

Em tempo de execução, cada campo vem da primeira fonte presente: ambiente (`N8N_HOST`/`N8N_API_KEY`) → config do repositório → profile do repositório no store pessoal → instância global (`credentialRef`). Uma chave do store só é usada com o host do próprio registro. `project credentials set --credential-ref` troca a conexão direta do profile pela instância. Não coloque chaves no `n8n-agent.json` versionado. Detalhes: `docs/SEGURANCA_CREDENCIAIS.md` do n8n-agent.
