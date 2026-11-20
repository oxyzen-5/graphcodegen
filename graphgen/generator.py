"""Scoped generation: a node and its subnodes -> code, reviewed as a diff before it lands.

Each run gets its own git worktree (branch gen/<run_id>) of the app repo. Claude Code edits
files there; the run then shows the staged diff. Accept merges the branch into main and
records ownership, contracts and the spec hashes the code was generated from. Reject drops it.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from .llm import LLM
from .models import Graph
from .store import GitError, Project, git, write_json
from .targets import target_brief

RunStatus = Literal["running", "review", "accepted", "rejected", "failed"]

GEN_SCHEMA = {
    "type": "object",
    "properties": {
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "files": {"type": "array", "items": {"type": "string"}},
                    "contract": {"type": "string"},
                },
                "required": ["id", "files", "contract"],
                "additionalProperties": False,
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["nodes", "summary"],
    "additionalProperties": False,
}

SYSTEM = (
    "You are the code generator of graphgen. You implement parts of an application from a tree of "
    "plain-language node specs. You only touch code for the nodes in scope, keep everything else "
    "working, and write clean, idiomatic, readable code a developer would keep."
)


class ActiveRunError(RuntimeError):
    pass


class Run(BaseModel):
    id: str
    node_id: str
    scope: list[str]
    spec_hashes: dict[str, str]
    status: RunStatus = "running"
    created_at: float = Field(default_factory=time.time)
    finished_at: float | None = None
    progress: list[str] = Field(default_factory=list)
    summary: str = ""
    diff: str = ""
    files: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    check_errors: list[str] = Field(default_factory=list)
    result_nodes: list[dict] = Field(default_factory=list)
    error: str | None = None

    @property
    def branch(self) -> str:
        return f"gen/{self.id}"


class Generator:
    """Owns run state for one workspace; runs generations on background threads."""

    def __init__(self, llm: LLM):
        self.llm = llm
        self._threads: dict[str, threading.Thread] = {}

    # ---- persistence ----------------------------------------------------------------

    def _save(self, project: Project, run: Run) -> None:
        write_json(project.runs_dir / f"{run.id}.json", run.model_dump())

    def get_run(self, project: Project, run_id: str) -> Run:
        path = project.runs_dir / f"{run_id}.json"
        if not path.is_file():
            raise KeyError(run_id)
        return Run.model_validate_json(path.read_text(encoding="utf-8"))

    def list_runs(self, project: Project) -> list[Run]:
        if not project.runs_dir.is_dir():
            return []
        runs = [Run.model_validate_json(p.read_text(encoding="utf-8")) for p in project.runs_dir.glob("*.json")]
        return sorted(runs, key=lambda r: r.created_at, reverse=True)

    def active_run(self, project: Project) -> Run | None:
        for run in self.list_runs(project):
            if run.status in ("running", "review"):
                return run
        return None

    # ---- lifecycle --------------------------------------------------------------------

    def start(self, project: Project, node_id: str, *, background: bool = True) -> Run:
        with project.lock:
            active = self.active_run(project)
            if active:
                raise ActiveRunError(
                    f"run {active.id} for {active.node_id} is still {active.status}; accept or reject it first"
                )
            graph = project.load()
            scope_nodes = graph.subtree(node_id)
            run = Run(
                id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
                node_id=node_id,
                scope=[n.id for n in scope_nodes],
                spec_hashes={n.id: n.spec_hash() for n in scope_nodes},
            )
            self._save(project, run)

        if background:
            t = threading.Thread(target=self._execute, args=(project, run, graph), daemon=True)
            self._threads[run.id] = t
            t.start()
        else:
            self._execute(project, run, graph)
        return run

    def _execute(self, project: Project, run: Run, graph: Graph) -> None:
        worktree = project.staging_dir / run.id
        lock = threading.Lock()

        def progress(msg: str) -> None:
            with lock:
                run.progress.append(msg)
                self._save(project, run)

        try:
            project.staging_dir.mkdir(parents=True, exist_ok=True)
            git(project.app_dir, "worktree", "add", "-q", "-b", run.branch, str(worktree), "main")
            progress(f"Staging worktree ready on branch {run.branch}")

            result = self.llm.agent(
                build_prompt(graph, run), cwd=worktree, schema=GEN_SCHEMA, system=SYSTEM, on_event=progress
            )

            git(worktree, "add", "-A")
            files = [f for f in git(worktree, "diff", "--cached", "--name-only").splitlines() if f]
            run.diff = git(worktree, "diff", "--cached", "--stat", "--patch", "--no-color")
            run.files = files
            run.summary = str(result.get("summary", ""))
            run.result_nodes = [n for n in result.get("nodes", []) if isinstance(n, dict) and n.get("id") in run.scope]
            owners = graph.owner_of()
            run.out_of_scope = sorted(f for f in files if owners.get(f) and owners[f] not in run.scope)
            run.check_errors = check_python(worktree, files)
            run.status = "review"
        except Exception as exc:  # noqa: BLE001 - any failure ends the run visibly
            run.status = "failed"
            run.error = str(exc)
            _cleanup(project, run)
            with project.lock:
                g = project.load()
                if g.has(run.node_id):
                    g.get(run.node_id).failed = True
                    project.save(g)
        finally:
            run.finished_at = time.time()
            with lock:
                self._save(project, run)

    def accept(self, project: Project, run_id: str) -> Run:
        with project.lock:
            run = self.get_run(project, run_id)
            if run.status != "review":
                raise ValueError(f"run {run_id} is {run.status}, not awaiting review")
            worktree = project.staging_dir / run.id
            if run.files:
                git(worktree, "commit", "-q", "-m", f"graphgen: generate {run.node_id}\n\nrun {run.id}")
                try:
                    git(project.app_dir, "merge", "-q", "--ff-only", run.branch)
                except GitError:
                    git(project.app_dir, "merge", "-q", "--no-edit", run.branch)

            graph = project.load()
            claimed: set[str] = set()
            for item in run.result_nodes:
                if not graph.has(item["id"]):
                    continue
                node = graph.get(item["id"])
                files = [f for f in item.get("files", []) if isinstance(f, str)]
                if files:
                    node.owns = sorted(set(node.owns) | set(files))
                    claimed |= set(files)
                if item.get("contract"):
                    node.contract = item["contract"]
            unclaimed = [f for f in run.files if f not in claimed and f not in graph.owner_of()]
            if unclaimed and graph.has(run.node_id):
                head = graph.get(run.node_id)
                head.owns = sorted(set(head.owns) | set(unclaimed))
            for nid, spec_hash in run.spec_hashes.items():
                if graph.has(nid):
                    node = graph.get(nid)
                    node.generated_from = spec_hash
                    node.failed = False
            project.save(graph)

            run.status = "accepted"
            _cleanup(project, run)
            self._save(project, run)
            return run

    def reject(self, project: Project, run_id: str) -> Run:
        with project.lock:
            run = self.get_run(project, run_id)
            if run.status != "review":
                raise ValueError(f"run {run_id} is {run.status}, not awaiting review")
            run.status = "rejected"
            _cleanup(project, run)
            self._save(project, run)
            return run


def _cleanup(project: Project, run: Run) -> None:
    worktree = project.staging_dir / run.id
    if worktree.exists():
        git(project.app_dir, "worktree", "remove", "--force", str(worktree), check=False)
    git(project.app_dir, "worktree", "prune", check=False)
    git(project.app_dir, "branch", "-D", run.branch, check=False)


def check_python(root, files: list[str]) -> list[str]:
    """Syntax-check changed Python files; returns one message per failing file."""
    errors = []
    for rel in files:
        path = root / rel
        if rel.endswith(".py") and path.is_file():
            proc = subprocess.run(
                [sys.executable, "-c", "import ast,sys; ast.parse(open(sys.argv[1]).read(), sys.argv[1])", str(path)],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                errors.append(f"{rel}: {proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else 'syntax error'}")
    return errors


def build_prompt(graph: Graph, run: Run) -> str:
    meta = graph.project
    idx = graph.index()
    target_node = idx[run.node_id]
    scope = set(run.scope)

    scope_lines = []
    for n in graph.subtree(run.node_id):
        indent = "  " * (graph.depth(n.id) - graph.depth(run.node_id))
        uses = ", ".join(link.to for link in n.links) or "none"
        owns = ", ".join(n.owns) or "none yet"
        status = n.status()
        scope_lines.append(
            f"{indent}- id: {n.id}\n{indent}  title: {n.title}\n{indent}  status: {status}\n"
            f"{indent}  uses: {uses}\n{indent}  owns: {owns}\n{indent}  spec: {' '.join(n.spec.split())}"
        )

    external = []
    for n in graph.subtree(run.node_id):
        for link in n.links:
            if link.to not in scope and link.to in idx:
                dep = idx[link.to]
                external.append(
                    f"- {dep.id} ({dep.title}) owns {', '.join(dep.owns) or 'nothing yet'}\n"
                    f"  contract: {dep.contract or '(not generated yet; infer from its spec: ' + dep.spec + ')'}"
                )
    chain = "\n".join(f"- {a.id} ({a.title}): {a.spec}" for a in graph.ancestors(run.node_id)) or "- none (root)"
    other_owned = [f"- {path} -> {nid}" for path, nid in sorted(graph.owner_of().items()) if nid not in scope]

    stale_note = ""
    if any(idx[i].status() == "stale" for i in run.scope):
        stale_note = (
            "\nSome nodes in scope are 'stale': their spec changed since their code was generated. "
            "Update their existing files so the code matches the new spec; change only what the spec change requires.\n"
        )

    return f"""Generate code for one node of an application and all of its subnodes.

