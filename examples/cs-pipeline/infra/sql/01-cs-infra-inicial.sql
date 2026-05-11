BEGIN;

-- Base minima da infraestrutura atual.
--
-- O projeto em producao usa hoje apenas:
-- 1. cs_eventos_processados -> idempotencia + auditoria do payload bruto
-- 2. cs_agenda_marcos      -> fila logica dos marcos diarios
--
-- Contrato atual de tipo_evento aceito pela automacao:
-- - onboarding_d0
-- - onboarding_d3
-- - onboarding_d7
-- - onboarding_d15
-- - onboarding_d30
-- - onboarding_d60
-- - ongoing_entrada
-- - ongoing_30d
-- - recuperacao_entrada
-- - recuperacao_30d
-- - reembolso_entrada
--
-- Sempre que surgir um novo tipo_evento, atualizar em conjunto:
-- 1. as validacoes nos workflows
-- 2. o dispatcher
-- 3. as constraints SQL abaixo

CREATE TABLE IF NOT EXISTS public.cs_eventos_processados (
    evento_id uuid PRIMARY KEY,
    email text NOT NULL,
    origem text NOT NULL,
    tipo_evento text NOT NULL,
    payload_original jsonb NOT NULL DEFAULT '{}'::jsonb,
    criado_em timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT cs_eventos_processados_tipo_evento_check CHECK (
        tipo_evento IN (
            'onboarding_d0',
            'onboarding_d3',
            'onboarding_d7',
            'onboarding_d15',
            'onboarding_d30',
            'onboarding_d60',
            'ongoing_entrada',
            'ongoing_30d',
            'recuperacao_entrada',
            'recuperacao_30d',
            'reembolso_entrada'
        )
    )
);

CREATE TABLE IF NOT EXISTS public.cs_agenda_marcos (
    id bigserial PRIMARY KEY,
    evento_id uuid NOT NULL,
    email text NOT NULL,
    tipo_evento text NOT NULL,
    disparar_em date NOT NULL,
    status text NOT NULL DEFAULT 'pendente',
    tentativas integer NOT NULL DEFAULT 0,
    payload_evento jsonb NOT NULL DEFAULT '{}'::jsonb,
    publicado_em timestamptz NULL,
    ultimo_erro text NULL,
    criado_em timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT cs_agenda_marcos_tipo_evento_check CHECK (
        tipo_evento IN (
            'onboarding_d0',
            'onboarding_d3',
            'onboarding_d7',
            'onboarding_d15',
            'onboarding_d30',
            'onboarding_d60',
            'ongoing_entrada',
            'ongoing_30d',
            'recuperacao_entrada',
            'recuperacao_30d',
            'reembolso_entrada'
        )
    ),
    CONSTRAINT cs_agenda_marcos_status_check CHECK (status IN ('pendente', 'publicado', 'erro')),
    CONSTRAINT cs_agenda_marcos_tentativas_check CHECK (tentativas >= 0)
);

-- O scheduler consulta assim:
--   WHERE status = 'pendente'
--     AND disparar_em <= CURRENT_DATE
--
-- Este indice permite o Postgres localizar primeiro os pendentes e,
-- dentro deles, navegar pela data sem precisar varrer a tabela inteira.
CREATE INDEX IF NOT EXISTS idx_cs_agenda_marcos_status_disparar_em
    ON public.cs_agenda_marcos (status, disparar_em);

-- Garante que o mesmo evento nao agenda duas vezes o mesmo tipo_evento
-- para o mesmo dia. Sem isso, um reprocessamento ou duplicidade de fluxo
-- poderia criar dois registros identicos na agenda.
CREATE UNIQUE INDEX IF NOT EXISTS uq_cs_agenda_marcos_evento_tipo_data
    ON public.cs_agenda_marcos (evento_id, tipo_evento, disparar_em);

COMMENT ON TABLE public.cs_eventos_processados IS
'Ingress de eventos externos. Usada para idempotencia por evento_id e para auditoria do payload bruto recebido.';

