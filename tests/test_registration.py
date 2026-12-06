from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import tomlkit
import yaml

from n8n_agent.mcp_launcher import resolve_registered_root
from n8n_project.registration import (apply_registration_plan, asset_root, plan_registration, register_client, validate_skill)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "n8n-agent.json").write_text(json.dumps({"id": "test-project", "version": 1}))
    return root


def test_real_skill_yaml_and_old_description_regression():
    text = asset_root().joinpath("skills/n8n-agent/SKILL.md").read_text()
    metadata = validate_skill(text)
    assert metadata["name"] == "n8n-agent"
    assert "n8n-agent-mcp:" in metadata["description"]
    old = text.replace("description: >-\n  ", "description: ")
    with pytest.raises(yaml.YAMLError):
        validate_skill(old)
    assert json.loads(asset_root().joinpath(".codex-plugin/plugin.json").read_text())["skills"] == "./skills/"
    assert "mcpServers" in json.loads(asset_root().joinpath(".mcp.json").read_text())


@pytest.mark.parametrize("client", ["codex", "claude", "gemini", "copilot"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_merge_idempotent_plan_and_identity(project, tmp_path, client, scope):
    home = tmp_path / "home"
    plan = plan_registration(client, scope, project, home=home)
    assert all(not Path(item["path"]).exists() for item in plan["entries"])
    config = Path(plan["entries"][1]["path"])
    config.parent.mkdir(parents=True, exist_ok=True)
    key = "mcp_servers" if client == "codex" else "mcpServers"
    seed = {"theme": "keep", key: {"other": {"command": "other"}}}
    config.write_text(tomlkit.dumps(seed) if client == "codex" else json.dumps(seed))
    result = register_client(client, scope, project, home=home, apply=True)
    assert result["applied"]
    data = tomlkit.parse(config.read_text()) if client == "codex" else json.loads(config.read_text())
    assert data["theme"] == "keep"
    assert data[key]["other"] == {"command": "other"}
    server = data[key]["n8n-agent"]
    assert server["args"][:3] == ["mcp", "--project-id", "test-project"]
    assert ("--root" in server["args"]) == (scope == "user")
    assert str(project) in server["args"] if scope == "user" else str(project) not in config.read_text()
    again = register_client(client, scope, project, home=home, apply=True)
    assert all(item["action"] == "unchanged" for item in again["entries"])
    assert again["written"] == []
    assert all("content" not in item for item in result["entries"])


def test_conflict_and_replace_preserves_other_skill(project, tmp_path):
    plan = plan_registration("claude", "project", project)
    skill = Path(plan["entries"][0]["path"])
    skill.parent.mkdir(parents=True)
    skill.write_text("custom skill")
    other = skill.parent.parent / "other" / "SKILL.md"
    other.parent.mkdir()
    other.write_text("other skill")
    plan = plan_registration("claude", "project", project)
    assert not plan["can_apply"]
    with pytest.raises(ValueError, match="Conflito"):
        apply_registration_plan(plan)
    assert skill.read_text() == "custom skill"
    register_client("claude", "project", project, apply=True, replace=True)
    assert other.read_text() == "other skill"


def test_invalid_and_stale_config_not_overwritten(project):
    path = project / ".mcp.json"
    path.write_text("{broken")
    with pytest.raises(ValueError, match="inválida"):
        register_client("claude", "project", project, apply=True)
    assert not (project / ".claude").exists()
    path.write_text('{}')
    plan = plan_registration("claude", "project", project)
    path.write_text('{"new":true}')
    with pytest.raises(ValueError, match="mudou"):
        apply_registration_plan(plan)
    assert not (project / ".claude").exists()


def test_plan_output_never_leaks_existing_server_secrets(project):
    path = project / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"env": {"TOKEN": "secret-test-value"}}}}))
    result = register_client("claude", "project", project)
    assert "secret-test-value" not in json.dumps(result)
    assert "secret-test-value" in path.read_text()


