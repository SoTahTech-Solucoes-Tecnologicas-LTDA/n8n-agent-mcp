from __future__ import annotations

import bisect
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.fs import read_json, read_text
from common.text import compact_snippet


@dataclass(slots=True)
class NodeInfo:
    order: int
    name: str
    id: str | None
    type: str
    type_version: int | float | str | None
    position: list[Any]
    lines: tuple[int, int]
    flags: list[str]
    disabled: bool = False

    @property
    def short_type(self) -> str:
        return self.type.rsplit(".", 1)[-1]


@dataclass(slots=True)
class Edge:
    from_node: str
    from_index: int
    to_node: str
    to_index: int
    kind: str


@dataclass(slots=True)
class StickyNote:
    lines: tuple[int, int]
    text: str


@dataclass(slots=True)
class WorkflowMap:
    path: Path
    workflow: dict[str, Any]
    nodes: list[NodeInfo]
    edges: list[Edge]
    sticky_notes: list[StickyNote]

    @property
    def node_names(self) -> set[str]:
        return {node.name for node in self.nodes}

    @property
    def total_lines(self) -> int:
        return int(self.workflow.get("total_lines", 0))

    @property
    def name(self) -> str:
        return str(self.workflow.get("name") or "")

    @property
    def id(self) -> str | None:
        value = self.workflow.get("id")
        return str(value) if value else None


def is_workflow_data(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and isinstance(data.get("nodes"), list)
        and isinstance(data.get("connections", {}), dict)
    )


def coerce_workflow_data(data: Any, source: str | Path = "workflow") -> dict[str, Any]:
    if is_workflow_data(data):
        return data
    if isinstance(data, list):
        workflows = [item for item in data if is_workflow_data(item)]
        if len(workflows) == 1:
            return workflows[0]
        if len(workflows) > 1:
            raise ValueError(
                f"{source} contém {len(workflows)} workflows; informe um arquivo com workflow único."
            )
    raise ValueError(
        f"{source} não parece um workflow n8n JSON: esperado objeto com lista 'nodes'."
    )


TRIGGER_HINTS = (
    "trigger",
    "webhook",
    "chatTrigger",
    "formTrigger",
    "scheduleTrigger",
    "executeWorkflowTrigger",
)


def _line_number(newlines: list[int], offset: int) -> int:
    return bisect.bisect_right(newlines, offset) + 1


def _matching_close(text: str, start: int, open_char: str, close_char: str) -> int:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("JSON malformado: fechamento não encontrado.")


def _nodes_array_span(text: str) -> tuple[int, int] | None:
    match = re.search(r'"nodes"\s*:', text)
    if not match:
        return None
    start = text.find("[", match.end())
    if start == -1:
        return None
    end = _matching_close(text, start, "[", "]")
    return start, end


