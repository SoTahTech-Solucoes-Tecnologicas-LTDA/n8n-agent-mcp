# Contratos de Dados dos Workflows

Este documento consolida inputs, outputs, efeitos colaterais e campos realmente relevantes de cada workflow atual. É a fonte de verdade para contratos de dados dos workflows.

## Visão Geral

Campos centrais do projeto hoje:
- `evento_id`: UUID (v4) gerado no ingress e propagado ponta a ponta. Serve de chave de idempotência e nenhum consumer sobrescreve.
- `email`: Obrigatório, com validação sistemática por regex.
- `tipo_evento`: Definido e amarrado às constraints estritas do banco (`onboarding_d0`, `onboarding_d3`, `onboarding_d7`, `onboarding_d15`, `onboarding_d30`, `onboarding_d60`, `ongoing_entrada`, `ongoing_30d`, `recuperacao_entrada`, `recuperacao_30d`, `reembolso_entrada`).
- `origem`: Opcional/Contextual. Circula apenas quando é preciso diferenciar quem disparou (ex: `ongoing_entrada`, `recuperacao_entrada`, `reembolso_entrada`).
- `nome`: Opcional/Contextual. Usado apenas quando o `tipo_evento` precisa do dado antes dele existir no RD Station (ex: `onboarding_d0` e `reembolso_entrada`). Para todo o resto, o card no RD é a fonte da verdade oficial.
- `telefone`: Opcional/Contextual. Usado nos marcos que disparam template via Chatwoot/Evolution; quando existir, deve ser preservado em `payload_evento` para os próximos marcos.
- `evento_hotmart`: Opcional/Contextual. Circula no Funil 4 quando a entrada veio da Hotmart para diferenciar `SUBSCRIPTION_CANCELLATION`, `PURCHASE_REFUNDED` e `PURCHASE_PROTEST` sem inferir iniciador.

Campos que continuam úteis, mas não devem circular por todos os workflows:
- `payload_original` em `cs_eventos_processados` para auditoria do ingress. Tudo que não pertence ao contrato mínimo de fila central fica mantido nessa coluna JSONB.
- `payload_evento` em `cs_agenda_marcos` para carregar só o que o scheduler precisa republicar, hoje `nome`, `origem` e `telefone` quando houver disparo de template. O banco exige `status` em (`pendente`, `publicado`, `erro`).

### Regras Transversais de Dados
- **Ausência de valor:** O `null` explícito é o sinal de ausência; nunca usar string vazia (`""`).
- **Datas e timezone:** Validações temporais devem considerar ISO 8601 com fuso BRT (UTC-3), preferencialmente com normalização na entrada do evento.
- **Contrato Mínimo das Filas:** No mundo externo (webhooks) chega o payload completo, mas dentro das filas só devem circular estes campos centrais obrigatórios, buscando mais dados (como os específicos de produto e negociação) no CRM no momento da respectiva automação.

## Workflows de Produção

### `cs-pipeline-hotmart-webhook-compra-aprovada`

Arquivo: [cs-pipeline-hotmart-webhook-compra-aprovada.json](../n8n-workflows/cs-pipeline-hotmart-webhook-compra-aprovada.json)

Entrada externa:
- webhook `POST` da Hotmart
- resposta imediata no webhook (`responseMode = onReceived`)
- teste de entrada por `Disparo Manual - Teste` com nó `Set` de payload

Campos lidos do payload:
- `body.id`
- `body.event`
- `body.data.buyer.email`
- `body.data.buyer.name`
- `body.data.buyer.first_name`
- `body.data.buyer.checkout_phone`

Contrato normalizado interno:

```json
{
  "evento_id": "uuid",
  "email": "string",
  "nome": "string | null",
  "telefone": "string | null",
  "origem": "hotmart_purchase_approved",
  "tipo_evento": "onboarding_d0",
  "evento_hotmart": "PURCHASE_APPROVED | outro valor vindo da Hotmart"
}
```

Validações:
- `evento_id` com formato UUID
- `email` com regex
- `tipo_evento` fixo pelo contrato

Saídas:
- fila principal `cs_eventos_pipeline_de_sucesso`
- insert idempotente em `cs_eventos_processados`
- fila de erro `cs_eventos_pipeline_de_sucesso_errors`
- resultado local `publicado` ou `duplicado_descartado`

### `cs-pipeline-hotmart-webhook-cancelamento-de-assinatura`

