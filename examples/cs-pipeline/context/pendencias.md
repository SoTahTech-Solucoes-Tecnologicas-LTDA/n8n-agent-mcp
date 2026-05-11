# Pendências e Ambiguidades — Funis de CS

## Pendências Importantes

| # | Descrição | Dono | O que bloqueia |
|---|-----------|------|----------------|
| 1 | **Etapa `Adoção` no RD Station:** existe nos fluxos `.mmd` (D+7 a D+30/D+60) mas não está descrita no texto do markdown original. É uma etapa real a criar no RD ou apenas agrupamento visual no diagrama? | Danízia | Configuração dos funis no RD |
| 2 | **Página de boas-vindas** (link referenciado na Msg1) ainda não construída. | Danízia + produto | Cadastro do template Msg1 |
| 3 | **Pesquisa de desengajamento** (link referenciado na Msg-Recuperacao) ainda não construída. | Danízia + produto | Cadastro do template Msg-Recuperacao |

## Pendências Parciais

| # | Descrição | Dono | O que bloqueia |
|---|-----------|------|----------------|
| 1 | **Nomes exatos das tags no RD:** `aluno_ativo`, `aluno_inativo` e `recuperado` são sugestões. Confirmar nomes, critério de remoção e se são mutuamente exclusivas (ex: um card pode ter as duas ao mesmo tempo?). | Danízia | Automações de tag no N8N/RD (D+15, D+30) |
| 2 | **V2 do Funil 4:** a Hotmart não informa quem iniciou cancelamento/reembolso. Na V1, `PURCHASE_REFUNDED` e `PURCHASE_PROTEST` entram no mesmo tratamento operacional de reembolso e não há mensagem automática. Para V2, decidir se `PURCHASE_PROTEST` ganha trilha própria, como tratar `PURCHASE_CHARGEBACK` e/ou se existirá processo operacional para marcar ações administrativas. | Heitor + Danízia + Gustavo | Qualquer automação futura de mensagem no Funil 4 |

## Pendências Não Bloqueantes

| # | Descrição | Dono |
|---|-----------|------|
| 1 | **Ds faltando nas copies do markdown:** Msgs 2 e 3 não mencionam D+3 e D+7 explicitamente no texto. Os Ds estão corretos nos `.mmd`. Inconsistência apenas no documento, não afeta implementação. | Danízia |
| 2 | **Follow-up do Ongoing sem variação V1/V2:** no Onboarding há mensagens distintas para ativo vs inativo; no Ongoing há uma única mensagem de follow-up para todos. Intencional? Candidato para v2. | Danízia |
| 3 | **Personalização por produto (v2):** quem escreve as copies para Formação AR e Assinatura Anual? Há prazo? Algum outro produto prioritário além desses dois? | Danízia |
