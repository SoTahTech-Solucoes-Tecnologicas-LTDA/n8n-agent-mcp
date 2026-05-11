# Guia de Aplicação do SQL de Infraestrutura

Este setup foi simplificado para refletir o que os workflows realmente usam hoje.

Tabelas obrigatórias da base atual:
- `cs_eventos_processados`
- `cs_agenda_marcos`
- `cs_funil3_tentativas`

## Indices e por que importam

### `idx_cs_agenda_marcos_status_disparar_em`

Definicao:

```sql
CREATE INDEX IF NOT EXISTS idx_cs_agenda_marcos_status_disparar_em
    ON public.cs_agenda_marcos (status, disparar_em);
```

Como funciona:
- o scheduler consulta `status = 'pendente'` e `disparar_em <= CURRENT_DATE`
- como o indice comeca por `status`, o Postgres encontra primeiro so o subconjunto pendente
- como a segunda coluna e `disparar_em`, ele consegue navegar por data dentro desse subconjunto

Por que importa:
- evita scan desnecessario da tabela inteira todo dia
- melhora bastante quando a agenda crescer e houver muitos registros ja `publicado` ou `erro`
- e o indice que mais conversa com a query real do scheduler

### `uq_cs_agenda_marcos_evento_tipo_data`

Definicao:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_cs_agenda_marcos_evento_tipo_data
    ON public.cs_agenda_marcos (evento_id, tipo_evento, disparar_em);
