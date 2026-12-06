# Catálogo por instância e scaffold local

A família `nodes` permite procurar tipos sem escrever todo o JSON do node. O MCP local expõe `n8n_nodes_list`, `n8n_nodes_search`, `n8n_nodes_describe`, `n8n_nodes_scaffold` e `n8n_nodes_options`. A edição estrutural também possui `n8n_local_add_node`, `n8n_local_remove_node`, `n8n_local_connect` e `n8n_local_format`, reutilizando os editores CLI existentes, com diff e aplicação explícita.

## Escolher a fonte

Por padrão, nenhuma chamada remota é feita:

```bash
n8n-agent nodes list
n8n-agent nodes search --query "HTTP Request"
```

Sem snapshot, esses comandos consultam a biblioteca TOON do projeto. Informam origem do exemplo e compatibilidade não verificada; exemplos não provam que o tipo está carregado nem constituem schema. Se a biblioteca estiver vazia, a saída explica como fornecer uma fonte autorizada ou conectar o MCP opcional. REST continua independente.

Para descoberta na instância, configure o MCP nativo pelo [doctor](DOCTOR.md), usando URL e token próprios fora do repositório:

```bash
n8n-agent nodes search --native --query "HTTP Request" --profile dev
n8n-agent nodes describe n8n-nodes-base.httpRequest --native --profile dev
```

`--native` é opt-in e respeita local-only; `--allow-cloud` só deve ser usado quando o usuário autoriza a consulta. Ausência de conexão/permissão gera diagnóstico seguro e fallback TOON. Não há acesso a `/types/nodes.json`, rotas privadas do editor, instalação de community packages ou mudança de configuração global.

A bridge usa `search_nodes` com `queries: [...]` e interpreta seu **texto** (`results`), incluindo nome/versão e discriminators. Uma seção de community nodes verificados **não instalados** gera `registry_available`; ela nunca é considerada carregada. Busca ausente é `not_found_or_not_loaded`: pode haver pacote quebrado, restrição ou ausência, sem afirmar uma causa não comprovada. Após o administrador corrigir o pacote, use `--refresh`. A ferramenta não reinstala nada.

`get_node_types` recebe objetos `{nodeId, version, resource, operation, mode}` e retorna **TypeScript textual** em `definitions`. A versão numérica vem da busca/solicitação. Labels de gerador como `(v45)` e `(v10)` não são convertidos ingenuamente em versão do node ou do servidor.

A busca é parcial, pode incluir relacionados e não fornece enumeração exaustiva. `--max-results` limita apresentação e informa `collected`, `shown` e `presentation_truncated`. `complete`/`instance_catalog_complete` não se tornam verdadeiros porque uma busca trouxe poucos resultados. Não há `--all` prometendo catálogo completo. `list --native` exige um termo (`--query`), pela mesma limitação.

## Schemas e snapshots autorizados

O parser TypeScript extrai declarações geradas `*Params`/`*Config`, propriedades, literais de discriminator, `@default`, `@required`, condições simples `@displayOptions.show/hide`, coleções aninhadas e annotations de métodos dinâmicos. Nunca executa TypeScript. Defaults vazios/null/multilinha omitidos pelo gerador não são inventados. Imports não resolvidos, variantes ambíguas, operadores condicionais complexos, tipos opacos usados e campos obrigatórios faltantes deixam pendências explícitas.

Somente formas comprovadas viram tipo validado: `string`, `number`, `boolean`, `Expression<string|number|boolean>`, uniões dessas formas com literais entre aspas/números/booleanos e `undefined` (literais como `'a|b'` ou `'x[]'` continuam uma única opção) e objetos `{…}`/`{…} | undefined` como coleção. Arrays (`string[]`, `Array<…>`, `ReadonlyArray<…>`, `Expression<string[]>`), genéricos/records (`Record<…>`, `Map<…>`, `Partial<…>`), tuplas, uniões mistas (`string | number`, `string | string[]`), interseções, funções, template literals e nomes opacos (`IDataObject`, `unknown`, `any`) ficam `type=unknown`; encontrar `string` dentro do tipo não prova um parâmetro escalar. Propriedade `unknown` visível na variante gera `Tipo complexo requer schema/validação específica` e impede `local_ready`, mesmo opcional e omitida; com `--apply`, o valor informado entra apenas como `local_draft`. Para validar esses parâmetros, use snapshot autorizado com o `type` real quando ele for suportado (por exemplo `multiOptions`).

