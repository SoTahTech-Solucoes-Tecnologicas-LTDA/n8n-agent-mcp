# N8N — API, Ferramentas e Limitações

Documento gerado a partir das sessões de trabalho com `url_n8n` em 2026-04-24.

## Para que serve o n8nac (n8n-as-code)

O `n8nac` é uma ferramenta **code-first** para gerenciar workflows n8n como código TypeScript versionado. Ele **não é** uma ferramenta de administração da instância.

| O que o n8nac FAZ | O que o n8nac NÃO FAZ |
|---|---|
| Converte JSON ↔ TypeScript (`.workflow.ts`) | Criar/mover pastas |
| Push/pull de workflows individuais | Gerenciar credenciais em massa |
| Validar nodes contra o schema do n8n | Deletar workflows em lote |
| Testar workflows via webhook/chat/form | Listar pastas ou projetos (sem licença) |
| Listar status de sync (local vs remoto) | Importar múltiplos JSONs de uma vez |
| Inspechar execuções | Mover workflows entre pastas |

**Fluxo típico do n8nac:**
```
JSON exportado → convert → .workflow.ts → editar código → push → n8n cloud
```

O n8nac é ideal para **desenvolvimento e versionamento de workflows**, não para administração da instância. Para operações em massa (importar vários arquivos, mover para pastas), a API direta é mais adequada.

## Camadas de API do n8n

O n8n 2.x expõe duas APIs com autenticações diferentes:

### 1. API Pública — `/api/v1/`

- **Autenticação:** Header `X-N8N-API-KEY: <chave>`
- **Chave armazenada em:** `~/.config/n8nac-nodejs/credentials.json`
- **Para que serve:** CRUD de workflows, execuções, credenciais, tags
- **Suporte a pastas:** Não exposto (campo `folderId` ausente nas respostas)

Endpoints funcionais confirmados:

```
GET    /api/v1/workflows           → listar workflows
POST   /api/v1/workflows           → criar workflow
PUT    /api/v1/workflows/{id}      → atualizar workflow completo
GET    /api/v1/workflows/{id}      → buscar workflow por ID
GET    /api/v1/tags                → listar tags
POST   /api/v1/tags                → criar tag
GET    /api/v1/executions          → listar execuções
```

Endpoints que **não existem** nesta instância:

```
GET/POST /api/v1/workflow-folders  → 404
GET/POST /api/v1/folders           → 404
GET/POST /api/v1/projects          → requer licença Enterprise
DELETE   /api/v1/workflows/{id}    → 403 Forbidden (sem permissão via API key)
PATCH    /api/v1/workflows/{id}    → 405 Method Not Allowed
```

### 2. API Interna — `/rest/`

- **Autenticação:** Cookie de sessão do browser (não aceita API key)
- **Para que serve:** Tudo que o frontend usa — incluindo pastas, projetos, configurações da instância
- **Suporte a pastas:** Sim — `/rest/workflows/folders` responde com 401 (existe mas requer sessão)
- **Acesso programático:** Não é possível sem sessão de browser autenticada

## Campos aceitos na criação de workflows via API

`POST /api/v1/workflows` aceita apenas:

```json
{
  "name": "string",
  "nodes": [],
  "connections": {},
  "settings": {
    "executionOrder": "v1",
    "timezone": "America/Sao_Paulo",
    "saveManualExecutions": false,
    "saveExecutionProgress": true,
    "saveDataSuccessExecution": "all",
    "saveDataErrorExecution": "all",
    "executionTimeout": -1,
    "callerPolicy": "workflowsFromSameOwner",
    "availableInMCP": false
  }
}
```

**Campos que causam erro se enviados:**

| Campo | Erro |
|---|---|
| `active` | `request/body/active is read-only` |
| `tags` | `request/body/tags is read-only` |
| `id`, `versionId`, `createdAt`, `updatedAt` | campos read-only |
| `settings.binaryMode` | `request/body/settings must NOT have additional properties` |
| `meta` | pode causar conflito por `instanceId` externo |

## Script de importação em massa (Python)