```

Como funciona:
- o banco nao aceita duas linhas com a mesma combinacao de `evento_id`, `tipo_evento` e `disparar_em`

Por que importa:
- impede o mesmo marco de ser agendado duas vezes para o mesmo evento no mesmo dia
- protege contra reprocessamentos, duplicidade de ingress ou erros de implementacao nos funis
- permite usar `ON CONFLICT` nos inserts de agenda de forma segura
- usa `evento_id` em vez de `email` porque o mesmo email pode ter mais de um evento legitimo ao longo do tempo

## O que ficou e por quê

### `cs_eventos_processados`

- `evento_id`: chave de idempotência dos ingress.
- `email`: facilita suporte operacional e leitura humana dos eventos.
- `origem`: diferencia de onde o evento entrou.
- `tipo_evento`: registra qual contrato interno foi publicado.
- `payload_original`: guarda o bruto do ingresso só para auditoria e rastreio.
- `criado_em`: dá ordem temporal sem depender do payload externo.

### `cs_agenda_marcos`

- `id`: identificador simples para atualizar o registro no scheduler.
- `evento_id`: mantém vínculo com o evento que originou o marco.
- `email`: apoio operacional e rastreabilidade.
- `tipo_evento`: define o que o scheduler vai republicar.
- `disparar_em`: controla o dia do disparo.
- `status`: permite distinguir pendente, publicado e erro.
- `tentativas`: evita perder histórico de reprocessamento.
- `payload_evento`: carrega só o contexto mínimo que o scheduler precisa republicar.
- `publicado_em`: ajuda a auditar quando um marco foi enviado.
- `ultimo_erro`: deixa explícito por que um registro falhou.
- `criado_em`: data base de criação do marco.

### `cs_funil3_tentativas`

- `evento_id` + `tentativa`: chave de idempotência do Funil 3.
- `status`: registra se a tentativa foi enviada, recuperou, agendou próxima tentativa, virou `Alunos Perdidos` ou caiu em erro.
- `referencia_agenda_id`: liga tentativas D+30 ao marco que o scheduler publicou.
- `detalhes`: guarda respostas resumidas dos sub-workflows para auditoria operacional.

## Valores esperados por coluna

### `cs_eventos_processados`

| Coluna | Obrigatoria | Default | Valores esperados | Quem grava | Quem usa |
|---|---|---|---|---|---|
| `evento_id` | sim | sem default | UUID valido | webhooks Hotmart, testes, validacao SQL | idempotencia e auditoria |
| `email` | sim | sem default | email valido | webhooks Hotmart, testes, validacao SQL | suporte operacional e leitura |
| `origem` | sim | sem default | string contratual. Exemplos atuais: `hotmart_purchase_approved`, `hotmart_cancelamento_origem_desconhecida`, `hotmart_reembolso_origem_desconhecida`, `validacao_manual`, `teste_postgres_inserts` | webhooks Hotmart, testes, validação SQL | rastreio |
| `tipo_evento` | sim | sem default | `onboarding_d0`, `onboarding_d3`, `onboarding_d7`, `onboarding_d15`, `onboarding_d30`, `onboarding_d60`, `ongoing_entrada`, `ongoing_30d`, `recuperacao_entrada`, `recuperacao_30d`, `reembolso_entrada` | webhooks Hotmart, testes, validacao SQL | contrato interno |
| `payload_original` | sim | `'{}'::jsonb` | JSON bruto do evento externo | webhooks Hotmart, testes, validacao SQL | auditoria |
| `criado_em` | sim | `now()` | timestamp | banco | auditoria |

Observacao:
- na producao atual, os ingress gravam `onboarding_d0` e `reembolso_entrada`
- os demais `tipo_evento` ja fazem parte do contrato total do sistema e ficam aceitos no banco para manter consistencia do dicionario

### `cs_agenda_marcos`

| Coluna | Obrigatoria | Default | Valores esperados | Quem grava | Quem usa |
|---|---|---|---|---|---|
| `id` | sim | `bigserial` | inteiro sequencial | banco | updates do scheduler |
| `evento_id` | sim | sem default | UUID valido | testes, validacao SQL, futuros funis | rastreio e unicidade |
| `email` | sim | sem default | email valido | testes, validacao SQL, futuros funis | apoio operacional |
| `tipo_evento` | sim | sem default | `onboarding_d0`, `onboarding_d3`, `onboarding_d7`, `onboarding_d15`, `onboarding_d30`, `onboarding_d60`, `ongoing_entrada`, `ongoing_30d`, `recuperacao_entrada`, `recuperacao_30d`, `reembolso_entrada` | testes, validacao SQL, futuros funis | scheduler e dispatcher |
| `disparar_em` | sim | sem default | `date` | testes, validacao SQL, futuros funis | scheduler |
| `status` | sim | `'pendente'` | `pendente`, `publicado`, `erro` | banco, testes, scheduler | scheduler e operacao |
| `tentativas` | sim | `0` | inteiro `>= 0` | banco, testes, scheduler | reprocessamento |
| `payload_evento` | sim | `'{}'::jsonb` | JSON pequeno. Uso atual: `nome`, `origem`, `telefone`. Em teste: `ambiente` | testes, validacao SQL, funis | scheduler |
| `publicado_em` | nao | `NULL` | timestamp | scheduler | auditoria |
| `ultimo_erro` | nao | `NULL` | texto curto do motivo | scheduler | reprocessamento e suporte |
| `criado_em` | sim | `now()` | timestamp | banco | auditoria |

## Onde cada tabela e usada hoje

### `cs_eventos_processados`

Escrita atual:
- [cs-pipeline-hotmart-webhook-compra-aprovada.json](n8n-workflows/cs-pipeline-hotmart-webhook-compra-aprovada.json)
- [cs-pipeline-hotmart-webhook-cancelamento-de-assinatura.json](n8n-workflows/cs-pipeline-hotmart-webhook-cancelamento-de-assinatura.json)
- [cs-test-postgres-inserts.json](../../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-postgres-inserts.json)
- [02-cs-infra-validacao.sql](infra/sql/02-cs-infra-validacao.sql)

Leitura atual:
- operacional e auditoria manual

### `cs_agenda_marcos`

Escrita atual:
- [cs-pipeline-funil-1-onboarding.json](../../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-funil-1/cs-pipeline-funil-1-onboarding.json)
- [cs-test-postgres-inserts.json](../../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-postgres-inserts.json)
- [02-cs-infra-validacao.sql](infra/sql/02-cs-infra-validacao.sql)

Leitura e update atual:
- [cs-scheduler-diario.json](n8n-workflows/cs-scheduler-diario.json)
- [cs-test-scheduler-diario.json](../../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-tests/cs-test-scheduler-diario.json)
- [02-cs-infra-validacao.sql](infra/sql/02-cs-infra-validacao.sql)

## Aderencia dos workflows ao padrao atual

Conferido no estado atual:
- os webhooks de producao gravam em `cs_eventos_processados` apenas com `evento_id`, `email`, `origem`, `tipo_evento` e `payload_original`
- o scheduler so le `id`, `evento_id`, `email`, `tipo_evento`, `payload_evento.nome`, `payload_evento.origem` e `payload_evento.telefone`
- o scheduler so escreve `status = 'publicado'` ou `status = 'erro'`, incrementando `tentativas`
- os testes de Postgres usam a mesma chave unica da agenda: `(evento_id, tipo_evento, disparar_em)`
- os `tipo_evento` aceitos no scheduler e no dispatcher batem com a lista documentada no SQL

Pendencia funcional que continua existindo:
- a orquestracao completa apos a saida do Funil 1 depende de importar/ativar os Funis 2 e 3 junto com a infra complementar deles no ambiente de destino

### `cs_funil3_tentativas`

Escrita atual:
- [cs-pipeline-funil-3-recuperacao-e-desengajamento.json](../../n8n-workflows/cs-pipeline-de-sucesso-do-cliente-funil-3/cs-pipeline-funil-3-recuperacao-e-desengajamento.json)

Uso:
- impedir que a mesma tentativa do Funil 3 dispare mensagem duplicada em reprocessamentos;
- auditar retorno ao Funil 2, agendamento da próxima tentativa e caminho de `Alunos Perdidos`.

## Pré-requisitos

- Postgres acessível a partir do ambiente do n8n.
- Usuário com permissão para `CREATE TABLE`, `CREATE INDEX`, `INSERT`, `UPDATE` e `SELECT`.
- `psql` instalado no host de operação.

## O que deve estar pronto antes de seguir para os workflows de negócio

- `cs_eventos_processados` criada e aceitando `INSERT` idempotente por `evento_id`.
- `cs_agenda_marcos` criada com `status`, `tentativas`, constraints de `tipo_evento` e índice `(status, disparar_em)`.
- `cs_funil3_tentativas` criada com índice único `(evento_id, tentativa)`.
- Smoke test de `SELECT`, `INSERT` e `UPDATE` concluído sem erro.
- Dados de teste persistentes preparados para `cs-test-scheduler-diario` quando necessário.