Arquivo: [cs-pipeline-hotmart-webhook-cancelamento-de-assinatura.json](../n8n-workflows/cs-pipeline-hotmart-webhook-cancelamento-de-assinatura.json)

Entrada externa:
- webhook `POST` da Hotmart
- resposta imediata no webhook (`responseMode = onReceived`)
- teste de entrada por `Disparo Manual - Teste` com nó `Set` de payload

Campos lidos do payload:
- `body.id`
- `body.event`
- `body.data.subscriber.email` em cancelamento
- `body.data.subscriber.name` em cancelamento
- `body.data.buyer.email` em reembolso
- `body.data.buyer.name` ou `body.data.buyer.first_name` em reembolso

Contrato normalizado interno:

```json
{
  "evento_id": "uuid",
  "email": "string",
  "nome": "string | null",
  "origem": "hotmart_cancelamento_origem_desconhecida | hotmart_reembolso_origem_desconhecida",
  "tipo_evento": "reembolso_entrada",
  "evento_hotmart": "SUBSCRIPTION_CANCELLATION | PURCHASE_REFUNDED | PURCHASE_PROTEST"
}
```

Regra de origem:
- a Hotmart não informa no payload se a ação foi iniciada pelo aluno ou por admin;
- por isso, a V1 não usa `hotmart_autoatendimento_*` nem `hotmart_admin_*` como origem real;
- `PURCHASE_REFUNDED` e `PURCHASE_PROTEST` geram `hotmart_reembolso_origem_desconhecida`;
- `SUBSCRIPTION_CANCELLATION` gera `hotmart_cancelamento_origem_desconhecida`.

Fora do contrato V1:
- `PURCHASE_CHARGEBACK` deve ser avaliado em V2 como chargeback efetivado pelo banco/cartão.
- rótulos de arquivos de mock como `Aluno` e `Admin` são apenas referência histórica; não fazem parte do contrato do workflow.

Saídas:
- fila principal `cs_eventos_pipeline_de_sucesso`
- insert idempotente em `cs_eventos_processados`
- fila de erro `cs_eventos_pipeline_de_sucesso_errors`
- resultado local `publicado` ou `duplicado_descartado`

### `cs-scheduler-diario`

Arquivo: [cs-scheduler-diario.json](../n8n-workflows/cs-scheduler-diario.json)

Entradas:
- cron diario
- disparo manual
- leitura em `cs_agenda_marcos`

Campos lidos do banco:
- `id`
- `evento_id`
- `email`
- `tipo_evento`
- `payload_evento.nome`
- `payload_evento.origem`
- `payload_evento.telefone`

Contrato normalizado interno:

```json
{
  "referencia_agenda_id": "number",
  "evento_id": "uuid",
  "email": "string",
  "tipo_evento": "string",
  "nome": "string | null",
  "origem": "string | null",
  "telefone": "string | null"
}
```

Saídas:
- fila principal `cs_eventos_pipeline_de_sucesso`
- update em `cs_agenda_marcos` para `status = publicado`
- fila de erro `cs_eventos_pipeline_de_sucesso_errors`
- update em `cs_agenda_marcos` para `status = erro`

### `cs-dispatcher`

Arquivo: [cs-dispatcher.json](../n8n-workflows/cs-dispatcher.json)

Entrada:
- fila `cs_eventos_pipeline_de_sucesso`

Contrato esperado:

```json
{
  "evento_id": "uuid",
  "email": "string",
  "tipo_evento": "onboarding_d0 | onboarding_d3 | onboarding_d7 | onboarding_d15 | onboarding_d30 | onboarding_d60 | ongoing_entrada | ongoing_30d | recuperacao_entrada | recuperacao_30d | reembolso_entrada",
  "nome": "string | null",
  "origem": "string | null",
  "telefone": "string | null",
  "evento_hotmart": "SUBSCRIPTION_CANCELLATION | PURCHASE_REFUNDED | PURCHASE_PROTEST | null"
}
```

Metadado de fila usado:
- header `x-delivery-count`

Saídas:
- `Execute Workflow` para o funil certo
- fila de erro `cs_eventos_pipeline_de_sucesso_errors` quando contrato invalido ou tentativas excedidas

Observação:
- o dispatcher não guarda regra de negócio de funil

### `cs-pipeline-hub-informations`

Arquivo: [cs-pipeline-hub-informations.json](../n8n-workflows/cs-pipeline-hub-informations.json)

Entrada:

```json
{
  "email": "string",
  "origem_consulta": "string | null",
  "referencia_temporal": "string | null"
}
```

