from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from common.excludes import load_excludes
from common.fs import ProtectedPathError, cli_path, guard_cli_paths, iter_files, path_refusal, read_confined_text, read_json, read_text, write_json_canonical
from common.n8n_index import coerce_workflow_data, parse_workflow
from common.project_config import workflow_relative_path, workflow_slug, workflows_dir as configured_workflows_dir
from common.runtime import display_path, resolve_root


WORKFLOWS_DIR = "n8n-workflows"
LOCAL_SEARCH_DEFAULT_EXCLUDES = (
    "old",
    "cs-pipeline-de-sucesso-do-cliente-mocks",
    "cs-pipeline-de-sucesso-do-cliente-tests",
)


def read_workflow_json(path: Path) -> dict[str, Any]:
    return coerce_workflow_data(read_json(path), path)


def try_read_workflow_json(path: Path) -> dict[str, Any] | None:
    try:
        return read_workflow_json(path)
    except Exception:
        return None

NODE_KEY_ORDER = (
    "parameters",
    "type",
    "typeVersion",
    "position",
    "id",
    "name",
    "credentials",
    "disabled",
    "retryOnFail",
    "maxTries",
    "waitBetweenTries",
    "alwaysOutputData",
    "executeOnce",
    "onError",
    "notes",
    "notesInFlow",
    "continueOnFail",
)

WORKFLOW_KEY_ORDER = (
    "name",
    "nodes",
    "pinData",
    "connections",
    "active",
    "settings",
    "versionId",
    "id",
    "meta",
    "tags",
    "createdAt",
    "updatedAt",
)


def project_root(args: Any) -> Path:
    return resolve_root(getattr(args, "root", None))


def local_root(args: Any) -> Path:
    """Root das ferramentas locais, com --output e --excludes-file confinados antes de qualquer leitura ou escrita."""
    root = project_root(args)
    guard_cli_paths(args, root)
    return root


def read_local_json(root: Path, value: str, *, label: str) -> Any:
    """JSON de argumento (--patch-file, --params-file) relativo ao diretório atual, confinado ao root."""
    path = cli_path(root, value, label=label, base=Path.cwd())
    try:
        return json.loads(read_confined_text(root, path))
    except ProtectedPathError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, UnicodeError):
        raise SystemExit(f"{label} não encontrado ou ilegível: {value}.") from None
    except ValueError as exc:
        raise SystemExit(f"{label} não é JSON válido: {value} (linha {getattr(exc, 'lineno', '?')}).") from None


def workflows_root(root: Path) -> Path:
    return configured_workflows_dir(root)


def iter_workflow_files(
    root: Path,
    args: Any,
    *,
    folder: str | None = None,
    extra_defaults: Iterable[str] | None = None,
) -> list[Path]:
    # --folder parte de workflowsDir; ambos ficam dentro do root. Links para fora e a área de segredos são ignorados.
    base = workflows_root(root)
    base = cli_path(root, base / folder if folder else base, label="--folder" if folder else "workflowsDir")
    refusal = path_refusal(root)
    excludes = load_excludes(args, root, extra_defaults=extra_defaults)
    files = [
        path
        for path in iter_files(
            base,
            include=getattr(args, "include", None),
            excludes=excludes,
            max_depth=getattr(args, "max_depth", None),
        )
        if path.suffix == ".json" and refusal(path) is None
    ]
    return sorted(files)


def resolve_workflow_file(root: Path, value: str, args: Any | None = None, *, label: str = "workflow") -> Path:
    for base in (root, workflows_root(root)):
        if (base / value).is_file():
            return cli_path(root, value, label=label, base=base)

    query = value.lower()
    matches: list[Path] = []
    dummy_args = args or type("Args", (), {"include": [], "exclude": [], "no_default_excludes": False, "include_all": False, "excludes_file": None, "max_depth": None})()
    for candidate in iter_workflow_files(root, dummy_args):
        if query in candidate.name.lower() or query in candidate.relative_to(root).as_posix().lower():
            matches.append(candidate)
            continue
        try:
            data = read_workflow_json(candidate)
        except Exception:
            continue
        if query in str(data.get("id") or "").lower() or query in str(data.get("name") or "").lower():
            matches.append(candidate)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise SystemExit(f"Workflow não encontrado: {value}")
    names = ", ".join(display_path(path) for path in matches[:8])
    raise SystemExit(f"Workflow ambíguo para {value!r}: {names}")


