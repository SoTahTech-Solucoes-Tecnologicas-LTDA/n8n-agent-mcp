# n8n Agent Tools Repository Layout

Este repo deve virar duas coisas ao mesmo tempo:

1. pacote instalável global (`n8n-agent`);
2. exemplo real de projeto n8n usando o pacote.

Nenhum material real precisa ser apagado para chegar lá. A organização deve separar código do produto, templates reutilizáveis e artefatos do projeto CS usado como referência.

## Layout alvo

```text
.
├── pyproject.toml                 # pacote global n8n-agent-tools
├── prompts/                       # prompt canônico empacotado
├── tools/                         # código Python do pacote
│   ├── n8n_agent/                 # CLI global + templates
│   ├── n8n_local/                 # leitura/edição local de workflows JSON
│   ├── n8n_cloud/                 # sync via API pública n8n
│   ├── n8n_examples/              # biblioteca TOON de exemplos de nodes
│   ├── n8n_project/               # bootstrap, config, profiles, credenciais, escopo, contexto
│   └── common/
├── docs/                          # docs do pacote
├── examples/
│   └── cs-pipeline/               # projeto real de referência preservado
└── plugins/                       # futuro plugin Codex/Claude/Gemini
```

## Layout de projeto n8n consumidor

Quando o usuário instala o pacote global, o projeto n8n deve ficar assim:

```text
my-n8n-project/
├── n8n-agent.json                 # config versionável
├── .mcp.json                      # opcional, sem segredo
├── workflows/                     # ou n8n-workflows/, configurável
│   ├── workflow-a.json
│   └── workflow-b.json
├── context/
│   └── n8n-agent/                 # contexto opcional instalado via comando
└── .n8n-agent/
    ├── cloud-scope.json           # escopo cloud versionável do projeto
    ├── examples/                  # exemplos TOON sanitizados, pode versionar
    ├── state/                     # estado local/remoto por profile, não versionar
    └── mode.json                  # local-only do projeto, não versionar
```

Segredos ficam fora do repo:

```text
~/.config/n8n-agent/credentials.json
```

## Workflow filename

Nome de arquivo vem do nome do workflow:

```text
[CS Pipeline] [Dispatcher] - Fila Unica
→ cs-pipeline-dispatcher-fila-unica.json
```

Regras:

- minúsculo;
- caracteres especiais removidos;
- espaços viram `-`;
- extensão `.json`;
- se houver colisão com outro workflow remoto, sufixo `-<id-prefix>`.

## Organização local vs pastas n8n Cloud

A API pública `/api/v1` não expõe pastas do n8n. Logo, este kit não consegue espelhar pastas reais da UI por API key.

Alternativas suportadas:

- `sync.layout = "flat"`: todos workflows em `workflows/`.
- `sync.layout = "by_tag"`: usa primeira tag remota como subpasta local.
- `sync.layout = "by_profile"`: separa por profile (`dev`, `prod`).
- `sync.pathRules`: regras por regex de nome para mandar workflows a subpastas locais.
- `.n8n-agent/cloud-scope.json`: tags, regex de nome e manifest de IDs para filtrar a instância remota.

Exemplo:

```json
{
  "workflowsDir": "workflows",
  "sync": {
    "layout": "flat",
    "pathRules": [
      { "match": "^\\[CS\\].*Dispatcher", "path": "dispatchers" },
      { "match": "Webhook", "path": "ingress" }
    ]
  }
}
```

## Fluxo recomendado

Novo projeto:

```bash
n8n-agent project init --name my-n8n-project --workflows-dir workflows --profile prod --host https://n8n.example.com --with-readme --with-mcp --with-context
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --api-key-stdin
n8n-agent project scope init --tag "Projeto X"
n8n-agent cloud list --scope --profile prod
n8n-agent cloud pull --scope --profile prod
n8n-agent examples ingest --all
```

Trabalhar somente local neste chat/projeto:

```bash
n8n-agent project mode local-only --reason "local divergente do remoto"
n8n-agent project mode show
```

Nesse modo, `n8n-agent cloud/*` bloqueia antes de consultar a API. Para uma exceção pontual:

```bash
n8n-agent cloud status --scope --profile prod --allow-cloud
```

Para liberar de vez:

```bash
n8n-agent project mode cloud-ok
```

Editar workflow existente:

```bash
n8n-agent cloud status --scope --profile prod
n8n-agent cloud diff <workflow-id> --profile prod
n8n-agent local index workflows/<workflow>.json
n8n-agent local get-node workflows/<workflow>.json --name "<node>"
n8n-agent local edit-node workflows/<workflow>.json --name "<node>" --set parameters.foo=bar
n8n-agent local edit-node workflows/<workflow>.json --name "<node>" --set parameters.foo=bar --apply
n8n-agent local validate workflows/<workflow>.json
n8n-agent cloud push workflows/<workflow>.json --profile prod
```

Criar workflow novo:

```bash
# criar arquivo local em workflows/<slug>.json
n8n-agent local validate workflows/<slug>.json
n8n-agent cloud create workflows/<slug>.json --profile prod
```

## Decisão: API pública como motor padrão

O kit usa API pública por padrão porque:

- trabalha direto com JSON exportado do n8n;
- evita `.workflow.ts` e decorators quando objetivo é edição cirúrgica por agente;
- permite pull/push/create/list/status em qualquer projeto com API key;
- encaixa melhor com MCP e TOON.

`n8nac` continua útil como referência ou adaptador futuro para schema/test-plan, mas não deve ser dependência obrigatória do fluxo principal.
