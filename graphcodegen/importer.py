"""Codebase import: an existing repository -> a graphcodegen project whose nodes describe the code.

By default graphcodegen works in place: the imported folder itself is the app (a folder that is not
a git repository gets `git init` and a first commit), accepted generations are committed to the
branch that was checked out, and the graph is kept in <folder>/graphcodegen_summary (summary.py).
With copy=True the source is copied into the workspace instead (git clone when it is a repository,
a plain copy otherwise) and the original is only written to for its summary.

Importing a folder that has a summary (or a graphcodegen export) reopens that graph instead of
scanning. Otherwise Claude Code reads the code with read-only tools and maps it into a node tree: each node gets a spec describing what the code does, the
files it owns and its contract. Nodes start as "generated" because the code already matches
their text; editing a node's text then changes the existing code through reviewed diffs.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .handedits import apply_spec, current_branch, last_commits, node_changes, propose_spec
from .llm import READ_TOOLS, LLM, ProgressFn
from .models import ROOT_ID, Graph, Node, ProjectMeta, slugify
from .planner import SPEC_RULES, _resolve_links
from .store import Project, Workspace, git
from .summary import SUMMARY_DIR, file_state, new_files, read_summary, record_files, save_manifest, write_summary

# Never copied from a non-git source, and never listed for the scan.
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", "dist", "build", ".next", ".idea", ".vscode", "target",
    SUMMARY_DIR,
}  # fmt: skip
MAX_LISTED_FILES = 1500

_NODE = {
    "type": "object",
    "properties": {
        "key": {"type": "string", "description": "snake_case identifier, unique among siblings"},
        "title": {"type": "string"},
        "spec": {"type": "string", "description": "what this part of the code does, as a node spec"},
        "uses": {"type": "array", "items": {"type": "string"}, "description": "keys of sibling nodes it depends on"},
        "files": {"type": "array", "items": {"type": "string"}, "description": "repo-relative files this node owns"},
        "contract": {"type": "string", "description": "functions, classes, endpoints and types others rely on"},
    },
    "required": ["key", "title", "spec", "uses", "files", "contract"],
    "additionalProperties": False,
}

IMPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "app_spec": {"type": "string", "description": "2-4 sentence summary of the whole application"},
        "target": {"type": "string", "description": "the stack, e.g. 'python-fastapi' or 'Node.js 20, Express, Jest'"},
        "root_files": {"type": "array", "items": {"type": "string"}, "description": "app-wide files (config, entry point)"},
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {**_NODE["properties"], "children": {"type": "array", "items": _NODE}},
                "required": [*_NODE["required"], "children"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["app_spec", "target", "root_files", "nodes"],
    "additionalProperties": False,
}

SYSTEM = (
    "You map existing codebases into graphcodegen node trees. Each node is a short plain-language spec of one "
    "part of the application, written so a code generator could re-implement that part from the spec and "
    "a developer can change behaviour by editing the text. You only read code; you never change it."
)


class ImportError_(ValueError):
    pass


def copy_source(source: Path, dest: Path) -> None:
    """Clone a git repository (or copy a plain directory) into dest, leaving dest on branch main."""
    source = source.expanduser().resolve()
    if not source.is_dir():
        raise ImportError_(f"{source} is not a directory")
    if (source / ".git").exists():
        # The clone's upload-pack runs as its own git process and does not inherit -c options, so it
        # needs safe.directory itself for sources on foreign-owned mounts.
        git(dest.parent, "clone", "-q", "--no-hardlinks", "-u", "git -c safe.directory='*' upload-pack",
            str(source), dest.name)  # fmt: skip
        git(dest, "checkout", "-q", "-B", "main")
        git(dest, "remote", "remove", "origin", check=False)
    else:
        shutil.copytree(source, dest, ignore=shutil.ignore_patterns(*SKIP_DIRS))
        git(dest, "init", "-q", "-b", "main")
        git(dest, "add", "-A")
        git(dest, "-c", "user.name=graphcodegen", "-c", "user.email=graphcodegen@localhost",
            "commit", "-q", "--allow-empty", "-m", "graphcodegen: import of existing code")  # fmt: skip
    git(dest, "config", "user.name", "graphcodegen")
    git(dest, "config", "user.email", "graphcodegen@localhost")


def init_in_place(folder: Path) -> str:
    """Make sure folder is a git repository on a branch; returns the branch graphcodegen will commit to."""
    if not (folder / ".git").exists():
        git(folder, "init", "-q", "-b", "main")
        # Keep dependency and build folders out of the first commit without adding a .gitignore.
        exclude = folder / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as f:
            f.write("".join(f"{d}/\n" for d in sorted(SKIP_DIRS - {".git"})))
        git(folder, "add", "-A")
        git(folder, "-c", "user.name=graphcodegen", "-c", "user.email=graphcodegen@localhost",
            "commit", "-q", "--allow-empty", "-m", "graphcodegen: import of existing code")  # fmt: skip
    branch = current_branch(folder)
    if not branch:
        raise ImportError_(f"{folder} is on a detached HEAD; check out the branch GraphCodeGen should commit to")
    if not git(folder, "rev-parse", "--verify", "-q", "HEAD", check=False).strip():
        raise ImportError_(f"{folder} has no commits yet; commit the code first")
    return branch


def list_files(app_dir: Path) -> list[str]:
    files = [f for f in git(app_dir, "ls-files").splitlines() if f and not set(Path(f).parts) & SKIP_DIRS]
    return sorted(files)


def create_imported_project(workspace: Workspace, name: str, source: Path, copy: bool = False) -> Project:
    """Make the project (in place, or with a copy of the code); the graph has only a root until scan_project runs.

    A folder that already has a graphcodegen summary or export is reopened with that graph instead
    (project.restored), and a folder graphcodegen already works in reopens that project.
    """
    source = source.expanduser().resolve()
    if not source.is_dir():
        raise ImportError_(f"{source} is not a directory")
    if not copy:
        existing = workspace.in_place_project(source)
        if existing is not None:
            existing.restored = True
            return existing
    base = slugify(name) or "app"
    slug, i = base, 2
    while (workspace.projects_dir / slug).exists():
        slug = f"{base}_{i}"
        i += 1
    path = workspace.projects_dir / slug
    path.mkdir(parents=True)
    project = Project(path)
    try:
        if copy:
            copy_source(source, project.app_dir)
        else:
            project.set_in_place(source, init_in_place(source))
    except Exception:
        shutil.rmtree(path, ignore_errors=True)
        raise

    from .export import exported_graph  # local import: export uses handedits, which this module also uses

    summary = read_summary(source)
    saved, manifest = summary if summary else (exported_graph(source), {})
    if saved is not None:
        # A summary or export: reopen its graph (texts, links, ownership, status) instead of scanning.
        saved.project.slug = slug
        saved.project.name = name
        saved.project.imported_from = str(source)
        project.save(saved)
        if manifest:
            save_manifest(project, manifest)
        project.restored = True
        return project
    graph = Graph(
        project=ProjectMeta(
            slug=slug, name=name, description=f"Imported from {source}", target="existing code",
            imported_from=str(source),
        ),
        nodes=[Node(id=ROOT_ID, title=name, spec=f"Existing code imported from {source}; not scanned yet.")],
    )  # fmt: skip
    project.save(graph)
    return project


def scan_project(project: Project, llm: LLM, on_event: ProgressFn | None = None) -> Graph:
    """Ask Claude Code (read-only) to map the copied code into nodes, then record them."""
    files = list_files(project.app_dir)
    if not files:
        raise ImportError_("no files to import")
    listed = files[:MAX_LISTED_FILES]
    more = f"\n... and {len(files) - len(listed)} more files" if len(files) > len(listed) else ""
    prompt = f"""Map the existing codebase in the current directory into a graphcodegen node tree.

