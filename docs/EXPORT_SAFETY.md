# Exports versionáveis e identidade local

`cloud pull` valida a projeção que será exportada antes de gravar arquivos,
registrar estado ou produzir o diff público. A validação também ocorre em
`--dry-run`, `--keep-meta` e `--include-operational-data`. Por padrão, `pinData`
e `staticData` são omitidos antes da validação; optar por dados operacionais não
autoriza segredos inline. Um arquivo local existente também é validado antes de
entrar no diff do pull. Um lote legado inteiro passa por preflight antes da
primeira escrita: um workflow inseguro no fim do lote não deixa exports ou
estado parcial dos anteriores. Falhas de disco durante a aplicação continuam
podendo deixar progresso parcial; preflight não é uma transação de filesystem.

O guard específico `common.export_safety.assert_versionable_export` reconhece
nomes sensíveis normalizados como `Authorization`, `Cookie`, `X-API-Key`,
`apiKey`, `clientSecret`, `accessToken`, `password` e `privateKey`, tanto como
chaves diretas quanto como pares `name`/`key`/`headerName` e
`value`/`values`/`headerValue`. Strings literais não vazias nesses campos são
bloqueadas, inclusive em arrays. `nodes[].credentials.<tipo>.data` é bloqueado
independentemente dos nomes internos: exports de credenciais devem guardar
referências `{id, name}`. Campos benignos como `tokenCount: 123` e parâmetros
editáveis desconhecidos continuam preservados.

Expressões com referência de runtime, por exemplo `={{ $env.API_KEY }}`,
`Bearer {{ $credentials.apiKey }}` e `={{ $json.token }}`, e referências de
ambiente `${API_KEY}`, são aceitas. Uma expressão contendo apenas uma string
literal, inclusive um `$env` dentro de aspas, continua sendo literal. O guard é
conservador sobre formatos conhecidos e não detecta todo segredo em texto livre,
expressões mistas, nomes arbitrários ou formatos novos. Revise o arquivo antes
de versioná-lo. O erro não contém o valor nem chaves/nomes controlados pelo
workflow: `ExportSafetyError` herda `ValueError` e expõe `paths` como tupla de
caminhos feitos de tokens estáticos e índices. O guard não substitui valores por
placeholders, não remove conteúdo editável e não altera canonical, hash ou DTOs
de escrita usados em outros fluxos.

No layout `remote_tree`, `cloud sync plan`, pull, status e diff usam o mesmo
preflight. Um export inseguro vira ação `blocked` com motivo
`unsafe_versionable_export` e paths seguros; o relatório fica incompleto.
Nenhum arquivo ou estado do lote é escrito, mesmo com `--write`. Os planos
públicos nunca incluem os payloads dos workflows.

`cloud diff` legado valida ambos os lados antes de construir o diff público.
Snapshots operacionais ausentes do export local são omitidos da projeção da
comparação, preservando a equivalência com o remoto sem trazer esses dados para
a saída. Dados operacionais presentes explicitamente no arquivo local são
validados como parte da comparação.

Status e diff legados só adotam automaticamente um arquivo gerenciado quando
profile e identidade exata da conexão correspondem. A identidade compartilhada
inclui root, profile, host normalizado e fingerprint não reversível da chave.
A resolução consulta ownership em todos os arquivos de estado, incluindo nomes
legados e `tree_namespaces`; restrições declaradas no namespace e no registro
precisam concordar. Um nome ou ID igual não autoriza reutilizar arquivo de outra
conexão. O resultado é `identity_mismatch` em vez de `in-sync` quando o vínculo
não corresponde. Estado sem identidade comprovada também exige revisão.

O fallback por nome/ID continua disponível para arquivos locais sem ownership.
`cloud diff ID --against arquivo.json` é uma comparação explícita, permitida
independentemente do ownership; a proteção contra segredos continua aplicada.
Esses comandos não migram nem reescrevem o estado durante a leitura. Estado
ilegível impede a adoção automática, com diagnóstico estático e indicação de
`--against` para comparação explícita.

Regressões offline: `uv run pytest -q tests/test_export_safety.py`. Clientes
fictícios, hosts `.invalid`, segredos sintéticos, XDG temporário e bloqueio de
sockets comprovam o comportamento local, sem validação em instância n8n real.