Saída de sucesso:

```json
{
  "status_consulta": "sucesso",
  "fonte_dados": "hub",
  "encontrado": "boolean",
  "nome": "string | null",
  "email": "string | null",
  "telefone": "string | null",
  "data_ultimo_acesso": "datetime | null",
  "data_ultima_atividade": "datetime | null",
  "certificados_emitidos": "number | null",
  "cursos_concluidos": "number | null",
  "projetos_concluidos": "number | null",
  "mensagem_erro": null,
  "origem_consulta": "string | null",
  "referencia_temporal": "string | null"
}
```

Saída de erro de validação:

```json
{
  "status_consulta": "erro",
  "fonte_dados": "hub",
  "encontrado": false,
  "nome": null,
  "email": "string | null",
  "telefone": null,
  "data_ultimo_acesso": null,
  "data_ultima_atividade": null,
  "certificados_emitidos": null,
  "cursos_concluidos": null,
  "projetos_concluidos": null,
  "mensagem_erro": "entrada_invalida",
  "origem_consulta": "string | null",
  "referencia_temporal": "string | null"
}
```

### `cs-subworkflow-dispara-template-chatwoot`

Arquivo: [cs-subworkflow-dispara-template-chatwoot.json](../n8n-workflows/cs-subworkflow-dispara-template-chatwoot.json)

Entrada:

```json
{
  "evento_id": "uuid | null",
  "email": "string",
  "nome": "string | null",
  "telefone": "string",
  "template": "string",
  "produto": "string | null",
  "evo_instance": "string",
  "tag": "string",
  "inbox_id": "string"
}
```

Etapas de dados relevantes:
- normaliza telefone
- gera numero com e sem `9`
- escolhe o numero validado no WhatsApp
- busca contato no Chatwoot
- localiza conversa aberta
- aplica tag

Saída de sucesso:

```json
{
  "status": "enviado",
  "evento_id": "uuid | null",
  "email": "string | null",
  "conversation_id": "string | null",
  "numero_validado": true,
  "contato_localizado": true,
  "conversa_aberta": true,
  "tag_aplicada": true,
  "telefone_usado": "string | null",
  "fonte_execucao": "real",
  "mensagem_erro": null
}
```

Saídas de erro controlado:
- `entrada_invalida`
- `telefone_invalido`
- `numero_nao_encontrado_no_whatsapp`
- `contato_chatwoot_nao_localizado`
- `conversa_aberta_nao_localizada`

Contrato de erro:

```json
{
  "status": "erro",
  "evento_id": "uuid | null",
  "email": "string | null",
  "conversation_id": "string | null",
  "numero_validado": "boolean",
  "contato_localizado": "boolean",
  "conversa_aberta": "boolean",
  "tag_aplicada": "boolean",
  "telefone_usado": "string | null",
  "fonte_execucao": "real | erro_validacao",
  "mensagem_erro": "string"
}
```

### `cs-subworkflow-cria-ou-move-card-rd`

Arquivo: [cs-subworkflow-cria-ou-move-card-rd.json](../n8n-workflows/cs-subworkflow-cria-ou-move-card-rd.json)

Entrada:

```json
{
  "email": "string",
  "nome": "string | null",
  "pipeline_destino": "string",
  "etapa_destino": "string",
  "tags": [],
  "campos_custom": {}
}
```

Saídas possíveis:

```json
{
  "deal_id": "string | null",
  "acao": "criado | movido | no_op_mesma_etapa | erro",
  "pipeline_destino": "string | null",
  "etapa_destino": "string | null",
  "tags_enviadas": [],
  "campos_custom_enviados": {},
  "fonte_execucao": "real | erro_validacao",
  "mensagem_erro": "string | null"
}
```

Efeitos colaterais:
- busca deal por email
- move deal existente ou cria novo
- aplica tags quando o array `tags` tem itens
- aplica campos customizados quando `campos_custom` tem chaves

### `cs-pipeline-funil-1-onboarding`

Arquivo: [cs-pipeline-funil-1-onboarding.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-funil-1/cs-pipeline-funil-1-onboarding.json)

Entrada:

```json
{
  "evento_id": "uuid",
  "email": "string",
  "tipo_evento": "onboarding_d0 | onboarding_d3 | onboarding_d7 | onboarding_d15 | onboarding_d30 | onboarding_d60",
  "nome": "string | null",
  "origem": "string | null",
  "telefone": "string | null",
  "referencia_agenda_id": "number | null"
}
```

