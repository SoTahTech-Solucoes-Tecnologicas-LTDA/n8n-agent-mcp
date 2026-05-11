-- Tabela para controle de round-robin de agentes CS no Chatwoot
-- Funil de Reembolso/Cancelamento fica com Danile Nobre (ID a confirmar).
--

CREATE TABLE IF NOT EXISTS public.cs_agente_round_robin (
    id      SERIAL PRIMARY KEY,
    ultimo_agente_id INTEGER NOT NULL DEFAULT 17,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Inserir linha inicial (executar apenas uma vez)
INSERT INTO public.cs_agente_round_robin (id, ultimo_agente_id)
VALUES (1, 17)
ON CONFLICT (id) DO NOTHING;

-- Função auxiliar: retorna o próximo agente e atualiza o estado
CREATE OR REPLACE FUNCTION cs_get_next_agente()
RETURNS INTEGER AS $$
DECLARE
    v_current INTEGER;
    v_next    INTEGER;
BEGIN
    SELECT ultimo_agente_id
      INTO v_current
      FROM public.cs_agente_round_robin
     WHERE id = 1
       FOR UPDATE;

    v_next := CASE WHEN v_current = 17 THEN 18 ELSE 17 END;

    UPDATE public.cs_agente_round_robin
       SET ultimo_agente_id = v_next,
           updated_at = NOW()
     WHERE id = 1;

    RETURN v_next;
END;
$$ LANGUAGE plpgsql;