Files in the repository:
{chr(10).join(listed)}{more}

Read enough of the code (Glob, Grep, Read) to understand what each part does: entry points, routes,
models, services, UI, tests. Then return:
- app_spec: what the application does, 2-4 sentences.
- target: the stack (language, framework, test runner). Use exactly "python-fastapi" if it is a Python
  FastAPI app with pytest; otherwise describe it.
- root_files: app-wide files (entry point, settings, dependency manifests, README) that belong to no feature.
- nodes: 3-8 top-level nodes (features, layers or modules as the code is actually organised), each with
  0-6 children for its distinct parts.

Every node's spec must describe what the code DOES now (behaviour, endpoints, data, rules), not what it
should do; mention notable limitations you see. Give every node the files that implement it, as paths
from the list above. Each source file belongs to exactly one node, the deepest one it implements; a
parent may own shared files of its children. Put tests with the node they test. Skip generated,
vendored and binary files. contract: what other parts rely on (functions, classes, endpoints, types).

{SPEC_RULES}
"""
    result = llm.agent(prompt, cwd=project.app_dir, schema=IMPORT_SCHEMA, system=SYSTEM, on_event=on_event,
                       tools=READ_TOOLS)  # fmt: skip
    return record_scan(project, result, set(files))


def record_scan(project: Project, result: dict, known_files: set[str]) -> Graph:
    """Turn a scan result into nodes that own the real files and count as generated."""
    claimed: set[str] = set()

    def own(items) -> list[str]:
        out = []
        for f in items or []:
            f = str(f).strip().lstrip("./")
            if f in known_files and f not in claimed:
                claimed.add(f)
                out.append(f)
        return sorted(out)

    with project.lock:
        graph = project.load()
        root = graph.get(graph.root)
        for child_id in list(root.children):
            graph.remove_subtree(child_id)
        if result.get("app_spec"):
            root.spec = result["app_spec"].strip()
            graph.project.description = root.spec
        target = str(result.get("target") or "").strip()
        if target:
            graph.project.target = target

        top_ids: dict[str, str] = {}
        pending: list[tuple[str, list[str], dict[str, str]]] = []
        # Children claim files first: a file belongs to the deepest node that names it.
        for item in result.get("nodes", []):
            top = graph.add_child(root.id, item["title"].strip(), item["spec"].strip(), key=item.get("key"))
            top.contract = str(item.get("contract", "")).strip()
            top_ids[slugify(item.get("key") or item["title"])] = top.id
            child_ids: dict[str, str] = {}
            for sub in item.get("children", []) or []:
                child = graph.add_child(top.id, sub["title"].strip(), sub["spec"].strip(), key=sub.get("key"))
                child.contract = str(sub.get("contract", "")).strip()
                child.owns = own(sub.get("files"))
                child_ids[slugify(sub.get("key") or sub["title"])] = child.id
                pending.append((child.id, sub.get("uses", []), child_ids))
            top.owns = own(item.get("files"))
            top.planned = bool(top.children)
            pending.append((top.id, item.get("uses", []), top_ids))
        _resolve_links(graph, pending)

        root.owns = own(result.get("root_files"))
        # Files nobody claimed stay with the root, so every file has an owner.
        root.owns = sorted(set(root.owns) | (known_files - claimed))
        root.planned = True

        commits = last_commits(project.app_dir)
        for n in graph.nodes:
            n.generated_from = n.spec_hash()
            # The imported history is not graphcodegen's, so acknowledge it: only later edits count as hand edits.
            n.hand_ack = {f: commits[f].sha for f in n.owns if f in commits}
        project.save(graph)
        # The graph now describes every file as it is: remember them, to notice later changes.
        manifest = {f: st for f in sorted(known_files) if (st := file_state(project.app_dir / f))}
        save_manifest(project, manifest)
        if not project.in_place and graph.project.imported_from:
            # Copies: leave the summary next to the original, so importing it again needs no scan.
            try:
                write_summary(Path(graph.project.imported_from), graph, manifest)
            except OSError:
                pass  # a read-only source just has no summary
        return graph


def rescan_changed(project: Project, llm: LLM, on_event: ProgressFn | None = None) -> dict:
    """Re-read only the nodes whose files changed (and give new files to the root), updating their text."""
    emit = on_event or (lambda _m: None)
    with project.lock:
        graph = project.load()
        changes = node_changes(project, graph)
        added = new_files(project, graph, list_files(project.app_dir))
        titles = {n.id: n.title for n in graph.nodes}
    updated, unchanged, failed = [], [], []
    for node_id, files in changes.items():
        emit(f"Re-reading {titles.get(node_id, node_id)} ({len(files)} changed file{'s' if len(files) != 1 else ''})")
        try:
            proposal = propose_spec(project, node_id, llm)
            apply_spec(project, node_id, proposal["spec"])
            (updated if proposal["changed"] else unchanged).append(node_id)
        except Exception as exc:  # noqa: BLE001 - one node failing must not stop the others
            emit(f"Could not re-read {titles.get(node_id, node_id)}: {exc}")
            failed.append(node_id)
    if added:
        emit(f"{len(added)} new file{'s' if len(added) != 1 else ''} added to the root node")
        with project.lock:
            graph = project.load()
            root = graph.get(graph.root)
            root.owns = sorted(set(root.owns) | set(added))
            project.save(graph)
            record_files(project, added)
    return {"updated": updated, "unchanged": unchanged, "failed": failed, "new_files": added}


def import_brief(graph: Graph) -> str:
    """Generation guidance for imported code: follow the codebase, not a template."""
    return f"""This application was imported from an existing codebase (stack: {graph.project.target}).
