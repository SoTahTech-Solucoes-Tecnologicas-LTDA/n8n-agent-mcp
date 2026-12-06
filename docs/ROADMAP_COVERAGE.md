# Cobertura do roadmap de instalação, bootstrap e API/MCP

Este mapa cobre cada critério de aceite das issues #1–#19. As referências abaixo são código, testes e documentos versionados. Os testes usam fixtures sanitizadas e HTTP loopback; não certificam um serviço n8n real, sua licença ou versão inteira. A investigação histórica em 2.50.6 permanece separada em `REFAC_PASTAS_TAGS.md`.

Classes: **A** já atendido na base; **O** implementado e validado offline; **E** implementado com validação externa exigida pelo critério pendente; **B** bloqueado por integração/evidência final descrita. As pendências externas estão discriminadas ao final; nenhuma implementação viável foi adiada por essa classificação. Este registro é uma auditoria técnica, sem alterar checklists ou declarar aceite pelo mantenedor.

## Validação desta revisão

Snapshot de código validado: `3909eee`; as alterações posteriores registram a auditoria e seus resultados na documentação. A suíte completa passou com **652 testes**; uma execução independente repetiu **652 passed in 15.28s**. Compilação, build limpo de wheel/sdist e `git diff --check` passaram. A distribuição sdist contém scripts/docs/testes, e o wheel contém os assets ocultos de plugin/MCP e SKILL.md.

O wheel foi instalado em venv novo no Linux/Python 3.11.14, com HOME/XDG novos e consumidor fora do checkout. O smoke versionado `scripts/smoke_installed_wheel.py` passou: imports isolados `python -I` em site-packages, entrypoints, quatro formatos de cliente, setup de repo existente/retomada, doctor, assets, MCP local com 47 ferramentas e guards de sessão; o bridge nativo foi exercitado somente por HTTP loopback.

Com esse mesmo wheel, Gemini CLI 0.40.1 executou descoberta real (`skills list`) e exibiu `n8n-agent [Enabled]` após instalação→setup local-only em repo existente→registro de skill pessoal no HOME temporário. README/configuração alheia foram preservados. A pasta de projeto continuou sem trust; a descoberta veio da skill pessoal. Não foram usados modelo, API de modelo ou n8n live. Os procedimentos e limites estão em `VALIDATION.md`, `COMPATIBILITY.md`, `SETUP.md` e `REGISTRO_CLIENTES.md`.

## #1 — base

**A**: `227cd92` contém gateway `cloud api`/`n8n_cloud_api`, PATCH, root inicializado, `--write`, sensitive guard, scope e destino de pull. Os testes de `tests/test_n8n_agent_cli.py` preservam a base; a feature evolui o registro portátil para `args=[mcp, --project-id, ID]`, validando o projeto encontrado pelo cwd/ancestrais; o assert antigo foi substituído por verificação desses argumentos. Não duplicar esta implementação no roadmap.

## #2 — bug: corrigir frontmatter YAML da skill e validar sua descoberta

Fontes inspecionadas: `tools/n8n_project/registration.py; plugins/n8n-agent-mcp/skills/n8n-agent/SKILL.md; docs/REGISTRO_CLIENTES.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Todos os SKILL.md distribuídos têm YAML válido e descrição reconhecível. | **O** | test_registration.py::test_real_skill_yaml_and_old_description_regression; asset real validado por PyYAML, descrição antiga rejeitada. |
| C2. A skill instalada em um diretório aceito pelo cliente aparece no mecanismo de descoberta. | **O** | `docs/REGISTRO_CLIENTES.md` registra o smoke real de descoberta Gemini com skill pessoal e HOME isolado. Satisfaz pelo menos um cliente; descoberta real Codex/Claude/Copilot permanece externa. |
| C3. A validação falha com a descrição antiga e passa com a correção. | **O** | test_registration.py::test_real_skill_yaml_and_old_description_regression. |
| C4. Documentação distingue CLI, skill, plugin e servidor MCP. | **O** | docs/REGISTRO_CLIENTES.md, primeiros parágrafos distinguem as quatro camadas e ausência de hook automático. |

## #3 — feat: instalar skills e registrar MCP por cliente com merge seguro

Fontes inspecionadas: `pyproject.toml; tools/n8n_project/registration.py; tools/n8n_agent/mcp_launcher.py; docs/REGISTRO_CLIENTES.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Wheel instalado em ambiente limpo inclui/acessa os assets necessários. | **O** | package-dir n8n_agent.assets aponta à fonte única plugins; package-data inclui SKILL.md, manifest e .mcp.json. `scripts/smoke_installed_wheel.py` exige assets do wheel instalado fora do checkout; smoke do wheel final passou conforme registro acima; repita após qualquer mudança de produto. |
| C2. Registro idempotente preserva configurações preexistentes e não adiciona segredos. | **O** | test_registration.py::test_merge_idempotent_plan_and_identity (quatro clientes/escopos), test_plan_output_never_leaks_existing_server_secrets, test_conflict_and_replace_preserves_other_skill. |
| C3. Pelo menos Codex, Claude e Gemini têm exemplos e smoke tests de seus formatos. | **O** | test_registration.py parametriza Codex TOML e Claude/Gemini/Copilot JSON; exemplos e caminhos em docs/REGISTRO_CLIENTES.md. Smoke de formato não comprova ativação do cliente. |
| C4. Um projeto movido/clonado segue funcional com configuração de projeto; registro global não opera silenciosamente em outro repo. | **O** | test_registration.py::test_project_can_move_and_personal_root_is_bound: root portátil por projeto e root absoluto pessoal + project-id; mcp_launcher valida identidade local. |
| C5. A ferramenta informa quando o cliente precisa recarregar/aprovar o servidor. | **O** | Saída e docs instruem recarregar/aprovar e confirmar descoberta; nenhum trust automático. |