Application: {meta.name}
{meta.description}

{target_brief(meta.target)}

Whole application plan (for orientation only):
{graph.outline()}

Parent chain of the node in scope:
{chain}

NODE IN SCOPE: {target_node.id} ({target_node.title}) and its subnodes:
{chr(10).join(scope_lines)}
SCOPE_IDS: {", ".join(run.scope)}
{stale_note}
Nodes outside scope that the scope uses (read their files if you need details; do not change them):
{chr(10).join(external) or "- none"}

Files owned by nodes outside scope (do not modify, except minimal wiring such as registering a router in app/main.py):
{chr(10).join(other_owned) or "- none"}

Instructions:
1. Read the existing files first (Glob/Read) and match their style, imports and structure.
2. Implement every node in scope according to its spec. The repository is the current working directory.
3. Start every file you create with a comment naming the deepest node it implements, e.g. `# graphgen-node: {target_node.id}`.
4. Create app/main.py, requirements.txt and shared app/core/ modules if they are missing and the scope needs them.
5. Add or update pytest tests under tests/ for the behaviour in scope.
6. You cannot run commands; write code carefully so it imports and runs.

When done, report for EACH node id in SCOPE_IDS: the files (relative paths) that implement it, and its
contract: the functions, classes, endpoints and data types other nodes may rely on, in a few lines.
Also give a 1-3 sentence summary of what changed.
"""
