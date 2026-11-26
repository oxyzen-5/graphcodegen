"""The graph summary saved next to imported code, and the file manifest that tells when code changed.

    <code folder>/graphcodegen_summary/
        graph.json      every node (text, links, owned files, status)
        files.json      for each owned file: modified time, size and content hash when the graph last
                        matched it (after a scan, an accepted generation or "Update text from code")
        graph.mmd       the node tree as a Mermaid flowchart
        README.md

Importing a folder that has a summary reopens the graph instead of re-reading the code. A file whose
content no longer matches files.json makes its node show as changed. The modified time is only a
fast first check: a clone or checkout gives every file a new time, so a mismatch is confirmed with
the content hash before anything counts as changed.

The workspace project keeps its own files.json too, so the check also works while graphcodegen runs.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from .models import Graph
from .store import Project, _atomic_write

SUMMARY_DIR = "graphcodegen_summary"
MANIFEST = "files.json"

_README = """# {name}: graphcodegen summary

graphcodegen wrote this folder. It holds the graph of the code in the parent folder, so importing the
folder again reopens the graph instead of re-reading all the code.

- `graph.json`: every node (its text, links, the files it owns and whether the code is in step).
- `files.json`: each owned file's modified time, size and content hash when the graph last matched it.
  Files whose content changed since show as changed in graphcodegen, with a "Rescan changed" button.
- `graph.mmd`: the node tree as a Mermaid flowchart.

You can commit this folder, ignore it, or delete it (the next import then re-reads the code).
"""

# (absolute path, mtime_ns, size) -> sha256, so unchanged files are hashed once per server run.
_hash_cache: dict[tuple[str, int, int], str] = {}
_cache_lock = threading.Lock()


def _sha256(path: Path, mtime_ns: int, size: int) -> str:
    key = (str(path), mtime_ns, size)
    with _cache_lock:
        if key in _hash_cache:
            return _hash_cache[key]
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    with _cache_lock:
        _hash_cache[key] = digest
    return digest


def file_state(path: Path) -> dict | None:
    """{mtime_ns, size, sha256} for a file, or None when it does not exist."""
    try:
        st = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    return {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "sha256": _sha256(path, st.st_mtime_ns, st.st_size)}


def matches(path: Path, entry: dict) -> bool:
    """True when the file still has the recorded content (the modified time alone is not trusted)."""
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_size != entry.get("size"):
        return False
    if st.st_mtime_ns == entry.get("mtime_ns"):
        return True
    return _sha256(path, st.st_mtime_ns, st.st_size) == entry.get("sha256")


# ---- the project's manifest -----------------------------------------------------------------


def manifest_path(project: Project) -> Path:
    return project.path / MANIFEST


def has_manifest(project: Project) -> bool:
    return manifest_path(project).is_file()


def load_manifest(project: Project) -> dict[str, dict]:
    try:
        return json.loads(manifest_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_manifest(project: Project, manifest: dict[str, dict]) -> None:
    text = json.dumps(dict(sorted(manifest.items())), indent=1) + "\n"
    _atomic_write(manifest_path(project), text)
    if project.in_place:
        _atomic_write(project.app_dir / SUMMARY_DIR / MANIFEST, text)


def record_files(project: Project, files) -> None:
    """The graph now matches these files as they are on disk: remember them (or forget deleted ones)."""
    manifest = load_manifest(project)
    for f in files:
        state = file_state(project.app_dir / f)
        if state is None:
            manifest.pop(f, None)
        else:
            manifest[f] = state
    save_manifest(project, manifest)


def changed_files(project: Project, graph: Graph) -> dict[str, list[str]]:
    """node id -> owned files whose content differs from the manifest (edited or deleted)."""
    if not has_manifest(project):
        return {}
    manifest = load_manifest(project)
    out: dict[str, list[str]] = {}
    for n in graph.nodes:
        files = [f for f in n.owns if f in manifest and not matches(project.app_dir / f, manifest[f])]
        if files:
            out[n.id] = sorted(files)
    return out


def new_files(project: Project, graph: Graph, listed: list[str]) -> list[str]:
    """Files in the code that no node owns and the manifest has never seen."""
    if not has_manifest(project):
        return []
    manifest = load_manifest(project)
    owners = graph.owner_of()
    return sorted(f for f in listed if f not in owners and f not in manifest)


# ---- the summary folder ---------------------------------------------------------------------


def write_summary(folder: Path, graph: Graph, manifest: dict[str, dict] | None = None) -> None:
    """Write graph.json, graph.mmd and README.md (and files.json when given) to <folder>/graphcodegen_summary."""
    dest = folder / SUMMARY_DIR
    _atomic_write(dest / "graph.json", graph.model_dump_json(indent=2) + "\n")
    _atomic_write(dest / "graph.mmd", graph.to_mermaid())
    readme = dest / "README.md"
    if not readme.exists():
        _atomic_write(readme, _README.format(name=graph.project.name))
    if manifest is not None:
        _atomic_write(dest / MANIFEST, json.dumps(dict(sorted(manifest.items())), indent=1) + "\n")


def read_summary(folder: Path) -> tuple[Graph, dict[str, dict]] | None:
    """The graph and manifest saved in <folder>/graphcodegen_summary, if there is a valid one."""
    dest = folder.expanduser() / SUMMARY_DIR
    try:
        graph = Graph.model_validate_json((dest / "graph.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        manifest = json.loads((dest / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    return graph, manifest