def connection_edges_count(connections: dict[str, Any]) -> int:
    total = 0
    for kinds in (connections or {}).values():
        if not isinstance(kinds, dict):
            continue
        for outputs in kinds.values():
            if not isinstance(outputs, list):
                continue
            if outputs and all(isinstance(item, dict) for item in outputs):
                total += len(outputs)
                continue
            for targets in outputs:
                if isinstance(targets, list):
                    total += len(targets)
    return total


def tag_names(tags: Any) -> list[str]:
    if not isinstance(tags, list):
        return []
    names: list[str] = []
    for tag in tags:
        if isinstance(tag, dict):
            names.append(str(tag.get("name") or tag.get("id") or ""))
        else:
            names.append(str(tag))
    return [name for name in names if name]


def workflow_record(path: Path, root: Path) -> dict[str, Any]:
    data = read_workflow_json(path)
    nodes = data.get("nodes") or []
    connections = data.get("connections") or {}
    return {
        "file": path.relative_to(root),
        "name": data.get("name"),
        "id": data.get("id"),
        "nodes_count": len(nodes),
        "connections_count": connection_edges_count(connections),
        "active": data.get("active"),
        "tags": tag_names(data.get("tags")),
        "has_credentials": any(bool(node.get("credentials")) for node in nodes if isinstance(node, dict)),
        "last_modified": path.stat().st_mtime,
        "lines": len(read_text(path).splitlines()),
    }


def line_range_text(path: Path, start: int, end: int, *, root: Path | None = None) -> str:
    # Com root, a releitura confere o arquivo aberto (o trecho cru não pode vir de um link trocado após o parse).
    lines = (read_confined_text(root, path, errors="ignore") if root else read_text(path)).splitlines()
    if not start or not end:
        return ""
    return "\n".join(lines[max(start - 1, 0) : min(end, len(lines))])


def node_line_index(path: Path) -> dict[str, str]:
    try:
        workflow_map = parse_workflow(path)
    except Exception:
        return {}
    return {
        node.name: f"{node.lines[0]}-{node.lines[1]}"
        for node in workflow_map.nodes
        if node.lines != (0, 0)
    }


def workflow_map_payload(path: Path, *, no_routing: bool = False, no_sticky: bool = False, only_ai: bool = False, by: str = "order") -> dict[str, Any]:
    from common.n8n_index import ai_connections, node_to_dict, routing_tree

    workflow_map = parse_workflow(path)
    nodes = workflow_map.nodes
    if only_ai:
        ai_node_names = {
            edge.from_node for edge in workflow_map.edges if edge.kind != "main"
        } | {edge.to_node for edge in workflow_map.edges if edge.kind != "main"}
        nodes = [node for node in nodes if "AI" in node.flags or node.name in ai_node_names]
    if by == "name":
        nodes = sorted(nodes, key=lambda node: node.name.lower())
    elif by == "id":
        nodes = sorted(nodes, key=lambda node: node.id or "")

    payload: dict[str, Any] = {
        "workflow": workflow_map.workflow,
        "file": path,
        "nodes": [node_to_dict(node) for node in nodes],
        "settings": workflow_map.workflow.get("settings") or {},
    }
    if not no_routing:
        payload["routing"] = routing_tree(workflow_map)
        payload["ai_connections"] = ai_connections(workflow_map)
    if not no_sticky:
        payload["sticky_notes"] = [
            {"lines": f"{note.lines[0]}-{note.lines[1]}", "text": note.text}
            for note in workflow_map.sticky_notes
        ]
    return payload