def _object_spans_in_array(text: str, start: int, end: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    depth = 0
    in_string = False
    escaped = False
    object_start: int | None = None
    for index in range(start + 1, end):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char in "[{":
            if char == "{" and depth == 0:
                object_start = index
            depth += 1
        elif char in "]}":
            depth -= 1
            if char == "}" and depth == 0 and object_start is not None:
                spans.append((object_start, index))
                object_start = None
    return spans


def _node_flags(node: dict[str, Any]) -> list[str]:
    node_type = str(node.get("type") or "")
    short = node_type.rsplit(".", 1)[-1]
    flags: list[str] = []
    if any(hint.lower() in short.lower() for hint in TRIGGER_HINTS):
        flags.append("trigger")
    if node.get("credentials"):
        flags.append("creds")
    if node.get("disabled"):
        flags.append("disabled")
    if "langchain" in node_type or short.startswith(("lm", "memory", "tool", "agent", "outputParser")):
        flags.append("AI")
    return flags


def _parse_edges(connections: dict[str, Any]) -> list[Edge]:
    edges: list[Edge] = []
    for source_name, kinds in (connections or {}).items():
        if not isinstance(kinds, dict):
            continue
        for kind, outputs in kinds.items():
            if not isinstance(outputs, list):
                continue
            normalized_outputs: list[Any]
            if outputs and all(isinstance(item, dict) for item in outputs):
                normalized_outputs = [outputs]
            else:
                normalized_outputs = outputs
            for from_index, targets in enumerate(normalized_outputs):
                if not isinstance(targets, list):
                    continue
                for target in targets:
                    if not isinstance(target, dict):
                        continue
                    to_node = target.get("node")
                    if not to_node:
                        continue
                    edge_kind = str(target.get("type") or kind)
                    edges.append(
                        Edge(
                            from_node=str(source_name),
                            from_index=from_index,
                            to_node=str(to_node),
                            to_index=int(target.get("index") or 0),
                            kind=edge_kind,
                        )
                    )
    return edges


def _sticky_notes(nodes: list[dict[str, Any]], node_infos: list[NodeInfo]) -> list[StickyNote]:
    notes: list[StickyNote] = []
    for node, info in zip(nodes, node_infos, strict=False):
        if info.short_type != "stickyNote":
            continue
        text = node.get("parameters", {}).get("content") or node.get("parameters", {}).get("text")
        notes.append(StickyNote(lines=info.lines, text=compact_snippet(str(text or ""), limit=140)))
    return notes


def parse_workflow(path: Path) -> WorkflowMap:
    path = path.resolve()
    text = read_text(path)
    data = coerce_workflow_data(read_json(path), path)
    newlines = [match.start() for match in re.finditer("\n", text)]
    span = _nodes_array_span(text)
    node_spans = _object_spans_in_array(text, *span) if span else []
    raw_nodes = data.get("nodes") or []

    node_infos: list[NodeInfo] = []
    for index, node in enumerate(raw_nodes):
        start_line = end_line = 0
        if index < len(node_spans):
            start, end = node_spans[index]
            start_line = _line_number(newlines, start)
            end_line = _line_number(newlines, end)
        node_infos.append(
            NodeInfo(
                order=index,
                name=str(node.get("name") or f"node_{index}"),
                id=str(node.get("id")) if node.get("id") else None,
                type=str(node.get("type") or ""),
                type_version=node.get("typeVersion"),
                position=list(node.get("position") or []),
                lines=(start_line, end_line),
                flags=_node_flags(node),
                disabled=bool(node.get("disabled")),
            )
        )

    workflow = {
        "name": data.get("name"),
        "id": data.get("id"),
        "active": data.get("active"),
        "total_lines": len(text.splitlines()),
        "nodes": len(raw_nodes),
        "connections": len(_parse_edges(data.get("connections") or {})),
        "settings": data.get("settings") or {},
        "tags": data.get("tags") or [],
    }
    return WorkflowMap(
        path=path,
        workflow=workflow,
        nodes=node_infos,
        edges=_parse_edges(data.get("connections") or {}),
        sticky_notes=_sticky_notes(raw_nodes, node_infos),
    )


def find_node(workflow_map: WorkflowMap, id_or_name: str) -> NodeInfo:
    query = id_or_name.lower()
    exact = [
        node
        for node in workflow_map.nodes
        if (node.id and node.id.lower() == query) or node.name.lower() == query
    ]
    if exact:
        return exact[0]
    partial = [node for node in workflow_map.nodes if query in node.name.lower()]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise SystemExit(f"Node não encontrado: {id_or_name}")
    names = ", ".join(node.name for node in partial[:8])
    raise SystemExit(f"Consulta ambígua para node {id_or_name!r}: {names}")


def node_outgoing(workflow_map: WorkflowMap, name: str, *, kind: str | None = None) -> list[Edge]:
    return [
        edge
        for edge in workflow_map.edges
        if edge.from_node == name and (kind is None or edge.kind == kind)
    ]


def node_incoming(workflow_map: WorkflowMap, name: str, *, kind: str | None = None) -> list[Edge]:
    return [
        edge
        for edge in workflow_map.edges
        if edge.to_node == name and (kind is None or edge.kind == kind)
    ]


def ai_connections(workflow_map: WorkflowMap) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, list[str]]] = {}
    for edge in workflow_map.edges:
        if edge.kind == "main":
            continue
        grouped.setdefault(edge.to_node, {}).setdefault(edge.kind, []).append(edge.from_node)
    return [
        {"agent": agent, "uses": {kind: sorted(nodes) for kind, nodes in kinds.items()}}
        for agent, kinds in sorted(grouped.items())
    ]


def routing_tree(workflow_map: WorkflowMap, *, max_depth: int = 16) -> list[str]:
    incoming_main = {edge.to_node for edge in workflow_map.edges if edge.kind == "main"}
    outgoing_main = {edge.from_node for edge in workflow_map.edges if edge.kind == "main"}
    node_by_name = {node.name: node for node in workflow_map.nodes}
    starts = [
        node.name
        for node in workflow_map.nodes
        if node.name in outgoing_main
        and ("trigger" in node.flags or node.name not in incoming_main)
        and node.short_type != "stickyNote"
    ]
    if not starts:
        starts = sorted(outgoing_main - incoming_main)

    routes: list[str] = []

    def visit(name: str, path: list[str], seen: set[str], depth: int) -> None:
        if depth >= max_depth or name in seen:
            routes.append(" → ".join(path + ([f"{name} (loop)"] if name in seen else [])))
            return
        edges = node_outgoing(workflow_map, name, kind="main")
        if not edges:
            routes.append(" → ".join(path + [name]))
            return
        for edge in edges:
            label = name if edge.from_index == 0 else f"{name}.out({edge.from_index})"
            visit(edge.to_node, path + [label], seen | {name}, depth + 1)

    for start in starts:
        if node_by_name.get(start, NodeInfo(0, "", None, "", None, [], (0, 0), [])).short_type == "stickyNote":
            continue
        visit(start, [], set(), 0)

    unique: list[str] = []
    for route in routes:
        if route not in unique:
            unique.append(route)
    return unique


def node_to_dict(node: NodeInfo) -> dict[str, Any]:
    return {
        "name": node.name,
        "type": node.short_type,
        "full_type": node.type,
        "typeVersion": node.type_version,
        "flags": node.flags,
        "lines": f"{node.lines[0]}-{node.lines[1]}",
        "id": node.id,
    }
