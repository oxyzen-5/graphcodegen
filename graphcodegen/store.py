"""On-disk workspace: one folder per project holding graph.json, the generated app (a git
repo), staging worktrees for in-flight generations, and run records.

    <home>/projects/<slug>/
        graph.json          the node graph (source of truth for intent)
        app/                generated code, its own git repo on branch main
                            (absent for in-place imports: inplace.json points at the real folder)
        inplace.json        {"path": the imported folder, "branch": the branch graphcodegen commits to}
        files.json          manifest of owned files (imported projects; see summary.py)
        staging/<run_id>/   git worktree a generation writes into before review
        runs/<run_id>.json  generation run records
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .models import ROOT_ID, Graph, Node, ProjectMeta, slugify


class GitError(RuntimeError):
    pass


def git(cwd: Path, *args: str, check: bool = True) -> str:
    """Run git; safe.directory=* because workspaces may live on foreign-owned mounts."""
    proc = subprocess.run(
        ["git", "-c", "safe.directory=*", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


_APP_GITIGNORE = "__pycache__/\n*.pyc\n.venv/\n.env\n*.db\n.pytest_cache/\n"


class Project:
    _locks: dict[str, threading.RLock] = {}
    _locks_guard = threading.Lock()

    def __init__(self, path: Path):
        self.path = path
        self.slug = path.name
        self.restored = False  # set when a project is reopened from a graphcodegen export or summary
        with Project._locks_guard:
            self.lock = Project._locks.setdefault(str(path.resolve()), threading.RLock())
        self._inplace: dict | None = None
        try:
            self._inplace = json.loads((path / "inplace.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

    @property
    def in_place(self) -> bool:
        """True when graphcodegen works directly in the imported folder instead of a copy."""
        return self._inplace is not None

    @property
    def branch(self) -> str:
        """The branch accepted generations are committed to."""
        return self._inplace["branch"] if self._inplace else "main"

    def set_in_place(self, folder: Path, branch: str) -> None:
        self._inplace = {"path": str(folder), "branch": branch}
        _atomic_write(self.path / "inplace.json", json.dumps(self._inplace, indent=2) + "\n")

    @property
    def graph_path(self) -> Path:
        return self.path / "graph.json"

    @property
    def app_dir(self) -> Path:
        return Path(self._inplace["path"]) if self._inplace else self.path / "app"

    @property
    def staging_dir(self) -> Path:
        return self.path / "staging"

    @property
    def runs_dir(self) -> Path:
        return self.path / "runs"

    def load(self) -> Graph:
        return Graph.model_validate_json(self.graph_path.read_text(encoding="utf-8"))

    def save(self, graph: Graph) -> None:
        _atomic_write(self.graph_path, graph.model_dump_json(indent=2) + "\n")
        if self._inplace:
            # The code and the graph live together, so the summary next to the code follows every change.
            from .summary import write_summary  # local import: summary imports this module

            write_summary(self.app_dir, graph)


class Workspace:
    def __init__(self, home: Path):
        self.home = home.expanduser()
        self.projects_dir = self.home / "projects"
        self.projects_dir.mkdir(parents=True, exist_ok=True)

    def list_projects(self) -> list[ProjectMeta]:
        metas = []
        for p in sorted(self.projects_dir.iterdir()):
            gp = p / "graph.json"
            if gp.is_file():
                try:
                    metas.append(Graph.model_validate_json(gp.read_text(encoding="utf-8")).project)
                except ValueError:
                    continue
        return metas

    def remove_project(self, project: Project) -> Path | None:
        """Take a project off the list. The code is never deleted: an in-place project's code is the user's
        folder (left as it is, summary included); code kept in the workspace is moved to <home>/removed/.
        Returns where workspace code was moved, if any."""
        kept = None
        if not project.in_place and project.app_dir.is_dir():
            kept = self.home / "removed" / f"{project.slug}-{time.strftime('%Y%m%d-%H%M%S')}"
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(project.app_dir), str(kept))
        shutil.rmtree(project.path)
        return kept

    def in_place_project(self, folder: Path) -> Project | None:
        """The project already working in place in this folder, if any."""
        folder = folder.expanduser().resolve()
        for p in sorted(self.projects_dir.iterdir()):
            project = Project(p)
            if project.in_place and (p / "graph.json").is_file() and project.app_dir.resolve() == folder:
                return project
        return None

    def project(self, slug: str) -> Project:
        if slug != slugify(slug) or not slug:
            raise KeyError(slug)
        path = self.projects_dir / slug
        if not (path / "graph.json").is_file():
            raise KeyError(slug)
        return Project(path)

    def create_project(self, name: str, description: str) -> Project:
        base = slugify(name) or "app"
        slug, i = base, 2
        while (self.projects_dir / slug).exists():
            slug = f"{base}_{i}"
            i += 1
        path = self.projects_dir / slug
        path.mkdir(parents=True)
        project = Project(path)

        graph = Graph(
            project=ProjectMeta(slug=slug, name=name, description=description),
            nodes=[Node(id=ROOT_ID, title=name, spec=description)],
        )
        project.save(graph)

        app = project.app_dir
        app.mkdir()
        git(app, "init", "-q", "-b", "main")
        git(app, "config", "user.name", "graphcodegen")
        git(app, "config", "user.email", "graphcodegen@localhost")
        (app / ".gitignore").write_text(_APP_GITIGNORE, encoding="utf-8")
        (app / "README.md").write_text(f"# {name}\n\n{description}\n\nGenerated by graphcodegen.\n", encoding="utf-8")
        git(app, "add", "-A")
        git(app, "commit", "-q", "-m", "graphcodegen: initial commit")
        return project


def write_json(path: Path, data: dict) -> None:
    _atomic_write(path, json.dumps(data, indent=2) + "\n")
