# 2 — Implementação do funil de onboarding e ongoing no CRM com os analistas

**Envolvidos:** Danizia e Heitor

## Apresentação do funcionamento nos funis

🔗 [Reunião - drive.google.com](https://drive.google.com/file/d/1E7nnGDaLgG8kl5RpJMGUAU1rfWUXB2VZ/view?usp=sharing)

## Desenho da lógica das automações e integrações

👤 Danízia Menezes de Lima Silva - [[CS] — Fluxo no Canva - Automações e Funis](https://www.canva.com/design/DAHCPqaleGI/wIu1tdktpscIwTyUJBqnmA/edit)

## Informações importantes

- Todos os funis já estão criados no RD Station.
- Atualmente iremos trabalhar a seguinte configuração: toda negociação criada no funil de onboarding deve ser distribuída entre o **Gabriel Firmino** e a **Ynara Costa**. Dessa forma, mesmo que um card saia de um funil para o outro, ele permanece com o mesmo agente responsável. O objetivo disso é manter cada CS com uma carteira fixa de clientes, assim eles conseguem rastrear quem eles "perderam" na carteira e quanto de impacto isso teve de receita.
- No funil de reembolso e cancelamento, todo card transferido para ele ou criado nele deve ser atribuído atualmente ao agente **Danile Nobre**.
> Danízia - "caso haja mudança no quadro da equipe entro em contato para mudar ou acrescentar os agentes"
- Todos os contatos ativos disparados abaixo precisam funcionar da seguinte forma:
  - O disparo ocorre através de um agente específico; depois disso, toda mensagem da automação deve ser disparada através do mesmo agente anterior — justamente para mantermos um grupo de clientes fixos para cada agente.
  - Sempre que o aluno interagir com qualquer um dos templates a seguir, o Isaac não deve interferir e a conversa deve ser atribuída ao agente responsável. Todos para **Gabriel** e **Ynara**. A **Danile** atualmente fica responsável por tratar apenas dos reembolsos e cancelamentos (time de suporte).

## Copies das mensagens envolvidas na automação

## Copies do funil de ONBOARDING

> **PS:** Todas as mensagens enviadas a um aluno devem ser pelo mesmo agente. Isso mantém sua carteira e faz o aluno atrelar o agente ao seu caso específico.

### Mensagem 1 (CADASTRADO)

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_1_boas_vindas`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

> **Fluxo:** Chatwoot dispara mensagem → dai para frente o aluno pede ajuda ou segue normalmente, e o analista de CS atribuido atende.

**Mensagem:**
```markdown
Olá! Seja bem-vindo(a) à Asimov Academy!

Faço parte do time de Experiência do Aluno e estou à disposição para te orientar no uso da plataforma, bem como te acompanhar no seu processo de aprendizado.

Acesse agora a sua página de boas-vindas. Reuni tudo o que você precisa saber dentro dela, ok? 

🔗 https://boasvindas.asimov.academy/

Caso encontre qualquer dificuldade, pode responder essa mensagem que estarei aqui para te ajudar. Lembrando que o time atua de segunda a sexta, das 9hrs às 18hrs, então basta enviar a mensagem e aguardar que em breve te retorno.
```

### Mensagem 2

> **Fluxo:** Verifica se o aluno realizou o primeiro acesso.
> - ✅ Aluno realizou primeiro acesso → **Mensagem 2, V1**
> - ❌ Aluno ainda não realizou primeiro acesso → **Mensagem 2, V2**

#### Mensagem 2, V1 (CADASTRADO)

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_2_v1_primeiro_acesso_realizado`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

**Mensagem:**
```markdown
Opa, tudo bem? Analista de Experiência do Aluno da Asimov aqui.

Vi aqui que você realizou seu primeiro acesso na nossa plataforma. Ocorreu tudo bem? Curtiu o que você acessou?

Caso encontre qualquer dificuldade, pode responder essa mensagem que estarei aqui para te ajudar. Lembrando que o time atua de segunda a sexta, das 9hrs às 18hrs, então basta enviar a mensagem e aguardar que em breve te retorno.
```

#### Mensagem 2, V2 (CADASTRADO)

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_2_v2_primeiro_acesso_pendente`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

**Mensagem:**
```markdown
Opa, tudo bem? Analista de Experiência do Aluno da Asimov aqui.

Vi aqui que você ainda não realizou seu primeiro acesso na nossa plataforma. Tá precisando de ajuda com algo? 

Lembrando que estou aqui para te acompanhar durante o seu processo de aprendizado, ok? 

Caso encontre qualquer dificuldade, pode responder essa mensagem que estarei aqui para te ajudar. Lembrando que o time atua de segunda a sexta, das 9hrs às 18hrs, então basta enviar a mensagem e aguardar que em breve te retorno.
```

### Mensagem 3

> **Fluxo:** Verifica se o aluno assistiu alguma aula.
> - ✅ Aluno assistiu algo → **Mensagem 3, V1**
> - ❌ Aluno ainda não assistiu nada → **Mensagem 3, V2**

#### Mensagem 3, V1 (CADASTRADO)

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_3_v1_aulas_iniciadas`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

**Mensagem:**
```markdown
Opa! Analista de Experiência do Aluno da Asimov aqui.

Vi aqui que você já tá assistindo suas primeiras aulas. Boa, continue assim! 

Agora me conta: tá com alguma dúvida ou precisando de ajuda com alguma outra coisa dentro da plataforma? Pode responder essa mensagem que estarei aqui para te ajudar. Lembrando que o time atua de segunda a sexta, das 9hrs às 18hrs, então basta enviar a mensagem e aguardar que em breve te retorno.
```

#### Mensagem 3, V2

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_3_v2_aulas_pendentes`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

**Mensagem:**
```markdown
Opa, [Nome do Aluno], tudo bem?

Vi aqui que você ainda não assistiu nenhuma aula na nossa plataforma. O que aconteceu? Tá com alguma dificuldade?

Lembrando que estou aqui para te acompanhar durante o seu processo de aprendizado, ok?

Caso encontre qualquer dificuldade, pode me chamar.
```

### Mensagem 4 — D15

> **Fluxo (D15):** Verifica atividade do aluno na plataforma.
> - ✅ Aluno ativo → criar tag de aluno ativo com base na informação de qual aluno está ativo na plataforma → **Mensagem 4, V1** (disparo da pesquisa de NPS de primeiras impressões)
> - ❌ Aluno inativo → criar tag de aluno inativo (inativo = não logou OU não assistiu nada) → **Mensagem 4, V2**
>
> Enquanto o aluno/card estiver nessa etapa, a tag no RD mudaria de acordo com a atividade no hub do aluno.

#### Mensagem 4, V1

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_4_v1_d15_aluno_ativo_nps`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

**Mensagem:**
```markdown
Opa, [Nome do Aluno], tudo bem?

Completamos 15 dias desde que você entrou na Asimov! Topa ajudar respondendo nossa pesquisa de satisfação inicial? É bem curtinha, mas vai nos ajudar a manter nossa plataforma sempre em melhoria.

🔗 https://forms.gle/S4pKqqcnYqk8wGtM8

Caso encontre qualquer dificuldade, pode me chamar.
```

#### Mensagem 4, V2

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_4_v2_d15_aluno_inativo`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

**Mensagem:**
```markdown
Opa, [Nome do Aluno], tudo bem?

Completamos 15 dias desde que você entrou na Asimov, mas vi que você ainda não realizou nenhuma atividade na nossa plataforma. O que aconteceu? Tá com alguma dificuldade?

Lembrando que estou aqui para te acompanhar durante o seu processo de aprendizado, ok?

Caso encontre qualquer dificuldade, pode me chamar.
```

### Mensagem final do funil

> **Fluxo:** Verifica se o aluno emitiu o primeiro certificado no hub ou concluiu o primeiro curso ou projeto.
>
> - ✅ **Sim** → Mover card para a base do **funil de ongoing** e disparar mensagem.
> - ❌ **Não** → Continuar no funil de onboarding. Aguardar +30 dias; se o aluno mantiver inativo → mover card para a base do **funil de desengajamento** + disparo da mensagem de recuperação do aluno + pesquisa.

#### Aluno NÃO concluiu nenhum projeto ou curso (D30)

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_onboarding_mensagem_final_d30_sem_conclusao`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

> Aluno não concluiu nenhum projeto ou curso, não emitiu nenhum certificado após 30 dias da compra (D30) → aguardar +30 dias e disparar a seguinte mensagem:

**Mensagem:**
```markdown
Opa, [Nome do Aluno], tudo bem?

Vi que desde que você adquiriu acesso à nossa plataforma você ainda não realizou nenhuma atividade. O que aconteceu? Tá com alguma dificuldade?

Lembrando que estou aqui para te acompanhar durante o seu processo de aprendizado, ok?

Caso encontre qualquer dificuldade, pode me chamar.
```

#### Aluno emitiu qualquer certificado durante o funil

> A partir do momento em que o aluno emite qualquer certificado ou conclui qualquer curso ou projeto, ele deve ser movido para o **funil de ONGOING** e seguir a sequência de mensagens descritas a seguir.

## Copies do funil de ONGOING

### Mensagem 1

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_ongoing_mensagem_1_primeira_conclusao`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

> Enviada assim que qualquer aluno emite o seu **PRIMEIRO certificado** ou **CONCLUI** o seu primeiro curso ou projeto desde que comprou qualquer um dos nossos produtos (formação, trilha anual ou vitalício).

> **Fluxo:** Disparo da mensagem de início de ongoing → aluno pode pedir ajuda, mas será atendimento humano no mesmo agente atribuido.

**Mensagem:**
```markdown
Opa, [Nome do Aluno]!

Vi que você concluiu seu primeiro curso ou projeto na nossa plataforma. Boa! Continue assim!

A partir de agora irei passar por aqui periodicamente para checar se você precisa de algo, ok?

Caso encontre qualquer dificuldade, pode me chamar.
```

### Mensagem padrão de follow up

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_ongoing_mensagem_padrao_follow_up`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

> Depois do citado acima, o aluno ficará recebendo uma mensagem de follow up **a cada 30 dias**. A automação deve se alimentar da atividade do aluno na plataforma. A partir do momento que o aluno ficar **mais de 60 dias inativo**, ele passará para o **funil de DESENGAJAMENTO E RECUPERAÇÃO**.

**Mensagem:**
```markdown
Opa, [Nome do Aluno]!

Passando pra checar se tá tudo bem por aí nos seus estudos. Tá com alguma dúvida ou precisando de apoio?

Lembrando que você pode sempre me chamar aqui nesse chat que estou à disposição para te atender, beleza?
```

## Copies do funil de DESENGAJAMENTO E RECUPERAÇÃO

### Mensagem 1

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_desengajamento_mensagem_1_recuperacao`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

> Qualquer aluno que ficar **inativo por mais de 60 dias** cai nesse funil e recebe essa mensagem. Depois de receber a primeira vez, essa mesma mensagem deve ser disparada **a cada 30 dias**. Se depois de **3 tentativas** o aluno permanecer inativo na plataforma → espaçar disparo para **a cada 60 dias**.

> **Fluxo:** Todo aluno desengajado do hub há mais de 60 dias cai na base do funil → disparo da mensagem de recuperação + pesquisa → dai para frente o aluno pede ajuda ou segue normalmente, e o analista de CS atribuido atende.

**Mensagem:**
```markdown
O que precisa acontecer para você voltar?

Vi que você não realiza nenhuma atividade na nossa plataforma há um certo tempo, mas gostaríamos de te trazer de volta à ativa. Topa ajudar respondendo nossa pesquisa para entendermos como podemos te ajudar a engajar novamente nos seus estudos? É bem curtinha e vai nos ajudar a manter nossa plataforma sempre em melhoria.

🔗 [link da pesquisa que ainda vai ser construída]
```

> **Aluno ficou ativo novamente?** → Mover para o **funil de ongoing** → aguardar 3 dias e seguir com o fluxo de follow up de lá.

## Copies do funil de REEMBOLSO E CANCELAMENTO

### Mensagem de documentacao interna do pedido de reembolso

**Cadastro na Meta:**
- **Nome do template:** `cs_danizia_reembolso_documentacao_interna_pedido`
- **Categoria:** Marketing
- **Idioma:** Português (Brasil)

> **Status atual:** manter apenas documentada para a **V2**. Na V1, o Funil 4 nao dispara mensagem automatica; ele apenas posiciona card/tag para tratativa humana.

> **Fluxo:** disparar somente quando o aluno solicitar **reembolso direto pela Hotmart**, sem falar com a equipe antes.

> **Nao disparar** esta mensagem para:
> - pedidos vindos manualmente pelo suporte
> - transferencias internas para o funil 4
> - pedidos de cancelamento que nao sejam um pedido formal de reembolso na Hotmart

**Mensagem:**
```json
Olá! Vimos que você deu entrada em um pedido de reembolso, seguiremos com o seu pedido sem nenhum tipo de impeditivo conforme as regras dos nossos termos de uso, mas apenas para nível de documentação interna em melhorias, qual seria o seu motivo?
```

**Regra de disparo:**
- a mensagem deve sair pela caixa de entrada do CS
- se o aluno ja teve atendimento anterior no CS, a mensagem deve sair pelo mesmo analista
- se o aluno ainda nao passou pelo CS, a distribuicao pode ser aleatoria
- depois do disparo, o tratamento continua humano
