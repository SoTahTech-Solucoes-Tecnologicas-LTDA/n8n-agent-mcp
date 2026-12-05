---
name: n8n-agent
description: >-
  Use when working on n8n workflow JSON projects with n8n-agent-mcp: inspect/edit workflows locally, manage n8n credentials and profiles, build TOON node examples, run local-only sessions, or sync with n8n Cloud/API only when explicitly requested.
---

# n8n Agent

Use the `n8n-agent-mcp` MCP server when available. Start by calling `project_config_read` or `project_instructions_read mode=summary`; use `mode=full` only when the full prompt is needed.

## Operating Rules

- Treat local workflow JSON as the working source of truth.
- If the user asks to work only local, call `project_mode_set mode=local-only scope=session` and avoid every `n8n_cloud_*` tool.
- Use cloud tools only when the user asks for remote status, diff, pull, push, sync, executions, tags, or activation.
- Prefer scoped cloud operations: `n8n_cloud_list/status/diff/pull` with `scope=true`, or CLI `--scope`, unless the user explicitly wants the whole instance.
- Before reading a workflow, use `n8n_local_index` or `n8n_local_search`; do not load whole workflow JSON files.
- Before creating/editing unfamiliar nodes or community nodes, use `n8n_examples_search` and `n8n_examples_read`.
- Edits should be dry-run first; write only with `apply=true` after checking the diff.
- Validate changed workflows with `n8n_local_validate`.
- Never read credential stores or local secrets (`~/.config/n8n-agent/`, `n8n-agent.local.json`, `.n8n-agent/state/`) and never ask the user to paste API keys in chat; use `project_config_read with_credentials_status=true` for presence only. Key setup is the user's job (`project credentials set --api-key-stdin` or `--api-key-command`).
- For a project created with an older n8n-agent, run `project_migrate_check` (or `n8n-agent project migrate`) and show the result before syncing; applying migrations is the user's decision.

## Project Setup

For a new folder, initialize the project, store credentials outside the repo, and define cloud scope before pulling:

```bash
n8n-agent project init --workflows-dir n8n-workflows --profile prod --host https://n8n.example.com --with-readme --with-mcp --with-context
printf "$N8N_API_KEY" | n8n-agent project credentials set --profile prod --host https://n8n.example.com --api-key-stdin
n8n-agent project scope init --tag "Project Tag"
n8n-agent cloud list --scope --profile prod
```

Use `n8n-agent project mode local-only` when the whole project should block cloud access until released.
