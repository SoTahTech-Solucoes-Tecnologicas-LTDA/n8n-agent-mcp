# Regras de Negócio — Sucesso do Cliente

Este arquivo concentra o contexto de negócio recebido da Danízia e as definições usadas para interpretar os fluxos. A lógica detalhada de cada funil fica nos diagramas em [funis](../funis). As copies originais ficam em [copies-por-funis-danizia.md](./copies-por-funis-danizia.md).

## Visão Geral

O projeto automatiza parte do acompanhamento de sucesso do aluno, sem substituir o atendimento humano quando o aluno pede ajuda ou quando há risco comercial/suporte.

Funis envolvidos:

- **Onboarding:** primeiros marcos depois da compra.
- **Ongoing:** acompanhamento recorrente de alunos ativos.
- **Recuperação/Desengajamento:** tentativa de reengajar alunos inativos.
- **Reembolso/Cancelamento:** organização operacional de casos críticos para o time humano.

## Definições de Atividade

| Status | Significado |
|---|---|
| Ativo | Fez login e realizou ao menos uma atividade no período analisado. |
| Inativo | Não fez login ou fez login sem atividade no período analisado. |
| Desengajado | Ficou 60 dias sem login e sem atividade. |
| Recuperado | Aluno que estava no fluxo de recuperação e voltou a engajar. |

Regras de leitura:

- As checagens do Onboarding são acumuladas desde D+0.
- Se o aluno fez uma atividade antes, essa atividade continua valendo nas próximas checagens do mesmo funil.
- Conclusão de curso, projeto ou certificado indica avanço positivo para Ongoing.
- O Hub deve devolver dados brutos; a interpretação fica no n8n.

## Atendimento Humano

O time humano entra quando o aluno demonstra necessidade ou quando o caso exige tratativa manual.

Entradas humanas:

- resposta livre do aluno;
- reembolso/cancelamento;
- NPS crítico, que continua manual na V1.

Roteamento esperado:

- Onboarding, Ongoing e Recuperação: Gabriel Firmino e Ynara Costa, conforme carteira/atribuição no RD.
- Reembolso/Cancelamento: Danile Nobre ou time responsável pela tratativa de suporte.

## Mensagens e Templates

Todas as copies originais e observações da Danízia ficam em [copies-por-funis-danizia.md](./copies-por-funis-danizia.md).

Regras da V1:

- templates estáticos, sem personalização dinâmica;
- sem agente nomeado no texto da mensagem;
- pontos de personalização futura podem existir como planejamento de V2, mas não devem ser preenchidos automaticamente na V1;
- a Msg1 do Onboarding ainda precisa de versão genérica sem `[Nome do Aluno]`;
- links de página de boas-vindas e pesquisa de desengajamento ainda dependem de definição.

## RD Station

O RD é a fonte operacional dos cards e da carteira.

Regras:

- card existente deve ser movido, não duplicado;
- tags oficiais ainda precisam ser confirmadas;
- etapa `Adoção` precisa ser confirmada como etapa real no RD;
- campos e IDs reais ficam no setup/globals, não neste arquivo.

## Hotmart e Funil 4

A Hotmart envia eventos diferentes para cancelamento e reembolso:

- `SUBSCRIPTION_CANCELLATION`: cancelamento de assinatura.
- `PURCHASE_REFUNDED`: reembolso.
- `PURCHASE_PROTEST`: tratar operacionalmente como reembolso na V1, até existir regra separada confiável.
- Em reembolso, a Hotmart pode disparar primeiro cancelamento e depois reembolso.
- Cancelamento sozinho não significa reembolso.

Limitação confirmada:

- o payload de cancelamento/reembolso não informa se a ação foi iniciada pelo aluno ou por admin;
- por isso, a regra antiga de separar `autoatendimento` versus `admin` não é confiável para a V1.

Regra V1:

- qualquer cancelamento vindo da Hotmart move/cria card no Funil 4 e segue para atendimento humano;
- qualquer reembolso vindo da Hotmart (`PURCHASE_REFUNDED` ou `PURCHASE_PROTEST`) move/cria card no Funil 4, aplica tag de tratativa manual para CS e segue para atendimento humano;
- nenhum caso Hotmart do Funil 4 dispara mensagem automática na V1;
- transferência manual do suporte também não dispara mensagem automática;
- idempotência e busca no RD precisam impedir card duplicado quando a Hotmart enviar cancelamento e reembolso em sequência.

Observação:

- payloads reais salvos com rótulos como `Aluno` e `Admin` servem como evidência histórica de teste, não como contrato de origem confiável da Hotmart.

Possíveis V2:

- separar `PURCHASE_PROTEST` em trilha própria de disputa, se a operação precisar diferenciar isso do reembolso genérico;
- avaliar `PURCHASE_CHARGEBACK` como chargeback efetivado pelo banco/cartão, com baixa operacional e rastreabilidade;
- criar processo operacional para o time marcar ações administrativas antes de executar algo na Hotmart;
- só voltar a automatizar mensagem se houver origem confiável.

## Responsabilidades Externas

- Gabriel: endpoint do Hub com dados brutos acumulados.
- Gustavo: canal/número do WhatsApp no Chatwoot e eventuais ajustes da Hotmart fora deste projeto.
- Danízia: validação das regras de negócio, copies, tags, etapas e pendências de atendimento.
