#!/usr/bin/env python3
"""Explicit installed-wheel smoke; never imported by pytest and never contacts n8n.

Needs uv on PATH. Installation may fetch declared wheel dependencies unless
--offline/--wheelhouse is supplied. All product processes run outside the checkout.
"""
from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread


def native_fixture(command, env: dict, consumer: Path) -> dict:
    """Exercise the installed native bridge against our loopback textual fixture."""
    manual, globals_type, http = ("n8n-nodes-base.manualTrigger", "n8n-nodes-globals.globalConstants",
                                 "n8n-nodes-base.httpRequest")
    errors, calls = [], []
    token = "synthetic-installed-wheel-token"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                check(self.headers.get("Authorization") == f"Bearer {token}", "Fixture auth mismatch")
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = request["method"]
                calls.append(method)
                if method == "notifications/initialized":
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if method == "initialize":
                    result = {"protocolVersion": "2025-06-18", "serverInfo": {"name": "local-fixture", "version": "1"}}
                elif method == "tools/list":
                    result = {"tools": [{"name": name, "annotations": {"readOnlyHint": True}}
                                        for name in ("search_nodes", "get_node_types", "validate_node_config")]}
                elif method == "tools/call":
                    name, args = request["params"]["name"], request["params"]["arguments"]
                    if name == "search_nodes":
                        kind = args["queries"][0]
                        display = {manual: "Manual", globals_type: "Globals", http: "HTTP"}[kind]
                        version = 4.5 if kind == http else 1
                        data = {"results": f"- {kind}\n  Display Name: {display}\n  Version: {version}\n  Description: Offline fixture\n"}
                    elif name == "get_node_types":
                        kind = args["nodeIds"][0]["nodeId"]
                        definitions = {manual: "export interface ManualV1Params {}",
                            globals_type: "export interface GlobalsV1Params {}\nexport interface GlobalsV1Credentials { globalConstantsApi: CredentialReference; }",
                            http: 'export interface HttpV45Params { /** @default GET */ method?: "GET" | "POST"; url: string; }'}
                        data = {"definitions": definitions[kind]}
                    elif name == "validate_node_config":
                        data = {"valid": True, "results": [{"valid": True}]}
                    else:
                        raise RuntimeError("Unexpected native tool")
                    result = {"structuredContent": data, "content": [{"type": "text", "text": json.dumps(data)}]}
                else:
                    raise RuntimeError("Unexpected native method")
                body = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "synthetic-fixture-session")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                errors.append(str(exc))
                self.send_error(500, "Local fixture failed")

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    previous = env.copy()
    env.update(N8N_AGENT_LOCAL_ONLY="false", N8N_MCP_URL=f"http://127.0.0.1:{server.server_port}/mcp", N8N_MCP_TOKEN=token)
    try:
        workflow = consumer / "n8n-workflows" / "native-fixture.json"
        workflow.write_text(json.dumps({"name": "Native fixture", "nodes": [], "connections": {}, "settings": {}}))

        def scaffold(kind, *extra):
            return json.loads(command("nodes", "scaffold", kind, "--native", "--workflow", "native-fixture",
                                      "--format", "json", *extra).stdout)

        before = workflow.read_bytes()
        check(not scaffold(manual)["applied"] and workflow.read_bytes() == before, "Native dry-run changed graph")
        results = [scaffold(manual, "--apply"),
                   scaffold(globals_type, "--credential-ref", "globalConstantsApi=synthetic-ref:Fixture Globals", "--apply"),
                   scaffold(http, "--param", "url=https://example.test", "--validate-native", "--apply")]
        check(all(item["applied"] and item["local_ready"] and not item["ready"] and
                  item["readiness"]["execution"] == "not_validated" for item in results),
              "Fixture graph falsely claims runtime readiness")
        for source, target in (("Manual", "Globals"), ("Globals", "HTTP")):
            command("local", "connect", "native-fixture", "--from", source, "--to", target, "--apply", "--format", "json")
        graph = json.loads(workflow.read_text())
        check(len(graph["nodes"]) == 3 and graph["settings"] == {}, "Fixture graph missing nodes/settings")
        check(graph["connections"]["Manual"]["main"][0][0]["node"] == "Globals" and
              graph["connections"]["Globals"]["main"][0][0]["node"] == "HTTP", "Fixture graph connections failed")
        for cache in (Path(env["XDG_CACHE_HOME"])).rglob("*.json"):
            check(token not in cache.read_text(), "Native fixture token leaked to cache")
        check(not errors and "tools/call" in calls, f"Native fixture failed: {errors}")
        return {"transport": "Streamable HTTP loopback fixture", "response": "results:string/definitions:string",
                "graph": "Manual → Globals → HTTP", "execution": "not_validated"}
    finally:
        env.clear()
        env.update(previous)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def check(condition: object, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def smoke(wheel: Path, scratch: Path, uv: str, *, offline: bool = False,
          wheelhouse: Path | None = None) -> dict:
    home, consumer, venv = (scratch / name for name in ("home", "consumer", "venv"))
    home.mkdir()
    consumer.mkdir()
    checkout_candidates = {Path(__file__).resolve().parents[1], wheel.parent.parent}
    for checkout in checkout_candidates:
        if (checkout / "pyproject.toml").is_file():
            check(not consumer.is_relative_to(checkout),
                  "Temporary consumer must be outside checkout; set TMPDIR to an external directory")
    # Deliberately do not inherit credentials, client homes, PYTHONPATH/PYTHONHOME,
    # N8N_AGENT_ROOT, uv environment selectors, or the user's XDG directories.
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(home),
           "XDG_CONFIG_HOME": str(home / "config"), "XDG_CACHE_HOME": str(home / "cache"),
           "XDG_DATA_HOME": str(home / "data"), "UV_CACHE_DIR": str(scratch / "uv-cache"),
           "UV_PYTHON_DOWNLOADS": "never", "N8N_AGENT_LOCAL_ONLY": "1"}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    def run(args: list[str | Path], *, input_text: str | None = None,
            success: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run([str(arg) for arg in args], cwd=consumer, env=env,
                                text=True, input=input_text, capture_output=True, timeout=120)
        check((result.returncode == 0) == success,
              f"Command failed expectation: {args}\n{result.stdout}\n{result.stderr}")
        return result

    run([uv, "venv", "--python", sys.executable, venv])
    bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
    python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    cli = bin_dir / ("n8n-agent.exe" if os.name == "nt" else "n8n-agent")
    mcp_cli = bin_dir / ("n8n-agent-mcp.exe" if os.name == "nt" else "n8n-agent-mcp")
    install = [uv, "pip", "install", "--python", str(python), str(wheel)]
    if offline:
        install.append("--offline")
    if wheelhouse:
        install.extend(["--no-index", "--find-links", str(wheelhouse)])
    run(install)
    env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]

    def command(*args: str, success: bool = True) -> subprocess.CompletedProcess:
        return run([python, "-I", "-m", "n8n_agent.cli", *args], success=success)

    run([cli, "--help"])
    command("cloud", "workflow", "unarchive", "--help")
    command("project", "init", "--root", str(consumer), "--name", "Wheel smoke",
            "--with-context", "--format", "json")
    # -I eliminates cwd/environment imports. Every package origin must be inside
    # this new venv, including assets and prompt modules.
    probe = '''import importlib, json, pathlib, sys
from importlib import resources
from n8n_project.registration import validate_skill
modules = ["n8n_agent", "mcp_server", "common.capabilities", "common.export_safety", "common.sync_resolution", "n8n_cloud.data_tables", "n8n_project.setup", "n8n_cloud.lifecycle",
           "n8n_nodes.catalog", "n8n_project.registration", "n8n_agent.assets", "prompts"]
origins = {name: str(pathlib.Path(importlib.import_module(name).__file__).resolve()) for name in modules}
for path in origins.values():
    assert pathlib.Path(path).is_relative_to(pathlib.Path(sys.prefix).resolve()), path
    assert "site-packages" in pathlib.Path(path).parts, path
assets = resources.files("n8n_agent.assets")
assert json.loads(assets.joinpath(".codex-plugin/plugin.json").read_text())["skills"] == "./skills/"
assert "mcpServers" in json.loads(assets.joinpath(".mcp.json").read_text())
assert validate_skill(assets.joinpath("skills/n8n-agent/SKILL.md").read_text())["name"] == "n8n-agent"
assert resources.files("prompts").joinpath("PROMPT_INICIAL_N8N_AGENTE.md").read_text().strip()
print(json.dumps(origins))
'''
    origins = json.loads(run([python, "-I", "-c", probe]).stdout)
    check(list((consumer / "context" / "n8n-agent").glob("*.md")), "Context templates missing")

    # Preserve unrelated servers and skill files in all four documented formats.
    paths = {"codex": ".codex/config.toml", "claude": ".mcp.json",
             "gemini": ".gemini/settings.json", "copilot": ".github/mcp.json"}
    skills = {"codex": ".agents", "claude": ".claude", "gemini": ".gemini", "copilot": ".github"}
    for client, relative in paths.items():
        path = consumer / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('[mcp_servers.unrelated]\ncommand = "keep-me"\n' if client == "codex"
                        else json.dumps({"mcpServers": {"unrelated": {"command": "keep-me"}}}))
        other = consumer / skills[client] / "skills" / "unrelated" / "SKILL.md"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("preserve unrelated skill")
        before = path.read_bytes()
        preview = json.loads(command("project", "register", "--client", client, "--apply",
                                     "--dry-run", "--format", "json").stdout)
        check(not preview["applied"] and path.read_bytes() == before, "Registration dry-run wrote files")
        result = json.loads(command("project", "register", "--client", client, "--apply", "--format", "json").stdout)
        check(result["state"] == "complete" and result["applied"], "Registration failed")
        saved = path.read_bytes()
        again = json.loads(command("project", "register", "--client", client, "--apply", "--format", "json").stdout)
        check(not again["written"] and path.read_bytes() == saved, "Registration is not idempotent")
        check("keep-me" in path.read_text() and other.read_text() == "preserve unrelated skill",
              "Registration changed unrelated content")

    workflow = consumer / "n8n-workflows" / "wheel-smoke.json"
    workflow.write_text(json.dumps({"name": "Wheel smoke", "nodes": [], "connections": {}, "settings": {}}))
    add = ("local", "add-node", "wheel-smoke", "--name", "Manual", "--type",
           "n8n-nodes-base.manualTrigger", "--typeVersion", "1", "--format", "json")
    before = workflow.read_bytes()
    check(not json.loads(command(*add).stdout)["applied"] and workflow.read_bytes() == before,
          "Local dry-run changed workflow")
    check(json.loads(command(*add, "--apply").stdout)["applied"], "Local add-node did not apply")
    command(*add, "--apply", success=False)  # duplicate name must fail safely
    check(len(json.loads(workflow.read_text())["nodes"]) == 1, "Error damaged workflow")
    command("local", "validate", "wheel-smoke", "--format", "json")
    history_plan = json.loads(command("cloud", "lifecycle", "history", "--workflow-id", "synthetic-workflow",
                                      "--dry-run", "--format", "json").stdout)
    check(history_plan["network"] is False and history_plan["state"] == "local_plan", "Lifecycle dry-run reached network")
    forbidden_directory = scratch / "dry-run-must-not-exist"
    forbidden_output = forbidden_directory / "nested" / "plan.json"
    redirected_plan = json.loads(command("cloud", "lifecycle", "history", "--workflow-id", "synthetic-workflow",
                                        "--dry-run", "--output", str(forbidden_output), "--format", "json").stdout)
    check(redirected_plan["dry_run"] and redirected_plan["state"] == "local_plan" and
          redirected_plan["network"] is False and redirected_plan["action"] == "history",
          "Lifecycle dry-run with output did not return a local stdout plan")
    check(not forbidden_output.exists() and not forbidden_directory.exists(), "Lifecycle dry-run wrote output/directories")
    blocked = command("cloud", "discover", "--format", "json", success=False)
    check("local-only" in blocked.stderr, "Cloud was not blocked before credentials/network")

    def message(identifier: int | None, method: str, params: dict | None = None) -> dict:
        data = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if identifier is not None:
            data["id"] = identifier
        return data

    requests = [message(1, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                         "clientInfo": {"name": "installed-wheel-smoke", "version": "1"}}),
                message(None, "notifications/initialized"), message(2, "tools/list"),
                message(3, "prompts/list"), message(4, "prompts/get", {"name": "n8n_agent_context"}),
                message(5, "resources/list"), message(6, "resources/read", {"uri": "n8n-agent://prompts/context"}),
                message(7, "tools/call", {"name": "n8n_local_add_node", "arguments": {}}),
                # Synchronous server ignores cancellation notifications; this tests
                # stream recovery, not interruption of an in-flight remote mutation.
                message(None, "notifications/cancelled", {"requestId": 7, "reason": "smoke"}),
                message(8, "tools/call", {"name": "project_mode_set", "arguments": {"mode": "local-only", "scope": "session"}}),
                message(9, "tools/call", {"name": "n8n_cloud_discover", "arguments": {}}),
                message(10, "tools/call", {"name": "n8n_nodes_search", "arguments": {"query": "http", "native": True}}),
                message(11, "tools/call", {"name": "project_doctor", "arguments": {"online": True, "native": True}}),
                message(12, "tools/call", {"name": "project_mode_read", "arguments": {}}),
                message(15, "tools/call", {"name": "project_setup", "arguments": {"local_only": False,
                    "bootstrap": "pull", "remote_project_id": "synthetic-project", "allow_all_scope": True,
                    "apply_remote": True, "dry_run": True}}),
                message(13, "tools/call", {"name": "project_mode_set", "arguments": {"mode": "cloud-ok", "scope": "session"}}),
                message(14, "tools/call", {"name": "project_config_read", "arguments": {}})]
    config = json.loads((consumer / ".mcp.json").read_text())
    launch_args = config["mcpServers"]["n8n-agent"]["args"]
    wire = "{malformed\n" + "".join(json.dumps(item) + "\n" for item in requests)
    env["N8N_AGENT_LOCAL_ONLY"] = "false"  # Prove the session guard independently.
    before_mcp = {path: path.read_bytes() for path in consumer.rglob("*") if path.is_file()}
    replies = [json.loads(line) for line in run([cli, *launch_args], input_text=wire).stdout.splitlines()]
    env["N8N_AGENT_LOCAL_ONLY"] = "1"
    check(replies[0]["error"]["code"] == -32700, "Malformed JSON was not reported")
    by_id = {item["id"]: item for item in replies if item.get("id") is not None}
    check(len(replies) == 16, "Notification unexpectedly produced a response")
    check(by_id[1]["result"]["serverInfo"]["name"] == "n8n-agent-mcp", "MCP initialize failed")
    names = {item["name"] for item in by_id[2]["result"]["tools"]}
    workflow_schema = next(item["inputSchema"] for item in by_id[2]["result"]["tools"]
                           if item["name"] == "n8n_cloud_workflow")
    check({"remote_project_id", "remote_folder_id", "recursive", "archived", "project_id"} <=
          workflow_schema["properties"].keys(), "Workflow source/destination selectors missing from installed MCP")
    expected = {"project_register", "project_setup", "project_doctor", "n8n_cloud_discover", "n8n_cloud_tags",
                "n8n_cloud_api", "n8n_cloud_data_tables", "n8n_cloud_lifecycle", "n8n_nodes_scaffold", "n8n_nodes_describe",
                "n8n_local_add_node", "n8n_local_remove_node", "n8n_local_connect"}
    check(expected <= names, f"Expected MCP tools missing: {expected - names}")
    check(by_id[3]["result"]["prompts"] and by_id[4]["result"]["messages"], "Packaged prompt unavailable")
    check(by_id[5]["result"]["resources"] and by_id[6]["result"]["contents"], "Packaged resource unavailable")
    check(by_id[7]["result"]["isError"], "Invalid tool call did not fail")
    for identifier in (9, 10):
        check(by_id[identifier]["result"]["isError"] and "local-only" in by_id[identifier]["result"]["content"][0]["text"],
              "MCP session local-only did not block REST/native before connection")
    session_doctor = json.loads(by_id[11]["result"]["content"][0]["text"])
    check(session_doctor["rest"]["status"] == "blocked_local_only" and
          session_doctor["native"]["status"] == "blocked_local_only", "Session doctor attempted online checks")
    check("env_local_only: false" in by_id[12]["result"]["content"][0]["text"], "Session guard leaked environment")
    setup_session_plan = json.loads(by_id[15]["result"]["content"][0]["text"])
    check(setup_session_plan["dry_run"] and setup_session_plan["plan"]["local_only"] and
          setup_session_plan["plan"]["remote"] == [], "Installed MCP setup bypassed session local-only")
    check(before_mcp == {path: path.read_bytes() for path in consumer.rglob("*") if path.is_file()},
          "Installed MCP session/dry-run changed consumer files")
    check("effective_local_only: false" in by_id[13]["result"]["content"][0]["text"], "Session guard could not clear")
    check(not by_id[14]["result"]["isError"], "MCP did not recover after error/cancellation notification")
    # Exercise the second installed console entrypoint independently.
    direct = run([mcp_cli], input_text=json.dumps(message(1, "initialize")) + "\n")
    check(json.loads(direct.stdout)["result"]["serverInfo"]["name"] == "n8n-agent-mcp", "MCP entrypoint failed")
    doctor = json.loads(command("doctor", "--format", "json").stdout)
    check(doctor["local_mcp"]["status"] == "ok" and doctor["rest"]["status"] == "not_requested",
          "Offline doctor failed")
    native = native_fixture(command, env, consumer)
    # Setup must also work from the wheel in an existing consumer directory.
    # Its persistent local-only setting belongs to this separate disposable root.
    setup_consumer = scratch / "setup-consumer"
    setup_consumer.mkdir()
    (setup_consumer / "README.md").write_text("preserve existing repository notes")
    (setup_consumer / ".mcp.json").write_text(json.dumps({"mcpServers": {"unrelated": {"command": "keep-me"}}}))
    setup_args = ("project", "setup", "--root", str(setup_consumer), "--non-interactive",
                  "--local-only", "--client", "claude", "--format", "json")
    before_setup = {path.name: path.read_bytes() for path in setup_consumer.iterdir()}
    preview = json.loads(command(*setup_args, "--dry-run").stdout)
    check(preview["dry_run_kind"] == "local_read_only" and
          before_setup == {path.name: path.read_bytes() for path in setup_consumer.iterdir()},
          "Installed setup dry-run changed existing repository")
    prepared = json.loads(command(*setup_args).stdout)
    check(prepared["status"] == "prepared" and prepared["local_ready"] and not prepared["ready"],
          "Installed local setup did not preserve readiness distinction")
    check((setup_consumer / "README.md").read_text() == "preserve existing repository notes" and
          json.loads((setup_consumer / ".mcp.json").read_text())["mcpServers"]["unrelated"]["command"] == "keep-me",
          "Installed setup changed preexisting repository content")
    resumed = json.loads(command(*setup_args).stdout)
    check(resumed["status"] == "prepared" and all(not item["written"] for item in resumed["registrations"]),
          "Installed setup registration was not resumable/idempotent")
    return {"status": "pass", "wheel": wheel.name, "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            "python": sys.version.split()[0], "platform": sys.platform, "imports": origins, "mcp_tools": len(names),
            "client_formats": list(paths), "consumer_outside_checkout": True,
            "native_n8n": "not_requested", "real_client_discovery": "not_tested",
            "native_fixture": native,
            "setup": "existing repository/local-only/dry-run/resume; external readiness pending",
            "cancellation": "notification/recovery only; synchronous dispatch"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--offline", action="store_true", help="Disable dependency downloads (use with wheelhouse).")
    parser.add_argument("--wheelhouse", type=Path, help="Directory containing all dependency wheels; no package index.")
    parser.add_argument("--report", type=Path, help="Write a JSON report outside the temporary environment.")
    args = parser.parse_args()
    wheel = args.wheel.expanduser().resolve()
    check(wheel.is_file() and wheel.suffix == ".whl", "Provide an existing built .whl")
    uv = shutil.which("uv")
    check(uv, "uv is required on PATH")
    with tempfile.TemporaryDirectory(prefix="n8n-wheel-smoke-") as temporary:
        report = smoke(wheel, Path(temporary), uv, offline=args.offline,
                       wheelhouse=args.wheelhouse.resolve() if args.wheelhouse else None)
    # Paths in the report are evidence of the deleted isolated environment.
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        args.report.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
