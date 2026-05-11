
## Riscos e Mitigações

| # | Risco | Impacto | Mitigação |
|---|---|---|---|
| R1 | Cron diário falhar um dia | Alunos recebem Msg um dia depois | Scheduler é idempotente; próximo tick pega o atrasado. Alerta se `count(disparar_em::date < today AND status='pendente') > 0` após execução |
| R2 | Webhook Hotmart duplicado gera 2 cards | Confusão comercial | `cs_eventos_processados` com `event_id` PK + `cria-ou-move-card-rd` busca antes de criar |
| R3 | Corrida entre webhook e operação manual | Card duplicado | Busca antes de criar; falha rara → DLQ para revisão |
| R4 | Chatwoot rejeita template | Msg não sai | 4xx → DLQ com `motivo`; Global Constants permite trocar `template_id` sem redeploy |
| R5 | Hub indisponível | Decisão sem dado | Retry exponencial → DLQ; marco fica `erro`, operador decide reprocessar |
| R6 | Snapshot de homologação permanecer como dependência do fluxo real | Decisões com dados de teste | checklist de publicação exige revisar snapshots, host final e credencial do Hub antes de ativar |
| R7 | Fila `cs_eventos_pipeline_de_sucesso` crescer demais | Processamento atrasado | Quorum queue + prefetch no dispatcher + métrica de profundidade |
| R8 | Loop F2↔F3 infinito | Spam no aluno | Idempotência de `evento_id` + alerta se > 3 transições/30d para mesmo e-mail |
| R9 | Bloqueadores de terceiros (Hub, WhatsApp, copies) atrasam | Cronograma | snapshots de homologação + exemplo de disparo de mensagem permitem avançar sem travar implementação |
| R10 | Reembolso e cancelamento serem eventos distintos | F4 não pega todos os casos | Segundo webhook publica no mesmo `tipo_evento`; F4 não muda |
| R11 | Scheduler rodar com dado inconsistente | Marco errado disparado | Workflow `cs-test-scheduler-diario` valida comportamento em dataset controlado antes de subir |

## Etiquetas Chatwoot (Labels)

Criar manualmente em **Configurações → Etiquetas** no Chatwoot. Após criar, preencher os valores `TODO_TAG_*` no `.env` do Globals CS (`global/globals-cs -pipeline-funis/.env`).

| Nome (identifier)               | Descrição                                    | Cor HEX   |
|---------------------------------|----------------------------------------------|-----------|
| `cs_onboarding`                 | Aluno em fase de Onboarding (D0–D60)         | `#1A6DC2` |
| `cs_ongoing`                    | Aluno em fase de Ongoing (pós-conclusão)     | `#27AE60` |
| `cs_recuperacao`                | Aluno em fase de Recuperação/Desengajamento  | `#E67E22` |
| `cs_reembolso_tratativa_manual` | Reembolso aguardando tratativa manual        | `#C0392B` |

Atualizar o `.env` após criação:

```json
{
    "TAG_CHATWOOT_ONBOARDING": "cs_onboarding",
    "TAG_CHATWOOT_ONGOING": "cs_ongoing",
    "TAG_CHATWOOT_RECUPERACAO": "cs_recuperacao",
    "TAG_REEMBOLSO_TRATATIVA_MANUAL": "cs_reembolso_tratativa_manual"
}
```

## Tags e Campos RD Station

As tags abaixo são enviadas para o subworkflow `Cria ou Move Card RD` no campo `tags`. O subworkflow envia para o RD em `data.tags`.

| Variável | Valor atual | Uso |
|---|---|---|
| `TAG_ALUNO_ATIVO` | `aluno_ativo` | Aplicada quando o aluno está ativo ou entra no Ongoing vindo do Funil 1. |
| `TAG_ALUNO_INATIVO` | `aluno_inativo` | Aplicada quando o aluno está inativo no D15 ou é movido para Recuperação/Alunos Perdidos. |
| `TAG_RECUPERADO` | `recuperado` | Aplicada quando o aluno volta a engajar e retorna para Ongoing. |

Os campos abaixo são enviados para o subworkflow `Cria ou Move Card RD` no objeto `campos_custom`. O subworkflow envia para o RD em `data.custom_fields`, usando o valor da variável como slug do campo.

| Variável | Slug atual | Uso |
|---|---|---|
| `CAMPO_STATUS_AUTOMACAO` | `status_automacao` | Campo principal de estado da automação no card RD. Usado em Funis 1, 2, 3 e 4. |
| `CAMPO_TENTATIVA_RECUPERACAO` | `tentativa_recuperacao` | Usado no Funil 3 para registrar a tentativa atual no RD. |
| `CAMPO_CADENCIA_RECUPERACAO_DIAS` | `cadencia_recuperacao_dias` | Usado no Funil 3 para registrar a cadência aplicada no RD. |
| `CAMPO_ORIGEM_FUNIL_3` | `origem_funil_3` | Usado quando o card passa pelo Funil 3 ou volta recuperado para Ongoing. |

Observações importantes:

- Os workflows devem referenciar essas tags/campos via Globals (`$vars.TAG_*` e `$vars.CAMPO_*`), não como texto solto.
- Payloads internos de agenda podem usar nomes próprios, como `dias_sem_atividade`, `ciclo_origem`, `tag_aplicada`, `cadencia_dias` e `origem`. Esses campos ficam no banco/retorno operacional e não são enviados como `custom_fields` ao RD.
- Se quiser enviar novos campos para o RD, criar primeiro o campo custom no RD e depois adicionar uma variável `CAMPO_*` no Globals e no example.

## Pipelines e Etapas RD Station

A combinação correta pelos `funis/*.mmd` é esta:

| Pipeline RD                         | Etapas válidas pelo desenho |
|-------------------------------------|-----------------------------|
| `[CS] Onboarding`                   | `Onboarding`, `Adoção`      |
| `[CS] Ongoing`                      | `Base`                      |
| `[CS] Recuperação e Desengajamento` | `Base`, `Alunos Perdidos`   |
| `[CS] Reembolso e Cancelamento`     | `Entrada`                   |

Pelos fluxos:

- D0: Onboarding → etapa Onboarding
- D7/D15: Onboarding → etapa Adoção
- D30 com conclusão: Ongoing → Base
- D60 sem conclusão: Recuperação → Base
- Funil 3 após tentativas esgotadas: Recuperação → Alunos Perdidos
- Funil 4: Reembolso/Cancelamento → Entrada

## Contrato `tipo_evento`

`tipo_evento` é contrato interno do pipeline, não configuração de ambiente. Por isso, a princípio **não deve ir para Globals**.

Motivos:

- o banco valida esses valores com `CHECK` em `infra/sql/01-cs-infra-inicial.sql`;
- `cs_funil3_tentativas` também limita o Funil 3 a `recuperacao_entrada` e `recuperacao_30d` em `infra/sql/03-cs-funil3-controle-tentativas.sql`;
- dispatcher, scheduler e funis roteiam por esses valores;
- mudar um `tipo_evento` exige migração coordenada de SQL, dispatcher, scheduler, funil e testes. Se ficar em Globals, o workflow pode aceitar um valor que o banco rejeita, ou o banco pode aceitar algo que o dispatcher não sabe rotear.

Uso recomendado: manter como enum hardcoded de contrato, documentado e coberto por testes locais. Se a duplicação incomodar, o melhor próximo passo é criar uma validação local que compare a lista do SQL com dispatcher/scheduler/funis, não mover para `.env`.

Lista canônica atual:

| `tipo_evento` | Funil | Quem cria/publica | Quem consome/roteia | Uso |
|---|---|---|---|---|
| `onboarding_d0` | Funil 1 | Webhook Hotmart compra aprovada (`cs-pipeline-hotmart-webhook-compra-aprovada`) | Dispatcher → Funil 1 → D0 | Entrada inicial do aluno no Onboarding. Cria/move card no RD para Onboarding, envia Msg1 e agenda `onboarding_d3`. |
| `onboarding_d3` | Funil 1 | D0 agenda em `cs_agenda_marcos` | Scheduler → Dispatcher → Funil 1 → D3 | Consulta primeiro acesso no Hub, envia Msg2 V1/V2 e agenda `onboarding_d7`. |
| `onboarding_d7` | Funil 1 | D3 agenda em `cs_agenda_marcos` | Scheduler → Dispatcher → Funil 1 → D7 | Move card para Adoção, consulta atividade, envia Msg3 V1/V2 e agenda `onboarding_d15`. |
| `onboarding_d15` | Funil 1 | D7 agenda em `cs_agenda_marcos` | Scheduler → Dispatcher → Funil 1 → D15 | Classifica ativo/inativo, aplica tag RD, envia Msg4 V1/V2 e agenda `onboarding_d30`. |
| `onboarding_d30` | Funil 1 | D15 agenda em `cs_agenda_marcos` | Scheduler → Dispatcher → Funil 1 → D30 | Consulta conclusão. Se concluiu, agenda/publica entrada no Ongoing; se não, agenda `onboarding_d60`. |
| `onboarding_d60` | Funil 1 | D30 sem conclusão agenda em `cs_agenda_marcos` | Scheduler → Dispatcher → Funil 1 → D60 | Reavalia conclusão. Se concluiu, envia para Ongoing; se não, envia mensagem final e agenda/publica `recuperacao_entrada`. |
| `ongoing_entrada` | Funil 2 | Funil 1 com conclusão ou Funil 3 recuperado | Scheduler/Dispatcher → Funil 2 → Entrada | Entrada no Ongoing. Move card para Ongoing/Base, envia Msg1 Ongoing e agenda o ciclo `ongoing_30d`. |
| `ongoing_30d` | Funil 2 | Entrada Ongoing ou ciclo ativo agenda próximo ciclo | Scheduler → Dispatcher → Funil 2 → Ciclo 30d | Ciclo recorrente de acompanhamento. Se 60+ dias sem atividade, agenda/publica `recuperacao_entrada`; se ativo, envia follow-up e agenda novo `ongoing_30d`. |
| `recuperacao_entrada` | Funil 3 | Funil 1 D60 sem conclusão ou Funil 2 inativo 60d | Scheduler/Dispatcher → Funil 3 | Primeira entrada/tentativa de recuperação. Registra tentativa em `cs_funil3_tentativas`, envia mensagem de recuperação e decide se volta para Ongoing ou agenda próxima tentativa. |
| `recuperacao_30d` | Funil 3 | Funil 3 quando aluno não recupera na tentativa anterior | Scheduler → Dispatcher → Funil 3 | Tentativas posteriores de recuperação. Após limite de tentativas, move para Alunos Perdidos. |
| `reembolso_entrada` | Funil 4 | Webhook Hotmart de cancelamento/reembolso/protesto ou suporte manual | Dispatcher → Funil 4 | Entrada única para cancelamento, reembolso e protesto. Move/cria card em Reembolso e Cancelamento/Entrada e segue para tratativa humana sem mensagem automática V1. |

