# Arquitetura — Automação do Funil de CS Automático

Este arquivo descreve a arquitetura e as decisões de alto nível. Regras técnicas ficam em [regras-de-desenvolvimento-n8n.md](./regras-de-desenvolvimento-n8n.md), contratos ficam em [contratos-de-dados-workflows.md](./contratos-de-dados-workflows.md) e schema/tabelas ficam em [infra/sql](../infra/sql/README.md).

## Decisão Arquitetural

O projeto separa workflows por responsabilidade, em vez de concentrar toda a lógica em um workflow único.

Motivos:
- cada funil tem cadência, risco e regra próprios;
- é possível desligar ou ajustar um funil sem afetar os demais;
- debug e reprocessamento ficam mais simples;
- sub-workflows reutilizáveis reduzem duplicação nas integrações;
- fila única com dispatcher simplifica monitoria e roteamento.

Tradeoff aceito:
- existem mais artefatos para manter, compensados por documentação, contratos e globals.

## Topologia

Fluxo macro:

1. Ingress Hotmart normaliza, valida, registra idempotência e publica evento interno.
2. Scheduler diário publica marcos pendentes registrados no banco.
3. Dispatcher consome a fila única e roteia por `tipo_evento`.
4. Funis executam a regra de negócio.
5. Sub-workflows concentram integrações com Hub, RD Station e Chatwoot/Evolution.

## Componentes

### Fila única

A arquitetura usa uma fila principal de trabalho e uma fila lógica de erro. Os nomes e contratos estão em [contratos-de-dados-workflows.md](./contratos-de-dados-workflows.md).

### Dispatcher

O dispatcher é o único consumer da fila principal. Ele não contém regra de funil; apenas valida, respeita tentativas e chama o workflow correto.

### Scheduler diário

O scheduler acorda os marcos futuros materializados no banco. Não há `Wait` de longa duração para D+X.

### Sub-workflows

Sub-workflows isolam integrações externas:

- Hub: consulta dados brutos do aluno.
- RD Station: cria ou move card, aplica tags e campos.
- Chatwoot/Evolution: dispara template, localiza conversa e aplica tag.

## Funil 4 na V1

A Hotmart não expõe no payload se reembolso/cancelamento foi iniciado pelo aluno ou por admin. Por isso, a V1 usa regra conservadora:

- `SUBSCRIPTION_CANCELLATION`: mover/criar card e seguir para atendimento humano, sem mensagem automática.
- `PURCHASE_REFUNDED` e `PURCHASE_PROTEST`: tratar operacionalmente como reembolso, mover/criar card, aplicar tag de reembolso para CS e seguir para atendimento humano, sem mensagem automática.
- Quando um reembolso aciona antes um cancelamento, idempotência e busca no RD devem impedir duplicidade de card.

Possíveis evoluções, como separar `PURCHASE_PROTEST` em caminho próprio, tratar `PURCHASE_CHARGEBACK` em trilha dedicada ou criar processo operacional para marcar ações de admin, ficam documentadas como pendência, não como regra adicional da V1.

## Dependências de Setup

Setup, credenciais, URLs, placeholders e checklist ficam em [setup-do-projeto-atual.md](./setup-do-projeto-atual.md). Constantes compartilhadas ficam em [preset-global-constants-n8n.md](./preset-global-constants-n8n.md).