Literais de opção escapados pelo gerador (`\'`, `\\`, `\n`, `\r`, `\t`) são decodificados; outro escape deixa a propriedade `unknown`. A pertinência às opções compara tipos JSON: `true` não casa com `1`, e `1` não casa com `true` (1 e 1.0 casam). Uma união só de literais, sem `Expression<…>` (discriminadores como `operation: 'get'` e parâmetros `noDataExpression`), não aceita expressão `={{…}}`: o valor fica pendente (`Expressão não aceita pelo tipo`). Uniões com `Expression<…>` continuam aceitando expressão. Tipos com parênteses aninhados além de 32 níveis ficam `unknown`. `null` fornecido para um escalar ou uma união de literais vinda do TypeScript fica pendente (`Tipo inválido`), porque as formas aceitas nunca incluem `null`; snapshots seguem o próprio schema. O cache do catálogo inclui o formato do parser: depois de atualizar o n8n-agent, schemas gravados pela versão anterior não são reaproveitados.

Use `--resource`, `--operation` e `--mode` para selecionar a variante anunciada. Uma descrição com várias variantes não escolhe automaticamente uma operação de negócio. Versões antigas que não aparecem na busca atual não são declaradas carregadas só porque há um arquivo TypeScript para elas.

Quando o TypeScript não expõe dados suficientes, um administrador pode fornecer um snapshot de descrições de nodes obtido por exportação autorizada do próprio ambiente/pacote. O formato aceito é:

```json
{
  "format": "n8n-agent-node-catalog/v1",
  "provenance": {
    "source": "exportacao-autorizada-do-administrador",
    "capturedAt": "2026-12-03T00:00:00Z",
    "instance": "https://n8n.example.com",
    "serverVersion": "versao-observada"
  },
  "complete": false,
  "nodes": [
    {
      "name": "pacote.tipoReal",
      "displayName": "Nome real",
      "version": 1,
      "properties": [],
      "credentials": [],
      "package": {"name": "pacote", "version": "versao-observada", "state": "loaded"}
    }
  ]
}
```

O exemplo mostra o **formato**, não um tipo instalado. `properties` deve conter as descrições reais (`name`, `type`, `required`, `default`, `displayOptions`, `options` etc.). `credentials` contém somente schemas de tipos (`name`, `required`, `displayOptions`), nunca IDs, `data` ou valores. O snapshot é informado explicitamente por `--catalog-file catalogo/autorizado.json` (na ferramenta MCP, `catalog_file`). O arquivo precisa ficar dentro do projeto e fora da área de segredos (store pessoal, `*.local.json`, `.env` e `.n8n-agent/state`): caminho relativo parte do diretório atual e links simbólicos são resolvidos antes da verificação. Fora disso, a recusa cita só o argumento e o arquivo não é aberto; copie para o projeto um snapshot exportado em outra pasta. Dentro do projeto, falhas de leitura têm mensagem única (`não encontrado ou ilegível`, `não é JSON UTF-8 válido`), sem conteúdo. Source, instância e data são obrigatórios. Campos extras de proveniência e dados de autenticação em URLs não são ecoados.

O arquivo não prova estado atual: `availability=snapshot_claimed`, `live_verified=false`, proveniência e `snapshot_stale` ficam visíveis. `complete` na entrada é uma declaração sobre o snapshot, reportada como `snapshot_complete_declared`; não prova enumeração completa da instância. `--ttl` controla a idade aceita; snapshot vencido deixa pendência. Estado de pacote `failed_to_load`/`not_installed` bloqueia scaffold. Não reutilize credenciais ou IDs operacionais de outra instância porque o nome do tipo coincide.

## Gerar uma estrutura local

```bash
n8n-agent nodes scaffold n8n-nodes-base.httpRequest \
  --native --profile dev --workflow meu-workflow \
  --param url='https://example.com' --name "Consultar API"
# Confira o diff e pending; acrescente --apply para inserir somente no arquivo local.
```

O comando gera UUID, nome sem colisão, posição, `typeVersion` confirmado e defaults aplicáveis; aceita vários `--param CAMPO=JSON_OU_TEXTO`. Não preenche URLs, dados de negócio ou credenciais fictícias. `--dry-run` prevalece sobre `--apply`. O scaffold nativo sempre atualiza busca e definição antes de escrever, para detectar mudança de pacote.

Um rascunho incompleto pode ser inserido localmente com `--apply`, mas continua `state=local_draft`, `local_ready=false` e `ready=false`; cada obrigatório restante aparece em `pending`. Um schema de snapshot ou nativo pode gerar `local_ready=true`, porém `ready=false` permanece para runtime: ainda exige validação externa da compatibilidade, credenciais e execução. `readiness` separa estrutura local, configuração de parâmetros, presença observada, validação nativa de parâmetros, referências e execução. `remote_written=false` e `execution_validated=false` deixam esse limite explícito.