COMMENT ON COLUMN public.cs_eventos_processados.evento_id IS
'UUID do evento recebido. Chave primaria e chave de idempotencia.';

COMMENT ON COLUMN public.cs_eventos_processados.email IS
'Email normalizado usado no contrato interno e no suporte operacional.';

COMMENT ON COLUMN public.cs_eventos_processados.origem IS
'Origem funcional do evento. Exemplos atuais: hotmart_purchase_approved, hotmart_cancelamento_origem_desconhecida, hotmart_reembolso_origem_desconhecida. Campo extensivel por contrato.';

COMMENT ON COLUMN public.cs_eventos_processados.tipo_evento IS
'Contrato interno do evento. Valores aceitos: onboarding_d0, onboarding_d3, onboarding_d7, onboarding_d15, onboarding_d30, onboarding_d60, ongoing_entrada, ongoing_30d, recuperacao_entrada, recuperacao_30d, reembolso_entrada.';

COMMENT ON COLUMN public.cs_eventos_processados.payload_original IS
'Payload bruto recebido do sistema externo. Mantido para auditoria e rastreio, nao para circular no workflow.';

COMMENT ON COLUMN public.cs_eventos_processados.criado_em IS
'Timestamp de gravacao no banco. Default: now().';

COMMENT ON TABLE public.cs_agenda_marcos IS
'Fila logica diaria dos marcos futuros. O scheduler le daqui, publica na fila unica e atualiza status e tentativas.';

COMMENT ON COLUMN public.cs_agenda_marcos.id IS
'Identificador tecnico do registro da agenda.';

COMMENT ON COLUMN public.cs_agenda_marcos.evento_id IS
'Evento que originou este marco. Permite rastrear a agenda de volta ao ingress.';

COMMENT ON COLUMN public.cs_agenda_marcos.email IS
'Email do aluno para apoio operacional e filtros simples.';

COMMENT ON COLUMN public.cs_agenda_marcos.tipo_evento IS
'Tipo de marco que o scheduler vai republicar. Valores aceitos: onboarding_d0, onboarding_d3, onboarding_d7, onboarding_d15, onboarding_d30, onboarding_d60, ongoing_entrada, ongoing_30d, recuperacao_entrada, recuperacao_30d, reembolso_entrada.';

COMMENT ON COLUMN public.cs_agenda_marcos.disparar_em IS
'Data em que o scheduler pode publicar este marco.';

COMMENT ON COLUMN public.cs_agenda_marcos.status IS
'Valores aceitos: pendente, publicado, erro. Default: pendente. pendente = aguardando scheduler; publicado = enviado para a fila; erro = falha controlada que exige revisao ou reprocessamento.';

COMMENT ON COLUMN public.cs_agenda_marcos.tentativas IS
'Contador de tentativas do scheduler. Default: 0. Incrementa quando publica ou quando marca erro controlado.';

COMMENT ON COLUMN public.cs_agenda_marcos.payload_evento IS
'Contexto minimo para republicacao. Uso atual: nome e origem. Em testes pode carregar ambiente = teste.';

COMMENT ON COLUMN public.cs_agenda_marcos.publicado_em IS
'Timestamp do momento em que o scheduler publicou o marco com sucesso.';

COMMENT ON COLUMN public.cs_agenda_marcos.ultimo_erro IS
'Ultimo motivo de erro controlado registrado pelo scheduler.';

COMMENT ON COLUMN public.cs_agenda_marcos.criado_em IS
'Timestamp de criacao do registro. Default: now().';

COMMENT ON INDEX public.idx_cs_agenda_marcos_status_disparar_em IS
'Indice principal do scheduler. Otimiza a busca por registros pendentes vencidos por data.';

COMMENT ON INDEX public.uq_cs_agenda_marcos_evento_tipo_data IS
'Impede duplicar o mesmo marco do mesmo evento no mesmo dia.';

COMMIT;
