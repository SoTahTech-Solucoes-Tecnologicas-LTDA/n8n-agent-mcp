# MCP e skill nos clientes de IA

Instalar o pacote disponibiliza `n8n-agent` e `n8n-agent-mcp`. O cliente também precisa descobrir a skill e iniciar o servidor MCP no projeto correto. Esses passos são independentes; instalar o pacote ou habilitar o MCP nativo no n8n não conecta automaticamente o agente.

## Registrar no projeto

Dentro de uma pasta inicializada com `n8n-agent.json`:

```bash
n8n-agent project register --client codex --scope project
n8n-agent project register --client codex --scope project --apply
n8n-agent doctor --format json
```

Use `claude`, `gemini` ou `copilot` para os demais adaptadores. O primeiro comando planeja; `--apply` grava. Outros servidores e skills são preservados. Conflitos exigem `--replace` explícito; configuração inválida não é substituída. `--components skill|mcp` seleciona somente um componente.

O [guia de registro](REGISTRO_CLIENTES.md) contém destinos por cliente, diferenças entre projeto e usuário, precedência de arquivos, comandos de descoberta e as verificações já realizadas. O adaptador Copilot atende ao **Copilot CLI**, não à extensão VS Code nem ao antigo `gh copilot`.

Recarregue o cliente e confira a skill e o servidor na interface dele. Aprovação de servidor e confiança no projeto permanecem sob controle do cliente. O doctor verifica assets, configuração, origem dos executáveis e handshake local; não declara descoberta real da skill apenas porque encontrou o arquivo.

## Root e isolamento

O registro de projeto usa `n8n-agent mcp --project-id ID`. Inicie o cliente dentro do projeto: o launcher procura a configuração no cwd e ancestrais e confere o ID, inclusive em clones movidos. Outro projeto é recusado.

Para iniciar fora da pasta, use registro pessoal:

```bash
n8n-agent project register --client gemini --scope user --apply
```

Ele vincula root absoluto e ID àquele projeto. Se mover o projeto, registre novamente. Em configurações manuais, `N8N_AGENT_ROOT` absoluto também seleciona o root; `doctor --project-id ID` ajuda a detectar um projeto válido diferente do pretendido.

Profiles versionáveis ficam em `n8n-agent.json`; a chave REST fica no armazenamento pessoal, fora do repo. Instâncias pessoais podem ser reutilizadas por `credentialRef`. Consulte [múltiplas instâncias](MULTIPLAS_INSTANCIAS.md). Um profile incompleto não reutiliza silenciosamente credenciais de outro profile.

## Trabalho local e conexões remotas

O MCP local edita workflows e usa a API REST apenas nas ações cloud solicitadas. `project_mode_set mode=local-only scope=session` bloqueia cloud na sessão; `n8n-agent project mode local-only` bloqueia no projeto.

O MCP **nativo** do n8n é opcional e tem URL e autenticação próprias. A bridge de diagnóstico/catálogo deste pacote usa leituras; não habilita o recurso nem reinstala community nodes. Uma conexão independente configurada no cliente exige também que o agente respeite o pedido de trabalho local. Mesmo host e projeto visível não provam mesma conta REST/MCP: IDs cruzados exigem evidência confiável de identidade.

Veja [conexão nativa e catálogo](AGENTES_E_IDES.md), [doctor e identidade](DOCTOR.md) e [Quickstart](QUICKSTART.md).

## Diagnóstico

```bash
n8n-agent --help
n8n-agent doctor --root /caminho/do/projeto --format json
n8n-agent project config show --with-secrets-status
n8n-agent local list
```

Para consultas remotas deliberadas, `doctor --online --native` testa as duas conexões separadamente, respeitando local-only. Falta de token nativo não impede REST. HTTP 403 pode refletir scope, permissão ou licença; não justifica ampliar permissões automaticamente. O relatório sugere a próxima ação sem reinstalar pacotes ou alterar configurações globais.

## Migração, bases antigas e proteção de chaves

- `n8n-agent project migrate` (ou a ferramenta MCP somente leitura `project_migrate_check`) verifica projetos criados com versões anteriores; `--apply` executa as migrações locais com backup e `--scan PASTA` verifica vários projetos. Veja [migração](MIGRACAO.md).
- `n8n_cloud_sync` aceita `action=rebaseline` (registra bases antigas; com `write=true` remove dos arquivos só os `pinData`/`staticData` vazios gravados pela versão anterior, listados em `strip_operational` no plano) e `action=rebind` (reassocia a árvore remota após girar a chave ou mover o repositório); ambos só planejam sem `write=true` e nunca alteram o remoto.
- Chaves ficam fora do repositório e podem vir de um gerenciador de segredos por comando; `n8n-agent project register --client claude --protect-secrets` adiciona regras para o Claude Code não ler o store. Veja [segurança das credenciais](SEGURANCA_CREDENCIAIS.md).