## #4 — feat: descobrir capacidades da API e ampliar o gateway cloud api

Fontes inspecionadas: `tools/n8n_cloud/api.py; tools/common/capabilities.py; tools/common/pagination.py; docs/API_CAPABILITIES.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Discovery e Data Tables passam pelo gateway conforme a política de acesso. | **O** | test_capabilities_pagination.py::test_gateway_allowlist_and_sensitive_guard; discovery/data-tables permitidos; métodos mutáveis/sensíveis continuam exigindo intenção. |
| C2. Paginação funciona com cursor e skip/take, sem apresentar primeira página como catálogo completo. | **O** | test_cursor_pages_preserve_params_and_stop_at_null; test_folders_offset_contract_and_changing_count; test_cap_and_failed_first_page_preserve_continuation; test_single_page_does_not_claim_completeness_and_redacts. |
| C3. Instância antiga sem discovery recebe diagnóstico/fallback útil. | **O** | test_discovery_status_does_not_echo_body (401/403/404), fallback conservative/unsupported; spec.info.version não usado como versão instalada. |
| C4. Testes cobrem 401/403/404, caminhos e corpos inválidos, isolamento de arquivos, redaction e allowlist. | **O** | test_gateway_rejects_path_confusion, test_gateway_body_guards_and_no_echo, test_gateway_schema_external_refs_never_fetch, test_gateway_credential_response_suppresses_arbitrary_values, guards antes da rede. |
| C5. Help/documentação explicam os limites reais e a opção de API genérica continua disponível. | **O** | Help inclui max-pages/pagination-mode/refresh-discovery; docs/API_CAPABILITIES.md registra limites e gateway genérico. |

## #5 — feat: adicionar doctor para instalação, root, API e identidade REST/MCP

Fontes inspecionadas: `tools/n8n_project/doctor.py; tools/common/native_mcp.py; docs/DOCTOR.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Detecta instalação antiga e root incorreto com ação concreta de correção. | **O** | test_native_mcp_doctor.py::test_local_handshake_invalid_output_timeout_and_divergent_install; test_doctor_invalid_root_identity_and_local_only. Relatório compara executáveis/tools/origem e oferece correção. |
| C2. Detecta projetos REST/MCP diferentes antes de reutilizar IDs ou executar escrita cruzada. | **O** | test_identity_requires_actor_bound_evidence_and_compares_every_field; test_personal_alias_evidence_and_context_mismatch_without_claiming_same_account; NativeMCPClient bloqueia cruzamento sem prova. Igualdade de host não prova ator. |
| C3. Falta de MCP nativo não impede operações REST suportadas. | **O** | test_doctor_rest_remains_available_when_optional_native_forbidden; REST e native separados na saída. |
| C4. Não altera configurações globais da instância nem instala/reinstala pacotes automaticamente. | **O** | diagnose somente inspeciona processos/config/REST/MCP quando solicitado; não chama installer, enable global ou pacote community. |
| C5. Saída e erros não exibem tokens; checks online respeitam local-only e intenção explícita. | **O** | test_doctor_offline_real_handshake_and_no_secrets; test_native_status_errors_never_echo_auth_or_body; session guards e assert_cloud_allowed precedem checks remotos. |
| C6. Tests com instalações divergentes, handshake inválido, contas diferentes e ausência de permissão para verificar identidade. | **O** | test_local_handshake_invalid_output_timeout_and_divergent_install; test_native_invalid_handshake_and_incomplete_catalogue; testes de ator/permission/unverified. |

## #6 — feat: criar project setup interativo e retomável preservando project init

