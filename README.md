# n8n Agent Tools

Ferramenta global instalável para agentes de IA trabalharem com projetos n8n versionáveis sem copiar `tools/` para cada repo.

O objetivo é simples: cada projeto n8n vira um repositório Git próprio, com workflows em JSON, contexto local, MCP configurado e credenciais fora do repositório. A CLI global `n8n-agent` é instalada uma vez e usada por Codex, Claude, Gemini, Copilot e IDEs com agentes.

## O Que Este Repo Entrega

- CLI global: `n8n-agent`.
- Servidor MCP: `n8n-agent mcp`.
- Setup guiado e retomável: `n8n-agent project setup` (alias `start`).
- Bootstrap não interativo compatível: `n8n-agent project init`.
- Registro de MCP e skill por cliente, com plano e merge de configuração.
- Doctor offline e diagnóstico remoto opcional.
- Leitura e edição local de workflows JSON.
- Sync explícito com a API pública do n8n.
- Escopo cloud por projeto para evitar varrer a instância inteira.
- Organização remota por IDs e sync opcional da árvore de pastas.
- Execução explícita com acompanhamento, histórico, versões e rollback para rascunho.
- Profiles e credenciais locais fora do repo.
- Modo `local-only` para bloquear cloud.
- Biblioteca TOON de exemplos de nodes reais.
- Catálogo de nodes e scaffold local por fonte autorizada, com pendências explícitas.
- Plugin inicial para agentes em `plugins/n8n-agent-mcp`.
- Projeto real de referência preservado em `examples/cs-pipeline`.

## Modelo Mental

O projeto consumidor é a fonte local de trabalho. A nuvem n8n é consultada ou alterada só quando o usuário pedir.

```text
repo do projeto n8n
  n8n-agent.json
  .mcp.json
  context/
  scripts/
  .n8n-agent/cloud-scope.json
  n8n-workflows/

máquina do usuário
  ~/.config/n8n-agent/credentials.json
  n8n-agent instalado globalmente
```

Segredos ficam fora do repo. Pull e diff bloqueiam literais de segredo reconhecidos antes de escrever ou apresentar conteúdo; [formatos cobertos e isolamento de identidade](docs/EXPORT_SAFETY.md). O escopo combina tags, regex de nome e manifesto de IDs com seletores de projeto/pasta por profile. `sync.layout=remote_tree` espelha a hierarquia por identidade; os layouts anteriores continuam disponíveis. As operações remotas dependem das capacidades, permissões e licença da conexão; consulte a [descoberta da API](docs/API_CAPABILITIES.md). A [investigação de n8n 2.50.6](docs/REFAC_PASTAS_TAGS.md) registra evidências históricas, sem garantir suporte universal.

## Instalação

Durante desenvolvimento neste checkout:

```bash
uv run --project . n8n-agent --help
uv run --project . n8n-agent mcp
```

Depois de publicar o repositório:

```bash
uv tool install git+https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-mcp.git
n8n-agent --help
```

Depois de atualizar, confira os projetos que já existiam. A verificação não grava nada; `--apply` aplica só as migrações locais seguras, com backup, e `--include-personal-store` libera ajustes no store pessoal:

```bash
n8n-agent project migrate --scan ~/repos
```

A migração nunca executa comandos de segredo nem leva para o store comandos ou URLs vindos do config versionado. Os backups não guardam valores de segredos: o do config sai sem eles, e o de configs de clientes redige as entradas de outros servidores MCP. Esta versão não lê mais `.env` nem as credenciais do n8nac: a verificação aponta os profiles que dependiam deles, e `--apply --include-personal-store` copia a chave do `.env` para o store pessoal, vinculada ao host. A linha `N8N_API_KEY` continua pendente até você apagá-la do `.env`. A verificação também aponta o que esta versão recusa e a anterior aceitava, como a chave do `n8n-agent.local.json` sem host no mesmo arquivo. Veja [o que cada verificação faz](docs/MIGRACAO.md).

