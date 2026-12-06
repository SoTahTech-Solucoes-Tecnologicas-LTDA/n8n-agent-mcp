"""Instâncias globais reutilizáveis entre repositórios: seleção no setup, precedência e isolamento por conexão/profile."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest

# Reutiliza sandbox/fake API do setup também com --import-mode=importlib.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_setup import API, connected, journal, run, sandbox  # noqa: E402,F401
from common import project_config  # noqa: E402
from common.project_config import resolve_project_credentials, set_project_credentials  # noqa: E402
from common.sync_state import state_path  # noqa: E402
from n8n_project import setup  # noqa: E402

ACME = ("https://acme.test/automation", "synthetic-acme-key")
BETA = ("https://beta.test", "synthetic-beta-key")
PULL = {"bootstrap": "pull", "tags": ["safe"], "apply_remote": True}
WORKFLOW = {"id": "w1", "name": "Shared workflow", "nodes": [], "connections": {}, "settings": {}, "isArchived": False,
            "parentFolder": {"id": "f1"}, "homeProject": {"id": "p1"}, "tags": [{"name": "safe"}]}
DISCOVERY = {"data": {"resources": {"projects": {"endpoints": [{"method": "POST", "path": "/projects"}]}}, "scopes": []}}


class Connection(API):
    """Fake REST de uma instância: guarda host/chave usados pelo setup; responde discovery e um workflow."""
    def __init__(self, host, api_key):
        super().__init__()
        self.host, self.api_key = host, api_key

    def get(self, endpoint, **kw):
        answers = {"/discover": DISCOVERY, "/workflows": {"data": [WORKFLOW], "nextCursor": None}, "/workflows/w1": WORKFLOW}
        if endpoint in answers:
            self.calls.append(("GET", endpoint, kw))
            return copy.deepcopy(answers[endpoint])
        return super().get(endpoint, **kw)


@pytest.fixture
def fleet(sandbox, monkeypatch):
    """Um cliente por conexão aberta pelo setup; discovery real, com cache em XDG_CACHE_HOME do sandbox."""
    opened = []
    def build(args):
        opened.append(Connection(args.host, args.api_key))
        return opened[-1]
    monkeypatch.setattr(setup, "build_client", build)
    return opened


def used(fleet):
    return [(client.host, client.api_key) for client in fleet]


def instance(name, host, key):
    """Instância global já salva por outro repositório, como `project credentials set --instance`."""
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["instances"][name] = {"host": host, "api_key": key}
        project_config.save_secret_store(data)


def store():
    return project_config.load_secret_store()


def store_bytes():
    path = project_config.secret_store_path()
    return path.read_bytes() if path.exists() else None


def linked(root, profile="default"):
    """Profile deste repositório no store pessoal."""
    return store()["projects"][project_config.load_project_config(root)["id"]]["profiles"][profile]


def snapshot(root):
    return {path: path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def setup_with(root, profile="default", **options):
    return run({"root": root, "profile": profile, "local_only": False, "remote_project_id": "p1", **options})


def setup_journal(root, profile):
    return json.loads((root / ".n8n-agent/state/setup" / (hashlib.sha256(profile.encode()).hexdigest()[:20] + ".json")).read_text())


def capability_caches(sandbox):
    return sorted((sandbox.parent / "cache/n8n-agent/capabilities").glob("*.json"))


def identities(root, profile="default"):
    """Identidades de conexão dos namespaces de sync deste root/profile."""
    namespaces = json.loads(state_path(root, profile).read_text())["tree_namespaces"].values()
    return {item["connection_identity"] for item in namespaces}


def native_namespace(root, profile="default"):
    """Namespace do cache do catálogo nativo ($XDG_CACHE_HOME/n8n-agent/nodes/<namespace>)."""
    from common.native_mcp import native_connection
    return native_connection(root, profile).namespace


def native_secrets(name):
    """URL/token do MCP nativo guardados na instância global, compartilhados por todos os vinculados."""
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["instances"][name]["secrets"] = {"nativeMcpUrl": f"https://{name}.test/mcp-server/http", "nativeMcpToken": f"synthetic-{name}-token"}
        project_config.save_secret_store(data)


def assert_no_secret(sandbox, roots, results, *values):
    public = [json.dumps(result, default=str).encode() for result in results]
    public += [content for root in roots for content in snapshot(root).values()]
    public += [path.read_bytes() for path in capability_caches(sandbox)]
    assert not [value for value in values for item in public if value.encode() in item]


def test_two_roots_reuse_one_global_instance_with_isolated_state(sandbox, fleet):
    other = sandbox.parent / "other-repo"
    first = setup_with(sandbox, instance="acme", host=ACME[0] + "/settings/api", api_key=ACME[1], **PULL)
    second = setup_with(other, instance="acme", **PULL)
    assert first["status"] == second["status"] == "prepared"
    assert (first["instance"], second["instance"]) == ({"name": "acme", "created": True}, {"name": "acme", "created": False})
    assert used(fleet) == [ACME, ACME]
    # Criada uma vez com os valores da execução; o segundo repositório só vincula, sem cópia da chave.
    assert store()["instances"] == {"acme": {"host": ACME[0], "api_key": ACME[1]}}
    for root in (sandbox, other):
        assert linked(root) == {"credentialRef": "acme"}
        resolved = resolve_project_credentials(root)
        assert (resolved["host"], resolved["api_key"], resolved["credential_ref"]) == (*ACME, "acme")
        assert journal(root)["choices"]["instance"] == "acme"
        assert len(list((root / "n8n-workflows").rglob("*.json"))) == 1
    # Mesma instância, estado e caches separados por root.
    assert identities(sandbox) and identities(sandbox).isdisjoint(identities(other))
    assert len(capability_caches(sandbox)) == 2
    native_secrets("acme")
    assert native_namespace(sandbox) != native_namespace(other)
    assert_no_secret(sandbox, [sandbox, other], [first, second], ACME[1], "synthetic-acme-token")


def test_one_root_two_profiles_bind_different_instances_with_isolated_state(sandbox, fleet):
    instance("acme", *ACME)
    instance("beta", *BETA)
    dev = setup_with(sandbox, "dev", instance="acme", **PULL)
    prod = setup_with(sandbox, "prod", instance="beta", **PULL)
    assert dev["status"] == prod["status"] == "prepared"
    assert used(fleet) == [ACME, BETA]
    for profile, name, values in (("dev", "acme", ACME), ("prod", "beta", BETA)):
        assert linked(sandbox, profile) == {"credentialRef": name}
        resolved = resolve_project_credentials(sandbox, profile=profile)
        assert (resolved["host"], resolved["api_key"], resolved["credential_ref"]) == (*values, name)
        assert setup_journal(sandbox, profile)["choices"]["instance"] == name
    assert setup_journal(sandbox, "dev")["remote_identity"] != setup_journal(sandbox, "prod")["remote_identity"]
    assert state_path(sandbox, "dev") != state_path(sandbox, "prod")
    assert identities(sandbox, "dev").isdisjoint(identities(sandbox, "prod"))
    exported = sorted(path.relative_to(sandbox / "n8n-workflows").parts[0].split("--")[0] for path in (sandbox / "n8n-workflows").rglob("*.json"))
    assert exported == ["dev", "prod"]
    assert len(capability_caches(sandbox)) == 2
    assert store()["instances"] == {"acme": {"host": ACME[0], "api_key": ACME[1]}, "beta": {"host": BETA[0], "api_key": BETA[1]}}
    native_secrets("acme")
    native_secrets("beta")
    assert native_namespace(sandbox, "dev") != native_namespace(sandbox, "prod")
    assert_no_secret(sandbox, [sandbox], [dev, prod], ACME[1], BETA[1], "synthetic-acme-token", "synthetic-beta-token")


def test_runtime_explicit_environment_overrides_linked_instance(sandbox, fleet, monkeypatch):
    from common.api import N8nClient
    instance("acme", *ACME)
    assert setup_with(sandbox, instance="acme")["status"] == "prepared"
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == ACME
    monkeypatch.setenv("N8N_HOST", "https://env.test")
    monkeypatch.setenv("N8N_API_KEY", "synthetic-env-key")
    resolved = resolve_project_credentials(sandbox)
    assert (resolved["host"], resolved["api_key"], resolved["credential_ref"]) == ("https://env.test", "synthetic-env-key", "acme")
    client = N8nClient.from_env(root=sandbox)
    assert (client.host, client.api_key) == ("https://env.test", "synthetic-env-key")
    # Sem mistura: a chave do ambiente não segue para o host da instância, que não guarda essa chave.
    monkeypatch.delenv("N8N_HOST")
    resolved = resolve_project_credentials(sandbox)
    assert (resolved["host"], resolved["api_key"], resolved["blocked_reason"]) == (ACME[0], None, "host_binding")


@pytest.mark.parametrize(("interface", "divergent"), [
    ("engine", {"host": "https://other.test"}),
    ("engine", {"api_key": "synthetic-other-key"}),
    ("engine", {"env": {"N8N_API_KEY": "synthetic-other-key"}}),
    ("engine", {"env": {"N8N_HOST": "https://other.test"}}),
    ("cli", {"host": "https://other.test"}),
], ids=["host", "chave", "env-chave", "env-host", "cli-host"])
def test_divergent_values_for_existing_instance_are_refused_without_writing(sandbox, fleet, monkeypatch, interface, divergent):
    instance("acme", *ACME)
    before = store_bytes()
    for key, value in divergent.get("env", {}).items():
        monkeypatch.setenv(key, value)
    options = {key: value for key, value in divergent.items() if key != "env"}
    with pytest.raises(setup.SetupError, match=r"divergem da instância global 'acme'.*project credentials set --instance acme") as error:
        if interface == "cli":
            argv = ["--root", str(sandbox), "--non-interactive", "--connected", "--instance", "acme", "--remote-project-id", "p1", "--host", options["host"]]
            setup.collect_payload(setup.build_parser().parse_args(argv))
        else:
            setup_with(sandbox, instance="acme", **options)
    assert "synthetic" not in str(error.value)
    assert store_bytes() == before and not sandbox.exists() and not fleet


@pytest.mark.parametrize("partial", [{}, {"host": ACME[0]}], ids=["sem-valores", "sem-chave"])
def test_unknown_instance_without_host_and_key_is_actionable_without_writing(sandbox, fleet, partial):
    with pytest.raises(setup.SetupError, match=r"'missing' inexistente.*--host.*--api-key-stdin.*credentials list --instances"):
        setup_with(sandbox, instance="missing", **partial)
    assert not sandbox.exists() and store_bytes() is None and not fleet


@pytest.mark.parametrize("existing", [True, False], ids=["vincula", "cria"])
def test_mcp_instance_argument_matches_cli(sandbox, fleet, monkeypatch, capsys, existing):
    import mcp_server
    schema = mcp_server.TOOLS["project_setup"].input_schema["properties"]
    assert schema["instance"]["type"] == "string" and "api_key" not in schema
    outcomes = {}
    for interface in ("cli", "mcp"):
        root = sandbox.parent / f"{interface}-repo"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(sandbox.parent / f"{interface}-config"))
        creation = {} if existing else {"host": ACME[0]}
        if existing:
            instance("acme", *ACME)
        else:
            # A ferramenta MCP recusa chave em argumento, e o argumento host só confirma um host já salvo: para criar
            # a instância pelo MCP, host e chave vêm do ambiente do servidor (escolha do usuário, não do agente).
            monkeypatch.setenv("N8N_API_KEY", ACME[1])
            monkeypatch.setenv("N8N_HOST", ACME[0])
        if interface == "cli":
            argv = ["--root", str(root), "--non-interactive", "--connected", "--instance", "acme", "--remote-project-id", "p1"]
            result = setup.collect_payload(setup.build_parser().parse_args(argv + [item for key, value in creation.items() for item in ("--" + key, value)]))
        else:
            monkeypatch.setattr(mcp_server, "PROJECT_ROOT", root)
            monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
            result = json.loads(mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "instance": "acme", "remote_project_id": "p1", **creation}))
        monkeypatch.delenv("N8N_API_KEY", raising=False)
        monkeypatch.delenv("N8N_HOST", raising=False)
        resolved = resolve_project_credentials(root)
        outcomes[interface] = (result["status"], result["instance"], store()["instances"], linked(root), journal(root)["choices"]["instance"],
                               (resolved["host"], resolved["api_key"], resolved["credential_ref"]))
        assert_no_secret(sandbox, [root], [result], ACME[1])
    assert outcomes["cli"] == outcomes["mcp"]
    assert outcomes["cli"][:2] == ("prepared", {"name": "acme", "created": not existing})
    assert used(fleet) == [ACME, ACME]
    output = capsys.readouterr()
    assert ACME[1] not in output.out + output.err


@pytest.mark.parametrize("saved", ["nada", "host-no-store", "instancia"])
def test_mcp_host_argument_only_confirms_a_saved_host(sandbox, fleet, monkeypatch, saved):
    import mcp_server
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
    monkeypatch.setenv("N8N_API_KEY", ACME[1])  # chave do ambiente do servidor MCP: explícita do processo, sem vínculo a host
    chosen = {}
    if saved == "host-no-store":
        set_project_credentials(sandbox, host=ACME[0])
    elif saved == "instancia":
        instance("acme", *ACME)
        chosen = {"instance": "acme"}
    before = store_bytes()
    # O agente não escolhe para onde vai a chave: host fora dos salvos é recusado antes de rede e de escrita.
    for options in ({}, {"instance": "nova"}, {"dry_run": True}):
        with pytest.raises(ValueError, match=r"host já salvo.*n8n-agent project setup.*Nenhuma requisição") as error:
            mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": False, "remote_project_id": "p1", **chosen, **options, "host": "https://agent-chosen.test"})
        assert ACME[1] not in str(error.value)
    assert not fleet and store_bytes() == before and not sandbox.exists()
    confirm = {"local_only": False, "remote_project_id": "p1", **chosen, "host": ACME[0] + "/settings/api"}
    if saved == "nada":  # nada salvo: host novo só pela CLI do usuário (ou N8N_HOST no ambiente do servidor)
        with pytest.raises(ValueError, match="host já salvo"):
            mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], confirm)
        assert not fleet and store_bytes() == before
    elif saved == "host-no-store":
        # Host salvo sem a chave no mesmo registro: a chave do ambiente do servidor não vai para ele (a execução também a recusaria).
        with pytest.raises(ValueError, match=r"chave do ambiente \(N8N_API_KEY\) só segue.*argumento host só confirma") as error:
            mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], confirm)
        assert ACME[1] not in str(error.value) and not fleet and store_bytes() == before
    else:  # o host salvo, em qualquer forma, só confirma
        assert json.loads(mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], confirm))["status"] == "prepared"
        assert used(fleet) == [ACME]


def test_mcp_host_argument_is_ignored_in_local_only(sandbox, monkeypatch):
    import mcp_server
    monkeypatch.setattr(mcp_server, "PROJECT_ROOT", sandbox)
    monkeypatch.setattr(mcp_server, "_SESSION_LOCAL_ONLY", None)
    result = json.loads(mcp_server._invoke_tool(mcp_server.TOOLS["project_setup"], {"local_only": True, "host": "https://agent-chosen.test"}))
    assert result["status"] == "prepared" and result["local_only"] and store_bytes() is None


def test_interactive_lists_instances_by_name_and_host_never_keys(sandbox, fleet):
    instance("acme", *ACME)
    instance("beta", *BETA)
    instance("leaky", "https://user:synthetic-userinfo@leaky.test/n8n?token=synthetic-query", "synthetic-leaky-key")
    shown, asked = [], []
    def answer(label):
        asked.append(label)
        return "beta" if label.startswith("Conexão") else ""
    result = setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, prompt=answer,
                             hidden=lambda label: pytest.fail("chave pedida para instância existente"), display=shown.append)
    listing = next(json.loads(item)["instances"] for item in shown if item.startswith('{"instances"'))
    assert listing == [{"name": "acme", "host": ACME[0]}, {"name": "beta", "host": BETA[0]}, {"name": "leaky", "host": "https://leaky.test/n8n"}]
    assert any(label.startswith("Conexão") and "direta" in label for label in asked)
    public = "\n".join(shown + asked)
    assert not [value for value in (ACME[1], BETA[1], "synthetic-leaky-key", "synthetic-userinfo", "synthetic-query") if value in public]
    assert result["status"] == "prepared" and used(fleet) == [BETA]
    assert linked(sandbox) == {"credentialRef": "beta"}


@pytest.mark.parametrize("choice", ["direta", "gamma"])
def test_interactive_direct_or_new_instance_reads_key_hidden(sandbox, fleet, choice):
    instance("acme", *ACME)
    asked, hidden = [], []
    def answer(label):
        asked.append(label)
        if label.startswith("Conexão"):
            return choice
        return BETA[0] + "/settings/api" if label.startswith("Host REST") else ""
    def secret(label):
        hidden.append(label)
        return BETA[1]
    result = setup.run_setup({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, prompt=answer, hidden=secret, display=lambda _: None)
    assert result["status"] == "prepared" and used(fleet) == [BETA] and len(hidden) == 1
    assert BETA[1] not in "\n".join(asked)
    if choice == "direta":
        assert linked(sandbox) == {"host": BETA[0], "api_key": BETA[1]} and "gamma" not in store()["instances"]
    else:
        assert linked(sandbox) == {"credentialRef": "gamma"} and store()["instances"]["gamma"] == {"host": BETA[0], "api_key": BETA[1]}
    assert store()["instances"]["acme"] == {"host": ACME[0], "api_key": ACME[1]}


def test_profile_cannot_switch_to_instance_with_another_connection(sandbox, fleet):
    instance("acme", *ACME)
    instance("beta", *BETA)
    setup_with(sandbox, instance="acme")
    before = store_bytes()
    with pytest.raises(setup.SetupError, match="conexão REST difere do journal"):
        setup_with(sandbox, instance="beta")
    assert store_bytes() == before and linked(sandbox) == {"credentialRef": "acme"}
    assert journal(sandbox)["choices"]["instance"] == "acme"
    # Sem opção, o mesmo profile retoma a instância vinculada.
    assert setup_with(sandbox)["instance"] == {"name": "acme", "created": False}
    assert used(fleet) == [ACME, BETA, ACME]


def test_direct_profile_is_not_silently_replaced_by_another_instance(sandbox, fleet):
    run(connected(sandbox))  # conexão direta: host/chave próprios do profile no store pessoal
    instance("acme", *ACME)
    before = (store_bytes(), snapshot(sandbox))
    with pytest.raises(setup.SetupError, match="host/chave próprios.*outro profile"):
        setup_with(sandbox, instance="acme")
    assert (store_bytes(), snapshot(sandbox)) == before
    # Sem --instance o profile continua direto, como em tempo de execução: host/chave próprios prevalecem
    # até sobre um credentialRef gravado depois. Hoje `project credentials set --credential-ref` remove a conexão
    # direta; o estado misto vem de stores gravados por versões anteriores e é montado direto no store.
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["projects"][project_config.load_project_config(sandbox)["id"]]["profiles"]["default"]["credentialRef"] = "acme"
        project_config.save_secret_store(data)
    result = setup_with(sandbox)
    assert result["status"] == "prepared" and "instance" not in result
    assert linked(sandbox) == {"host": API.host, "api_key": API.api_key, "credentialRef": "acme"}
    assert used(fleet) == [(API.host, API.api_key)] * 2


def test_promoting_direct_profile_to_instance_makes_rotation_reach_every_repository(sandbox, fleet):
    run(connected(sandbox))
    created = setup_with(sandbox, instance="shared", host=API.host, api_key=API.api_key)
    assert created["instance"] == {"name": "shared", "created": True}
    assert linked(sandbox) == {"credentialRef": "shared"}  # cópia própria igual removida: a instância passa a valer
    other = sandbox.parent / "other-repo"
    assert setup_with(other, instance="shared")["instance"] == {"name": "shared", "created": False}
    set_project_credentials(other, instance="shared", api_key="synthetic-rotated-key")  # atualização consciente
    assert {resolve_project_credentials(root)["api_key"] for root in (sandbox, other)} == {"synthetic-rotated-key"}


@pytest.mark.parametrize("versioned", [{"host": "https://versioned.test"}, {"credentialRef": "beta"}], ids=["host", "credentialRef"])
def test_repository_config_cannot_shadow_selected_instance(sandbox, fleet, versioned):
    instance("acme", *ACME)
    instance("beta", *BETA)
    sandbox.mkdir()
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": versioned}}))
    before = (store_bytes(), snapshot(sandbox))
    with pytest.raises(setup.SetupError, match="config do repositório"):
        setup_with(sandbox, instance="acme")
    assert (store_bytes(), snapshot(sandbox)) == before and not fleet


def test_versioned_credential_ref_selects_instance_without_option(sandbox, fleet):
    instance("beta", *BETA)
    sandbox.mkdir()
    (sandbox / "n8n-agent.json").write_text(json.dumps({"version": 1, "name": "repo", "workflowsDir": "n8n-workflows", "profiles": {"default": {"credentialRef": "beta"}}}))
    result = setup_with(sandbox)
    assert result["status"] == "prepared" and result["instance"] == {"name": "beta", "created": False}
    assert used(fleet) == [BETA] and linked(sandbox) == {"credentialRef": "beta"}


def test_instance_changed_during_setup_is_neither_overwritten_nor_linked(sandbox, monkeypatch):
    instance("acme", *ACME)
    def build(args):
        client = Connection(args.host, args.api_key)
        original = client.get
        def get(endpoint, **kw):
            if endpoint == "/workflows":
                instance("acme", ACME[0], "synthetic-rotated-key")  # outra execução atualiza a instância no meio do setup
            return original(endpoint, **kw)
        client.get = get
        return client
    monkeypatch.setattr(setup, "build_client", build)
    with pytest.raises(setup.SetupError, match="mudou durante o setup"):
        setup_with(sandbox, instance="acme")
    assert store()["instances"] == {"acme": {"host": ACME[0], "api_key": "synthetic-rotated-key"}}
    assert not store()["projects"]


def test_concurrent_creation_of_same_instance_never_overwrites(sandbox, fleet):
    from test_setup_concurrency import concurrently
    roots = [sandbox.parent / name for name in ("r1", "r2")]
    outcomes = concurrently(*(lambda root=root, key=key: setup_with(root, instance="shared", host=ACME[0], api_key=key)
                              for root, key in zip(roots, ("synthetic-key-1", "synthetic-key-2"))))
    won = [index for index, outcome in enumerate(outcomes) if not isinstance(outcome, BaseException)]
    assert len(won) == 1 and outcomes[won[0]]["instance"] == {"name": "shared", "created": True}
    lost = outcomes[1 - won[0]]
    # Conforme o timing: a instância já existia na validação inicial, ou surgiu durante o setup (revalidação sob o lock).
    assert isinstance(lost, setup.SetupError) and ("mudou durante o setup" in str(lost) or "divergem da instância global 'shared'" in str(lost))
    assert store()["instances"]["shared"] == {"host": ACME[0], "api_key": f"synthetic-key-{won[0] + 1}"}
    assert linked(roots[won[0]]) == {"credentialRef": "shared"}
    assert project_config.load_project_config(roots[1 - won[0]])["id"] not in store()["projects"]
    # A recusa não prendeu o perdedor à própria chave no journal: retomar vinculando à instância vencedora funciona.
    retry = setup_with(roots[1 - won[0]], instance="shared")
    assert retry["status"] == "prepared" and retry["instance"] == {"name": "shared", "created": False}
    assert linked(roots[1 - won[0]]) == {"credentialRef": "shared"}


def test_link_waits_for_personal_store_lock_and_changes_nothing_when_busy(sandbox, fleet, monkeypatch):
    from common import file_lock
    from test_setup_concurrency import held_by_another_process
    instance("acme", *ACME)
    before = store_bytes()
    monkeypatch.setattr(file_lock, "LOCK_TIMEOUT", 0.3)
    path = project_config.secret_store_path()
    with held_by_another_process(path.with_name(path.name + ".lock")):
        with pytest.raises(setup.SetupError, match="store pessoal.*aguarde"):
            setup_with(sandbox, instance="acme")
    assert store_bytes() == before
    assert setup_with(sandbox, instance="acme")["status"] == "prepared" and linked(sandbox) == {"credentialRef": "acme"}


def test_link_instance_never_alters_an_existing_instance(sandbox):
    instance("acme", *ACME)
    project_config.link_instance(sandbox, profile="default", instance="acme", host="https://other.test", api_key="synthetic-other-key")
    assert store()["instances"] == {"acme": {"host": ACME[0], "api_key": ACME[1]}}
    assert linked(sandbox) == {"credentialRef": "acme"}
    with pytest.raises(ValueError, match="exige host e api_key"):
        project_config.link_instance(sandbox, profile="other", instance="missing", host=ACME[0])
    assert set(store()["instances"]) == {"acme"}


def test_dry_run_plans_instance_without_writing(sandbox):
    instance("acme", *ACME)
    before = store_bytes()
    result = run({"root": sandbox, "local_only": False, "instance": "acme", "dry_run": True})
    assert result["plan"]["instance"] == "acme" and ACME[1] not in json.dumps(result)
    assert not sandbox.exists() and store_bytes() == before


def test_local_only_defers_instance_binding(sandbox):
    instance("acme", *ACME)
    before = store_bytes()
    result = run({"root": sandbox, "local_only": True, "instance": "acme"})
    assert result["status"] == "prepared" and any("instância global" in item and "local-only" in item for item in result["pending"])
    assert store_bytes() == before


# Regressões da verificação adversarial: host validado = host usado em execução, opção x ambiente,
# chave no config do repositório, seleção implícita só de instância completa e identidade só após o vínculo.


def test_instance_saved_with_screen_url_is_refused_instead_of_validating_another_url(sandbox, fleet):
    instance("acme", ACME[0] + "/settings/api", ACME[1])  # como `credentials set --host <URL da tela>` grava
    before = store_bytes()
    with pytest.raises(setup.SetupError, match="sem normalizar"):
        setup_with(sandbox, instance="acme")
    assert store_bytes() == before and not fleet


def test_repository_host_in_screen_url_form_is_refused_for_instance(sandbox, fleet):
    instance("acme", *ACME)
    sandbox.mkdir(parents=True, exist_ok=True)
    (sandbox / "n8n-agent.local.json").write_text(json.dumps({"profiles": {"default": {"host": ACME[0] + "/settings/api"}}}))
    with pytest.raises(setup.SetupError, match="host diferente"):
        setup_with(sandbox, instance="acme")
    assert not fleet


@pytest.mark.parametrize("env", [("N8N_API_KEY", "synthetic-other-key"), ("N8N_HOST", "https://other.test")])
def test_option_cannot_mask_divergent_environment_for_instance(sandbox, fleet, monkeypatch, env):
    instance("acme", *ACME)
    monkeypatch.setenv(*env)
    before = store_bytes()
    with pytest.raises(setup.SetupError, match="divergem entre opção e ambiente"):
        setup_with(sandbox, instance="acme", host=ACME[0], api_key=ACME[1])
    assert store_bytes() == before and not fleet


def test_assistant_asks_key_of_new_instance_even_with_environment_key(sandbox, fleet, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", "synthetic-env-key")
    asked = []
    def hidden(label):
        asked.append(label)
        return ACME[1]
    answers = {"Conexão": "acme", "Host REST da nova instância": ACME[0]}
    def prompt(label):
        return next((value for key, value in answers.items() if label.startswith(key)), "")
    with pytest.raises(setup.SetupError, match="divergem entre opção e ambiente"):
        run({"root": sandbox, "local_only": False, "remote_project_id": "p1"}, interactive=True, prompt=prompt, hidden=hidden)
    assert any("nova instância" in label and "N8N_API_KEY" in label for label in asked)
    assert "acme" not in store()["instances"] and not fleet


def test_repository_config_key_blocks_linking_even_when_equal(sandbox, fleet):
    instance("acme", *ACME)
    sandbox.mkdir(parents=True, exist_ok=True)
    (sandbox / "n8n-agent.local.json").write_text(json.dumps({"profiles": {"default": {"api_key": ACME[1]}}}))
    with pytest.raises(setup.SetupError, match="define a chave deste profile"):
        setup_with(sandbox, instance="acme")
    assert not fleet


def test_secrets_only_instance_reference_keeps_direct_connection(sandbox, fleet):
    with project_config.secret_store_lock():
        data = project_config.load_secret_store()
        data["instances"]["native-only"] = {"secrets": {"nativeMcpUrl": "https://mcp.test/mcp"}}
        project_config.save_secret_store(data)
    set_project_credentials(sandbox, profile="default", credential_ref="native-only")
    result = setup_with(sandbox, host=ACME[0], api_key=ACME[1])
    assert result["status"] == "prepared" and "instance" not in result and used(fleet) == [ACME]
    assert store()["instances"]["native-only"] == {"secrets": {"nativeMcpUrl": "https://mcp.test/mcp"}}


def test_repository_direct_connection_wins_over_old_credential_ref(sandbox, fleet):
    instance("acme", *ACME)
    set_project_credentials(sandbox, profile="default", credential_ref="acme")
    sandbox.mkdir(parents=True, exist_ok=True)
    (sandbox / "n8n-agent.local.json").write_text(json.dumps({"profiles": {"default": {"host": BETA[0], "api_key": BETA[1]}}}))
    result = setup_with(sandbox)
    assert result["status"] == "prepared" and "instance" not in result and used(fleet) == [BETA]
    assert store()["instances"]["acme"] == {"host": ACME[0], "api_key": ACME[1]}


def test_refusal_under_store_lock_does_not_bind_profile_to_unused_connection(sandbox, fleet, monkeypatch):
    instance("acme", *ACME)
    real_plan, calls = setup._instance_plan, []
    def rotating(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:  # revalidação sob o lock: outra execução rotacionou a chave da instância
            instance("acme", ACME[0], "synthetic-rotated-key")
        return real_plan(*args, **kwargs)
    monkeypatch.setattr(setup, "_instance_plan", rotating)
    with pytest.raises(setup.SetupError, match="mudou durante o setup"):
        setup_with(sandbox, instance="acme")
    assert "remote_identity" not in journal(sandbox)
    monkeypatch.setattr(setup, "_instance_plan", real_plan)
    result = setup_with(sandbox, instance="acme")
    assert result["status"] == "prepared" and used(fleet)[-1] == (ACME[0], "synthetic-rotated-key")
    assert linked(sandbox) == {"credentialRef": "acme"}


def test_direta_is_a_reserved_instance_name(sandbox, fleet):
    with pytest.raises(setup.SetupError, match="reservado"):
        setup_with(sandbox, instance="Direta", host=ACME[0], api_key=ACME[1])
    assert "Direta" not in store()["instances"] and not fleet