Follow its existing structure, naming, libraries, error handling and test setup; do not restructure it
or add new frameworks. Put new code where similar code already lives. Write or update tests the way the
existing tests are written."""


EXPAND_SCHEMA = {
    "type": "object",
    "properties": {"children": {"type": "array", "items": _NODE}},
    "required": ["children"],
    "additionalProperties": False,
}


def expand_imported_node(project: Project, node_id: str, llm: LLM, on_event: ProgressFn | None = None) -> Graph:
    """Break an imported node into subnodes by reading its code; the subnodes take over its files."""
    with project.lock:
        graph = project.load()
        node = graph.get(node_id)
        owned = list(node.owns)
        outline = graph.outline()
    if not owned:
        raise ImportError_(f"{node.title} owns no files to break down")
    prompt = f"""Break one node of an imported codebase into subnodes by reading its code.

Whole node tree (for orientation):
{outline}

Node: {node.id} ({node.title})
Spec: {node.spec}
OWNED_FILES: {", ".join(owned)}

Read these files. Return 2-6 children for the distinct parts of this node (e.g. one per endpoint group,
model, service or page), each with the files from OWNED_FILES that implement it. Files shared by
several children stay with the parent: leave them out. If the node is one small cohesive unit, return [].
Specs describe what the code does now.

