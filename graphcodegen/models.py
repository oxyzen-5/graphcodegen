"""Graph IR: a tree of nodes whose plain-language ``spec`` text drives code generation.

Each node is a small text field describing what one part of the app does. Nodes nest
(drill-down), may link to other nodes they use, and remember which files they own and
which version of their text the current code was generated from.
"""

from __future__ import annotations

import hashlib
import re
from typing import Literal

from pydantic import BaseModel, Field

IR_VERSION = "0.1"
ROOT_ID = "app"

Status = Literal["draft", "generated", "stale", "failed"]


class Link(BaseModel):
    to: str
    kind: str = "uses"


class Node(BaseModel):
    id: str
    title: str
    spec: str = ""
    parent: str | None = None
    children: list[str] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    # Interface other nodes rely on (signatures, endpoints, types), written by the generator.
    contract: str = ""
    # Files (relative to the app root) this node generated or was mapped to.
    owns: list[str] = Field(default_factory=list)
    # spec_hash() at the time the current code was generated; None = never generated.
    generated_from: str | None = None
    # True once subnodes have been planned (planning is lazy below the first two levels).
    planned: bool = False
    failed: bool = False
    # file -> sha of a hand-edit commit whose changes this node's spec already describes.
    hand_ack: dict[str, str] = Field(default_factory=dict)

    def spec_hash(self) -> str:
        return hashlib.sha256(f"{self.title}\n{self.spec}".encode()).hexdigest()[:16]

    def status(self) -> Status:
        if self.failed:
            return "failed"
        if self.generated_from is None:
            return "draft"
        return "generated" if self.generated_from == self.spec_hash() else "stale"


class ProjectMeta(BaseModel):
    slug: str
    name: str
    description: str
    target: str = "python-fastapi"
    # Set for projects made by importing an existing codebase (the folder; in place it is the app itself).
    imported_from: str | None = None


class Graph(BaseModel):
    ir_version: str = IR_VERSION
    project: ProjectMeta
    root: str = ROOT_ID
    nodes: list[Node] = Field(default_factory=list)

    # ---- lookup -------------------------------------------------------------------

    def index(self) -> dict[str, Node]:
        return {n.id: n for n in self.nodes}

    def get(self, node_id: str) -> Node:
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise KeyError(node_id)

    def has(self, node_id: str) -> bool:
        return any(n.id == node_id for n in self.nodes)

    def subtree(self, node_id: str) -> list[Node]:
        """The node and all its descendants, depth-first in child order."""
        idx = self.index()
        out: list[Node] = []

        def walk(nid: str) -> None:
            node = idx[nid]
            out.append(node)
            for child in node.children:
                if child in idx:
                    walk(child)

        walk(node_id)
        return out

    def ancestors(self, node_id: str) -> list[Node]:
        """Root first, excluding the node itself."""
        idx = self.index()
        chain: list[Node] = []
        cur = idx[node_id].parent
        while cur is not None and cur in idx:
            chain.append(idx[cur])
            cur = idx[cur].parent
        return list(reversed(chain))

    def depth(self, node_id: str) -> int:
        return len(self.ancestors(node_id))

    # ---- mutation -----------------------------------------------------------------

    def new_child_id(self, parent_id: str, title_or_key: str) -> str:
        base = f"{parent_id}.{slugify(title_or_key) or 'node'}"
        candidate, i = base, 2
        while self.has(candidate):
            candidate = f"{base}_{i}"
            i += 1
        return candidate

    def add_child(self, parent_id: str, title: str, spec: str, key: str | None = None) -> Node:
        parent = self.get(parent_id)
        node = Node(id=self.new_child_id(parent_id, key or title), title=title, spec=spec, parent=parent_id)
        self.nodes.append(node)
        parent.children.append(node.id)
        return node

    def remove_subtree(self, node_id: str) -> list[str]:
        if node_id == self.root:
            raise ValueError("cannot delete the root node")
        doomed = {n.id for n in self.subtree(node_id)}
        node = self.get(node_id)
        if node.parent and self.has(node.parent):
            parent = self.get(node.parent)
            parent.children = [c for c in parent.children if c != node_id]
        self.nodes = [n for n in self.nodes if n.id not in doomed]
        for n in self.nodes:
            n.links = [link for link in n.links if link.to not in doomed]
        return sorted(doomed)

    def owner_of(self) -> dict[str, str]:
        """file path -> owning node id."""
        return {path: n.id for n in self.nodes for path in n.owns}

    # ---- views --------------------------------------------------------------------

    def outline(self, max_spec: int = 160) -> str:
        """Compact indented outline of the whole graph, for LLM orientation."""
        lines: list[str] = []
        for n in self.subtree(self.root):
            spec = " ".join(n.spec.split())
            if len(spec) > max_spec:
                spec = spec[: max_spec - 1] + "…"
            lines.append(f"{'  ' * self.depth(n.id)}- [{n.id}] {n.title}: {spec}")
        return "\n".join(lines)

    def to_mermaid(self) -> str:
        """Mermaid flowchart: solid arrows for subnodes, dotted labelled arrows for links."""
        ids = {n.id: f"n{i}" for i, n in enumerate(self.subtree(self.root))}
        lines = ["flowchart LR"]
        for n in self.subtree(self.root):
            label = n.title.replace('"', "#quot;")
            lines.append(f'    {ids[n.id]}["{label}"]:::{n.status()}')
        for n in self.subtree(self.root):
            for child in n.children:
                if child in ids:
                    lines.append(f"    {ids[n.id]} --> {ids[child]}")
        for n in self.subtree(self.root):
            for link in n.links:
                if link.to in ids:
                    kind = re.sub(r"[^\w ]", "", link.kind) or "uses"
                    lines.append(f"    {ids[n.id]} -. {kind} .-> {ids[link.to]}")
        lines += [
            "    classDef draft stroke:#8a93a6",
            "    classDef generated stroke:#1f8a4c",
            "    classDef stale stroke:#b7791f",
            "    classDef failed stroke:#c53030",
        ]
        return "\n".join(lines) + "\n"


_slug_re = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    return _slug_re.sub("_", text.lower()).strip("_")[:40]
