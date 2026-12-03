from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def env_with_paths(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{ROOT / 'tools'}:{ROOT}:{env.get('PYTHONPATH', '')}"
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    env.pop("N8N_HOST", None)
    env.pop("N8N_API_URL", None)
    env.pop("N8N_API_KEY", None)
    return env


def run_cli(args: list[str], tmp_path: Path, *, env: dict[str, str] | None = None, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "n8n_agent.cli", *args],
        cwd=ROOT,
        env=env or env_with_paths(tmp_path),
        input=input_text,
        text=True,
        capture_output=True,
        timeout=30,
    )


def write_workflow(path: Path, *, workflow_id: str = "wf_1", name: str = "Demo Workflow") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "name": name,
                "id": workflow_id,
                "active": False,
                "nodes": [
                    {
                        "parameters": {"url": "https://example.com"},
                        "type": "n8n-nodes-base.httpRequest",
                        "typeVersion": 4,
                        "position": [0, 0],
                        "id": "node_1",
                        "name": "Fetch Example",
                    }
                ],
                "connections": {},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def test_cli_help() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "n8n_agent.cli", "--help"],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": f"{ROOT / 'tools'}:{ROOT}"},
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0
    assert "n8n-agent project init" in result.stdout
    assert "project scope <init|show|add|remove>" in result.stdout


def test_project_init_and_scope_show(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    result = run_cli(
        [
            "project",
            "init",
            "--root",
            str(project),
            "--name",
            "demo",
            "--profile",
            "prod",
            "--host",
            "https://n8n.example.com",
            "--with-readme",
            "--with-mcp",
            "--with-context",
            "--format",
            "json",
        ],
        tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert (project / "n8n-agent.json").exists()
    assert (project / ".mcp.json").exists()
    assert (project / ".n8n-agent" / "cloud-scope.json").exists()
    assert (project / "context" / "n8n-agent" / "credenciais-e-profiles.md").exists()
    mcp = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))
    assert mcp["mcpServers"]["n8n-agent"]["args"] == ["mcp", "--project-id", json.loads((project / "n8n-agent.json").read_text())["id"]]

    shown = run_cli(["project", "scope", "--root", str(project), "--format", "json", "show"], tmp_path)
    assert shown.returncode == 0, shown.stderr
    payload = json.loads(shown.stdout)
    assert payload["scope"]["mode"] == "manifest"
    assert payload["scope"]["workflowIds"] == []