```python
import json, os, subprocess, tempfile

N8N_HOST = "https://url_n8n"
N8N_KEY = "<sua-api-key>"  # ~/.config/n8nac-nodejs/credentials.json
ROOT = "./n8n-workflows"

STRIP_SETTINGS = {'binaryMode'}

json_files = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    if 'tests' in dirpath or 'n8n' in dirpath:
        continue
    for fname in sorted(filenames):
        if fname.endswith('.json'):
            json_files.append(os.path.join(dirpath, fname))

for fpath in json_files:
    with open(fpath) as f:
        wf = json.load(f)

    payload = {
        'name': wf['name'],
        'nodes': wf.get('nodes', []),
        'connections': wf.get('connections', {}),
    }

    settings = {k: v for k, v in wf.get('settings', {}).items() if k not in STRIP_SETTINGS}
    if settings:
        payload['settings'] = settings

    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp:
        json.dump(payload, tmp)
        tmp_path = tmp.name

    result = subprocess.run([
        'curl', '-s', '-X', 'POST', f'{N8N_HOST}/api/v1/workflows',
        '-H', f'X-N8N-API-KEY: {N8N_KEY}',
        '-H', 'Content-Type: application/json',
        '-d', f'@{tmp_path}'
    ], capture_output=True, text=True)

    os.unlink(tmp_path)
    resp = json.loads(result.stdout)
    status = '✓' if 'id' in resp else '✗'
    print(f"{status} {wf['name']} → {resp.get('id', resp.get('message', '?'))}")
```

## Gerenciamento de pastas — limitações e alternativas

### Por que a pasta não pode ser criada via API pública

O n8n 2.x adiciona o endpoint `/rest/workflows/folders` para o frontend, mas **não o expõe na API pública v1**. O campo `folderId`/`parentFolderId` não aparece nas respostas do `/api/v1/workflows`, e não é aceito no POST.

### O que funciona para pastas

| Abordagem | Status |
|---|---|
| Criar pasta pelo n8n UI | ✅ Funciona |
| Mover workflows para pasta pelo n8n UI | ✅ Funciona |
| `POST /api/v1/workflow-folders` | ❌ 404 |
| `POST /rest/workflows/folders` com API key | ❌ 401/404 |
| `parentFolderId` no POST de workflow | ❌ campo não aceito |
| n8nac folder create | ❌ comando não existe |

### Alternativa via tags

Tags são gerenciáveis pela API pública e podem servir como organização lógica:

```bash
# Criar tag
curl -X POST https://url_n8n/api/v1/tags \
  -H "X-N8N-API-KEY: $KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "CS Pipeline"}'

# Associar tag ao workflow (via PUT)
curl -X PUT https://url_n8n/api/v1/workflows/{id}/tags \
  -H "X-N8N-API-KEY: $KEY" \
  -H "Content-Type: application/json" \
  -d '[{"id": "<tag-id>"}]'
```

## MCP Server — norisix.n8n-mcp-vscode

### O que é

O `norisix.n8n-mcp-vscode` é uma extensão VSCode que também expõe um **MCP server** (Model Context Protocol), permitindo que o Claude Code acesse diretamente os endpoints da API pública do n8n como ferramentas nativas, sem precisar de curl ou Python.

- **Binário:** `~/.vscode/extensions/norisix.n8n-mcp-vscode-1.3.0/dist/mcp-server.js`
- **Total de tools:** 66
- **Protocolo:** JSON-RPC sobre stdio
- **Autenticação:** via env `N8N_API_KEY` e `N8N_API_URL`

### Como configurar no Claude Code

Criar `.mcp.json` na raiz do projeto (não em `.claude/settings.json` — esse arquivo não aceita `mcpServers`):

```json
{
  "mcpServers": {
    "n8n": {
      "command": "node",
      "args": ["/home/htasso/.vscode/extensions/norisix.n8n-mcp-vscode-1.3.0/dist/mcp-server.js"],
      "env": {
        "N8N_API_KEY": "<chave do ~/.config/n8nac-nodejs/credentials.json>",
        "N8N_API_URL": "https://url_n8n/api/v1"
      }
    }
  }
}
```

Adicionar `.mcp.json` ao `.gitignore` (contém a API key).

Após criar o arquivo, reiniciar o Claude Code para o MCP ser carregado.

### Operações testadas e confirmadas

| Operação | Tool MCP | Status |
|---|---|---|
| Listar todos os workflows | `mcp__n8n__get_workflows` | ✅ Funciona (resposta muito grande — usar grep/python pós-processamento) |
| Buscar workflow por ID | `mcp__n8n__get_workflows_id` | ✅ Funciona |
| Criar tag | `mcp__n8n__post_tags` | ✅ Funciona |
| Aplicar tag a workflow | `mcp__n8n__put_workflows_id_tags` | ✅ Funciona |
| Deletar workflow | `mcp__n8n__delete_workflows_id` | ❌ 403 Forbidden (limitação da API key, não do MCP) |
| Mover workflow entre pastas | não existe | ❌ Pastas não expostas na API pública v1 |
| Ativar workflow | `mcp__n8n__post_workflows_id_activate` | disponível, não testado |
| Transferir entre projetos | `mcp__n8n__put_workflows_id_transfer` | disponível, confirmado na sessão anterior |

### Aviso sobre tamanho das respostas

`mcp__n8n__get_workflows` retorna o JSON completo de todos os workflows (nodes, connections, settings). Para 30+ workflows isso ultrapassa o limite de tokens do contexto. Usar sempre com processamento externo:

```python
import json
with open('/tmp/mcp-resultado.txt') as f:
    data = json.load(f)
for w in data['data']:
    print(w['id'], w['name'])
```

### Inventário atual do projeto (2026-04-24)

**Projeto:** `Usp86Mfm516eX4cZ` — 33 workflows

#### CS Pipeline — Produção

| ID | Nome |
|---|---|
| `tCHxjkBZDwQJDUpw` | [CS Pipeline] [Dispatcher] - Fila Unica |
| `U3K3tXLfJkwPfnym` | [CS Pipeline] [Scheduler] - Diario |
| `SxvR7IcejYGeVHs2` | [CS Pipeline] [Get Hub] - Pegar Informacoes dos Alunos |
| `McTG5SJG1g1Okp9N` | [CS Pipeline] [Hotmart Webhook] - Compra Aprovada |
| `rjrkOGMc2wAN3KMF` | [CS Pipeline] [Hotmart Webhook] - Cancelamento de Assinatura |
| `EnOgJC7ZSH1XX192` | [CS Pipeline] [Subworkflow] - Cria ou Move Card RD |
| `gNEOQn7B3uAWpnPo` | [CS Pipeline] [Subworkflow] - Dispara Template Chatwoot |
| `a2uOXFjp2fg5MmEI` | [CS Pipeline] [Funil 1] - Onboarding |
| `1f9shWbCFXgFF4p0` | [CS Pipeline] [Funil 1] - D0 Onboarding |
| `iMVHKJQf8e3uCn3g` | [CS Pipeline] [Funil 1] - D3 Primeiro Acesso |
| `vpigqqrDDSo1JUAm` | [CS Pipeline] [Funil 1] - D7 Adoção |
| `HNVBVxotHnRihxVD` | [CS Pipeline] [Funil 1] - D15 Engajamento |
| `aXA34XPdG11A4DCy` | [CS Pipeline] [Funil 1] - D30 Conclusão |
| `fcpovl5RhrT2sYlQ` | [CS Pipeline] [Funil 1] - D60 Conclusão ou Recuperação |
| `hv61pn5w5hE5Jp47` | [CS Pipeline] [Funil 2] - Entrada |
| `K5WeXaLqfOTWIyTQ` | [CS Pipeline] [Funil 2] - Ongoing |
| `MyXQTkbZWsmfEtBK` | [CS Pipeline] [Funil 2] - Ciclo 30d |
| `BYH3rXmb6fEUL5C1` | [CS Pipeline] [Funil 3] - Recuperacao e Desengajamento |
| `0B8FSsVD8GrLRZgB` | [CS Pipeline] [Funil 3] - Processa Tentativa |
| `FLlZrqbP0WE8Ec5R` | [CS Pipeline] [Funil 4] - Reembolso e Cancelamento Real |

#### CS Pipeline — Tests (tag: `cs-pipeline-tests`, ID: `SNyRHaCsBac06EbF`)

| ID | Nome |
|---|---|
| `g7k2psSYfKGR3hSp` | [CS Test] Scheduler Diario |
| `IyXZ1tlXGyi2N0Sg` | [CS Test] Dispatcher - Routing |
| `gQkvwAdh8peEL6bC` | [CS Test] Chatwoot e Evolution |
| `CcvodRYKZzWxAOMb` | [CS Test] Postgres - Inserts |
| `2CTB74KxbtwRwfss` | [CS Test] Postgres - Schema |
| `Cjm1JadgGAwBcyrN` | [CS Test] RD Station - Busca Deal |
| `V0cCvP15Hvtlc4jn` | [CS Test] RD Station - Cria Deal |
| `vZakSdiy0Gv67qR7` | [CS Test] RD Station - Move Deal |
| `KUbu19vkCKKaV07O` | [CS Test] RD Station - Aplica Tag |
| `70PKv2c3iDcyQMNr` | [CS Test] RD Station - Campo Custom |

## Decisão de design: por que não usar o n8nac para importar

O n8nac foi **projetado para um fluxo code-first**: você escreve ou edita um `.workflow.ts` localmente e faz push de um arquivo por vez. Ele não tem comando de importação em lote de JSONs.

Para a tarefa de importar 20 workflows de uma vez, a API direta é mais adequada porque:
1. n8nac `push` exige arquivo `.workflow.ts` (não `.json` diretamente)
2. n8nac `convert-batch` converte JSONs para TypeScript, mas o push ainda é um por vez
3. A API `POST /api/v1/workflows` aceita o payload do JSON com pequenos ajustes de limpeza

**Use n8nac quando:** estiver desenvolvendo/editando workflows e quiser controle de versão via Git.

**Use a API direta quando:** precisar de operações em lote, automação CI/CD, ou funcionalidades não cobertas pelo n8nac.
