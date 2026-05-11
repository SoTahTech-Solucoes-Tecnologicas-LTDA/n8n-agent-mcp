BEGIN;

CREATE TABLE IF NOT EXISTS public.cs_funil3_tentativas (
    id bigserial PRIMARY KEY,
    evento_id uuid NOT NULL,
    email text NOT NULL,
    tentativa integer NOT NULL,
    tipo_evento text NOT NULL,
    origem text NULL,
    referencia_agenda_id bigint NULL REFERENCES public.cs_agenda_marcos(id) ON DELETE SET NULL,
    status text NOT NULL DEFAULT 'iniciado',
    reengajado boolean NULL,
    conversation_id text NULL,
    deal_id text NULL,
    proximo_disparo_em date NULL,
    detalhes jsonb NOT NULL DEFAULT '{}'::jsonb,
    ultimo_erro text NULL,
    criado_em timestamptz NOT NULL DEFAULT now(),
    atualizado_em timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT cs_funil3_tentativas_tentativa_check CHECK (tentativa BETWEEN 1 AND 3),
    CONSTRAINT cs_funil3_tentativas_tipo_evento_check CHECK (
        tipo_evento IN ('recuperacao_entrada', 'recuperacao_30d')
    ),
    CONSTRAINT cs_funil3_tentativas_status_check CHECK (
        status IN (
            'iniciado',
            'mensagem_enviada',
            'recuperado',
            'proxima_tentativa_agendada',
            'alunos_perdidos',
            'erro'
        )
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_cs_funil3_tentativas_evento_tentativa
    ON public.cs_funil3_tentativas (evento_id, tentativa);

CREATE INDEX IF NOT EXISTS idx_cs_funil3_tentativas_email_status
    ON public.cs_funil3_tentativas (email, status);

COMMENT ON TABLE public.cs_funil3_tentativas IS
'Log e trava idempotente das tentativas do Funil 3. Impede disparo duplicado por reprocessamento e registra resultado operacional.';

COMMENT ON COLUMN public.cs_funil3_tentativas.evento_id IS
'Evento original que levou o aluno ao Funil 3.';

COMMENT ON COLUMN public.cs_funil3_tentativas.tentativa IS
'Numero da tentativa principal de recuperacao. Valores aceitos na V1: 1, 2 e 3.';

COMMENT ON COLUMN public.cs_funil3_tentativas.status IS
'Estado operacional da tentativa: iniciado, mensagem_enviada, recuperado, proxima_tentativa_agendada, alunos_perdidos ou erro.';

COMMENT ON INDEX public.uq_cs_funil3_tentativas_evento_tentativa IS
'Trava idempotente que impede repetir a mesma tentativa do mesmo evento.';

COMMIT;
