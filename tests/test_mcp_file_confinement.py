"""Confinamento de caminhos das ferramentas MCP e CLIs locais.

Leituras e escritas ficam dentro do root do projeto, com links simbólicos resolvidos antes da verificação, e a área
de segredos (store pessoal, *.local.json, .env e .n8n-agent/state) é recusada explicitamente, mesmo dentro do root.
As recusas citam o argumento, nunca o conteúdo do arquivo. HOME/XDG temporários, sem rede e sem variáveis N8N_*.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from types import SimpleNamespace

import pytest


SECRET = "SYNTH-CONFINE-KEY-7a1c"  # fictício
MARKER = "SYNTH-OUTSIDE-MARK-93d0"  # conteúdo de arquivo fora do root
WORKFLOW = {"name": "A", "nodes": [{"id": "n1", "name": "Start", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1,
                                    "position": [0, 0], "parameters": {}}], "connections": {}}
OUTSIDE_WORKFLOW = {"name": f"Fora {MARKER}", "nodes": [{"id": "o1", "name": f"Leak {MARKER}", "type": "n8n-nodes-base.httpRequest",
                                                         "typeVersion": 4, "position": [0, 0], "parameters": {"url": f"https://x.invalid/{MARKER}"}}],
                    "connections": {}}
OUTSIDE = "fora do projeto"
SECRETS_AREA = "área de segredos"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for key in [key for key in os.environ if key.startswith("N8N_")]:
        monkeypatch.delenv(key)
    home = tmp_path / "home"
    for var, path in (("HOME", home), ("XDG_CONFIG_HOME", home / ".config"), ("XDG_CACHE_HOME", home / ".cache")):
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(var, str(path))
    store = home / ".config" / "n8n-agent" / "credentials.json"
    store.parent.mkdir(mode=0o700)
    store.write_text(json.dumps({"version": 1, "instances": {"acme": {"host": "https://acme.invalid", "api_key": SECRET}}, "projects": {}}))
    store.chmod(0o600)
    root = tmp_path / "repo"
    (root / "n8n-workflows").mkdir(parents=True)
    (root / "n8n-agent.json").write_text(json.dumps({"version": 1, "id": "confine", "activeProfile": "default", "profiles": {"default": {}}}))
    (root / "n8n-agent.local.json").write_text(json.dumps({"profiles": {"default": {"api_key": SECRET}}}))
    (root / ".env").write_text(f"N8N_API_KEY={SECRET}\n")
    (root / ".n8n-agent" / "state").mkdir(parents=True)
    (root / ".n8n-agent" / "state" / "default-0000.json").write_text(json.dumps({"identity": SECRET, "workflows": {}}))
    (root / "n8n-workflows" / "a.json").write_text(json.dumps(WORKFLOW, indent=2))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "wf.json").write_text(json.dumps(OUTSIDE_WORKFLOW, indent=2))
    monkeypatch.chdir(root)
    return SimpleNamespace(root=root.resolve(), store=store, outside=outside)


@pytest.fixture
def server(sandbox, monkeypatch):
    mcp = importlib.import_module("mcp_server")
    monkeypatch.setattr(mcp, "PROJECT_ROOT", sandbox.root)
    monkeypatch.setattr(mcp, "_SESSION_LOCAL_ONLY", False)
    return mcp


def call(server, tool: str, /, **arguments) -> tuple[bool, str]:
    """Chamada MCP real pelo dispatcher do servidor (subprocesso da CLI): (falhou, texto devolvido ao agente)."""
    try:
        return False, server._invoke_tool(server.TOOLS[tool], arguments)
    except (Exception, SystemExit) as exc:
        return True, str(exc)


def refused(result: tuple[bool, str], reason: str) -> bool:
    failed, text = result
    return failed and reason in text and SECRET not in text and MARKER not in text


def cli(capsys, monkeypatch, module, *argv: str) -> tuple[int, str]:
    """main() de uma CLI local no processo atual: (código de saída, stdout+stderr+mensagem de saída)."""
    monkeypatch.setattr(sys, "argv", [module.__name__, *argv])
    code, message = 0, ""
    try:
        module.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0 if exc.code is None else 1
        message = exc.code if isinstance(exc.code, str) else ""
    captured = capsys.readouterr()
    return code, captured.out + captured.err + message


def edit(server, patch_file: str) -> tuple[bool, str]:
    return call(server, "n8n_local_edit_node", workflow="n8n-workflows/a.json", name="Start", patch_file=patch_file)


def add(server, params_file: str) -> tuple[bool, str]:
    return call(server, "n8n_local_add_node", workflow="n8n-workflows/a.json", name="Novo", type="n8n-nodes-base.set",
                typeVersion=3, params_file=params_file)


def test_patch_and_params_files_never_read_the_personal_store(sandbox, server):
    workflow = sandbox.root / "n8n-workflows" / "a.json"
    before = workflow.read_text()
    assert refused(edit(server, str(sandbox.store)), SECRETS_AREA)
    assert refused(add(server, str(sandbox.store)), SECRETS_AREA)
    # "~" não é expandido: vira caminho relativo inexistente no projeto, sem conteúdo na resposta.
    failed, text = edit(server, "~/.config/n8n-agent/credentials.json")
    assert failed and SECRET not in text
    assert workflow.read_text() == before


def test_symlinks_and_hardlinks_to_secrets_are_resolved_before_the_check(sandbox, server):
    (sandbox.root / "patch.json").symlink_to(sandbox.store)
    hop = sandbox.outside / "hop.json"
    hop.symlink_to(sandbox.store)
    (sandbox.root / "chain.json").symlink_to(hop)
    (sandbox.root / "neutral.json").symlink_to(sandbox.root / "n8n-agent.local.json")  # nome neutro, alvo secreto no root
    os.link(sandbox.root / "n8n-agent.local.json", sandbox.root / "copy.json")
    for value in ("patch.json", "chain.json", "neutral.json", "copy.json"):
        assert refused(edit(server, value), SECRETS_AREA), value
    assert refused(add(server, "patch.json"), SECRETS_AREA)
    assert refused(add(server, "neutral.json"), SECRETS_AREA)


def test_project_secret_files_are_refused_inside_the_root(sandbox, server):
    for value in ("n8n-agent.local.json", ".n8n-agent/state/default-0000.json", ".env", "n8n-workflows/../n8n-agent.local.json"):
        assert refused(edit(server, value), SECRETS_AREA), value
    assert refused(add(server, ".n8n-agent/state/default-0000.json"), SECRETS_AREA)
    (sandbox.root / "outside-link.json").symlink_to(sandbox.outside / "wf.json")
    assert refused(edit(server, "outside-link.json"), OUTSIDE)
    assert refused(edit(server, str(sandbox.outside / "wf.json")), OUTSIDE)


def test_reads_check_the_opened_file_against_a_swap_after_the_check(sandbox):
    from common.fs import ProtectedPathError, confined_path, read_confined_text
    folder = sandbox.root / "patches"
    folder.mkdir()
    (folder / "credentials.json").write_text("{}")
    checked = confined_path(sandbox.root, "patches/credentials.json", label="--patch-file")
    assert read_confined_text(sandbox.root, checked) == "{}"
    # Corrida: entre a verificação e a leitura, a pasta vira link para o store pessoal.
    folder.rename(sandbox.root / "patches-old")
    folder.symlink_to(sandbox.store.parent)
    with pytest.raises(ProtectedPathError) as error:
        read_confined_text(sandbox.root, checked)
    assert SECRET not in str(error.value)


def test_content_readers_use_the_verified_read_after_the_check(sandbox, monkeypatch):
    """Corrida simulada em cada leitor que devolve conteúdo: a pasta já verificada vira link para o store."""
    from n8n_examples import _shared as examples
    from n8n_local import _shared as local, edit_node, get_node
    sandbox.store.write_text(json.dumps({"instances": {"acme": {"host": "https://acme.invalid", "api_key": SECRET}}}, indent=2))
    folder = sandbox.root / "flows"
    swaps = []

    def reset(content: str) -> None:
        if folder.is_symlink():
            folder.unlink()
        folder.mkdir()
        (folder / "credentials.json").write_text(content)

    def swap(result):
        swaps.append(folder.rename(sandbox.root / f"flows-{len(swaps)}"))
        folder.symlink_to(sandbox.store.parent)
        return result

    reset(json.dumps({"url": "https://ok.invalid"}))
    check = local.cli_path
    monkeypatch.setattr(local, "cli_path", lambda *a, **k: swap(check(*a, **k)) if k.get("label") == "--patch-file" else check(*a, **k))
    with pytest.raises(SystemExit) as error:
        edit_node.collect_payload(edit_node.build_parser().parse_args(["n8n-workflows/a.json", "--name", "Start", "--patch-file", "flows/credentials.json"]))
    assert "trocado" in str(error.value) and SECRET not in str(error.value)
    monkeypatch.setattr(local, "cli_path", check)

    reset(json.dumps(WORKFLOW, indent=2))  # o trecho cru do node (linhas 4-14) cobriria a linha da chave no store
    parse = get_node.parse_workflow
    monkeypatch.setattr(get_node, "parse_workflow", lambda path: swap(parse(path)))
    with pytest.raises(ValueError) as error:
        get_node.collect_payload(get_node.build_parser().parse_args(["flows/credentials.json", "--name", "Start", "--raw-json"]))
    assert SECRET not in str(error.value)

    reset("exemplo")
    confined = examples.confined_path
    monkeypatch.setattr(examples, "confined_path", lambda *a, **k: swap(confined(*a, **k)))
    with pytest.raises(ValueError):
        examples.read_example(folder, {"file": "credentials.json"})
    assert len(swaps) == 3


def test_examples_manifest_swapped_after_the_check_is_not_loaded(sandbox, monkeypatch):
    # O ingest regrava o manifest carregado no projeto: um link trocado não pode trazer o store para dentro do root.
    from n8n_examples import _shared as examples
    library = sandbox.root / "lib"
    library.mkdir()
    (library / "manifest.json").write_text(json.dumps({"version": 1, "examples": []}))
    checked = examples.manifest_path

    def swapped(root):
        path = checked(root)
        path.unlink()
        path.symlink_to(sandbox.store)
        return path

    monkeypatch.setattr(examples, "manifest_path", swapped)
    with pytest.raises(OSError):
        examples.load_manifest(library)


def test_in_root_patch_and_params_files_keep_working(sandbox, server):
    (sandbox.root / "patch.json").write_text(json.dumps({"url": "https://ok.invalid/patch"}))
    failed, text = edit(server, "patch.json")
    assert not failed and "https://ok.invalid/patch" in text
    (sandbox.root / "params.json").write_text(json.dumps({"mode": "manual-ok"}))
    failed, text = add(server, str(sandbox.root / "params.json"))
    assert not failed and "manual-ok" in text


def test_workflow_and_against_arguments_stay_inside_the_root(sandbox, server):
    outside_workflow = str(sandbox.outside / "wf.json")
    (sandbox.root / "n8n-workflows" / "linked.json").symlink_to(sandbox.outside / "wf.json")
    for name, arguments in (("n8n_local_get_node", {"workflow": outside_workflow, "name": "Leak"}),
                            ("n8n_local_get_node", {"workflow": "n8n-workflows/linked.json", "name": "Leak"}),
                            ("n8n_local_index", {"workflow": outside_workflow}),
                            ("n8n_local_diff", {"workflow": "n8n-workflows/a.json", "against": outside_workflow}),
                            ("n8n_local_edit_node", {"workflow": outside_workflow, "name": "Leak", "set_values": ["parameters.url=x"], "apply": True})):
        assert refused(call(server, name, **arguments), OUTSIDE), name
    assert MARKER in (sandbox.outside / "wf.json").read_text() and "parameters.url=x" not in (sandbox.outside / "wf.json").read_text()


def test_folders_and_listings_skip_files_outside_the_root(sandbox, server):
    (sandbox.root / "n8n-workflows" / "linked.json").symlink_to(sandbox.outside / "wf.json")
    (sandbox.root / "n8n-workflows" / "cfg.local.json").write_text(json.dumps({**WORKFLOW, "name": f"Local {SECRET}"}))
    # Sem oráculo: casar ou não casar a regex numa pasta externa dá a mesma recusa.
    for regex in (MARKER, "nada-casa-aqui"):
        assert refused(call(server, "n8n_local_search", folder=str(sandbox.outside), param_regex=regex), OUTSIDE)
    assert refused(call(server, "n8n_local_list", folder="../../outside"), OUTSIDE)
    assert refused(call(server, "n8n_local_validate", all=True, folder=str(sandbox.outside)), OUTSIDE)
    for name, arguments in (("n8n_local_list", {}), ("n8n_local_search", {"param_regex": MARKER}),
                            ("n8n_local_validate", {"all": True}), ("n8n_local_get_node", {"workflow": "Fora", "name": "Leak"})):
        failed, text = call(server, name, **arguments)
        assert SECRET not in text and MARKER not in text and "linked.json" not in text, (name, text)
    failed, text = call(server, "n8n_local_list")
    assert not failed and "a.json" in text


def test_examples_dirs_and_manifest_entries_are_confined(sandbox, server):
    library = sandbox.outside / "lib"
    assert refused(call(server, "n8n_examples_ingest", workflows=["n8n-workflows/a.json"], out=str(library)), OUTSIDE)
    assert not library.exists()
    record = {"id": "evil", "node_type": "x", "full_type": "x", "source_workflow": "w", "source_node": "n", "credential_types": [],
              "file": "n8n-agent.local.json"}
    (sandbox.root / "manifest.json").write_text(json.dumps({"version": 1, "examples": [record]}))
    assert refused(call(server, "n8n_examples_read", ref="evil", out="."), SECRETS_AREA)
    failed, text = call(server, "n8n_examples_search", out=".", with_content=True)
    assert not failed and SECRET not in text
    failed, text = call(server, "n8n_examples_ingest", workflows=["n8n-workflows/a.json"])
    assert not failed and (sandbox.root / ".n8n-agent" / "examples" / "manifest.json").is_file()


def test_configured_directories_outside_the_root_are_refused(sandbox, server):
    config_path = sandbox.root / "n8n-agent.json"
    config = json.loads(config_path.read_text())
    config_path.write_text(json.dumps({**config, "workflowsDir": str(sandbox.outside), "examples": {"dir": str(sandbox.outside / "lib")}}))
    assert refused(call(server, "n8n_local_list"), OUTSIDE)
    assert refused(call(server, "n8n_examples_ingest", all=True), OUTSIDE)
    assert not (sandbox.outside / "lib").exists()


INJECTION = "seria lido como opção"


def test_option_injection_through_positionals_cannot_write_outside_the_root(sandbox, server):
    # O MCP recusa antes da CLI qualquer posicional iniciado por '-': --output/--out/--root nunca são injetados.
    report = sandbox.outside / "report.toon"
    assert refused(call(server, "n8n_local_validate", workflow=f"--output={report}", all=True), INJECTION)
    assert not report.exists()
    library = sandbox.outside / "lib-injected"
    assert refused(call(server, "n8n_examples_ingest", workflows=[f"--out={library}", "n8n-workflows/a.json"]), INJECTION)
    assert not library.exists()
    local = sandbox.root / "n8n-agent.local.json"
    before = local.read_text()
    assert refused(call(server, "n8n_local_validate", workflow="--output=n8n-agent.local.json", all=True), INJECTION)
    assert local.read_text() == before
    store_dir = str(sandbox.store.parent)
    assert refused(call(server, "n8n_examples_ingest", workflows=[f"--root={store_dir}", "credentials.json"]), INJECTION)
    assert refused(call(server, "n8n_local_validate", workflow=f"--root={store_dir}", all=True), INJECTION)
    # A camada da CLI continua recusando a área de segredos mesmo com um --root explícito.
    assert refused(call(server, "n8n_examples_ingest", workflows=[str(sandbox.store)]), SECRETS_AREA)


def test_results_reader_stays_in_tools_results(sandbox, server):
    for value in (str(sandbox.store), "../../README.md", "../common/fs.py"):
        failed, text = call(server, "tools_results_read", file=value)
        assert failed and SECRET not in text, value


def test_cli_output_and_excludes_file_are_confined(sandbox, monkeypatch, capsys):
    from n8n_local import list as local_list
    target = sandbox.outside / "list.toon"
    code, text = cli(capsys, monkeypatch, local_list, "--output", str(target))
    assert code and OUTSIDE in text and not target.exists()
    (sandbox.root / "out.toon").symlink_to(sandbox.outside / "via-link.toon")
    code, text = cli(capsys, monkeypatch, local_list, "--output", "out.toon")
    assert code and OUTSIDE in text and not (sandbox.outside / "via-link.toon").exists()
    local = sandbox.root / "n8n-agent.local.json"
    before = local.read_text()
    code, text = cli(capsys, monkeypatch, local_list, "--output", "n8n-agent.local.json")
    assert code and SECRETS_AREA in text and local.read_text() == before
    code, text = cli(capsys, monkeypatch, local_list, "--excludes-file", str(sandbox.store))
    assert code and SECRETS_AREA in text and SECRET not in text
    code, text = cli(capsys, monkeypatch, local_list, "--output", "reports/list.toon")
    assert code == 0 and "a.json" in (sandbox.root / "reports" / "list.toon").read_text()


def test_paths_tools_read_only_inside_the_root(sandbox, monkeypatch, capsys):
    from paths import compact_tree, file_focus_excerpt, find_paths, path_stats
    (sandbox.root / "notes.txt").symlink_to(sandbox.store)
    for value in (str(sandbox.store), "notes.txt", ".env", "n8n-agent.local.json", ".n8n-agent/state/default-0000.json"):
        code, text = cli(capsys, monkeypatch, file_focus_excerpt, value)
        assert code and SECRETS_AREA in text and SECRET not in text, value
    code, text = cli(capsys, monkeypatch, file_focus_excerpt, str(sandbox.outside / "wf.json"))
    assert code and OUTSIDE in text and MARKER not in text
    code, text = cli(capsys, monkeypatch, file_focus_excerpt, "n8n-workflows/a.json", "--query", "Start")
    assert code == 0 and "Start" in text
    for module in (compact_tree, path_stats):
        code, text = cli(capsys, monkeypatch, module, str(sandbox.outside))
        assert code and OUTSIDE in text and "wf.json" not in text, module.__name__
    code, text = cli(capsys, monkeypatch, find_paths, "--output", str(sandbox.outside / "found.toon"))
    assert code and OUTSIDE in text and not (sandbox.outside / "found.toon").exists()


def test_prompt_master_from_repository_config_cannot_read_the_store(sandbox, server):
    config = sandbox.root / "n8n-agent.json"
    data = json.loads(config.read_text())
    for target in (str(sandbox.store), "n8n-agent.local.json"):
        data["prompts"] = {"master": target}
        config.write_text(json.dumps(data))
        failed, text = call(server, "project_instructions_read", mode="full")
        assert failed and SECRET not in text, target


def test_mode_file_linked_to_the_store_is_never_read_nor_overwritten(sandbox, server):
    from common.project_mode import read_mode
    mode = sandbox.root / ".n8n-agent" / "mode.json"
    mode.parent.mkdir(exist_ok=True)
    mode.symlink_to(sandbox.store)
    before = sandbox.store.read_bytes()
    assert read_mode(sandbox.root)["localOnly"] is True  # fail-safe: bloqueia a nuvem
    failed, text = call(server, "project_mode_read")
    assert SECRET not in text
    failed, text = call(server, "project_mode_set", mode="local-only", scope="project")
    assert failed and SECRET not in text
    assert sandbox.store.read_bytes() == before


def test_cloud_scope_file_linked_to_the_store_is_never_read_nor_overwritten(sandbox, server):
    from common.cloud_scope import normalize_cloud_scope
    scope = sandbox.root / ".n8n-agent" / "cloud-scope.json"
    scope.parent.mkdir(exist_ok=True)
    if scope.exists():
        scope.unlink()
    scope.symlink_to(sandbox.store)
    before = sandbox.store.read_bytes()
    failed, text = call(server, "project_scope_read")
    assert failed and SECRET not in text
    assert sandbox.store.read_bytes() == before
    assert "instances" not in normalize_cloud_scope({"mode": "all", "instances": {"acme": {"api_key": SECRET}}})


def test_cloud_file_arguments_never_reach_the_secrets_area(sandbox):
    import argparse
    from common.fs import ProtectedPathError
    from common.operational_io import read_object_input
    from common.sync_resolution import resolve_managed_local
    from n8n_cloud import api as cloud_api, data_tables
    from n8n_cloud._shared import resolve_project_output_path
    from n8n_cloud.credentials import CredentialOperationError, _read_protected_file
    root, store, local = sandbox.root, str(sandbox.store), "n8n-agent.local.json"
    with pytest.raises(ProtectedPathError):
        resolve_managed_local(root, "w1", profile=None, connection_identity="x", against=store)
    for value, external in ((local, False), (store, True), (".n8n-agent/state/x.json", False)):
        with pytest.raises(ProtectedPathError):
            resolve_project_output_path(root, value, allow_external=external)
    for value in (local, store):
        args = argparse.Namespace(body_json=None, body_file=value)
        with pytest.raises((ProtectedPathError, SystemExit)) as exc:
            cloud_api._body(args, root=root)
        assert SECRET not in str(exc.value)
        with pytest.raises(ValueError) as exc:
            data_tables._json_file(value, root)
        assert SECRET not in str(exc.value)
    with pytest.raises(ValueError):
        read_object_input(argparse.Namespace(root=str(root), run_data_file=store, run_data_stdin=False, run_data_env=None), prefix="run_data")
    with pytest.raises(CredentialOperationError):
        _read_protected_file(store, root)
