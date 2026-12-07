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

from .handedits import node_changes, prepare_app
from .llm import LLM
from .models import Graph
from .store import GitError, Project, git, write_json
from .summary import has_manifest, record_files

# graphcodegen's commits carry its own identity without touching the repository's git config
# (in-place projects are the user's own repository).
AS_GRAPHCODEGEN = ("-c", "user.name=graphcodegen", "-c", "user.email=graphcodegen@localhost")
from .targets import target_brief
from .importer import import_brief
from .testrun import TestResult, TestRunner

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
        "spec_updates": {
            "type": "array",
            "description": "with a change request: the full new spec of each node in scope that should now describe it; else []",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "spec": {"type": "string"}},
                "required": ["id", "spec"],
                "additionalProperties": False,
            },
        },
        "blocked_by": {
            "type": "array",
            "description": "nodes outside scope whose code causes failures you could not fix in scope",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["id", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["nodes", "summary", "spec_updates", "blocked_by"],
    "additionalProperties": False,
}

SYSTEM = (
    "You are the code generator of graphcodegen. You implement parts of an application from a tree of "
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
    # pytest results for the staged worktree; None until tests ran (or when testing is disabled).
    tests: TestResult | None = None
    testing: bool = False
    fix_attempts: int = 0
    # node id -> its files that were edited by hand (at run start); and those this run changes.
    hand_edited: dict[str, list[str]] = Field(default_factory=dict)
    hand_touched: list[str] = Field(default_factory=list)
    # The commit the run's worktree started from; diffs are against it.
    base: str = "main"
    # Out-of-scope nodes the generator says cause failures it cannot fix in scope.
    blocked_by: list[dict] = Field(default_factory=list)
    # A one-off change asked for this run ("Request a change"), and the node specs rewritten to describe it:
    # [{id, title, old, spec}]. Accept saves them, so the cards keep matching the code.
    request: str = ""
    spec_updates: list[dict] = Field(default_factory=list)
    # Nodes whose proposed spec was not saved because their text was edited while the run waited.
    spec_skipped: list[str] = Field(default_factory=list)

    @property
    def branch(self) -> str:
        return f"gen/{self.id}"


class Generator:
    """Owns run state for one workspace; runs generations on background threads."""

    def __init__(self, llm: LLM, tester: TestRunner | None = None):
        self.llm = llm
        self.tester = tester
        self._threads: dict[str, threading.Thread] = {}
        self._progress_lock = threading.Lock()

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

    def is_working(self, run: Run) -> bool:
        """True while this server is still running the run's agent (a "running" run left by a stopped server is not)."""
        t = self._threads.get(run.id)
        return run.status == "running" and t is not None and t.is_alive()

    def discard_active(self, project: Project) -> None:
        """Drop any unfinished run's staging worktree and branch (before a project is removed)."""
        for run in self.list_runs(project):
            if run.status in ("running", "review"):
                _cleanup(project, run)

    def active_run(self, project: Project) -> Run | None:
        for run in self.list_runs(project):
            if run.status in ("running", "review"):
                return run
        return None

    # ---- lifecycle --------------------------------------------------------------------

    def start(self, project: Project, node_id: str, *, request: str = "", background: bool = True) -> Run:
        with project.lock:
            active = self.active_run(project)
            if active:
                raise ActiveRunError(
                    f"run {active.id} for {active.node_id} is still {active.status}; accept or reject it first"
                )
            graph = project.load()
            prepare_app(project)
            scope_nodes = graph.subtree(node_id)
            run = Run(
                id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
                node_id=node_id,
                scope=[n.id for n in scope_nodes],
                spec_hashes={n.id: n.spec_hash() for n in scope_nodes},
                hand_edited=node_changes(project, graph),
                base=git(project.app_dir, "rev-parse", project.branch).strip(),
                request=request.strip(),
            )
            self._save(project, run)

        self._spawn(run, lambda: self._execute(project, run, graph), background)
        return run

    def _execute(self, project: Project, run: Run, graph: Graph) -> None:
        worktree = project.staging_dir / run.id
        try:
            project.staging_dir.mkdir(parents=True, exist_ok=True)
            git(project.app_dir, "worktree", "add", "-q", "-b", run.branch, str(worktree), run.base)
            self._progress(project, run, f"Staging worktree ready on branch {run.branch}")
            self._generate_and_check(project, run, graph, build_prompt(graph, run))
        except Exception as exc:  # noqa: BLE001 - any failure ends the run visibly
            self._fail(project, run, exc)
        finally:
            run.finished_at = time.time()
            self._save(project, run)

    def _progress(self, project: Project, run: Run, msg: str) -> None:
        with self._progress_lock:
            run.progress.append(msg)
            self._save(project, run)

    def _generate_and_check(self, project: Project, run: Run, graph: Graph, prompt: str) -> None:
        """One agent pass in the run's worktree, then stage, diff, syntax-check and test."""
        worktree = project.staging_dir / run.id
        result = self.llm.agent(
            prompt, cwd=worktree, schema=GEN_SCHEMA, system=SYSTEM, on_event=lambda m: self._progress(project, run, m)
        )
        self._restage(project, run, graph)
        run.summary = str(result.get("summary", "")) or run.summary
        idx = graph.index()
        run.blocked_by = [
            {"id": b["id"], "title": idx[b["id"]].title, "reason": str(b.get("reason", ""))}
            for b in result.get("blocked_by", []) or []
            if isinstance(b, dict) and b.get("id") in idx and b["id"] not in run.scope
        ]
        fresh = {n["id"]: n for n in result.get("nodes", []) if isinstance(n, dict) and n.get("id") in run.scope}
        merged = {n["id"]: n for n in run.result_nodes}
        for nid, item in fresh.items():
            old = merged.get(nid, {})
            files = sorted(set(old.get("files", [])) | set(item.get("files", [])))
            merged[nid] = {**old, **item, "files": files}
        run.result_nodes = list(merged.values())
        if run.request:
            updates = {}
            for u in result.get("spec_updates", []) or []:
                if isinstance(u, dict) and u.get("id") in run.scope and str(u.get("spec", "")).strip():
                    n = idx[u["id"]]
                    updates[n.id] = {"id": n.id, "title": n.title, "old": n.spec, "spec": str(u["spec"]).strip()}
            if updates:  # a fix pass that reports none keeps the first pass's proposals
                run.spec_updates = list(updates.values())
        run.check_errors = check_python(worktree, run.files)
        self._run_tests(project, run)
        run.status = "review"

    def _restage(self, project: Project, run: Run, graph: Graph) -> None:
        worktree = project.staging_dir / run.id
        git(worktree, "add", "-A")
        run.files = [f for f in git(worktree, "diff", "--cached", "--name-only", run.base).splitlines() if f]
        run.diff = git(worktree, "diff", "--cached", "--stat", "--patch", "--no-color", run.base)
        owners = graph.owner_of()
        # Test files are shared per feature and every run is asked to add tests, so they are not flagged.
        run.out_of_scope = sorted(
            f for f in run.files if owners.get(f) and owners[f] not in run.scope and not f.startswith("tests/")
        )
        hand = {f for files in run.hand_edited.values() for f in files}
        run.hand_touched = sorted(f for f in run.files if f in hand)

    def _run_tests(self, project: Project, run: Run) -> None:
        if self.tester is None:
            return
        self._progress(project, run, "Running the app's tests…")
        run.tests = self.tester.run(
            project.path, project.staging_dir / run.id, lambda m: self._progress(project, run, m)
        )

    def _fail(self, project: Project, run: Run, exc: Exception) -> None:
        run.status = "failed"
        run.error = str(exc)
        _cleanup(project, run)
        with project.lock:
            g = project.load()
            if g.has(run.node_id):
                g.get(run.node_id).failed = True
                project.save(g)

    # ---- review actions ---------------------------------------------------------------

    def _claim_review(self, project: Project, run_id: str, **changes) -> Run:
        """Load a run awaiting review and atomically mark it busy (testing or running)."""
        with project.lock:
            run = self.get_run(project, run_id)
            if run.status != "review" or run.testing:
                raise ValueError(f"run {run_id} is {'testing' if run.testing else run.status}, not awaiting review")
            for k, v in changes.items():
                setattr(run, k, v)
            self._save(project, run)
            return run

    def retest(self, project: Project, run_id: str, *, background: bool = True) -> Run:
        """Re-run the app's tests on a run awaiting review."""
        if self.tester is None:
            raise ValueError("testing is disabled")
        run = self._claim_review(project, run_id, testing=True)

        def work() -> None:
            try:
                self._run_tests(project, run)
            finally:
                run.testing = False
                self._save(project, run)

        self._spawn(run, work, background)
        return run

    def fix(self, project: Project, run_id: str, *, background: bool = True) -> Run:
        """Send failing test / syntax output back to Claude Code to repair the staged code."""
        run = self.get_run(project, run_id)
        problems = _problems(run)
        if not problems:
            raise ValueError("nothing to fix: tests pass and syntax checks are clean")
        run = self._claim_review(project, run_id, status="running", fix_attempts=run.fix_attempts + 1)
        graph = project.load()

        def work() -> None:
            try:
                self._progress(project, run, f"Fix attempt {run.fix_attempts}: sending failures to Claude Code")
                self._generate_and_check(project, run, graph, build_fix_prompt(graph, run, problems))
            except Exception as exc:  # noqa: BLE001
                self._fail(project, run, exc)
            finally:
                run.finished_at = time.time()
                self._save(project, run)

        self._spawn(run, work, background)
        return run

    def _spawn(self, run: Run, work, background: bool) -> None:
        if background:
            t = threading.Thread(target=work, daemon=True)
            self._threads[run.id] = t
            t.start()
        else:
            work()

    def accept(self, project: Project, run_id: str, specs: dict[str, str] | None = None) -> Run:
        """Merge the run. ``specs`` (node id -> text) overrides the proposed spec updates, as edited in review."""
        with project.lock:
            run = self.get_run(project, run_id)
            if run.status != "review" or run.testing:
                raise ValueError(f"run {run_id} is {'testing' if run.testing else run.status}, not awaiting review")
            worktree = project.staging_dir / run.id
            if run.files:
                # Edits made in the app while this run waited for review land first, as a hand edit.
                prepare_app(project)
                git(worktree, *AS_GRAPHCODEGEN, "commit", "-q", "-m", f"graphcodegen: generate {run.node_id}\n\nrun {run.id}")
                try:
                    git(project.app_dir, "merge", "-q", "--ff-only", run.branch)
                except GitError:
                    try:
                        git(project.app_dir, *AS_GRAPHCODEGEN, "merge", "-q", "--no-edit", run.branch)
                    except GitError as exc:
                        git(project.app_dir, "merge", "--abort", check=False)
                        git(worktree, "reset", "-q", "--soft", "HEAD~1")
                        conflicts = git(project.app_dir, "diff", "--name-only", "HEAD", run.branch).split()
                        raise ValueError(
                            "the generated code conflicts with hand edits made in the app since this run started "
                            f"({', '.join(conflicts[:5]) or exc}); reject it and generate again"
                        ) from None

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
            self._apply_spec_updates(graph, run, specs or {})
            project.save(graph)
            if has_manifest(project):
                # The accepted files now match their nodes' text (deleted ones drop out of the manifest).
                record_files(project, set(run.files) | {f for item in run.result_nodes for f in item.get("files", []) if isinstance(f, str)})

            run.status = "accepted"
            _cleanup(project, run)
            self._save(project, run)
            return run

    @staticmethod
    def _apply_spec_updates(graph: Graph, run: Run, edited: dict[str, str]) -> None:
        """Save the specs rewritten for a change request; the code was generated from them, so the nodes stay
        'generated'. A node whose text changed while the run waited keeps the newer text and turns stale."""
        run.spec_skipped = []
        for u in run.spec_updates:
            if not graph.has(u["id"]):
                continue
            node = graph.get(u["id"])
            text = str(edited.get(u["id"], u["spec"])).strip()
            if node.spec_hash() != run.spec_hashes.get(node.id):
                run.spec_skipped.append(node.id)
                continue
            if text:
                node.spec = text
                node.generated_from = node.spec_hash()

    def reject(self, project: Project, run_id: str) -> Run:
        with project.lock:
            run = self.get_run(project, run_id)
            if run.status != "review" or run.testing:
                raise ValueError(f"run {run_id} is {'testing' if run.testing else run.status}, not awaiting review")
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
        hand = run.hand_edited.get(n.id)
        scope_lines.append(
            f"{indent}- id: {n.id}\n{indent}  title: {n.title}\n{indent}  status: {status}\n"
            f"{indent}  uses: {uses}\n{indent}  owns: {owns}\n"
            + (f"{indent}  edited by hand since generation: {', '.join(hand)}\n" if hand else "")
            + f"{indent}  spec: {' '.join(n.spec.split())}"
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

    hand_note = ""
    if any(run.hand_edited.get(i) for i in run.scope):
        hand_note = (
            "\nSome files in scope were edited by hand after generation (listed per node). Keep those edits: "
            "change those files only where the spec requires it, and say in the summary which hand-edited files "
            "you changed and why.\n"
        )
    request_note = ""
    if run.request:
        request_note = f"""
CHANGE REQUEST from the reviewer for this run:
<<<
{run.request}
>>>
Make exactly this change, in the code of the node(s) in scope it concerns, and keep all other behaviour as it is
(the specs of nodes not marked stale already match the current code). Then, in spec_updates, give the full new spec of each node in
scope whose text should now describe the change (usually one: the deepest node whose code you changed). Keep
that spec's existing wording and add or adjust only the sentence(s) the change needs, in the same plain style.
"""
    spec_updates_line = (
        "Give spec_updates as described in the change request above." if run.request
        else "There is no change request: spec_updates is []."
    )
    stale_note = ""
    if any(idx[i].status() == "stale" for i in run.scope):
        stale_note = (
            "\nSome nodes in scope are 'stale': their spec changed since their code was generated. "
            "Update their existing files so the code matches the new spec; change only what the spec change requires.\n"
        )

    return f"""Generate code for one node of an application and all of its subnodes.

Application: {meta.name}
{meta.description}

{import_brief(graph) if meta.imported_from else target_brief(meta.target)}

Whole application plan (for orientation only):
{graph.outline()}

Parent chain of the node in scope:
{chain}

NODE IN SCOPE: {target_node.id} ({target_node.title}) and its subnodes:
{chr(10).join(scope_lines)}
SCOPE_IDS: {", ".join(run.scope)}
{request_note}{stale_note}{hand_note}
Nodes outside scope that the scope uses (read their files if you need details; do not change them):
{chr(10).join(external) or "- none"}

Files owned by nodes outside scope (do not modify, except minimal wiring such as registering a router in app/main.py):
{chr(10).join(other_owned) or "- none"}

Instructions:
1. Read the existing files first (Glob/Read) and match their style, imports and structure.
2. Implement every node in scope according to its spec. The repository is the current working directory.
3. Start every file you create with a comment naming the deepest node it implements, e.g. `# graphcodegen-node: {target_node.id}`.
4. {"Reuse the existing modules; add new files only where the codebase would put them." if meta.imported_from else "Create app/main.py, requirements.txt and shared app/core/ modules if they are missing and the scope needs them."}
5. Add or update pytest tests under tests/ for the behaviour in scope.
6. You cannot run commands; write code carefully so it imports and runs. After you finish, graphcodegen
   installs requirements.txt in a fresh virtualenv and runs `python -m pytest tests` from the repository root,
   then shows the results to the reviewer, so do not mention in the summary that tests were not run.

When done, report for EACH node id in SCOPE_IDS: the files (relative paths) that implement it, and its
contract: the functions, classes, endpoints and data types other nodes may rely on, in a few lines.
Also give a 1-3 sentence summary of what changed. In blocked_by, list nodes outside scope whose code
causes test failures you could not fix without changing their files (id and a short reason); else [].
{spec_updates_line}
"""


def _problems(run: Run) -> str:
    parts = []
    if run.check_errors:
        parts.append("Syntax check failures:\n" + "\n".join(run.check_errors))
    if run.tests and run.tests.status in ("failed", "error"):
        parts.append(f"pytest result: {run.tests.summary}\n\n{run.tests.output}")
    return "\n\n".join(parts)


def build_fix_prompt(graph: Graph, run: Run, problems: str) -> str:
    """The original generation brief plus the failures to repair, for a follow-up pass in the same worktree."""
    return f"""{build_prompt(graph, run)}

FOLLOW-UP PASS: you already generated code for this scope in the current directory (files changed so far:
{", ".join(run.files) or "none"}). graphcodegen then checked it and found problems:

{problems}

Fix the code so the tests pass. Read the failing tests and the code they exercise first. If a test
itself is wrong about the specs above, fix the test instead, and say so in the summary. If the failure is
an environment issue (e.g. a missing package), add it to requirements.txt. Keep changes minimal and in scope.
If a failure is caused by code that belongs to a node outside scope, do not change that code: list the
node in blocked_by so the reviewer can regenerate it.
Report files and contracts for every node in SCOPE_IDS again, as before.
"""
