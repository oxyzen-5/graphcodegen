"""Export a project to a folder (or a zip): the app's code as a git repository, plus the graph.

    <dest>/                 the generated code, a git repository with its full history (branch main)
    <dest>/.graphcodegen/       graph.json (nodes, texts, links, ownership, status), graph.mmd, README.md

Importing an exported folder in graphcodegen restores the project from .graphcodegen/graph.json
instead of scanning the code, so nothing is lost on the round trip.
"""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path

from .handedits import commit_hand_edits
from .models import Graph
from .store import Project, git

GRAPH_DIR = ".graphcodegen"
OLD_GRAPH_DIR = ".graphgen"  # exports made before the rename

_README = """# {name}: graphcodegen graph

This folder holds the graphcodegen design of the app in the parent folder.

- `graph.json`: every node (its text, links, the files it owns and whether the code is in step).
- `graph.mmd`: the node tree as a Mermaid flowchart (paste it into any Mermaid viewer).

To keep working on it, open graphcodegen, choose **Import existing code** and pick the parent folder.
graphcodegen restores this graph instead of re-reading the code.
"""


class ExportError(ValueError):
    pass


def export_project(project: Project, dest: Path) -> dict:
    """Write the project to dest (which must not exist, or be an empty folder)."""
    dest = dest.expanduser().resolve()
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ExportError(f"{dest} already exists and is not empty; choose a new folder")
    if project.path.resolve() in (dest, *dest.parents):
        raise ExportError("choose a folder outside graphcodegen's workspace")
    dest.parent.mkdir(parents=True, exist_ok=True)

    with project.lock:
        if not project.in_place:  # in place, the user's uncommitted work stays theirs and out of the export
            commit_hand_edits(project.app_dir)  # edits made in the app are part of the export
        graph = project.load()
        if dest.exists():
            dest.rmdir()
        git(dest.parent, "clone", "-q", "--no-hardlinks", "-b", project.branch, "-u", "git -c safe.directory='*' upload-pack",
            str(project.app_dir), dest.name)  # fmt: skip
        if project.branch != "main":
            git(dest, "checkout", "-q", "-B", "main")
    git(dest, "remote", "remove", "origin", check=False)

    meta = dest / GRAPH_DIR
    meta.mkdir(exist_ok=True)  # a project restored from an earlier export already has one
    (meta / "graph.json").write_text(graph.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (meta / "graph.mmd").write_text(graph.to_mermaid(), encoding="utf-8")
    (meta / "README.md").write_text(_README.format(name=graph.project.name), encoding="utf-8")
    git(dest, "add", GRAPH_DIR)
    if git(dest, "status", "--porcelain").strip():
        git(dest, "-c", "user.name=graphcodegen", "-c", "user.email=graphcodegen@localhost",
            "commit", "-q", "-m", "graphcodegen: export graph")  # fmt: skip

    files = [f for f in git(dest, "ls-files").splitlines() if f and not f.startswith(f"{GRAPH_DIR}/")]
    return {
        "path": str(dest),
        "nodes": len(graph.nodes),
        "code_files": len(files),
        "generated": sum(1 for n in graph.nodes if n.status() == "generated"),
    }


def export_zip(project: Project) -> Path:
    """Export to a temporary folder and zip it (including .git, so history survives). Caller deletes it."""
    tmp = Path(tempfile.mkdtemp(prefix="graphcodegen-export-"))
    try:
        folder = tmp / project.slug
        export_project(project, folder)
        archive = tmp / f"{project.slug}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    zf.write(path, Path(project.slug) / path.relative_to(folder))
        shutil.rmtree(folder)
        return archive
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def exported_graph(source: Path) -> Graph | None:
    """The graph saved by an export, if source is an exported folder."""
    path = next((p for d in (GRAPH_DIR, OLD_GRAPH_DIR) if (p := source.expanduser() / d / "graph.json").is_file()), None)
    if path is None:
        return None
    try:
        return Graph.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