`--validate-native` envia apenas parâmetros para `validate_node_config` **depois** de confirmar a presença/carregamento do tipo na busca. Um tipo inventado ou ausente não é enviado ao validador. Mesmo se ele responder `valid=true`, pendências locais continuam impedindo prontidão. Essa validação trata schema de parâmetros, não executa workflow nem prova credenciais/conexões em runtime.

Credenciais entram somente por referência:

```bash
n8n-agent nodes scaffold n8n-nodes-globals.globalConstants \
  --catalog-file catalogo/autorizado.json --workflow meu-workflow \
  --name Globals --credential-ref 'globalConstantsApi=ID_EXISTENTE:Nome da credencial' --apply
```

A referência `{id,name}` usa o mesmo contrato das credenciais remotas; nunca inclui `data`, chave REST ou token MCP. O nome/tipo/ID do exemplo precisa corresponder à sua instância e fonte autorizada. Scaffold não cria credenciais remotas.

Com catálogo real para os três tipos, monte o fluxo em operações pequenas, sem carregar o workflow inteiro no agente:

```bash
n8n-agent nodes scaffold n8n-nodes-base.manualTrigger --catalog-file catalogo/autorizado.json --workflow meu-workflow --name Manual --apply
# Adicione Globals por referência como acima.
n8n-agent nodes scaffold n8n-nodes-base.httpRequest --catalog-file catalogo/autorizado.json --workflow meu-workflow --name HTTP --param 'url=={{ $json.endpoint }}' --apply
n8n-agent local connect meu-workflow --from Manual --to Globals --apply
n8n-agent local connect meu-workflow --from Globals --to HTTP --apply
n8n-agent local validate meu-workflow
```

A URL é um parâmetro explícito, não valor de negócio inventado. Revise `pending` em cada passo. Add/remove/connect/format preservam nodes e grafo preexistentes, com a proteção existente do único trigger. As alterações permanecem locais até push explícito; esta sequência não executa o workflow.

## Opções dinâmicas e cache

`nodes options TIPO --native --version NUMERO --property CAMPO --credential-type TIPO_CRED --credential-id ID` resolve o método exato de `@searchListMethod`/`@loadOptionsMethod`; não adivinha nomes. Antes de `explore_node_resources`, confirma a referência por `list_credentials` **na mesma conexão nativa**. Referências ausentes são recusadas. IDs recebidos de outra conexão exigem `--cross-connection-ids` e identidade verificada pelo contrato da bridge; mismatch/unverified não é contornado. Use `--resource/--operation/--mode` e `--param` para dependências da variante.

Essa operação pode consultar o serviço externo da credencial; execute-a apenas quando essa leitura for desejada. `paginationToken` permanece explícito, com `complete=false` enquanto houver próxima página; erros de lookup não são tratados como catálogo vazio completo. Opções operacionais não entram no cache/export de schemas.

Caches ficam fora do repositório (`XDG_CACHE_HOME/n8n-agent/nodes`), por namespace com root/profile/URL/autenticação, contexto/versão do servidor MCP, operação/tipo/versão/discriminators e TTL. Definições possuem digest da fonte. A versão do pacote não é exposta pelo contrato textual nativo: fica `not_exposed`, sem inventar um valor; snapshots podem registrá-la. Cache não percebe reinstalação na mesma versão antes do TTL: `--refresh` invalida a observação consultada, e scaffold sempre atualiza. Resultado de describe vindo do cache recebe `loaded_cached`/`live_verified=false`. Novo token, profile, root, versão do servidor MCP ou solicitação de outra versão não reutiliza o mesmo registro. O campo MCP server version não é apresentado como versão n8n.

Os testes incluem textos realistas no formato do gerador, variantes, tipos compostos/uniões que nunca viram escalares, defaults aninhados, cache/TTL/autenticação, pacote quebrado/recarregado, validador falso positivo, credenciais por referência, grafo Manual → Globals → HTTP e CLI/MCP. Os dados são fixtures offline; nenhuma execução, instalação de community package ou instância n8n live foi validada nesta entrega.

Fontes oficiais consultadas em 03/12/2026: [contratos das ferramentas nativas](https://docs.n8n.io/connect/connect-to-n8n-mcp-server/mcp-server-tools-reference), [formatação da busca](https://github.com/n8n-io/n8n/blob/master/packages/@n8n/ai-utilities/src/node-catalog/search.ts), [definições por objetos/discriminators](https://github.com/n8n-io/n8n/blob/master/packages/@n8n/ai-utilities/src/node-catalog/get.ts), [gerador SDK e annotations](https://github.com/n8n-io/n8n/blob/master/packages/@n8n/workflow-sdk/src/generate-types/generate-types.ts). Workflow SDK usa representação de código própria; este cliente preserva o workflow JSON/local/Git. Imports/recursos avançados do SDK que não se traduzem no subset geram pendência ou exigem snapshot autorizado.
