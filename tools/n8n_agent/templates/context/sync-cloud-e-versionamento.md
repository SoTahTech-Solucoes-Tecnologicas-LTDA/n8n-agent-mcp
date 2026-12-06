# Sync Cloud e Versionamento

Use este contexto quando a tarefa envolver pull, push, diff, create ou organização local de workflows.

## Decisão padrão

Use `n8n-agent cloud/*` como motor principal. Ele usa a API pública `/api/v1` do n8n e trabalha direto com JSON.

`n8nac` pode ser útil para schema/test-plan em fluxos TypeScript, mas não é dependência obrigatória deste kit.

## Onde workflows ficam

O diretório vem de `n8n-agent.json`:

```json
{
  "workflowsDir": "workflows"
}
```

Se não existir config, o default atual é `n8n-workflows`.

Nome local padrão:

```text
Workflow Name -> workflow-name.json
```

Regras: minúsculo, sem caracteres especiais, espaços como `-`. Se houver colisão entre workflows remotos, acrescentar prefixo do ID remoto.

## Pastas da nuvem

Pastas dependem da versão, licença, permissões e capacidades anunciadas pela API pública. Use `n8n-agent cloud discover` para investigar a conexão; não use rotas privadas do editor como fallback. O ID local de `n8n-agent.json` não é um ID de projeto remoto.

Para organização local, use:

- `sync.layout = "flat"`
- `sync.layout = "by_tag"`
- `sync.layout = "by_profile"`
- `sync.layout = "remote_tree"` (opt-in por IDs remotos, com plano e conflitos)
- `sync.pathRules` por regex de nome

Para escopo remoto por projeto, use `.n8n-agent/cloud-scope.json`:

```json
{
  "mode": "manifest",
  "tags": ["Projeto X"],
  "nameRegex": "^\\[Projeto X\\]",
  "workflowIds": [],
  "includeInactive": true
}
```

Use `--scope` em operações em massa. Sem `--scope`, a CLI deixa explícito que está consultando `all_remote`.

Seletores `profiles.<profile>.remote` restringem projeto/pasta, recursão e arquivados antes do escopo local. ID local do consumidor e projectId remoto são distintos. Em `remote_tree`, use `cloud sync plan` antes de `cloud sync pull --write`; ausência no catálogo retém arquivos locais, sem inferir exclusão. Arquivos de outros profiles ou conexões não devem ser sobrescritos por coincidência de nome.

## Fluxo antes de editar

```bash
n8n-agent cloud status --scope --profile prod
n8n-agent cloud diff <workflow-id> --profile prod
```

Se remoto estiver mais novo, pergunte antes de pull.

## Modo local-only

Quando o usuário pedir para trabalhar só com o estado local, bloqueie cloud:

```bash
n8n-agent project mode local-only --reason "trabalho local divergente do remoto"
```

Enquanto ativo, comandos `n8n-agent cloud/*` falham antes de consultar a API. Para liberar:

```bash
n8n-agent project mode cloud-ok
```

Use `--allow-cloud` apenas em uma chamada específica quando o usuário pedir explicitamente consulta ou sync remoto.

## Fluxo de edição

```bash
n8n-agent local index workflows/<workflow>.json
n8n-agent local get-node workflows/<workflow>.json --name "<node>"
n8n-agent local edit-node workflows/<workflow>.json --name "<node>" --set parameters.foo=bar
n8n-agent local edit-node workflows/<workflow>.json --name "<node>" --set parameters.foo=bar --apply
n8n-agent local validate workflows/<workflow>.json
```

## Publicação

```bash
n8n-agent cloud push workflows/<workflow>.json --profile prod
```

Push salva o rascunho. Publicação exige intenção explícita:

```bash
n8n-agent cloud publish <id-remoto> --profile prod
```

Sem contrato que permita salvar um workflow publicado sem republicar, o cliente bloqueia a escrita. Falha parcial ou estado desconhecido exige conferir o remoto antes de repetir; mutações não têm retry automático. Veja `cloud diff` e o resultado de reconciliação.

## Estado local

O kit mantém estado por profile em:

```text
.n8n-agent/state/
```

Os arquivos isolam profiles e conexões e ajudam a mapear workflow remoto para arquivo local. Não versione esse estado. Metadados voláteis não entram no hash editável; `settings` obrigatório permanece no DTO. Pull omite dados operacionais por padrão; não os acrescente a exports ou exemplos sem intenção explícita e sanitização.

## Depois de atualizar o n8n-agent, girar a chave ou mover o repositório

- `n8n-agent project migrate` verifica o projeto (sem gravar) e lista o que muda; `--apply` executa as migrações locais com backup.
- `n8n-agent cloud sync rebaseline --write` registra as bases de workflows rastreados por versões anteriores sem tocar nos arquivos; arquivos com edição local ficam `needs_review`.
- `n8n-agent cloud sync rebind --write` reassocia a árvore remota à conexão atual depois de girar a chave ou mover a pasta, sem criar outra árvore.