Fontes inspecionadas: `Implementação de setup integrada: tools/n8n_project/setup.py; tests/test_project_setup.py; CLI/MCP dispatch`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. `project init` segue funcionando com comportamento compatível. | **O** | test_n8n_agent_cli.py::test_project_init_and_scope_show e init preservado; setup utiliza init só se configuração ausente. |
| C2. Setup em repo existente é idempotente e retomável; cancelar uma etapa não exige `--force` nem perde o que já existia. | **O** | test_cancel_and_resume_without_force; test_local_only_prepares_and_preserves_files_and_two_clients; test_unknown_post_checkpoint_prevents_blind_retry; test_remote_journal_cannot_reuse_ids_or_authorization_on_another_connection. |
| C3. Modo não interativo permite stdin/env/config, com erro acionável quando faltam campos. | **O** | test_inline_key_rejected_and_stdin_json_supported; test_real_cli_dry_run_json_and_missing_fields_do_not_prompt. Parser suporta config, stdin e env/store com erro acionável. |
| C4. Não grava chaves, valores de credenciais ou tokens nos arquivos versionados/logs/linha de comando. | **O** | test_success_connected_secret_absence_and_profile_isolation; test_json_secret_config_must_be_private_and_outside_repo; test_personal_credential_store_must_remain_outside_repository; input oculto e journal sem valores. |
| C5. Escolher local-only prepara o projeto sem chamadas remotas. | **O** | test_connected_never_disables_local_only; test_dry_run_zero_write_and_network; REST/native adiados explicitamente. |
| C6. Caminhos de sucesso, cancelamento, URL com subpath, falha de auth, licença limitada e dois agentes têm validação. | **O** | `tests/test_project_setup.py` cobre cancelamento, subpath, auth, 403/personal, dois adapters, conexão trocada e retomada. Licença real e ativação cliente continuam externas. |
| C7. Quickstart e help conduzem ao setup e explicam que apenas habilitar MCP no n8n não conecta o agente. | **O** | Help/alias start/MCP, docs/SETUP.md, README/QUICKSTART/GUIA em `0c7e5e2` conduzem ao setup e distinguem ativação n8n de conexão no cliente. |

## #7 — bug: separar payloads de leitura e escrita dos workflows no sync

Fontes inspecionadas: `tools/common/workflow_model.py; tools/common/sync_state.py; tools/n8n_cloud/workflow_write.py`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Pull → alteração local → diff → push funciona em fixture representativa de 2.50.6. | **O** | test_workflow_write_contracts.py::test_full_pull_edit_diff_push_publish_sequence usa fixture 2.50.6 com settings, activeVersion e nodeGroups. |
| C2. Settings vazio obrigatório é enviado; descrição nula é normalizada conforme operação. | **O** | test_read_canonical_and_write_dtos_are_distinct; canonical normaliza null/ausência e preserva settings={} no DTO. |
| C3. Mudança apenas em metadados de leitura não marca workflow como alterado. | **O** | test_metadata_hash_and_true_content_changes; test_metadata_only_changes_leave_structural_diff_empty. |
| C4. DTO create/update não envia campos readonly e preserva conteúdo gravável. | **O** | create/update DTOs distintos, READ_ONLY separado de WRITE_FIELDS; test_unsupported_extension_fails_loudly_and_schema_extension_is_preserved. pinData/staticData são preservados remotamente se omitidos localmente. |
| C5. Fixtures/testes cobrem casos acima, versões sem campos novos e preservação de parâmetros de nodes desconhecidos. | **O** | Fixture com futureParameter/nodeGroups/read-only e fallback legado; test_canonical_diff_regressions.py garante que remoção de contêiner vazio desconhecido é diferença real. |
| C6. Sync state usa a mesma normalização canônica dos comparadores, sem mascarar diferenças reais. | **O** | workflow_hash e sync_content_hash usam canonical_workflow; test_operational_opt_in_and_explicit_local_edit_are_preserved e testes de mudanças reais. |

## #8 — bug: impedir republicação implícita no push e separar rascunho/publicação

Fontes inspecionadas: `tools/n8n_cloud/push.py; publish.py; workflow_write.py; docs/PUBLISH_PULL_PUSH_SEGURO.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Push sem intenção de publicação não troca a saída do webhook publicado em instância compatível. | **E** | test_full_pull_edit_diff_push_publish_sequence confirma v1 ativo/v2 draft/v3, publishIfActive=false; sem contrato seguro, bloqueia published inclusive com force. Não houve webhook real: critério remoto permanece pendente externo. |
| C2. Publicar versão escolhida e despublicar são ações explícitas com retorno verificável. | **O** | `publication` exige schema versionId para escolha e GET de reconciliação; `test_publication_scope.py` cobre seleção de origem, GET race e zero mutações fora da seleção; `test_publish_failure_after_save_is_partial_and_old_flag_is_explicit` cobre partial. |
| C3. Status/diff distinguem rascunho e versão publicada. | **O** | publication_status retorna draft_version_id/published_version_id/has_unpublished_changes; diff e status exibem essas informações. |
| C4. Falha após salvar rascunho é reportada como estado parcial, sem dizer que nada mudou. | **O** | test_save_error_reconciles_and_reports_partial; test_publish_capability_failure_after_save_still_reports_partial; sync state só avança com confirmação. |
| C5. Testes reproduzem a sequência v1/v2/v3 e cobrem fallback legado, falha de publicação e flags antigas. | **O** | test_full_pull_edit_diff_push_publish_sequence; test_legacy_published_draft_is_blocked_and_unpublished_is_safe; deprecated activate-after mantém efeito explícito + partial. |

## #9 — bug: corrigir payload, renderização, paginação e limite de nomes das tags

Fontes inspecionadas: `tools/n8n_cloud/tags.py; tests/test_cloud_tags.py; docs/TAGS.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Aplicar tag existente, nova e além da primeira página funciona. | **O** | `test_apply_paginated_existing_new_and_duplicate` usa tag além da primeira página e criação/associação; `test_publication_scope.py` valida seleção antes de criar tags acessórias ou associar. |
| C2. Texto de apply não quebra; create/list mantêm saída consistente. | **O** | test_render_shapes (text/json/toon), test_cli_failure_emits_state_and_nonzero, render de create/list/apply dedicados. |
| C3. Limpar associações envia array vazio; argumentos duplicados não criam tags duplicadas. | **O** | test_deduplicate_ids_and_clear_explicit: lista vazia para clear e deduplicação antes da associação. |
| C4. 24 caracteres é aceito e 25 é diagnosticado antes da chamada na versão testada. | **O** | test_create_24_and_wrapped_response; test_validate_before_client rejeita 25 antes da conexão. |
| C5. Erros remotos preservam contexto sem concluir que todo 409 é duplicação. | **O** | test_partial_create_failure_preserves_confirmed_state_and_no_secret; test_failed_apply_reads_state_without_repeating_mutation; erro/status preservado sem inferir duplicação de todo409. |