{SPEC_RULES}
"""
    result = llm.agent(prompt, cwd=project.app_dir, schema=EXPAND_SCHEMA, system=SYSTEM, on_event=on_event,
                       tools=READ_TOOLS)  # fmt: skip

    with project.lock:
        graph = project.load()
        node = graph.get(node_id)
        available = set(node.owns)
        keyed: dict[str, str] = {}
        pending: list[tuple[str, list[str], dict[str, str]]] = []
        for sub in result.get("children", []) or []:
            files = sorted(f for f in (str(x).strip().lstrip("./") for x in sub.get("files") or []) if f in available)
            available -= set(files)
            child = graph.add_child(node.id, sub["title"].strip(), sub["spec"].strip(), key=sub.get("key"))
            child.contract = str(sub.get("contract", "")).strip()
            child.owns = files
            child.hand_ack = {f: sha for f, sha in node.hand_ack.items() if f in files}
            child.generated_from = child.spec_hash()
            keyed[slugify(sub.get("key") or sub["title"])] = child.id
            pending.append((child.id, sub.get("uses", []), keyed))
        node.owns = sorted(available)
        node.hand_ack = {f: sha for f, sha in node.hand_ack.items() if f in available}
        _resolve_links(graph, pending)
        node.planned = True
        project.save(graph)
        return graph
