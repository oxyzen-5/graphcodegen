"""Planning: app prompt -> preliminary graph (two levels), and lazy drill-down expansion."""

from __future__ import annotations

from .llm import LLM
from .models import Graph, Link, slugify
from .store import Project
from .targets import target_brief

_LEAF = {
    "type": "object",
    "properties": {
        "key": {"type": "string", "description": "snake_case identifier, unique among siblings"},
        "title": {"type": "string"},
        "spec": {"type": "string"},
        "uses": {"type": "array", "items": {"type": "string"}, "description": "keys of sibling nodes this one uses"},
    },
    "required": ["key", "title", "spec", "uses"],
    "additionalProperties": False,
}

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "app_spec": {"type": "string"},
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {**_LEAF["properties"], "children": {"type": "array", "items": _LEAF}},
                "required": [*_LEAF["required"], "children"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["app_spec", "nodes"],
    "additionalProperties": False,
}

EXPAND_SCHEMA = {
    "type": "object",
    "properties": {"children": {"type": "array", "items": _LEAF}},
    "required": ["children"],
    "additionalProperties": False,
}

SYSTEM = (
    "You are the planner of graphcodegen, a tool where software is designed as a tree of nodes. "
    "Each node is a short plain-language spec of one part of an application; developers edit "
    "these specs and generate code from them. Write specs a developer can read in five seconds "
    "and a code generator can implement without guessing."
)

SPEC_RULES = """Rules for every node spec:
- 1-4 sentences, plain language, concrete: name endpoints (METHOD /path), fields with types, limits, rules and who may do what.
- Describe behaviour, not implementation trivia; no code.
- Siblings must not overlap; together they cover the parent completely.
- "uses" lists keys of sibling nodes this node depends on (calls, reads data from)."""


def plan_app(project: Project, llm: LLM) -> Graph:
    with project.lock:
        graph = project.load()
    meta = graph.project
    prompt = f"""Plan the application below as a node tree.

Application name: {meta.name}
Description from the user:
{meta.description}

{target_brief(meta.target)}

Return:
- app_spec: the root node's spec, a 2-4 sentence summary of the whole app.
- nodes: 4-8 top-level nodes (major features or layers, e.g. auth, a domain area, storage, web UI),
  each with 2-6 children that break it down further.

{SPEC_RULES}
"""
    result = llm.structured(prompt, PLAN_SCHEMA, system=SYSTEM)

    with project.lock:
        graph = project.load()
        root = graph.get(graph.root)
        for child_id in list(root.children):
            graph.remove_subtree(child_id)
        if result.get("app_spec"):
            root.spec = result["app_spec"].strip()
        top_ids: dict[str, str] = {}
        pending_links: list[tuple[str, list[str], dict[str, str]]] = []
        for item in result.get("nodes", []):
            top = graph.add_child(root.id, item["title"].strip(), item["spec"].strip(), key=item.get("key"))
            top.planned = True
            top_ids[slugify(item.get("key") or item["title"])] = top.id
            child_ids: dict[str, str] = {}
            for sub in item.get("children", []):
                child = graph.add_child(top.id, sub["title"].strip(), sub["spec"].strip(), key=sub.get("key"))
                child_ids[slugify(sub.get("key") or sub["title"])] = child.id
                pending_links.append((child.id, sub.get("uses", []), child_ids))
            pending_links.append((top.id, item.get("uses", []), top_ids))
        _resolve_links(graph, pending_links)
        root.planned = True
        project.save(graph)
        return graph


def expand_node(project: Project, node_id: str, llm: LLM) -> Graph:
    with project.lock:
        graph = project.load()
        node = graph.get(node_id)
        chain = "\n".join(f"- {a.title}: {a.spec}" for a in graph.ancestors(node_id)) or "- (this is the root)"
        siblings = []
        if node.parent:
            siblings = [graph.get(s).title for s in graph.get(node.parent).children if s != node_id]
        outline = graph.outline()
        meta = graph.project

    prompt = f"""Break one node of an existing application plan into subnodes.

Application: {meta.name}
{target_brief(meta.target)}

Whole plan (for orientation; do not repeat other nodes' work):
{outline}

Parent chain:
{chain}

Node to break down: {node.title}
Spec: {node.spec}
Sibling nodes (out of scope): {", ".join(siblings) or "none"}

Return 2-6 children that together implement exactly this node's spec. If the node is already a
single small function or endpoint that should not be split, return an empty list.

{SPEC_RULES}
"""
    result = llm.structured(prompt, EXPAND_SCHEMA, system=SYSTEM)

    with project.lock:
        graph = project.load()
        node = graph.get(node_id)
        keyed: dict[str, str] = {}
        pending: list[tuple[str, list[str], dict[str, str]]] = []
        for sub in result.get("children", []):
            child = graph.add_child(node.id, sub["title"].strip(), sub["spec"].strip(), key=sub.get("key"))
            keyed[slugify(sub.get("key") or sub["title"])] = child.id
            pending.append((child.id, sub.get("uses", []), keyed))
        _resolve_links(graph, pending)
        node.planned = True
        project.save(graph)
        return graph


def _resolve_links(graph: Graph, pending: list[tuple[str, list[str], dict[str, str]]]) -> None:
    for node_id, uses, scope in pending:
        node = graph.get(node_id)
        for key in uses:
            target = scope.get(slugify(key))
            if target and target != node_id and all(link.to != target for link in node.links):
                node.links.append(Link(to=target))