## #10 — fix: controlar retries, concorrência e reconciliação de escritas parciais

Fontes inspecionadas: `tools/common/api.py; tools/n8n_cloud/workflow_write.py; tests/test_workflow_write_contracts.py`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Simulação de POST persistido seguido de 5xx não causa segunda criação silenciosa. | **O** | test_transport_never_retries_post_even_if_server_persisted; test_unknown_create_failure_does_not_write_local_id_or_retry; urllib também coberto. |
| C2. GET pode repetir de forma limitada; escritas seguem política documentada por operação. | **O** | test_transport_get_honors_bounded_retry_after_and_verbose_is_stderr; test_urllib_get_retries_bounded_but_post_500_never_repeats; mutações uma tentativa. |
| C3. Update concorrente conhecido é detectado sem sobrescrever silenciosamente a base. | **O** | test_known_concurrent_change_blocks_write_and_force_is_explicit; test_connection_identity_change_blocks_without_force; janela GET→PUT sem CAS documentada. |
| C4. 403/409 depois do save não é apresentado como rollback automático. | **O** | test_save_error_reconciles_and_reports_partial e test_reconciliation_denied_does_not_advance_sync_state explicitam saved/unknown; sem rollback alegado. |
| C5. Testes cobrem 429/Retry-After, timeout, 5xx, leitura de reconciliação negada e falha parcial de publicação. | **O** | test_transport_write_timeout_is_normalized_and_not_retried; GET Retry-After; publication failures/denied read cobertos. |

## #11 — feat: gerenciar projetos, pastas e organização de workflows pela API pública

Fontes inspecionadas: `tools/n8n_cloud/organization.py; organization_cli.py; tests/test_remote_organization_sync.py; docs/REMOTE_ORGANIZATION.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Hierarquia e movimentos são confirmados por leitura e teste isolado com verificação na UI. | **E** | test_folders_offset_tree_create_move_rename_and_readback; test_workflow_rename_and_root_move_are_verified_drafts_despite_put_omission confirmam leitura no servidor simulado. UI real ausente; team/cross-project não validados por ambiente/licença. |
| C2. Pastas/projetos de outras contas não são alterados ao resolver nomes ambíguos. | **O** | IDs explícitos e revalidação do detalhe; test_sync_folder_rename_profiles_hosts_and_projects_isolate_equal_names. `tests/test_remote_organization_sync.py` acrescenta guardas de origem de push/organization, inclusive force e corrida catálogo→GET; `test_publication_scope.py` cobre publish/activate/tags. |
| C3. Licença sem teamProjectsEnabled recebe fallback pessoal: GET/POST /projects retornaram 403 mesmo com todas as opções disponíveis da chave selecionadas. | **O** | test_projects_cursor_names_are_not_identity_and_403_fallback; 403 oferece personal só para pastas e não afirma causa de licença. K testa setup neste caminho. |
| C4. Limitações são explícitas: sem tags de pasta/DELETE público de tag anunciado; bulk por orquestração, não promessa de paridade total com UI. | **O** | docs/REMOTE_ORGANIZATION.md declara ausência de folder tags/DELETE tag/bulk nativo e necessidade de capacidades públicas. |
| C5. Testes cobrem raiz, subpastas, nome inválido (`/` recebeu 400), exclusão/transferência, paginação e resposta PUT incompleta. | **O** | test_folder_cycle_and_delete_policy_transfer_and_archive; test_invalid_folder_name_never_mutates; test_folders_offset_tree_create_move_rename_and_readback e PUT incompleto. |

## #12 — feat: sincronizar árvore remota de pastas e escopo por projeto/profile

Fontes inspecionadas: `tools/n8n_cloud/remote_sync.py; tools/common/remote_scope.py; docs/REMOTE_TREE_SYNC.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Workflow renomeado ou movido na UI mantém o ID e não gera segunda cópia no pull. | **O** | test_sync_plan_dry_run_and_pull_rename_move_keep_one_id; test_legacy_pull_keeps_existing_identity_on_rename_and_avoids_other_profile_path. UI é origem representada pela fixture, sem teste UI real. |
| C2. Projetos/profiles com nomes iguais ficam isolados. | **O** | test_sync_folder_rename_profiles_hosts_and_projects_isolate_equal_names; test_by_profile_honors_explicit_profile_over_active_and_environment. `tests/test_export_safety.py` cobre rejeição de ownership alheio em status/diff. |
| C3. Pastas aninhadas, raiz, filtros recursivos, arquivados e colisões têm testes. | **O** | test_remote_selectors_project_server_filter_folder_recursion_root_archived; test_sync_collisions_local_edits_and_partial_are_not_silenced; test_sync_archive_race_blocks_export. |
| C4. Scope vazio continua protegido e modo all exige intenção explícita nas operações em massa existentes. | **O** | test_sync_scope_exit_is_retained_and_empty_all_guards_survive; maybe_filter_by_scope e bulk guard preservados. |
| C5. Sync antigo continua funcional com migração documentada e sem necessidade de renomear todo o repo. | **O** | test_sync_legacy_state_migrates_only_exact_connection_and_preserves_other_profiles; test_legacy_layouts_and_operational_changes_do_not_false_diverge; migração documentada. |

