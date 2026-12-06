# Quickstart

## 1. Instalar e conferir a CLI

```bash
uv tool install git+https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp.git
n8n-agent --help
```

Durante desenvolvimento, use `uv run --project . n8n-agent --help`. Para testar uma branch ou o wheel desta PR sem instalar globalmente, siga o roteiro em [validação](VALIDATION.md).

Já tem projetos criados com uma versão anterior? Antes de sincronizar, confira-os com `n8n-agent project migrate --root PASTA` ou `--scan DIR`. A verificação não grava nada; [o que muda com `--apply`](MIGRACAO.md). Se a chave ficava no `.env` do projeto, ela deixa de ser lida: `--apply --include-personal-store` a copia para o store pessoal, vinculada ao host do mesmo `.env`, e o item fica pendente até você apagar `N8N_API_KEY` do `.env`. Uma chave no `n8n-agent.local.json` sem host no mesmo arquivo também é recusada agora, e a mesma opção a move para o store vinculada ao host mostrado. Com `N8N_API_KEY` exportado no shell, remova-o ou defina `N8N_HOST` junto: sozinho, ele é recusado em todos os projetos ([ambiente depois da atualização](MIGRACAO.md#ambiente-depois-da-atualização)).

## 2. Preparar o projeto pelo assistente

```bash
mkdir meu-projeto-n8n
cd meu-projeto-n8n
n8n-agent project setup
```

Escolha profile, diretório de workflows e modo. No modo conectado, o assistente lê a API key com entrada oculta ou reutiliza o store pessoal, consulta capacidades e permite escolher projeto/pasta por ID. Aceita a URL de Settings/API, inclusive com prefixo de proxy. Um 403 não comprova falta de licença: confira scopes e permissões.

Selecione os clientes que usará. Criações remotas e pull precisam de plano autorizado; nenhum workflow é publicado ou executado pelo setup. Para retomar após cancelamento, rode novamente no mesmo root/profile. Resposta incerta de criação exige conferir o recurso e fornecer seu ID, evitando repetir o POST. [Opções e recuperação](SETUP.md).

Para preparar somente arquivos e registros locais sem rede:

```bash
n8n-agent project setup --non-interactive --local-only \
  --client codex --client claude
```

Esse bloqueio persiste. Se decidir conectar depois, altere-o explicitamente com `n8n-agent project mode cloud-ok`; um bloqueio de ambiente ou sessão MCP continua valendo.

## 3. Conectar e revisar o plano sem perguntas

Com a chave já no store pessoal (ou `N8N_HOST` e `N8N_API_KEY` juntos no ambiente), em um projeto sem bloqueio local-only:

```bash
n8n-agent project setup --non-interactive --connected --profile dev \
  --remote-project-id ID_REAL --remote-folder-id ID_PASTA \
  --bootstrap pull --tag "Projeto X" --client codex
```

O comando prepara arquivos e apresenta o plano; retome para autorizar as ações escolhidas:

```bash
n8n-agent project setup --non-interactive --profile dev --apply-remote
```

Use `--api-key-stdin` para ler somente a chave de stdin, sem colocá-la no histórico. Chave REST e token do MCP nativo são distintos. Config versionável contém referências e seletores; segredos ficam no store pessoal fora do repo.

Sem filtro de tag, ID ou regex, o pull não amplia o escopo silenciosamente. `--allow-all-scope` é uma escolha explícita de todos os workflows do projeto/pasta selecionados. `personal` é alias apenas para pastas; pull exige ID real comprovado. Árvore vazia pode exigir informar esse ID manualmente.

## 4. Confirmar o cliente e diagnosticar

```bash
n8n-agent project doctor --profile dev
# Rede somente quando explicitamente solicitada:
n8n-agent project doctor --profile dev --online
```

Recarregue o cliente, aprove o projeto/MCP e confirme a descoberta da skill. Os adapters preservam configurações existentes: Codex usa TOML, Claude `.mcp.json`, Gemini `.gemini/settings.json` e Copilot seu formato próprio. Não copie um JSON genérico entre clientes. Veja [registro por agente](AGENTES_E_IDES.md#conectar-o-mcp-local-ao-agente).

`local_ready` confirma a preparação local; `ready: false` e as pendências indicam o que ainda exige validação. Arquivos de configuração não comprovam ativação no cliente ou execução de nodes.

## 5. Trabalhar localmente e sincronizar explicitamente

```bash
n8n-agent local list
n8n-agent examples ingest --all
n8n-agent cloud list --scope --profile dev
n8n-agent cloud diff --scope --profile dev
```

Revise as diferenças e use os comandos explícitos de escrita apenas quando autorizado. [Rascunho, publicação, conflitos e recuperação](PUBLISH_PULL_PUSH_SEGURO.md), [organização remota](REMOTE_ORGANIZATION.md) e [catálogo de nodes](NODE_CATALOG.md).

## Fluxo manual compatível

`project init` continua disponível para scripts e preparação manual:

```bash
n8n-agent project init --name meu-projeto-n8n --profile dev \
  --host https://n8n.example.com --with-readme --with-mcp --with-context
read -rs CHAVE_N8N   # entrada oculta; variável não exportada
printf '%s' "$CHAVE_N8N" | n8n-agent project credentials set --profile dev --host https://n8n.example.com --api-key-stdin
unset CHAVE_N8N
n8n-agent project scope init --tag "Projeto X"
n8n-agent project register --client codex --scope project
# Após revisar o plano:
n8n-agent project register --client codex --scope project --apply
```

O init preserva seu comportamento não interativo e não inicializa Git. Confira os arquivos antes de `git init`.

## MCP nativo opcional

Em **Settings → Instance-level MCP → Connect**, copie a Server URL e autentique o cliente. Habilitar acesso no n8n exige também conexão no cliente; OAuth é concluído no cliente oficial. URL/token nativos são separados da conexão REST. O setup aceita `--native`, e o doctor usa `--online --native` para diagnóstico explícito. Veja [autenticação e identidade REST/MCP](AGENTES_E_IDES.md#conectar-também-o-mcp-nativo-do-n8n). Mesmo host ou projetos visíveis não comprovam a mesma conta.
