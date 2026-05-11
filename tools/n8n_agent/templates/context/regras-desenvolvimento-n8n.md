# Regras de Desenvolvimento n8n

Este contexto é genérico. Adapte com regras de negócio do projeto quando necessário.

## Estrutura

- Nomeie nodes por intenção, não por tecnologia isolada.
- Use sticky notes para blocos relevantes quando o workflow for grande.
- Agrupe por responsabilidade: entrada, normalização, validação, decisão, efeitos colaterais, tratamento de erro.
- Sub-workflows devem ter contrato de entrada e saída explícito.
- Dispatcher não deve conter regra de negócio profunda; ele valida e roteia.

## Dados

- Defina contrato mínimo de fila/sub-workflow.
- Propague um identificador de correlação quando existir (`event_id`, `execution_id`, `request_id`, etc.).
- Registre idempotência antes de efeitos colaterais duplicáveis.
- Não dependa de campos implícitos sem validação.
- Normalize datas/timezone em um ponto claro.

## Integrações

- HTTP nodes devem ter timeout/retry adequado ao risco.
- 4xx de negócio deve virar erro controlado ou rota de rejeição, não retry infinito.
- 5xx/transiente pode ter retry/backoff.
- Credenciais devem ficar no sistema de credenciais do n8n; nunca no JSON do workflow.
- IDs de credential podem variar por ambiente; exemplos devem usar tipo de credential como referência, não ID real.

## Erros

- Tenha rota explícita para falha validável.
- Inclua `motivo`, origem, node/etapa e payload mínimo de diagnóstico.
- Não envie payload sensível completo para DLQ/log sem necessidade.

## Agentes

- Antes de criar node desconhecido, procure exemplo local em `n8n_examples_search`.
- Se existir community node, use `full_type` e `typeVersion` do exemplo como fonte mais confiável.
- Se criar node novo sem exemplo, valide e salve exemplo depois para reutilização.