Pontos que precisam ser atualizados juntos quando entrar um novo `tipo_evento`:

- constraints em `infra/sql/01-cs-infra-inicial.sql`;
- se for Funil 3, constraint em `infra/sql/03-cs-funil3-controle-tentativas.sql`;
- validação do dispatcher (`cs-dispatcher`);
- validação do scheduler (`cs-scheduler-diario`);
- roteador do funil correspondente;
- contratos de agenda/publicação que geram o próximo marco;
- testes/snapshots locais e `context/contratos-de-dados-workflows.md`.

## Agentes CS no Chatwoot

| ID Chatwoot | Nome            | Responsabilidade                         |
|-------------|-----------------|------------------------------------------|
| 17          | Gabriel Firmino | CS — Onboarding, Ongoing, Recuperação    |
| 18          | Ynara Costa     | CS — Onboarding, Ongoing, Recuperação    |
| 28          | Danile Nobre    | Suporte — Reembolso e Cancelamento       |

## Agentes CS no RD Station

Ical para integrações: https://crm.rdstation.com/integration/ics/:ID

|            ID            | Nome            | Responsabilidade                         |
|--------------------------|-----------------|------------------------------------------|
| 696f854a58b4a20013dff220 | Gabriel Firmino | CS — Onboarding, Ongoing, Recuperação    |
| 6970d0114c9d080015f5570c | Ynara Costa     | CS — Onboarding, Ongoing, Recuperação    |
| 69a594d79bc3e90013077bd6 | Danile Nobre    | Suporte — Reembolso e Cancelamento       |

**Time CS → Team ID: 4**
**Número de Atendimento para Cadastro dos Templates: 555196253887**
**Distribuição:** DB sequencial: `infra/sql/04-cs-round-robin-agentes.sql`.

## Variáveis TODO restantes no `.env`

| Chave                      | Como obter                                                          |
|----------------------------|---------------------------------------------------------------------|
| `EVOLUTION_INSTANCE_CS`    | Nome da instância Evolution usada pelo CS                           |
| `RD_STAGE_ALUNOS_PERDIDOS` | ID da etapa "Alunos Perdidos" no funil de Recuperação do RD Station |

## Templates WhatsApp — Cadastros pendentes na Meta

| Variável `.env` | Nome do template | Funil |
| :-: | :-: | :-: |
| `TEMPLATE_ONBOARDING_MSG1` | `cs_danizia_onboarding_mensagem_1_boas_vindas` | Onboarding |
| `TEMPLATE_ONBOARDING_MSG2_V1` | `cs_danizia_onboarding_mensagem_2_v1_primeiro_acesso_realizado | Onboarding |
| `TEMPLATE_ONBOARDING_MSG2_V2` | `cs_danizia_onboarding_mensagem_2_v2_primeiro_acesso_pendente` | Onboarding |
| `TEMPLATE_ONBOARDING_MSG3_V1` | `cs_danizia_onboarding_mensagem_3_v1_aulas_iniciadas` | Onboarding |
| `TEMPLATE_ONBOARDING_MSG3_V2` | `cs_danizia_onboarding_mensagem_3_v2_aulas_pendentes` | Onboarding |
| `TEMPLATE_ONBOARDING_MSG4_V1` | `cs_danizia_onboarding_mensagem_4_v1_d15_aluno_ativo_nps` | Onboarding |
| `TEMPLATE_ONBOARDING_MSG4_V2` | `cs_danizia_onboarding_mensagem_4_v2_d15_aluno_inativo` | Onboarding |
| `TEMPLATE_ONBOARDING_MSG_FINAL` | `cs_danizia_onboarding_mensagem_final_d30_sem_conclusao` |  Onboarding|
| `TEMPLATE_ONGOING_MSG1` | `cs_danizia_ongoing_mensagem_1_primeira_conclusao` | Ongoing |
| `TEMPLATE_ONGOING_FOLLOWUP` | `cs_danizia_ongoing_mensagem_padrao_follow_up` | Ongoing |
| `TEMPLATE_RECUPERACAO` | *(nome a confirmar com Danizia)* | Recuperação |
