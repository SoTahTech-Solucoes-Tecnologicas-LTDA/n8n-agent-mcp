# Guia de Programação n8n

Use este arquivo como contexto opcional para agentes quando a tarefa envolver criação ou edição de workflows n8n.

## Regras base

- Antes de editar um workflow grande, gere índice e leia só os nodes alvo.
- Prefira nodes declarativos (`Set`, `IF`, `Switch`, nodes nativos) a `Code` quando a regra for simples.
- Use `Code` quando houver transformação real, parsing complexo, normalização não trivial, agregação, deduplicação, ou regra difícil de expressar visualmente.
- Todo payload de entrada deve ser normalizado cedo em um node dedicado.
- Validação contratual deve acontecer antes de efeitos colaterais.
- Efeitos colaterais incluem HTTP externo, banco, fila, envio de mensagem, criação de card, ativação, push ou update remoto.
- Fluxos com webhook devem responder imediatamente quando o processamento posterior puder rodar assíncrono.
- Evite `Wait` longo para marcos futuros; materialize agenda em banco/fila e use scheduler.
- Use sub-workflows para integrações repetidas.
- Não espalhe URL, ID, tag, nome de fila, template ou pipeline por vários nodes; centralize via config/global/constants.

## Nodes `Code`

- Escreva código pequeno, determinístico e sem dependência externa.
- Preserve todos os campos que downstream precisa.
- Retorne sempre array de items no formato n8n esperado.
- Não use segredo hardcoded; leia de credenciais, variáveis ou input validado.
- Em erro esperado, retorne motivo estruturado ou use rota de erro explícita.
- Evite logs com payload sensível.

## Expressões

- Prefira expressões curtas e legíveis.
- Para expressão complexa repetida, normalize em node anterior.
- Não acesse payload bruto depois da normalização se já existe campo canônico.
- Use `null` para ausência real; evite string vazia como sinal de ausência.

## Revisão antes de publicar

- Valide estrutura local.
- Compare local vs remoto quando houver risco de edição via UI.
- Confirme IDs remotos antes de push.
- Não ative workflow sem pedido explícito.