Efeitos por marco:
- D+0: cria ou move card para Onboarding via sub-workflow RD, dispara Msg1 via sub-workflow Chatwoot/Evolution e agenda `onboarding_d3`.
- D+3: consulta Hub, dispara Msg2-V1 quando há primeiro acesso ou Msg2-V2 quando não há, e agenda `onboarding_d7`.
- D+7: move card para Adoção via RD, consulta Hub, dispara Msg3-V1 quando há atividade ou Msg3-V2 quando não há, e agenda `onboarding_d15`.
- D+15: consulta Hub, aplica tag `aluno_ativo` ou `aluno_inativo` via RD, dispara Msg4-V1 ou Msg4-V2 e agenda `onboarding_d30`.
- D+30: consulta Hub; com conclusão, move o card para Ongoing via RD e registra/publica `ongoing_entrada` para o Funil 2; sem conclusão, agenda `onboarding_d60`.
- D+60: consulta Hub; com conclusão tardia, move o card para Ongoing e registra/publica `ongoing_entrada`; sem conclusão, move o card para Recuperação, dispara Msg-Final e registra/publica `recuperacao_entrada` para o Funil 3.

Saídas atuais:
- `processado` por marco, com decisão e próximo marco quando aplicável
- `encaminhado_para_erro` quando erro controlado é enviado para a DLQ

Idempotência e erro:
- criação/movimentação de card usa o sub-workflow RD, que busca por e-mail antes de criar;
- agenda usa `ON CONFLICT (evento_id, tipo_evento, disparar_em) DO NOTHING`;
- transições para Ongoing e Recuperação são materializadas em `cs_agenda_marcos`, publicadas na fila principal e marcadas como `publicado` para deduplicação;
- erro de validação e erro controlado de Hub/RD/Chatwoot seguem para `cs_eventos_pipeline_de_sucesso_errors`.

### `cs-pipeline-funil-2-ongoing`

Arquivo: [cs-pipeline-funil-2-ongoing.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-funil-2/cs-pipeline-funil-2-ongoing.json)

Entrada:

```json
{
  "evento_id": "uuid",
  "email": "string",
  "tipo_evento": "ongoing_entrada | ongoing_30d",
  "nome": "string | null",
  "origem": "funil_1_onboarding | onboarding_d30 | funil_1_d30_conclusao | funil_1_d60_conclusao_tardia | funil_3_recuperacao | recuperacao_reengajado | funil_2_ongoing | string | null",
  "telefone": "string | null",
  "referencia_agenda_id": "number | null"
}
```

Regras de entrada:
- `ongoing_entrada` com origem do Funil 1 move/cria card no RD em Ongoing, dispara `TEMPLATE_ONGOING_MSG1` e agenda `ongoing_30d`;
- `ongoing_entrada` com origem do Funil 3 move/cria card no RD em Ongoing, aplica tag `recuperado` e agenda `ongoing_30d`;
- `ongoing_30d` sempre consulta o Hub antes de decidir follow-up ou transicao para recuperacao.

Saidas de sucesso:
- `entrada_processada` para entrada do Funil 1 ou retorno recuperado do Funil 3;
- `followup_enviado_proximo_ciclo_agendado` quando o aluno esta ativo;
- `movido_para_funil_3` quando ha 60+ dias sem atividade e a transicao foi publicada;
- `transicao_recuperacao_ja_registrada` quando a transicao ja havia sido registrada/publicada.

Efeitos colaterais:
- sub-workflow Hub para obter telefone e dados brutos de atividade;
- sub-workflow RD para mover/criar card no Ongoing ou na Recuperacao;
- sub-workflow Chatwoot/Evolution para `TEMPLATE_ONGOING_MSG1` e `TEMPLATE_ONGOING_FOLLOWUP`;
- insert idempotente em `cs_agenda_marcos` para o proximo `ongoing_30d`;
- publicacao de `recuperacao_entrada` na fila principal quando o aluno fica 60+ dias sem atividade;
- fila de erro `cs_eventos_pipeline_de_sucesso_errors` para validacao invalida e erros controlados de Hub, RD, telefone ou Chatwoot.

Controle de agenda:
- o proximo `ongoing_30d` usa `referencia_agenda_id.disparar_em + 30` quando veio do scheduler;
- quando nao ha `referencia_agenda_id`, usa `CURRENT_DATE + 30`;
- a deduplicacao usa a constraint existente `(evento_id, tipo_evento, disparar_em)`.

