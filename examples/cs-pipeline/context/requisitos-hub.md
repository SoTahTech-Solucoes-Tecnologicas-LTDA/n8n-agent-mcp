
# Requisitos do Endpoint do Hub — Automação de CS

## Objetivo

A automação no N8N precisa consultar o Hub periodicamente para saber o estado de acesso e atividade de cada aluno. As consultas acontecem nos marcos D+3, D+7, D+15, D+30 e D+60 do Onboarding e a cada 30 dias no Ongoing/Recuperação.

**Princípio acordado na reunião:** o Hub deve ficar o mais leve possível. Toda regra de negócio, processamento e cálculo de status do aluno fica do meu lado (N8N). O Hub só precisa **retornar dados brutos** quando eu consultar.

## Campos necessários no retorno

### Identificação
| Tipo | Descrição |
|------|-----------|
| string | Nome completo do aluno |
| string | Eco do parâmetro (confirmação de que encontrou o aluno) |

### Acesso e atividade
| Tipo | Descrição |
|------|-----------|
| datetime (ISO 8601) ou null | Timestamp do último login na plataforma. `null` se o aluno nunca logou. |
| datetime (ISO 8601) ou null | Timestamp da última atividade real (assistir aula, submeter projeto, etc.) — **distinto de acesso**. `null` se o aluno nunca teve atividade. |

### Conclusões acumuladas
| Tipo | Descrição |
|------|-----------|
| int | Quantidade total de certificados emitidos pelo aluno desde a compra |
| int | Quantidade total de cursos concluídos |
| int | Quantidade total de projetos concluídos |

## Por que cada campo é necessário

| Descrição | Usado em | Decisão no N8N |
|-------|----------|----------------|
| Data do Último Acesso | D+3 do Onboarding | "Aluno fez o primeiro login?" → define qual versão da Msg2 dispara |
| Data da Última Atividade | D+7, D+15 | "Aluno teve atividade na janela?" → define versão da Msg3 e Msg4 e se aplica tag `ativo`/`inativo` |
| Data da Última Atividade | Ongoing e Recuperação | "Passaram 60 dias sem atividade?" → move card para Recuperação |
| Certificados Emitidos | D+30 | "Emitiu algum certificado?" → move card para Ongoing |
| Cursos Concluidos | D+30 | "Concluiu algum curso?" → move card para Ongoing |
| Projetos Concluidos | D+30 | "Concluiu algum projeto?" → move card para Ongoing |

## Requisitos importantes

### 1. Dados históricos acumulados

O endpoint deve retornar dados acumulados **desde o início**, não apenas o estado recente.

**Exemplo:** se um aluno concluiu um curso no D+5, quando eu consultar o endpoint no D+30 ainda preciso saber que aquele curso foi concluído. Não quero uma resposta do tipo "o que ele fez nos últimos X dias" — quero o estado total acumulado.

### 2. Zero processamento de regra de negócio no Hub
Nada do tipo "este aluno está ativo?" ou "este aluno está no funil X?". O endpoint só devolve os dados brutos listados acima. Todo o resto é calculado no N8N.

### 3. Performance
As consultas são esparsas (um aluno é consultado poucas vezes ao longo de 60 dias). Mesmo assim, se houver algum rate limit que você queira que eu respeite, me avisa para eu configurar retry/backoff no N8N.

## O que NÃO é responsabilidade do Hub

Só para deixar explícito e não confundir escopo:

- **Solicitações de reembolso/cancelamento** → vêm direto da Hotmart pela integração existente.
- **Dados de compra** (produto, valor, data da transação) → também vêm da Hotmart quando o card é criado no RD.
- **Regra de "aluno ativo/inativo"** → calculada no N8N com base nos campos acima.
- **Aplicação de tags no RD Station** → feita pelo N8N após processar a resposta.
- **Disparo de mensagens no Chatwoot** → feito pelo N8N.
