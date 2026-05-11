# Regras de Desenvolvimento n8n

Fonte de verdade das regras técnicas para construir, revisar e manter os workflows n8n deste projeto.

Contratos de entrada, saída, filas, DLQ e payloads ficam em [contratos-de-dados-workflows.md](./contratos-de-dados-workflows.md). Schema e tabelas ficam apenas em [infra/sql](../infra/sql/README.md).

## Regras obrigatórias

- `Normaliza Campos` deve ser o primeiro nó útil depois do gatilho.
- `Normaliza Campos` deve ser um nó `Set` com `mode: raw` e `jsonOutput`.
- `Normaliza Campos` só centraliza referências do payload ou da entrada do sub-workflow. Não deve ter limpeza pesada, defaults escondidos ou regra de negócio.
- Quando um workflow interno precisa chamar outro, o padrão agora é usar um `Set` anterior com nome `Contrato - ...` para montar o payload final e deixar o `Execute Workflow` só como chamada.
- Depois vêm Nós Globais se for necessário, aquele está descrito aqui [globals](../global/preset-global-constants-n8n.md) 
- `Valida Campos` deve vir logo depois de `Normaliza Campos` ou dos nós Globais se houver.
- Validação contratual deve usar `IF` quando for simples. Não usar `Code` para validação básica de campo obrigatório, e-mail, UUID, tipo de evento ou origem.
- Nenhum workflow deve depender diretamente do payload bruto depois da normalização.
- Nenhum efeito colateral deve rodar antes de validar o contrato mínimo necessário.
- Idempotência deve ser registrada antes de publicar em fila ou chamar integração externa.
- Card no RD Station deve ser movido quando já existir. Não duplicar card para o mesmo aluno/evento sem decisão explícita.
- Regra de funil não entra no dispatcher. O dispatcher só valida contrato, respeita tentativas e roteia por `tipo_evento`.
- Hub, RD Station e Chatwoot/Evolution devem ser chamados via sub-workflows reutilizáveis, não espalhados dentro dos funis.
- Não usar `Wait` de longa duração para D+X. Marcos futuros ficam em banco e são acordados pelo scheduler diário.
- Todo erro de validação ou falha irrecuperável precisa ter rota explícita para a fila de erro.
- Todo workflow relevante precisa de `Sticky Note` explicando os blocos principais, o fluxo para qualquer pessoa entender só de olhar as notas. Elas devem ser diretas e sem prolixidade.
- Nomes de nós, descrições e documentação devem ficar em Português do Brasil, com acentuação correta. (variáveis são em português, mas sem acentuação, e com "_" no lugar de espaços, sempre tudo em minusculo a não ser que seja global, ai é tudo em maiusculo).

## Webhooks

- Todo nó `Webhook` de ingress deve usar resposta imediata: `responseMode = onReceived`, equivalente a `Immediately`.
- Não configurar ingress como `Using Respond to Webhook Node` sem existir um nó `Respond to Webhook`.
- Neste projeto, ingress de produção não deve depender de `Respond to Webhook`; depois do webhook entrar, o fluxo segue como processo interno.
- Webhook não deve conter regra de funil. Ele normaliza, valida, registra idempotência e publica o evento interno.

## Testes de Entrada e Mocks

- O gatilho real (`Webhook`, `RabbitMQ Trigger` ou `Execute Workflow Trigger`) não deve usar `pinData`.
- Para testar entrada sem chamada externa, criar `Disparo Manual - Teste` conectado a nós `Set` de cenário mock com formato JSON interno.
- Cada cenário de teste deve ser um nó `Set` próprio, com nome explícito:
  - `Teste - Payload Compra Aprovada`
  - `Teste - Payload Cancelamento Hotmart`
  - `Teste - Payload Reembolso Refunded`
  - `Teste - Payload Reembolso Protest`
- Quando surgirem payloads reais novos, adicionar novo nó `Set` sem mudar a estrutura visual principal do workflow.
- Se for necessário congelar resposta de integração para homologação, preservar o snapshot em nó `Set` dedicado com nome explícito.

## Constantes Globais