def test_project_can_move_and_personal_root_is_bound(project, tmp_path, monkeypatch):
    register_client("claude", "project", project, apply=True)
    relocated = tmp_path / "relocated"
    project.rename(relocated)
    subdir = relocated / "subdir"
    subdir.mkdir()
    monkeypatch.delenv("N8N_AGENT_ROOT", raising=False)
    monkeypatch.chdir(subdir)
    assert resolve_registered_root(None, "test-project") == relocated
    with pytest.raises(SystemExit, match="outro projeto"):
        resolve_registered_root(str(relocated), "wrong-id")
    with pytest.raises(SystemExit, match="não encontrado"):
        resolve_registered_root(str(project), "test-project")
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    with pytest.raises(SystemExit, match="não encontrado"):
        resolve_registered_root(None, "test-project")


def test_cli_dry_run_even_with_apply(project, tmp_path):
    result = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "project", "register", "--root", str(project), "--client", "gemini", "--apply", "--dry-run", "--format", "json"], text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert not json.loads(result.stdout)["applied"]
    assert not (project / ".gemini").exists()


def test_partial_write_reports_written_paths_and_recovers(project, monkeypatch):
    import n8n_project.registration as registration
    original = registration.os.replace
    calls = []
    def fail_second(source, destination):
        calls.append(destination)
        if len(calls) == 2:
            raise OSError("simulated storage failure")
        return original(source, destination)
    monkeypatch.setattr(registration.os, "replace", fail_second)
    result = register_client("claude", "project", project, apply=True)
    assert result["state"] == "partial"
    assert not result["applied"]
    assert len(result["written"]) == 1
    assert Path(result["written"][0]).is_file()
    assert not (project / ".mcp.json").exists()
    monkeypatch.setattr(registration.os, "replace", original)
    recovered = register_client("claude", "project", project, apply=True)
    assert recovered["state"] == "complete"
    assert (project / ".mcp.json").is_file()


def test_mcp_and_cli_use_same_sanitized_plan(project):
    env = os.environ.copy()
    env["N8N_AGENT_ROOT"] = str(project)
    env.pop("N8N_API_KEY", None)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "project_register", "arguments": {"client": "gemini"}}}
    result = subprocess.run([sys.executable, "-m", "mcp_server"], input=json.dumps(request) + "\n", cwd=project, env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert "error" not in response
    data = json.loads(response["result"]["content"][0]["text"])
    assert data == register_client("gemini", "project", project)
    assert not (project / ".gemini").exists()


def test_init_with_mcp_preserves_existing_servers(tmp_path):
    root = tmp_path / "new-project"
    root.mkdir()
    existing = {"mcpServers": {"unrelated": {"command": "keep-me"}}, "custom": 42}
    (root / ".mcp.json").write_text(json.dumps(existing))
    result = subprocess.run([sys.executable, "-m", "n8n_agent.cli", "project", "init", "--root", str(root), "--with-mcp", "--format", "json"], text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    data = json.loads((root / ".mcp.json").read_text())
    assert data["mcpServers"]["unrelated"] == {"command": "keep-me"}
    assert data["custom"] == 42
    assert data["mcpServers"]["n8n-agent"]["args"][1] == "--project-id"


def test_copilot_preserves_bare_format_and_reports_precedence(project):
    path = project / ".github/mcp.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"other": {"type": "local", "command": "keep"}}))
    (project / ".mcp.json").write_text('{"mcpServers":{}}')
    result = register_client("copilot", "project", project, apply=True)
    data = json.loads(path.read_text())
    assert "mcpServers" not in data
    assert data["other"]["command"] == "keep"
    assert data["n8n-agent"]["type"] == "local"
    assert "precedência" in result["warnings"][0]


@pytest.mark.parametrize("name", [".n8n-agent.json", "n8n-agent.config.json"])
def test_registration_and_launcher_accept_alternate_config_names(tmp_path, name):
    from n8n_agent.mcp_launcher import resolve_registered_root
    root = tmp_path / "alt"
    root.mkdir()
    (root / name).write_text(json.dumps({"id": "alt-project", "version": 1}))
    plan = register_client("claude", "project", root, home=tmp_path / "home")
    assert plan["entries"] and not plan["conflicts"]
    assert resolve_registered_root(str(root), "alt-project") == root.resolve()