## #13 — feat: oferecer CRUD de Data Tables, colunas e linhas com filtros e preview

Fontes inspecionadas: `tools/n8n_cloud/data_tables.py; tests/test_data_tables.py; docs/DATA_TABLES.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. CRUD e reorder funcionam com testes de contrato e fluxo isolado. | **O** | test_cli_mcp_integrated_fixture_flow_and_schema_export + test_column_reorder_and_type_guard exercitam CRUD/reorder via HTTP loopback. |
| C2. Update/upsert preview comprovadamente preserva dados; delete exige filtro ou comando clear explícito. | **O** | test_remote_preview_preserves_rows; test_mutation_filters_required_never_fall_back_to_clear; test_destructive_write_requires_explicit_confirmation. |
| C3. Não anuncia troca de tipo de coluna via PATCH nem paridade completa com MCP nativo. | **O** | column-update restringe campos a rename/index; test_column_reorder_and_type_guard e docs explicitam ausência de PATCH type/paridade universal. |
| C4. Schema pode ser exportado sem dados e reusado no bootstrap conforme capacidade. | **O** | versionable_schema retorna apenas name/columns e create_table_dto reutiliza esse schema; test_schema_roundtrip_preserves_order_without_operational_data. |
| C5. Documentação explica diferença REST/MCP: as 79 tools da sessão não cobriam todas as mutações REST de linhas. | **O** | docs/DATA_TABLES.md distingue REST e tools nativas; não presume cobertura por contagem de79. |

## #14 — feat: gerenciar credenciais remotas por schema sem expor valores secretos

Fontes inspecionadas: `tools/n8n_cloud/credentials.py; tests/test_cloud_credentials.py; docs/REMOTE_CREDENTIALS.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Create e partial update preservam campos omitidos e não exigem leitura secreta prévia. | **O** | test_create_no_read_permission_required_and_safe_reference; test_partial_update_omits_type_and_preserves_omitted_fields; nenhum GET secreto prévio. |
| C2. Falta de credential:read não é confundida com falha de todas as escritas. | **O** | test_discovery_read_scope_absent_does_not_block_advertised_write; test_forbidden_discovery_does_not_infer_all_writes_forbidden. |
| C3. Referência pode ser associada a node sem exportar data. | **O** | credential_reference retorna apenas id/name; test_remote_reference_can_be_applied_to_local_node_without_data; test_node_reference_and_examples_never_export_data. |
| C4. Tipo ausente/pacote quebrado recebe diagnóstico específico. | **O** | test_schema_missing_and_community_failed_load_stop_create; test_community_missing_and_installed_status; sem reinstalação automática. |
| C5. Redaction cobre saída, erro, corpo de request em logs e fixtures; só credenciais fictícias em testes. | **O** | test_safe_errors_and_output_formats; test_schema_never_echoes_defaults_or_response_extras; transport sem bodies em logs e fixtures sintéticas; arquivo secreto fora do root com modo seguro. OAuth real permanece externo. |

## #15 — feat: adicionar catálogo de nodes por instância com schemas e diagnóstico de community nodes