### `cs-pipeline-funil-3-recuperacao-e-desengajamento`

Arquivo: [cs-pipeline-funil-3-recuperacao-e-desengajamento.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-funil-3/cs-pipeline-funil-3-recuperacao-e-desengajamento.json)

Entrada:

```json
{
  "evento_id": "uuid",
  "email": "string",
  "tipo_evento": "recuperacao_entrada | recuperacao_30d",
  "nome": "string | null",
  "origem": "string | null",
  "referencia_agenda_id": "number | null"
}
```

Saídas atuais:
- `recuperado` quando o Hub indica reengajamento e o card volta para Funil 2/Ongoing com tag `recuperado`;
- `proxima_tentativa_agendada` quando a tentativa 1 ou 2 não recupera o aluno e agenda `recuperacao_30d` para 30 dias depois;
- `alunos_perdidos` quando a tentativa 3 não recupera o aluno, movendo o card para a etapa `Alunos Perdidos` e registrando cadência de 60 dias;
- `duplicado_descartado` quando `(evento_id, tentativa)` já existe em `cs_funil3_tentativas`;
- `encaminhado_para_erro` para validação, limite excedido ou erro controlado de Hub/RD/Chatwoot.

Controle de tentativa:
- a tentativa 1 vem de `recuperacao_entrada`;
- as tentativas 2 e 3 vêm de `recuperacao_30d`;
- o limite principal é 3 tentativas;
- `cs_funil3_tentativas` é a trava idempotente do disparo por `(evento_id, tentativa)`;
- o próximo `recuperacao_30d` é gravado em `cs_agenda_marcos`, sem `Wait` longo.

Campos relevantes no `payload_evento` de agenda gerado pelo Funil 3:

```json
{
  "nome": "string | null",
  "origem": "string | null",
  "origem_funil": "string | null",
  "tentativa_recuperacao": "number",
  "cadencia_dias": 30
}
```

Critério de reengajamento:
- Hub encontrado;
- `data_ultima_atividade` nos últimos 30 dias;
- quando `data_ultimo_acesso` existir, ele também precisa estar nos últimos 30 dias.

Efeitos colaterais:
- sub-workflow Hub antes da tentativa para evitar mensagem desnecessária;
- sub-workflow Chatwoot/Evolution para `TEMPLATE_RECUPERACAO`;
- sub-workflow Hub após a tentativa;
- sub-workflow RD para Funil 3, Funil 2/Ongoing ou `Alunos Perdidos`;
- fila de erro `cs_eventos_pipeline_de_sucesso_errors` para DLQ controlada.

### `cs-pipeline-funil-4-reembolso-e-cancelamnto-real`

Arquivo: [cs-pipeline-funil-4-reembolso-e-cancelamnto-real.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-funil-4/cs-pipeline-funil-4-reembolso-e-cancelamnto-real.json)

Entrada:

```json
{
  "evento_id": "uuid",
  "email": "string",
  "tipo_evento": "reembolso_entrada",
  "nome": "string | null",
  "origem": "hotmart_reembolso_origem_desconhecida | hotmart_cancelamento_origem_desconhecida | suporte_manual",
  "evento_hotmart": "PURCHASE_REFUNDED | PURCHASE_PROTEST | SUBSCRIPTION_CANCELLATION | null",
  "referencia_agenda_id": "number | null"
}
```

Saídas atuais:
- `handoff_humano` depois de criar/mover card no RD para a etapa de entrada do Funil 4;
- `encaminhado_para_erro` quando a entrada do Funil 4 é inválida ou quando o sub-workflow RD retorna erro controlado.

Contrato de sucesso:

```json
{
  "status": "handoff_humano",
  "funil": "funil_4_reembolso_cancelamento",
  "mensagem_automatica": "nao_enviar",
  "acao_card_rd": "criado | movido | no_op_mesma_etapa",
  "deal_id": "string",
  "tags_aplicadas": [],
  "evento_id": "uuid",
  "email": "string",
  "origem": "string",
  "evento_hotmart": "PURCHASE_REFUNDED | PURCHASE_PROTEST | SUBSCRIPTION_CANCELLATION | null",
  "evento_classificado": "reembolso_hotmart | cancelamento_hotmart | suporte_manual",
  "origem_iniciador_hotmart": "desconhecida | null",
  "auditoria": {
    "evento_id": "uuid",
    "evento_hotmart": "string | null",
    "payload_original_ref": "cs_eventos_processados.payload_original"
  }
}
```