Depois de atualizar, `N8N_API_KEY` exportado no shell sem `N8N_HOST` é recusado em todos os projetos, antes de qualquer requisição. Remova `N8N_API_KEY` do shell e da configuração do cliente MCP para usar a chave salva do profile, ou defina `N8N_HOST` junto. Veja [ambiente depois da atualização](docs/MIGRACAO.md#ambiente-depois-da-atualização).

## Criar Um Projeto n8n

Para começar pelo assistente:

```bash
mkdir meu-projeto-n8n
cd meu-projeto-n8n
n8n-agent project setup
```

O assistente prepara arquivos, escolhe profile e modo, configura REST com segredo fora do repositório e registra os clientes selecionados. Criação remota e pull exigem plano autorizado; salvar registros exige também recarregar e aprovar o MCP no cliente. Cancelamento pode ser retomado no mesmo root/profile. Veja [setup, uso sem perguntas e recuperação](docs/SETUP.md) e o [quickstart](docs/QUICKSTART.md).

Para começar sem rede e registrar dois clientes:

```bash
n8n-agent project setup --non-interactive --local-only --client codex --client claude
```

O modo local-only persiste até uma mudança explícita de modo. A preparação não comprova catálogo remoto ou execução; o resultado informa essas pendências. Para preparação manual, `project init` mantém o fluxo anterior:

```bash
mkdir meu-projeto-n8n
cd meu-projeto-n8n

n8n-agent project init \
  --name "meu-projeto-n8n" \
  --workflows-dir n8n-workflows \
  --profile prod \
  --host https://n8n.example.com \
  --with-readme \
  --with-mcp \
  --with-context
```

O comando cria:

```text
n8n-agent.json
.mcp.json
.gitignore
README.md
context/n8n-agent/*.md
scripts/README.md
.n8n-agent/cloud-scope.json
n8n-workflows/
```

Ele não inicializa Git. Revise os arquivos e rode `git init` manualmente quando quiser.

## Credenciais e Profiles

Salve credenciais fora do repositório. A chave vem de uma variável do shell que não é exportada (um `N8N_API_KEY` exportado iria para todo processo e, sem `N8N_HOST`, é recusado):

```bash
read -rs CHAVE_N8N   # entrada oculta
printf '%s' "$CHAVE_N8N" | n8n-agent project credentials set \
  --profile prod \
  --host https://n8n.sotahtech.com/ \
  --api-key-stdin
unset CHAVE_N8N
```

Com um gerenciador de segredos, o store guarda só o comando, executado quando uma conexão precisa da chave. No setup, ele roda uma vez: o `doctor` do fim reaproveita a conexão, então o gerenciador pede uma única aprovação.

```bash
n8n-agent project credentials set --profile prod --host https://n8n.sotahtech.com/ \
  --api-key-command "op read op://Cofre/n8n-prod/credential"
```

Verifique status sem revelar valores:

```bash
n8n-agent project credentials list
n8n-agent project config show --with-secrets-status
```

Teste credencial explicitamente:

```bash
n8n-agent project credentials test --profile prod
```

Profiles versionáveis ficam em `n8n-agent.json`; segredos ficam em `~/.config/n8n-agent/credentials.json`.

Para alternar profile ativo:

```bash
n8n-agent project profile list
n8n-agent project profile set-active staging --host https://staging-n8n.example.com
```

`N8N_AGENT_PROFILE` funciona como override para o processo atual:

```bash
N8N_AGENT_PROFILE=staging n8n-agent cloud status --scope
```

Para reutilizar a mesma instância em vários projetos, use uma instância global local:

```bash
read -rs CHAVE_N8N
printf '%s' "$CHAVE_N8N" | n8n-agent project credentials set \
  --profile prod \
  --instance acme-prod \
  --host https://n8n.acme.example \
  --api-key-stdin
unset CHAVE_N8N

n8n-agent project credentials set --profile prod --credential-ref acme-prod
```

No setup, `--instance acme-prod` (ou a pergunta **Conexão** do assistente, que lista só nome e host) vincula o profile a uma instância global sem copiar a chave; instâncias existentes nunca são alteradas pelo setup. A precedência entre ambiente, config do repositório, store pessoal e instância, e o isolamento por conexão e profile, estão em [múltiplas instâncias](docs/MULTIPLAS_INSTANCIAS.md#precedência).

## Escopo Cloud

Sem escopo, uma instância n8n pode ter workflows de várias empresas e projetos. Use escopo antes de listar, puxar ou comparar em massa.

```bash
n8n-agent project scope init --tag "Projeto X"
n8n-agent project scope show
```

Arquivo versionável:

```json
{
  "version": 1,
  "mode": "manifest",
  "tags": ["Projeto X"],
  "nameRegex": "^\\[Projeto X\\]",
  "workflowIds": [],
  "includeInactive": true
}
```

Comandos que aceitam `--scope`:

```bash
n8n-agent cloud list --scope --profile prod
n8n-agent cloud status --scope --profile prod
n8n-agent cloud diff --scope --profile prod
n8n-agent cloud pull --scope --profile prod
```

Para manter um manifesto explícito:

```bash
n8n-agent project scope add --workflow-id abc123
n8n-agent project scope remove --workflow-id abc123
```

Sem `--scope`, a saída deixa claro que está consultando `all_remote`.

## Fluxo Recomendado

1. Instale `n8n-agent` globalmente.
2. Crie um repo Git do projeto n8n.
3. Rode `n8n-agent project init`.
4. Configure credencial por profile.
5. Defina o escopo cloud por tag, regex ou IDs.
6. Faça o pull inicial só do escopo.
7. Gere exemplos TOON.
8. Abra a IDE com MCP.
9. Trabalhe local-first.
10. Faça push explícito só quando pedir.

Comandos:

```bash
n8n-agent cloud list --scope --profile prod
n8n-agent cloud pull --scope --profile prod
n8n-agent local list
n8n-agent examples ingest --all
n8n-agent local validate --all
```

## Trabalho Local

Ferramentas locais:

```bash
n8n-agent local list
n8n-agent local index <workflow>
n8n-agent local get-node <workflow> --name "Node"
n8n-agent local get-connections <workflow>
n8n-agent local search --type httpRequest
n8n-agent local edit-node <workflow> --name "Node" --set parameters.foo=bar
n8n-agent local validate <workflow>
```

Edições são pensadas para agentes: primeiro dry-run, depois `--apply`, e validação ao final.

## Modo Local-only

Quando o usuário pedir para trabalhar apenas no estado local:

```bash
n8n-agent project mode local-only --reason "trabalho local divergente do remoto"
```

Enquanto ativo, comandos cloud falham antes de procurar credencial ou chamar API.

Para liberar:

```bash
n8n-agent project mode cloud-ok
```

No MCP, agentes devem preferir `project_mode_set scope=session mode=local-only` para bloquear só o chat atual.

## MCP e IDEs

Comando do servidor:

```bash
n8n-agent mcp
```

Registre o cliente a partir do projeto inicializado:

```bash
n8n-agent project register --client codex --scope project
n8n-agent project register --client codex --scope project --apply
n8n-agent doctor --format json
```

Substitua `codex` por `claude`, `gemini` ou `copilot` (Copilot CLI). O primeiro comando mostra o plano, o segundo aplica a skill e a configuração MCP, preservando outras entradas. Recarregue o cliente e confira a descoberta da skill e do servidor. Consulte os [formatos, conflitos e escopos de registro](docs/REGISTRO_CLIENTES.md).

**Por que o projeto precisa ser inicializado antes:** instalar a CLI não registra automaticamente MCP nem skills nos clientes, e o servidor `n8n-agent mcp` recusa iniciar em pastas sem `n8n-agent.json` (`Root inválido para MCP`). Por isso, colocar `n8n-agent mcp` na configuração global sem `--root` faz o servidor falhar sempre que o cliente abrir um repositório que não seja n8n. Em uma pasta nova ou vazia:

1. Inicialize o projeto com `n8n-agent project setup` (ou `n8n-agent project init`).
2. Registre o cliente desejado no projeto (`n8n-agent project register --client <cliente> --scope project --apply`).
3. Abra uma nova sessão (ou recarregue o MCP) dentro da pasta inicializada.

Para que o agente conheça os comandos e consiga inicializar pastas novas via CLI antes de existir um MCP de projeto, instale apenas a skill no escopo pessoal (`--scope user --components skill --apply`).

**Quando o MCP não aparece no `/mcp` ou exige aprovação por cliente:**

- **Codex (`.codex/config.toml`)**: só lê o `.codex/config.toml` do projeto quando a pasta exata está marcada como confiável no `~/.codex/config.toml` do perfil ativo (`[projects."/caminho/do/projeto"]` com `trust_level = "trusted"`). Em containers ou montagens (como `/workspace/...` e `/ext/...`), o caminho confiável precisa ser o mesmo visto dentro daquele ambiente. Sem essa entrada, `codex mcp list` e `/mcp` ignoram o servidor do projeto.
- **Claude Code (`.mcp.json`)**: detecta o arquivo do projeto, mas mantém o servidor em `Pending approval` até você aprová-lo na primeira execução interativa de `claude` naquela pasta. Recomenda-se também aplicar a proteção contra leitura de credenciais com `n8n-agent project register --client claude --scope user --components none --protect-secrets --apply`.
- **Gemini CLI (`.gemini/settings.json`)**: lê o `.gemini/settings.json` do projeto em pastas confiáveis.
- **Antigravity CLI (`agy`)**: lê `config/mcp_config.json` / `settings.json` globais (não usa `.gemini/settings.json` por projeto da mesma forma que o Gemini CLI); mesmo configurado globalmente, exige estar em uma pasta com `n8n-agent.json` para conectar.
- **GitHub Copilot**: `--client copilot` grava `.github/mcp.json` para o **GitHub Copilot CLI** standalone (não configura a extensão Copilot do VS Code, que usa `.vscode/mcp.json`).
- **Sessões já abertas**: clientes iniciados antes do registro ou da atualização do pacote continuam com a configuração/processo anteriores até abrir uma nova sessão ou recarregar os servidores MCP.

Veja também o [guia de conexão por agente](docs/AGENTES_E_IDES.md#conectar-o-mcp-local-ao-agente).

**Para melhorar a criação de nodes:** conecte também, opcionalmente, o MCP nativo da instância. Habilite **Settings → Instance-level MCP**, abra **Connect**, copie a URL terminada em `/mcp-server/http` e autentique por OAuth ou pelo token específico do MCP. A API key REST não substitui essa autenticação. O MCP nativo oferece busca de nodes, definições e validação conforme a versão; ele complementa o MCP local. Veja o [passo a passo](docs/AGENTES_E_IDES.md#conectar-também-o-mcp-nativo-do-n8n).

### Isolamento de projetos

Operações cloud e o servidor MCP exigem que o root resolvido aponte para uma pasta inicializada com `n8n-agent.json`. Isso evita que um MCP global iniciado no diretório errado opere no workspace pai ou em outro projeto.

O registro de projeto gera `mcp --project-id ID`: procura o projeto no cwd e ancestrais, confere seu ID e continua portátil entre clones. Inicie o cliente dentro desse projeto (e, no Codex, confirme que o diretório está confiável no `config.toml`).

O registro pessoal (`--scope user`) inclui `--root` absoluto e o ID. Se configurar manualmente por variável de ambiente, use o caminho absoluto quando o servidor começar fora do projeto:

```json
"N8N_AGENT_ROOT": "/home/usuario/workspace/meu-projeto-n8n"
```

Compatibilidade temporária: `N8N_AGENT_ALLOW_UNINITIALIZED=1` permite rodar em pastas sem `n8n-agent.json`, mas não é recomendado para agentes.

### API controlada para agentes

Use `n8n-agent cloud api` quando precisar de um endpoint da API pública que ainda não tenha tool dedicada. O comando usa profiles/credential store do n8n-agent e não expõe a API key para scripts.

```bash
n8n-agent cloud api GET /workflows --paginate --allow-cloud --profile prod
n8n-agent cloud api GET /workflows/ID_DO_WORKFLOW --allow-cloud --profile prod
n8n-agent cloud api POST /tags --body-json '{"name":"Projeto X"}' --write --allow-cloud --profile prod
```

Métodos mutáveis (`POST`, `PUT`, `PATCH`, `DELETE`) exigem `--write`. Endpoints sensíveis, como credenciais, são bloqueados por padrão.

Substitua `ID_DO_WORKFLOW` pelo ID real. A lista de endpoints permitidos e a paginação ainda têm limites; veja a [comparação REST/MCP](docs/AGENTES_E_IDES.md#qual-conexão-usar-para-cada-tarefa).

## Biblioteca TOON de Exemplos

Gere exemplos sanitizados a partir de workflows reais:

```bash
n8n-agent examples ingest --all
n8n-agent examples search --type httpRequest
n8n-agent examples read <example-id>
```

Os exemplos ficam em `.n8n-agent/examples`. Eles ajudam agentes a criar nodes com parâmetros reais, especialmente community nodes e credenciais específicas.

## Layout Deste Repositório

```text
.
├── pyproject.toml                 # pacote Python global
├── uv.lock                        # lock de desenvolvimento
├── README.md                      # documentação principal
├── docs/                          # guias de uso e arquitetura
├── prompts/                       # prompt mestre empacotado
├── tools/                         # código do pacote
│   ├── n8n_agent/                 # dispatcher CLI e templates
│   ├── n8n_project/               # init/config/profile/credentials/scope/mode/context
│   ├── n8n_local/                 # leitura, edição e validação local
│   ├── n8n_cloud/                 # API pública n8n
│   ├── n8n_examples/              # biblioteca TOON
│   ├── paths/                     # utilitários auxiliares
│   └── common/                    # infra compartilhada
├── tests/                         # testes de fumaça e contratos principais
├── plugins/n8n-agent-mcp/       # plugin inicial para agentes
├── examples/cs-pipeline/          # projeto real preservado como referência
└── .github/workflows/ci.yml       # CI
```

Material externo de referência e docs antigas foram removidos da árvore principal para manter o futuro repositório enxuto. O exemplo real `examples/cs-pipeline` foi preservado.

## Documentação

- [Quickstart](docs/QUICKSTART.md)
- [Migração de projetos de versões anteriores](docs/MIGRACAO.md)
- [Segurança de chaves e credenciais](docs/SEGURANCA_CREDENCIAIS.md)
- [Criando um projeto n8n versionável](docs/CRIANDO_PROJETO_VERSIONAVEL.md)
- [Múltiplas instâncias e empresas](docs/MULTIPLAS_INSTANCIAS.md)
- [Agentes e IDEs](docs/AGENTES_E_IDES.md)
- [Registro de MCP e skill por cliente](docs/REGISTRO_CLIENTES.md)
- [Doctor e identidade REST/MCP](docs/DOCTOR.md)
- [Capacidades, paginação e gateway](docs/API_CAPABILITIES.md)
- [Tags](docs/TAGS.md)
- [Credenciais remotas por schema](docs/REMOTE_CREDENTIALS.md)
- [Data Tables, schema e preview de linhas](docs/DATA_TABLES.md)
- [Catálogo e scaffold de nodes](docs/NODE_CATALOG.md)
- [Organização de projetos, pastas e workflows](docs/REMOTE_ORGANIZATION.md)
- [Sync da árvore remota e migração](docs/REMOTE_TREE_SYNC.md)
- [Execução, histórico e rollback](docs/LIFECYCLE.md)
- [API versus MCP: escolha da conexão e exemplos](docs/AGENTES_E_IDES.md#qual-conexão-usar-para-cada-tarefa)
- [Investigação de compatibilidade n8n 2.50.6 e roadmap](docs/REFAC_PASTAS_TAGS.md)
- [Guia de ferramentas MCP](docs/GUIA_FERRAMENTAS.md)
- [Local-only mode](docs/LOCAL_ONLY.md)
- [Cloud scope, tags e pathRules](docs/CLOUD_SCOPE.md)
- [Biblioteca TOON de exemplos](docs/EXEMPLOS_TOON.md)
- [Pull/push com segurança](docs/PUBLISH_PULL_PUSH_SEGURO.md)
- [Layout do repositório](docs/REPOSITORY_LAYOUT.md)

## Desenvolvimento

Validações principais:

```bash
python3 -m compileall -q tools prompts tests
uv run --project . --group dev pytest -q
uv build --sdist --wheel
```

CI roda compile, testes e build.

Antes de criar o repositório Git, confira que artefatos locais não existem:

```bash
find . -maxdepth 3 \( -name '.venv' -o -name '__pycache__' -o -name 'dist' -o -name 'build' -o -name '*.egg-info' -o -name '.pytest_cache' \) -print
```

## O Que Fica Fora Do Repo

Ignorado por padrão:

- `.env`, `tools/.env`, `*.local.json`
- `~/.config/n8n-agent/credentials.json`
- `.n8n-agent/state/`
- `.n8n-agent/tmp/`
- `.n8n-agent/mode.json`
- `.venv/`, `dist/`, `build/`, `*.egg-info/`, caches
- `.claude/`, `.idea/`, `.vscode/`

Arquivos legados sensíveis de projetos n8n, como `env.json` e `n8nac-config.json`, também ficam ignorados.

A [matriz de compatibilidade](docs/COMPATIBILITY.md) separa contratos exercitados de validação externa pendente. Os comandos para reproduzir testes, build e smoke do wheel estão em [validação](docs/VALIDATION.md).

A [cobertura do roadmap](docs/ROADMAP_COVERAGE.md) registra os critérios das issues #1–#19, com evidências offline e validações externas pendentes.