def node_index(data: dict[str, Any], *, node_id: str | None = None, name: str | None = None) -> int:
    nodes = data.get("nodes") or []
    query = (node_id or name or "").lower()
    exact: list[int] = []
    partial: list[int] = []
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        if node_id and str(node.get("id") or "").lower() == query:
            exact.append(index)
        if name:
            node_name = str(node.get("name") or "")
            if node_name.lower() == query:
                exact.append(index)
            elif query in node_name.lower():
                partial.append(index)
    if exact:
        return exact[0]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise SystemExit("Node não encontrado.")
    names = ", ".join(str(nodes[index].get("name")) for index in partial[:8])
    raise SystemExit(f"Nome de node ambíguo: {names}")


def parse_assignment(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise SystemExit(f"Esperado chave=valor: {value}")
    key, raw = value.split("=", 1)
    key = key.strip()
    if not key:
        raise SystemExit(f"Caminho vazio em {value!r}")
    return key, raw


def _path_parts(path: str) -> list[str | int]:
    parts: list[str | int] = []
    for part in path.split("."):
        if part.isdigit():
            parts.append(int(part))
        else:
            parts.append(part)
    return parts


def get_dotted(target: Any, path: str) -> Any:
    current = target
    for part in _path_parts(path):
        current = current[part]
    return current


def set_dotted(target: Any, path: str, value: Any) -> Any:
    current = target
    parts = _path_parts(path)
    for part, next_part in zip(parts, parts[1:], strict=False):
        if isinstance(part, int):
            while len(current) <= part:
                current.append({} if not isinstance(next_part, int) else [])
            current = current[part]
            continue
        if part not in current or current[part] is None:
            current[part] = [] if isinstance(next_part, int) else {}
        current = current[part]
    last = parts[-1]
    old = None
    try:
        old = current[last]
    except Exception:
        pass
    if isinstance(last, int):
        while len(current) <= last:
            current.append(None)
        current[last] = value
    else:
        current[last] = value
    return old


def rename_node_everywhere(data: dict[str, Any], old_name: str, new_name: str) -> None:
    for node in data.get("nodes") or []:
        if isinstance(node, dict) and node.get("name") == old_name:
            node["name"] = new_name
    connections = data.get("connections") or {}
    if old_name in connections:
        connections[new_name] = connections.pop(old_name)
    for kinds in connections.values():
        if not isinstance(kinds, dict):
            continue
        for outputs in kinds.values():
            if not isinstance(outputs, list):
                continue
            groups = [outputs] if outputs and all(isinstance(item, dict) for item in outputs) else outputs
            for targets in groups:
                if not isinstance(targets, list):
                    continue
                for target in targets:
                    if isinstance(target, dict) and target.get("node") == old_name:
                        target["node"] = new_name


def canonical_node(node: dict[str, Any]) -> dict[str, Any]:
    ordered: dict[str, Any] = {}
    for key in NODE_KEY_ORDER:
        if key in node:
            ordered[key] = node[key]
    for key, value in node.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def canonical_workflow(data: dict[str, Any]) -> dict[str, Any]:
    ordered: dict[str, Any] = {}
    source = copy.deepcopy(data)
    if isinstance(source.get("nodes"), list):
        source["nodes"] = [
            canonical_node(node) if isinstance(node, dict) else node
            for node in source["nodes"]
        ]
    for key in WORKFLOW_KEY_ORDER:
        if key in source:
            ordered[key] = source[key]
    for key, value in source.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def save_workflow(path: Path, data: dict[str, Any]) -> None:
    write_json_canonical(path, canonical_workflow(data))


def flattened(value: Any, prefix: str = "") -> dict[str, Any]:
    # Empty containers are editable values too: dropping them hid changes in
    # unknown node parameters, even though the canonical hash changed.
    if isinstance(value, (dict, list)) and not value and prefix:
        return {prefix: value}
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            result.update(flattened(item, child))
        return result
    if isinstance(value, list):
        result = {}
        for index, item in enumerate(value):
            child = f"{prefix}.{index}" if prefix else str(index)
            result.update(flattened(item, child))
        return result
    return {prefix: value}


def _locations(
    name: str,
    side_a_label: str,
    side_b_label: str,
    side_a_lines: dict[str, str] | None,
    side_b_lines: dict[str, str] | None,
) -> dict[str, str]:
    locations: dict[str, str] = {}
    if side_a_lines and name in side_a_lines:
        locations[side_a_label] = side_a_lines[name]
    if side_b_lines and name in side_b_lines:
        locations[side_b_label] = side_b_lines[name]
    return locations


def _diff_item(path: str, side_a_value: Any, side_b_value: Any, side_a_label: str, side_b_label: str) -> dict[str, Any]:
    return {
        "path": path,
        side_a_label: side_a_value,
        side_b_label: side_b_value,
    }


def _workflow_fields_diff(side_a: dict[str, Any], side_b: dict[str, Any], label_a: str, label_b: str) -> list[dict[str, Any]]:
    from common.workflow_model import canonical_workflow as editable_workflow
    left, right = editable_workflow(side_a), editable_workflow(side_b)
    return [_diff_item(key, left.get(key), right.get(key), label_a, label_b)
            for key in sorted((set(left) | set(right)) - {"nodes", "connections", "settings"})
            if left.get(key) != right.get(key)]


def structural_diff_data(
    side_a: dict[str, Any],
    side_b: dict[str, Any],
    *,
    node: str | None = None,
    side_a_label: str = "side_a",
    side_b_label: str = "side_b",
    side_a_lines: dict[str, str] | None = None,
    side_b_lines: dict[str, str] | None = None,
) -> dict[str, Any]:
    side_a_nodes = {item.get("name"): item for item in side_a.get("nodes") or [] if isinstance(item, dict)}
    side_b_nodes = {item.get("name"): item for item in side_b.get("nodes") or [] if isinstance(item, dict)}
    node_names = sorted((set(side_a_nodes) | set(side_b_nodes)) - {None})
    nodes_added = []
    for name in node_names:
        if name in side_a_nodes:
            continue
        item = {"node": name, "only_on": side_b_label}
        locations = _locations(name, side_a_label, side_b_label, side_a_lines, side_b_lines)
        if locations:
            item["locations"] = locations
        nodes_added.append(item)
    nodes_removed = []
    for name in node_names:
        if name in side_b_nodes:
            continue
        item = {"node": name, "only_on": side_a_label}
        locations = _locations(name, side_a_label, side_b_label, side_a_lines, side_b_lines)
        if locations:
            item["locations"] = locations
        nodes_removed.append(item)
    nodes_changed: list[dict[str, Any]] = []
    for name in node_names:
        if node and node.lower() not in str(name).lower():
            continue
        if name not in side_a_nodes or name not in side_b_nodes:
            continue
        left = flattened(side_a_nodes[name])
        right = flattened(side_b_nodes[name])
        changes = []
        for key in sorted(set(left) | set(right)):
            if left.get(key) != right.get(key):
                changes.append(_diff_item(key, left.get(key), right.get(key), side_a_label, side_b_label))
        if changes:
            item: dict[str, Any] = {"node": name, "changes": changes}
            locations = _locations(name, side_a_label, side_b_label, side_a_lines, side_b_lines)
            if locations:
                item["locations"] = locations
            nodes_changed.append(item)

    side_a_connections = flattened(side_a.get("connections") or {})
    side_b_connections = flattened(side_b.get("connections") or {})
    connections_added = []
    connections_removed = []
    connections_changed = []
    for key in sorted(set(side_a_connections) | set(side_b_connections)):
        if side_a_connections.get(key) == side_b_connections.get(key):
            continue
        item = _diff_item(key, side_a_connections.get(key), side_b_connections.get(key), side_a_label, side_b_label)
        if key not in side_a_connections:
            connections_added.append(item)
        elif key not in side_b_connections:
            connections_removed.append(item)
        else:
            connections_changed.append(item)

    settings_changed = []
    side_a_settings = flattened(side_a.get("settings") or {})
    side_b_settings = flattened(side_b.get("settings") or {})
    for key in sorted(set(side_a_settings) | set(side_b_settings)):
        if side_a_settings.get(key) != side_b_settings.get(key):
            settings_changed.append(_diff_item(key, side_a_settings.get(key), side_b_settings.get(key), side_a_label, side_b_label))

    return {
        "compare": {
            "side_a": side_a_label,
            "side_b": side_b_label,
        },
        "nodes_added": nodes_added,
        "nodes_removed": nodes_removed,
        "nodes_changed": nodes_changed,
        "connections_added": connections_added,
        "connections_removed": connections_removed,
        "connections_changed": connections_changed,
        "settings_changed": settings_changed,
        "workflow_fields_changed": _workflow_fields_diff(side_a, side_b, side_a_label, side_b_label),
    }


def validate_workflow_data(data: dict[str, Any]) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    infos: list[dict[str, Any]] = []
    nodes = data.get("nodes") or []
    names: list[str] = []
    ids: list[str] = []
    trigger_names: set[str] = set()
    sticky_names: set[str] = set()
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append({"node_index": index, "message": "Node não é objeto."})
            continue
        name = str(node.get("name") or "")
        node_id = str(node.get("id") or "")
        node_type = str(node.get("type") or "")
        short_type = node_type.rsplit(".", 1)[-1]
        if not node_id:
            errors.append({"node": name or index, "message": "Node sem id."})
        if not name:
            errors.append({"node_id": node_id or index, "message": "Node sem name."})
        if node_id:
            ids.append(node_id)
        if name:
            names.append(name)
        if isinstance(node.get("typeVersion"), str):
            errors.append({"node": name, "message": "typeVersion deve ser número, não string."})
        if any(hint in short_type.lower() for hint in ("trigger", "webhook")):
            trigger_names.add(name)
        if short_type.lower() == "stickynote":
            sticky_names.add(name)
        if "credentials" in node and not node.get("credentials"):
            warnings.append({"node": name, "message": "credentials vazio."})

    for duplicated in sorted({item for item in ids if ids.count(item) > 1}):
        errors.append({"id": duplicated, "message": "id duplicado."})
    for duplicated in sorted({item for item in names if names.count(item) > 1}):
        errors.append({"node": duplicated, "message": "name duplicado."})

    incoming: set[str] = set()
    for source, kinds in (data.get("connections") or {}).items():
        if source not in names:
            errors.append({"connection": source, "message": "Conexão sai de node inexistente."})
        if not isinstance(kinds, dict):
            continue
        for outputs in kinds.values():
            groups = [outputs] if isinstance(outputs, list) and outputs and all(isinstance(item, dict) for item in outputs) else outputs
            if not isinstance(groups, list):
                continue
            for targets in groups:
                if not isinstance(targets, list):
                    continue
                for target in targets:
                    if not isinstance(target, dict):
                        continue
                    target_name = str(target.get("node") or "")
                    incoming.add(target_name)
                    if target_name not in names:
                        errors.append({"connection": f"{source} -> {target_name}", "message": "Conexão aponta para node inexistente."})

    for name in names:
        if name in trigger_names or name in sticky_names:
            continue
        if name not in incoming and name not in (data.get("connections") or {}):
            warnings.append({"node": name, "message": "Node sem conexão de entrada nem saída."})

    if not trigger_names:
        warnings.append({"message": "Nenhum trigger detectado por heurística."})
    else:
        infos.append({"triggers": sorted(trigger_names)})

    return {
        "error": errors,
        "warn": warnings,
        "info": infos,
        "ok": not errors,
    }


def canonical_hash(data: dict[str, Any]) -> str:
    from common.workflow_model import workflow_hash
    return workflow_hash(data)


def local_path_for_remote(root: Path, workflow: dict[str, Any]) -> Path:
    workflow_id = str(workflow.get("id") or "")
    for path in workflows_root(root).rglob("*.json"):
        try:
            data = read_workflow_json(path)
        except Exception:
            continue
        if str(data.get("id") or "") == workflow_id:
            return path
    candidate = workflows_root(root) / workflow_relative_path(root, workflow)
    if candidate.exists() and workflow_id:
        try:
            existing = read_workflow_json(candidate)
        except Exception:
            existing = {}
        existing_id = str(existing.get("id") or "")
        if existing_id and existing_id != workflow_id:
            candidate = candidate.with_name(f"{workflow_slug(workflow)}-{workflow_id[:8]}.json")
    return candidate