Regra V1:
- não disparar mensagem automática para Hotmart, porque a origem do iniciador é desconhecida;
- reembolso Hotmart (`PURCHASE_REFUNDED` e `PURCHASE_PROTEST`) deve ser sinalizado para tratativa manual do CS;
- cancelamento Hotmart segue para tratativa humana sem mensagem automática;
- suporte manual segue para tratativa humana sem mensagem automática.
- `PURCHASE_REFUNDED`, `PURCHASE_PROTEST` e `SUBSCRIPTION_CANCELLATION` são diferenciados pelo `evento_hotmart`, não por heurística;
- o sub-workflow RD busca card por e-mail antes de criar, então um reembolso posterior ao cancelamento move/atualiza o mesmo card e aplica a tag manual sem duplicar.

## Workflows de Teste

### `cs-test-postgres-schema`

Arquivo: [cs-test-postgres-schema.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-postgres-schema.json)

Entrada:

```json
{
  "ambiente": "teste",
  "escopo": "schema"
}
```

Saida:

```json
{
  "tabela_eventos_processados": {
    "ok": true,
    "total_registros": "number"
  },
  "tabela_agenda_marcos": {
    "ok": true,
    "total_registros": "number"
  },
  "tabela_funil3_tentativas": {
    "ok": true,
    "total_registros": "number"
  }
}
```

### `cs-test-postgres-inserts`

Arquivo: [cs-test-postgres-inserts.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-postgres-inserts.json)

Entrada:

```json
{
  "evento_id": "00000000-0000-4000-8000-000000000201",
  "email": "teste.postgres@asimov.academy",
  "origem": "teste_postgres_inserts",
  "tipo_evento": "onboarding_d0",
  "tipo_evento_agenda": "onboarding_d3"
}
```

Saida:

```json
{
  "evento_id": "00000000-0000-4000-8000-000000000201",
  "email": "teste.postgres@asimov.academy",
  "evento_processado_registrado": true,
  "agenda_registrada": true,
  "status_agenda": "pendente"
}
```

### `cs-test-rdstation-busca-deal`

Arquivo: [cs-test-rdstation-busca-deal.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-rdstation-busca-deal.json)

Entrada util:
- email de homologacao
- nome da negociacao de teste

Saida esperada:
- `http_status`
- `deal_encontrado`

### `cs-test-rdstation-cria-deal`

Arquivo: [cs-test-rdstation-cria-deal.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-rdstation-cria-deal.json)

Entrada util:
- `nome`
- `email`
- `pipeline_id`
- `stage_id`

Saida esperada:
- `http_status`
- `deal_id`

### `cs-test-rdstation-move-deal`

Arquivo: [cs-test-rdstation-move-deal.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-rdstation-move-deal.json)

Entrada util:
- `deal_id`
- `pipeline_id_destino`
- `stage_id_destino`

Saida esperada:
- `http_status`
- `movido`

### `cs-test-rdstation-aplica-tag`

Arquivo: [cs-test-rdstation-aplica-tag.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-rdstation-aplica-tag.json)

Entrada util:
- `deal_id`
- tags

Saida esperada:
- `http_status`
- `tags_aplicadas`

### `cs-test-rdstation-campo-custom`

Arquivo: [cs-test-rdstation-campo-custom.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-rdstation-campo-custom.json)

Entrada util:
- `deal_id`
- identificador do campo custom
- valor

Saida esperada:
- `http_status`
- `campo_atualizado`

### `cs-test-chatwoot-evolution`

Arquivo: [cs-test-chatwoot-evolution.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-chatwoot-evolution.json)

Entrada util:
- `nome`
- `email`
- `telefone`
- `template`
- `evo_instance`
- `tag`
- `inbox_id`

Saida esperada:
- `template_enviado`
- `contato_localizado`
- `tag_aplicada`

### `cs-test-scheduler-diario`

Arquivo: [cs-test-scheduler-diario.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-scheduler-diario.json)

Entrada util:
- registros em `cs_agenda_marcos` com `payload_evento.ambiente = teste`

Saida esperada:
- `queue_destino`
- `status_publicacao`

### `cs-test-dispatcher-routing`

Arquivo: [cs-test-dispatcher-routing.json](../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-dispatcher-routing.json)

Entrada util:
- lista de `tipo_evento`

Saidas esperadas:
- `workflow_destino_esperado`
- `tipo_evento`
