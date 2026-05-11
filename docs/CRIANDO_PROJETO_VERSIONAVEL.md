# Criando um Projeto n8n Versionável

Um projeto n8n deve ser um repo Git próprio. A ferramenta global fica instalada uma vez e o projeto guarda só configuração, contexto e workflows.

## Estrutura recomendada

```text
n8n-agent.json
.mcp.json
.gitignore
README.md
context/
scripts/
.n8n-agent/cloud-scope.json
n8n-workflows/
```

Arquivos de estado não devem ser versionados:

```text
.n8n-agent/state/
.n8n-agent/tmp/
.n8n-agent/mode.json
n8n-agent.local.json
```

## Bootstrap

```bash
n8n-agent project init \
  --name "meu-projeto" \
  --workflows-dir n8n-workflows \
  --profile prod \
  --host https://n8n.example.com \
  --with-readme \
  --with-mcp \
  --with-context
```

O comando não inicializa Git. Faça isso manualmente quando revisar os arquivos criados.

## Trabalho local

```bash
n8n-agent local list
n8n-agent local index <workflow>
n8n-agent local get-node <workflow> --name "Node"
n8n-agent local validate --all
```

Edite localmente, valide, revise diff e só então use cloud.
