BEGIN;

SELECT to_regclass('public.cs_eventos_processados') AS tabela_cs_eventos_processados;
SELECT to_regclass('public.cs_agenda_marcos') AS tabela_cs_agenda_marcos;

SELECT
    table_name,
    column_name,
    data_type
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name IN ('cs_eventos_processados', 'cs_agenda_marcos')
ORDER BY table_name, ordinal_position;

SELECT
    schemaname,
    tablename,
    indexname
FROM pg_indexes
WHERE schemaname = 'public'
  AND tablename IN ('cs_eventos_processados', 'cs_agenda_marcos')
ORDER BY tablename, indexname;

SELECT
    conrelid::regclass AS tabela,
    conname AS constraint_name,
    pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid IN ('public.cs_eventos_processados'::regclass, 'public.cs_agenda_marcos'::regclass)
ORDER BY conrelid::regclass::text, conname;

INSERT INTO public.cs_eventos_processados (
    evento_id,
    email,
    origem,
    tipo_evento,
    payload_original
)
VALUES (
    '00000000-0000-4000-8000-000000000001'::uuid,
    'teste.cs+infra@asimov.academy',
    'validacao_manual',
    'onboarding_d0',
    '{"ambiente":"teste","workflow":"validacao_sql"}'::jsonb
)
ON CONFLICT (evento_id) DO NOTHING;

INSERT INTO public.cs_agenda_marcos (
    evento_id,
    email,
    tipo_evento,
    disparar_em,
    status,
    tentativas,
    payload_evento
)
VALUES (
    '00000000-0000-4000-8000-000000000001'::uuid,
    'teste.cs+infra@asimov.academy',
    'onboarding_d3',
    CURRENT_DATE,
    'pendente',
    0,
    '{"ambiente":"teste","nome":"Teste Infra"}'::jsonb
)
ON CONFLICT (evento_id, tipo_evento, disparar_em) DO NOTHING;

SELECT
    'cs_eventos_processados' AS tabela,
    COUNT(*)::int AS total
FROM public.cs_eventos_processados
WHERE email = 'teste.cs+infra@asimov.academy';

SELECT
    'cs_agenda_marcos' AS tabela,
    COUNT(*)::int AS total
FROM public.cs_agenda_marcos
WHERE email = 'teste.cs+infra@asimov.academy';

UPDATE public.cs_agenda_marcos
SET status = 'erro',
    tentativas = tentativas + 1,
    ultimo_erro = 'falha_controlada_validacao'
WHERE email = 'teste.cs+infra@asimov.academy'
  AND tipo_evento = 'onboarding_d3';

SELECT
    id,
    email,
    tipo_evento,
    status,
    tentativas,
    ultimo_erro
FROM public.cs_agenda_marcos
WHERE email = 'teste.cs+infra@asimov.academy'
ORDER BY id DESC
LIMIT 1;

ROLLBACK;