Fontes inspecionadas: `tools/n8n_nodes/catalog.py; schema.py; tests/test_node_catalog_scaffold.py; docs/NODE_CATALOG.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Busca/describe funcionam sem exigir que a IA conheça o JSON do node. | **O** | test_real_search_text_and_registry_tier_are_distinguished; get_node_types usa nodeIds objetos; schema TypeScript/JSON normalizado para scaffold. |
| C2. Resultado parcial é identificado como parcial; disponibilidade e versão têm fonte verificável. | **O** | list/search marcam partial, cache/fonte/proveniência/version authority; test_cached_search_never_claims_a_fresh_loaded_observation; registro disponível não equivale a instalado. |
| C3. MCP ausente tem fallback útil e instrução de Settings → Instance-level MCP → Connect, sem exigir habilitar o recurso para usar REST. | **O** | test_native_unavailable_has_toon_fallback_and_safe_diagnostic; test_local_only_blocks_real_native_bridge_before_network_and_toon_fallback; docs instruem Connect sem impor native ao REST. |
| C4. Testes cobrem cache, identidade divergente, pacote quebrado/recarregado e falso positivo de validator. | **O** | test_native_cache_auth_version_ttl_refresh_and_package_reload; test_absent_or_broken_node_does_not_trust_false_positive_validator; native identity tests. Snapshot/parser subset falha fechado. |

## #16 — feat: gerar nodes a partir do catálogo e expor edição estrutural no MCP local

Fontes inspecionadas: `tools/n8n_nodes/scaffold.py; tools/n8n_local/*; tools/mcp_server.py; tests/test_node_catalog_scaffold.py`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Seleção gera node válido com UUID e nome sem colisão, versão/defaults corretos. | **O** | test_snapshot_scaffold_dry_run_defaults_names_refs_and_conditionals e test_typescript_defaults_required_conditions_nested_and_version_authority: UUID, nome único, defaults condicionais, pendências obrigatórias. |
| C2. Alteração permanece local até push explícito; dry-run não modifica arquivo. | **O** | test_snapshot_scaffold_dry_run_defaults_names_refs_and_conditionals; edição local só com apply; push é separado. |
| C3. Manual Trigger → Globals → HTTP Request pode ser montado pelo catálogo sem JSON inteiro manual. | **O** | test_manual_globals_http_graph_via_existing_editors_preserves_nodes; `scripts/smoke_installed_wheel.py` usa fixture textual HTTP e monta/conecta os três nodes. Execução n8n não reivindicada. |
| C4. Community package ausente e validador que aceita tipo inventado não resultam em falsa prontidão. | **O** | test_absent_or_broken_node_does_not_trust_false_positive_validator; test_missing_required_stays_draft_even_when_native_validator_says_valid; readiness.execution=not_validated. |
| C5. Tests cobrem variantes, parâmetros condicionais, credenciais por referência, add/connect/remove e preservação dos nodes existentes. | **O** | test_discriminator_variants_never_choose_unrequested_business_branch; conditional/default/credential tests; test_structural_mcp_tools_apply_and_error_does_not_kill_session; wrappers add/connect/remove/format presentes. |

## #17 — feat: executar workflows e consultar histórico, versões e dependências

Fontes inspecionadas: `tools/n8n_cloud/lifecycle.py; tools/common/execution_model.py; dependencies.py; docs/LIFECYCLE.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Execução Manual Trigger é possível com contrato suportado e tem status/erro verificável. | **O** | test_async_manual_run_uses_contract_and_safe_observations; test_real_http_cli_and_mcp_use_same_implementation; run requer executionId, contrato e intenção explícita. Runtime real desta feature não exercitado. |
| C2. Versões editada/publicada são distintas na apresentação e no rollback. | **O** | test_history_and_version_distinguish_draft_and_published; test_draft_rollback_preserves_workflow_identity_empty_settings_and_live_version; test_missing_historical_settings_preserves_nonempty_current_settings. |
| C3. Dependência não acessível é uma pendência explícita, não ausência silenciosa. | **O** | test_dependency_inaccessible_and_missing_metadata_are_pending; test_invalid_dependency_reference_does_not_claim_complete; collect_dependencies não transforma inaccessible em vazio. |
| C4. Testes cobrem execução assíncrona/erro/timeout, capacidade ausente, estados novos e escolha de versão. | **O** | test_http_execution_error_and_timeout_keep_execution_id; test_cancel_before_observation_is_local_only; test_run_refuses_absent_or_unknown_capability; test_error_and_new_terminal_states_remain_observable; versões inválidas bloqueadas. |
| C5. Guia corrige as instruções históricas e explica que executar workflow pode produzir efeitos nos serviços conectados. | **O** | docs/LIFECYCLE.md e guia principal corrigem Manual Trigger; run pode afetar serviços, usa head salvo, cancelamento somente do acompanhamento local. |

## #18 — fix: adicionar regressões de contrato e smoke tests dos artefatos instalados

Fontes inspecionadas: `Validação de artefatos: scripts/smoke_installed_wheel.py; live_validation_inventory.py; .github/workflows/ci.yml; docs/VALIDATION.md; COMPATIBILITY.md`.

| Critério | Classe | Evidência e limite |
| --- | --- | --- |
| C1. Testes offline detectam as regressões reais sem rede ou segredos. | **O** | `tests/test_workflow_write_contracts.py`, `test_cloud_tags.py`, `test_capabilities_pagination.py` e suites dedicadas cobrem fixtures/discovery/legado/save/tags/retries/paginação/HTTP loopback sem n8n pessoal. |
| C2. O artefato instalado é validado além do código-fonte. | **O** | `scripts/smoke_installed_wheel.py` e CI: wheel final instalado em venv/HOME/XDG novos, consumer externo, imports `python -I` em site-packages, ambos entrypoints, assets, registro dos 4 formatos, 47 ferramentas MCP, doctor e setup existente/retomada. SHA256 e ambiente registrados acima; sdist também inspecionado. |
| C3. Testes live nunca tocam recursos preexistentes nem presumem que REST/MCP são a mesma conta. | **O** | Não existe runner live automático; docs/VALIDATION.md define protocolo opt-in manual em destino descartável autorizado, identidade não presumida, IDs novos registrados. Não implica teste live executado. |
| C4. Falha ou cancelamento fornece inventário de fixtures para limpeza, distinguindo archive de delete. | **O** | test_live_validation_inventory.py passou no lote de testes; intent persistido antes de create, unknown reconciliação, archive continua cleanup candidate, deleted terminal; journal nunca remove remoto. |
| C5. Comandos reproduzíveis para teste/build estão documentados; resultados do ambiente pessoal são evidência, não requisito do CI. | **O** | docs/VALIDATION.md traz sync/test/build/smoke/diff-check e wheelhouse offline; COMPATIBILITY.md distingue contrato 2.50.6 de certificação de versão/licença. |

## #19 — tracking e encerramento

Os 17 itens do backlog desta issue remetem integralmente às análises #2–#18 acima. O tracking não acrescenta engine independente. Não marcar resolvidos critérios externos como se mocks ou investigação histórica provassem a feature atual.

| Critério de encerramento | Classe | Evidência e limite |
| --- | --- | --- |
| Issues vinculadas resolvidas ou adiamento justificado | **O** | Este mapa documenta adiamentos externos; manter os itens com limites descritos, sem alegar encerramento de validação externa. |
| Instalação limpa → setup em repo existente → descoberta no agente | **O** | Mesmo wheel final instalado em venv limpo; setup local-only em repo com README/configuração preexistentes preservados; registro da skill pessoal em HOME isolado e descoberta real Gemini CLI 0.40.1 `skills list`: Enabled. Descoberta dos demais clientes continua externa. |
| Save de rascunho e DTO sem readonly | **E** | Implementação e regressões offline atendidas (#7/#8); webhook publicado real continua pendente. |
| Capacidades/identidade/escopo/schema/dados/segredos | **O** | Guardas de capabilities/native identity e módulos dedicados; `test_publication_scope.py` cobre publish/activate/tags e efeitos acessórios, `test_export_safety.py` cobre export e ownership status/diff. Destinos novos explícitos e gateway genérico têm intenção própria, sem alegar ACL global. |
| Docs/help com comandos existentes e fallback/native opcional | **O** | `docs/SETUP.md`, Quickstart e guias por módulo mostram os comandos e limites; docs principais integradas em `0c7e5e2`. |
| Regressões e wheel; live opt-in isolado | **O** | 1275 testes completos (652 da entrega original, 227 das correções do review e 396 dos pedidos seguintes do mantenedor) e smoke do wheel final passaram, em Python 3.11 e 3.12. `scripts/live_validation_inventory.py` não chama API; `VALIDATION.md` define protocolo opt-in com recursos novos, identidade não presumida, intents/IDs e limpeza limitada à execução. |

## Correções do review de 05/12/2026

O review independente da PR reproduziu quatro falhas P2. Cada correção foi reproduzida primeiro no commit `053be72`, passou por teste de mutação (desfazer a correção faz os testes novos falharem) e por uma verificação adversarial independente, cujos achados também foram corrigidos e cobertos.

| Achado | Correção | Evidência |
| --- | --- | --- |
| 1. Setup reutilizava seleções antigas diante de nova intenção de criação (#6) | Opções desta execução têm precedência sobre o journal e o config, decidida antes do plano; IDs substituídos saem do journal; criações confirmadas são idempotentes por intenção; mutação incerta continua bloqueando POST repetido; autorização vale por destino concreto; alias `personal` resolvido para outro projeto não leva a pasta anterior; nomes normalizados como no POST; plano projeto+pasta validado inteiro antes do primeiro POST. | `tests/test_setup_intent_precedence.py` (engine, CLI e MCP). |
| 2. Setups simultâneos de profiles diferentes perdiam atualizações (#6, #12) | Lock por root com espera limitada em seções curtas sem rede/prompt, relendo o estado dentro da seção; lock próprio do store pessoal; gravação atômica com temporário único (store nasce 0600); `.gitignore` próprio em `.n8n-agent/state/`; FS sem lock falha na hora. | `tests/test_setup_concurrency.py`; 8 processos reais da CLI preservaram todos os profiles. |
| 3. Push confirmado deixava `remote_tree` desatualizado (#7, #10, #12) | O save confirmado avança, numa única gravação, o registro legado e o do namespace que gerencia exatamente o arquivo (mesma conexão e projeto); a base de divergência do push é a do arquivo enviado. | `tests/test_remote_tree_push_state.py`. |
| 4. Parser TS aceitava tipos incompatíveis (#15, #16) | Só formas exatas viram escalar; compostos ficam `unknown` com pendência; escapes do gerador decodificados; profundidade limitada; pertinência estrita a opções; expressão recusada em união só de literais; formato do parser na chave do cache. | `tests/test_typescript_schema_types.py`. |
| Diretriz: múltiplas instâncias globais | `project setup --instance` (CLI, MCP e assistente) sobre `instances.<nome>`/`credentialRef` do store pessoal, sem segredo versionado; precedência e isolamento documentados em `docs/MULTIPLAS_INSTANCIAS.md`. | `tests/test_setup_global_instances.py`. |

## Pedidos do mantenedor após o review

Depois das correções do review, o mantenedor pediu: corrigir também os problemas antigos levantados pela verificação, ter migração/verificação para os projetos já existentes e garantir que as chaves não vão para o GitHub nem são lidas por agentes sem permissão. Cada entrega passou por reprodução no código anterior, teste de mutação e rodadas sucessivas de verificação adversarial independente, até a última não encontrar mais caminho para o agente ler ou redirecionar segredos; os achados de cada rodada, inclusive problemas anteriores a esta PR, foram corrigidos com teste.

| Pedido | Entrega | Evidência |
| --- | --- | --- |
| Problemas antigos | Criação incerta resolvida pelo ID informado ou descartada pela CLI; nome/`workflowsDir` sem reversão por dado velho; pergunta de pasta com projeto a criar; árvore paralela após girar a chave ou mover o repositório (`cloud sync rebind`); bases da versão anterior (`cloud sync rebaseline`, sem escopo de nuvem e sem dados operacionais na base); push de cópia que não é o arquivo rastreado recusado; dois workflows gravados no mesmo arquivo pela versão anterior detectados e bloqueados até a separação; mudança só de runtime no remoto não bloqueia edição local; `pinData`/`staticData` vazios removidos pelo rebaseline; `null` recusado em escalar TS; `config init` sob o lock do root. | `tests/test_setup_preexisting.py`, `tests/test_remote_tree_identity.py`, `tests/test_rebaseline.py`, `tests/test_sync_fase3.py`, `tests/test_sync_final.py`, `tests/test_typescript_schema_types.py` |
| Migração e verificação | `n8n-agent project migrate` (`--scan` para vários projetos) verifica sem gravar e `--apply` migra com backup redigido: `.gitignore`, nomes de estado, registros de clientes de versões anteriores, vínculo das chaves antigas sem host, segredos do config versionado e do `n8n-agent.local.json` sem host (com `--include-personal-store`), credenciais de `.env`/n8nac e caches; aponta o que esta versão recusa (`vinculo_chave_host`), cópias com o mesmo id, arquivos de sync compartilhados e arquivos locais rastreados. A ferramenta MCP `project_migrate_check` é somente leitura e não compara valores de segredo. | `tests/test_project_migrate.py`, `tests/test_round4_integration.py`; verificação nos três projetos reais do mantenedor sem nenhuma escrita |
| Chaves fora do Git | Segredo em config versionado (inclusive host com usuário/senha) ou num `n8n-agent.local.json` rastreado pelo Git nunca é usado e bloqueia o profile com a ação exata; doctor e migrate usam a mesma definição e apontam chave em `.env`. | `tests/test_credentials_security.py`, `tests/test_setup_secret_commands.py` |
| Agentes sem acesso às chaves | Chave presa ao host do próprio registro, com validação estrita contra host forjado; chave do ambiente e do `n8n-agent.local.json` sem mistura de fontes; referência por comando (`--api-key-command`) para gerenciadores que pedem aprovação; `project register --protect-secrets` para o Claude Code (deny + sandbox, inclusive store em link simbólico); MCP e ferramentas locais confinados ao projeto e fora da área de segredos, inclusive `catalog_file` e `project_register`; subprocessos sem importar código do projeto e git sem executar programas do `.git/config`; `project_setup` pelo MCP não escolhe o host nem a URL do MCP nativo; a chave e o token do ambiente seguem o mesmo vínculo no setup e na execução; chave antiga sem host só é vinculada por decisão do usuário. Limites honestos em `docs/SEGURANCA_CREDENCIAIS.md`. | `tests/test_credentials_security.py`, `tests/test_mcp_file_confinement.py`, `tests/test_setup_secret_commands.py`, `tests/test_key_destination_guards.py`, `tests/test_agent_escape_and_hints.py`, `tests/test_registration_confinement.py` |

## Limites de evidência e validações adiadas

- **#8.C1**: executar um webhook publicado antes/depois do save exige instância autorizada e recurso descartável. A suíte offline comprova DTO e intenção `publishIfActive=false`, sem executar webhook.
- **#11.C1**: confirmação na UI, projetos de equipe e transferência real entre projetos dependem de ambiente/licença/permissão e autorização externa; não foram validados pela feature. Um 403 isolado não comprova causa de licença.
- **Clientes**: registro/parse e handshake não equivalem a descoberta/aprovação real. Gemini teve descoberta local demonstrada no mesmo wheel final; Codex/Claude/Copilot permanecem com essa etapa externa. OAuth/Bearer real do MCP nativo também permanece externo.
- **Runtime**: scaffold distingue `local_ready` de execução; o grafo Manual → Globals → HTTP foi montado via fixture. Não foi executado no n8n real desta feature.
- **Concorrência e exports**: preflight+GET não eliminam a corrida sem CAS remoto. O guard de export reconhece formas conhecidas de segredo e recusa o arquivo, preservando DTO/hash; não detecta todo segredo possível em texto livre.
- **Live**: `scripts/live_validation_inventory.py` é journal offline. Não cria, apaga ou prova identidade de recurso remoto. O protocolo de `VALIDATION.md` requer autorização de destino descartável e limpa somente IDs registrados pela execução. Archive continua pendência de limpeza.