- Centralizar filas, horários, URLs, IDs de workflow, IDs de pipeline/etapa, tags, templates e campos customizados em [preset-global-constants-n8n.md](./preset-global-constants-n8n.md).
- Valores de fila devem ficar referenciados por constante global. Não colocar o nome da fila direto, a não ser que seja o nó de trigger (que não tem como ver a variável global antes dele).

## Filas e Erros

- A fila principal é única. O roteamento acontece por `tipo_evento`.
- A fila de erro é obrigatória para rejeições e falhas controladas.
- Nome de node de fila deve seguir o padrão:
  - `Fila - OK - nome_da_fila`
  - `Fila - ERRO - para nome_da_fila_errors`
- Falha 3xx de negócio não deve ficar em retry infinito. Deve ir para erro com motivo claro.
- Duplicata detectada por idempotência encerra sem efeito colateral e sem erro.
- Erro de validação deve incluir `workflow_origem` e `motivo`.

## Scheduler

- O scheduler roda uma vez por dia no timezone `America/Sao_Paulo`.
- O horário alvo atual é 14:00 e deve ficar configurável no preset de globals.
- O scheduler só publica registros vencidos e pendentes.
- Se o cron falhar um dia, a próxima execução pega os registros atrasados.
- Reprocessamento deve ser manual e consciente, usando status/tentativas do banco.

## Sub-workflows

- Sub-workflow deve ter contrato de entrada e saída documentado em [contratos-de-dados-workflows.md](./contratos-de-dados-workflows.md).
- Para sub-workflows internos chamados só por outros workflows do projeto, preferir `Execute Workflow Trigger` em modo `Accept all data` (`inputSource: passthrough`) e deixar a validação no primeiro bloco útil do workflow.
- Quando um workflow chamar outro workflow, preferir um nó `Set` intermediário com nome `Contrato - ...` para montar o payload inteiro em JSON antes do `Execute Workflow`, em vez de configurar `workflowInputs` campo a campo.
- Sub-workflow deve retornar resposta contratual mesmo em erro controlado.
- Sub-workflow não deve conhecer regra específica de funil além dos dados que recebeu.
- Sub-workflow de RD deve buscar antes de criar.
- Sub-workflow de Chatwoot/Evolution deve validar telefone, enviar template, localizar contato/conversa e aplicar tag quando solicitado.
- Sub-workflow de Hub deve devolver dados brutos, sem regra de negócio dos funis.

## Funil 4 e Hotmart

- Na V1, a Hotmart não informa no payload se cancelamento/reembolso foi iniciado pelo aluno ou por admin.
- Por isso, eventos Hotmart do Funil 4 devem ser tratados de forma conservadora: mover/criar card, aplicar tag quando for reembolso e seguir para atendimento humano, sem mensagem automática.
- `PURCHASE_REFUNDED`, `PURCHASE_PROTEST` e `SUBSCRIPTION_CANCELLATION` podem chegar em sequência quando há tratativa de reembolso. O fluxo precisa ser idempotente e não pode duplicar card.
- `SUBSCRIPTION_CANCELLATION` sem reembolso é cancelamento, não reembolso.
- Na V1 deste projeto, `PURCHASE_PROTEST` entra no mesmo tratamento operacional de reembolso.
- `PURCHASE_CHARGEBACK` pode ser avaliado em V2 como chargeback efetivado pelo banco/cartão.
- Qualquer origem administrativa só pode ser automatizada se vier de processo operacional próprio ou payload real confiável.

## O que Não Fazer

- Não colocar regra de negócio dentro do dispatcher.
- Não chamar APIs externas diretamente dentro dos funis quando já existe sub-workflow.
- Não duplicar contrato em múltiplos markdowns.
- Não documentar schema/tabela fora de `infra/sql`.
- Não deixar webhook com `Using Respond to Webhook Node` sem nó de resposta.
- Não deixar erro silencioso.
- Não alterar a estrutura visual dos Mermaid; quando necessário, alterar apenas conteúdo textual de nós.

## Pontos Abertos Técnicos

- Vincular credenciais reais de Hub, Evolution, Chatwoot e RD nos nodes importados.
- Trocar placeholders de IDs por globals do community node.
- Validar filtro final de busca por e-mail no RD.
- Validar shape definitivo de `custom_fields` e tags no RD.
