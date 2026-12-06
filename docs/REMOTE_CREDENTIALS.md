# Credenciais remotas de nodes

`project credentials` guarda a chave de **conexão REST** fora do repositório.
`cloud credentials` gerencia as credenciais que os **nodes** usam na instância.
O token do MCP nativo é outra autenticação e não concede automaticamente os mesmos
scopes. O MCP local oferece `n8n_cloud_credentials`, com as mesmas ações da CLI;
não promete que o MCP nativo ofereça CRUD geral de credenciais.

```bash
n8n-agent cloud credentials schema httpBasicAuth --allow-sensitive --profile dev
n8n-agent cloud credentials create --name 'Credencial de teste' --type httpBasicAuth \
  --data-env N8N_TEST_CREDENTIAL_JSON --write --allow-sensitive --profile dev
n8n-agent cloud credentials rename CREDENTIAL_ID --name 'Novo nome' \
  --write --allow-sensitive --profile dev
n8n-agent cloud credentials update CREDENTIAL_ID --type httpBasicAuth \
  --secret-ref password=N8N_TEST_PASSWORD --write --allow-sensitive --profile dev
n8n-agent cloud credentials delete CREDENTIAL_ID --write --allow-sensitive --profile dev
```

As variáveis acima são **nomes de referências**, não valores. Forneça os valores
pelo gerenciador de segredos/ambiente da sessão, sem salvá-los em arquivos do projeto,
argumentos CLI, histórico de shell, exemplos TOON ou configurações versionadas.
Não use a chave da conexão REST como dados de uma credencial de node.

O modo `--data-stdin` recebe um objeto JSON por stdin. `--interactive` gera perguntas
a partir dos campos do schema, usa entrada oculta para todos os valores e exige
terminal com suporte à ocultação. Enter omite o campo; a validação final aplica os
requisitos e condicionais do schema. A interrupção antes da escrita não envia
mutação. Interromper durante a escrita deixa estado desconhecido.

`--data-file /caminho/externo/credencial.json` aceita somente arquivo regular,
pertencente ao usuário, com permissão 0600 ou 0400, fora do projeto. Symlink não é
aceito. Nenhuma fonte é copiada para o projeto. As entradas têm limite de 1 MiB.
`--data-env` recebe um objeto JSON completo; `--secret-ref FIELD=ENV_NAME` pode
complementar uma fonte sem repetir campos. O MCP aceita somente referências de
ambiente ou arquivo protegido, nunca um argumento com os dados secretos.

Create consulta o schema público antes de enviar dados. A disponibilidade do tipo
não depende de ler credenciais existentes. Por padrão, update envia apenas os campos
informados em `data` e **`isPartialData: true`**: o servidor mescla com os campos
existentes, sem GET prévio de segredos. `--type` em update identifica o schema usado
na validação e não muda o tipo armazenado. Para trocar o tipo explicitamente, use
`--change-type --type NOVO_TIPO` com dados completos; isso envia `type` e
`isPartialData: false`. Rename envia somente `name`.

O campo próprio do n8n `type: json` recebe JSON válido: objetos/arrays da fonte são
serializados como texto JSON para o campo; texto JSON é preservado. Expressões que
começam com `=` permanecem expressões. O cliente valida schemas localmente e nunca
busca referências externas de JSON Schema. Defaults/valores arbitrários não são
impressos no retorno de schema.

Para um tipo de pacote community, informe `--community-package NOME_DO_PACOTE`.
A consulta pública de pacotes reconhece `packageName` e `failedLoading`; pacote
explicitamente ausente ou com falha bloqueia a operação. Se essa consulta não for
permitida/anunciada, a saída informa que o pacote completo não foi verificado:
o schema disponível confirma somente que **aquele tipo de credencial** carregou.
Um schema 404 diagnostica tipo ausente ou não carregado, sem concluir qual pacote
está quebrado. Não há reinstalação nem mudança de configuração global.

Discovery anunciado orienta a disponibilidade das operações por conexão. Quando
discovery não existe/é negado, os comandos explícitos usam os endpoints públicos
documentados e marcam capacidade `unknown`; a resposta da operação decide o acesso.
Um 403 de leitura não é prova de que create/update/delete estejam proibidos, nem
prova isolada de restrição de licença. Root, profile e local-only continuam aplicados.
Todas as ações exigem `--allow-sensitive`; mutações também exigem `--write`.

As respostas expõem apenas metadados permitidos e `reference: {id, name}`. Dados,
corpos de erro e campos inesperados do servidor são descartados; verbose do transporte
é desativado nesta família. Falhas durante mutação retornam `state: unknown` e exit
1, sem afirmar rollback. Confirme o estado por uma ferramenta de metadados autorizada
ou pela interface antes de repetir. O resultado não presume permissão de leitura.

A referência pode ser usada pelo editor local existente:

```bash
n8n-agent local edit-node workflow.json --name HTTP \
  --set-credential 'httpBasicAuth=CREDENTIAL_ID:Nome público' --apply
```

Somente ID/nome entram no workflow; valores ficam na instância. A biblioteca de
exemplos também remove dados de credenciais e valores de pares de headers/query
cujo nome indica autenticação, inclusive segredos curtos.

Fontes oficiais: [credenciais REST](https://docs.n8n.io/connect/n8n-api/build-and-run/credentials.md),
[pacotes community](https://docs.n8n.io/connect/n8n-api/instance-operations/community-packages.md)
e [validação pública do n8n](https://github.com/n8n-io/n8n/blob/master/packages/cli/src/public-api/v1/handlers/credentials/credentials.utils.ts).
Os testes desta feature usam dados fictícios e servidor HTTP local de fixture;
nenhuma instância n8n real foi usada para validar estas mudanças.