def test_credentials_set_list_with_temp_store(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    env = env_with_paths(tmp_path)
    assert run_cli(["project", "init", "--root", str(project), "--profile", "prod"], tmp_path, env=env).returncode == 0

    saved = run_cli(
        [
            "project",
            "credentials",
            "--root",
            str(project),
            "--format",
            "json",
            "set",
            "--profile",
            "prod",
            "--host",
            "https://n8n.example.com",
            "--api-key-stdin",
        ],
        tmp_path,
        env=env,
        input_text="secret-key\n",
    )
    assert saved.returncode == 0, saved.stderr
    payload = json.loads(saved.stdout)
    assert payload["host_set"] is True
    assert payload["api_key_set"] is True

    listed = run_cli(["project", "credentials", "--root", str(project), "--format", "json", "list"], tmp_path, env=env)
    assert listed.returncode == 0, listed.stderr
    profiles = {item["profile"]: item for item in json.loads(listed.stdout)["profiles"]}
    assert profiles["prod"]["api_key_set"] is True
    assert "secret-key" not in (project / "n8n-agent.json").read_text(encoding="utf-8")


def test_local_only_blocks_cloud_before_credentials(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    env = env_with_paths(tmp_path)
    env["N8N_AGENT_LOCAL_ONLY"] = "1"
    assert run_cli(["project", "init", "--root", str(project)], tmp_path, env=env).returncode == 0

    result = run_cli(["cloud", "list", "--root", str(project), "--scope", "--format", "text"], tmp_path, env=env)
    assert result.returncode != 0
    assert "Cloud bloqueada por local-only mode" in result.stderr
    assert "Credenciais n8n não encontradas" not in result.stderr


def test_cloud_requires_initialized_project_before_credentials(tmp_path: Path) -> None:
    project = tmp_path / "not-initialized"
    project.mkdir()
    env = env_with_paths(tmp_path)

    result = run_cli(["cloud", "list", "--root", str(project), "--scope", "--format", "text"], tmp_path, env=env)
    assert result.returncode != 0
    assert "Esta pasta não tem n8n-agent.json" in result.stderr
    assert "Credenciais n8n não encontradas" not in result.stderr


def test_cloud_api_write_requires_explicit_write(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    env = env_with_paths(tmp_path)
    assert run_cli(["project", "init", "--root", str(project)], tmp_path, env=env).returncode == 0

    result = run_cli(["cloud", "api", "--root", str(project), "POST", "/tags", "--body-json", '{"name":"demo"}'], tmp_path, env=env)
    assert result.returncode != 0
    assert "POST requer --write" in result.stderr
    assert "Credenciais n8n não encontradas" not in result.stderr


def test_examples_ingest_ignores_non_workflow_and_search_read(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    env = env_with_paths(tmp_path)
    assert run_cli(["project", "init", "--root", str(project)], tmp_path, env=env).returncode == 0
    write_workflow(project / "n8n-workflows" / "demo.json")
    (project / "n8n-workflows" / "not-workflow.json").write_text('{"hello": "world"}\n', encoding="utf-8")

    ingested = run_cli(["examples", "ingest", "--root", str(project), "--format", "json", "--all"], tmp_path, env=env)
    assert ingested.returncode == 0, ingested.stderr
    payload = json.loads(ingested.stdout)
    assert payload["created_or_updated"] == 1
    assert payload["warnings"][0]["skipped"] is True

    searched = run_cli(["examples", "search", "--root", str(project), "--format", "json", "--type", "httpRequest"], tmp_path, env=env)
    assert searched.returncode == 0, searched.stderr
    hits = json.loads(searched.stdout)["hits"]
    assert len(hits) == 1

    read = run_cli(["examples", "read", "--root", str(project), hits[0]["id"]], tmp_path, env=env)
    assert read.returncode == 0, read.stderr
    assert "Fetch Example" in read.stdout


def test_slug_path_rules(tmp_path: Path) -> None:
    sys.path.insert(0, str(ROOT / "tools"))
    from common.project_config import workflow_relative_path

    project = tmp_path / "proj"
    config = {
        "sync": {
            "layout": "flat",
            "pathRules": [{"match": "Funil 1", "path": "funil-1"}],
        }
    }
    path = workflow_relative_path(project, {"name": "CS Funil 1 / Onboarding", "id": "abc"}, config)
    assert path.as_posix() == "funil-1/cs-funil-1-onboarding.json"


def test_mcp_initialize_tools_and_project_config(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    env = env_with_paths(tmp_path)
    assert run_cli(["project", "init", "--root", str(project), "--profile", "prod"], tmp_path, env=env).returncode == 0
    env["N8N_AGENT_ROOT"] = str(project)

    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "mcp_server.py")],
        cwd=ROOT,
        env=env,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None

    def rpc(message: dict[str, object]) -> dict[str, object]:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    initialized = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert initialized["result"]["serverInfo"]["name"] == "n8n-agent-mcp"
    tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tool_names = {item["name"] for item in tools["result"]["tools"]}
    assert "project_config_read" in tool_names
    assert "project_scope_read" in tool_names
    assert "n8n_cloud_api" in tool_names
    config = rpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "project_config_read", "arguments": {}},
        }
    )
    assert config["result"]["isError"] is False
    assert "project_id" in config["result"]["content"][0]["text"]
    proc.kill()
    proc.wait(timeout=5)
