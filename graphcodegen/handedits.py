"""Hand edits: changes a developer made to generated code outside graphcodegen.

graphcodegen's own commits have subjects starting with "graphcodegen:". Any other commit that last
touched a file a node owns is a hand edit, unless the node has acknowledged that commit (after
its spec was updated to describe the edit). Uncommitted changes in the app are committed as a
hand edit before each generation and acceptance, so they are never lost and always detected.

Projects that work in place (in the user's own repository) never commit the user's changes: Generate
and Accept refuse while tracked files have uncommitted changes, and a node counts as changed when its
files' content differs from the manifest (summary.py), committed or not.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from .llm import LLM
from .models import Graph
from .store import Project, git
from .summary import SUMMARY_DIR, changed_files, has_manifest, record_files

GRAPHCODEGEN_PREFIX = "graphcodegen:"
# Commits made before the rename from "graphgen" still count as the tool's own.
OWN_PREFIXES = (GRAPHCODEGEN_PREFIX, "graphgen:")
HAND_EDIT_MESSAGE = "hand edit: changes made outside graphcodegen"


@dataclass(frozen=True)
class LastCommit:
    sha: str
    subject: str

    @property
    def by_graphcodegen(self) -> bool:
        return self.subject.startswith(OWN_PREFIXES)


class DirtyRepoError(ValueError):
    pass


def current_branch(app_dir: Path) -> str | None:
    """The checked-out branch, or None for a detached HEAD."""
    return git(app_dir, "symbolic-ref", "-q", "--short", "HEAD", check=False).strip() or None


def ensure_clean(project: Project) -> None:
    """In-place projects: the folder must be on its branch with no uncommitted changes to tracked files."""
    branch = current_branch(project.app_dir)
    if branch != project.branch:
        raise DirtyRepoError(
            f"{project.app_dir} is on {branch or 'a detached HEAD'}, but GraphCodeGen commits to {project.branch}; "
            f"check out {project.branch} first"
        )
    dirty = git(project.app_dir, "status", "--porcelain", "--untracked-files=no", "--", ".",
                f":(exclude){SUMMARY_DIR}").strip()  # fmt: skip
    if dirty:
        files = [line[3:] for line in dirty.splitlines()]
        more = f" and {len(files) - 5} more" if len(files) > 5 else ""
        raise DirtyRepoError(
            f"{project.app_dir} has uncommitted changes ({', '.join(files[:5])}{more}); commit or stash them first"
        )


def prepare_app(project: Project) -> None:
    """Before generating or accepting: copies commit stray edits as a hand edit; in place, they must be committed."""
    if project.in_place:
        ensure_clean(project)
    else:
        commit_hand_edits(project.app_dir)


def commit_hand_edits(app_dir: Path) -> str | None:
    """Commit any uncommitted changes in the app as a hand edit; returns the new commit sha."""
    if not git(app_dir, "status", "--porcelain").strip():
        return None
    git(app_dir, "add", "-A")
    git(app_dir, "commit", "-q", "-m", HAND_EDIT_MESSAGE)
    return git(app_dir, "rev-parse", "HEAD").strip()


def last_commits(app_dir: Path) -> dict[str, LastCommit]:
    """file -> the newest non-merge commit on main that touched it (one git call for all files)."""
    out = git(app_dir, "log", "HEAD", "--no-merges", "--format=%x01%H%x02%s", "--name-only")
    result: dict[str, LastCommit] = {}
    current: LastCommit | None = None
    for line in out.splitlines():
        if line.startswith("\x01"):
            sha, _, subject = line[1:].partition("\x02")
            current = LastCommit(sha, subject)
        elif line.strip() and current and line not in result:
            result[line] = current
    return result


def uncommitted(app_dir: Path) -> set[str]:
    """Paths with uncommitted changes in the app (edited, added or deleted)."""
    out = set()
    for line in git(app_dir, "status", "--porcelain", "--untracked-files=all", "--", ".", f":(exclude){SUMMARY_DIR}").splitlines():
        path = line[3:]
        if " -> " in path:  # rename: count both sides
            old, _, path = path.partition(" -> ")
            out.add(old.strip('"'))
        out.add(path.strip('"'))
    return out


def hand_edited(graph: Graph, app_dir: Path) -> dict[str, list[str]]:
    """node id -> owned files whose latest change is an unacknowledged hand edit."""
    commits = last_commits(app_dir)
    dirty = uncommitted(app_dir)
    out: dict[str, list[str]] = {}
    for n in graph.nodes:
        files = [
            f for f in n.owns
            if f in dirty
            or (f in commits and not commits[f].by_graphcodegen and n.hand_ack.get(f) != commits[f].sha)
        ]  # fmt: skip
        if files:
            out[n.id] = sorted(files)
    return out


def node_changes(project: Project, graph: Graph) -> dict[str, list[str]]:
    """node id -> owned files changed outside graphcodegen since the node's text last matched them."""
    changed = changed_files(project, graph)
    if project.in_place:
        return changed  # content against the manifest; the user's own commits are not hand edits by themselves
    out = hand_edited(graph, project.app_dir)
    for nid, files in changed.items():
        out[nid] = sorted(set(out.get(nid, [])) | set(files))
    return out


def diff_since_generation(app_dir: Path, files: list[str], acked: dict[str, str] | None = None) -> str:
    """For each file, the diff from the version the node's text last described to the file on disk.

    That version is the newer of the last graphcodegen commit touching the file and the commit the
    node acknowledged (at import, or when its text was updated from the code).
    """
    acked = acked or {}
    parts = []
    for f in files:
        bases = [b for b in (
            git(app_dir, "log", "HEAD", "-1", "--format=%H", "-E", "--grep=^(graphcodegen|graphgen):", "--", f).strip(),
            acked.get(f, ""),
        ) if b and _git_ok(app_dir, "cat-file", "-e", f"{b}^{{commit}}")]  # fmt: skip
        base = _newest(app_dir, bases)
        if base:
            parts.append(git(app_dir, "diff", "--no-color", base, "--", f) or f"(no change to {f} since {base[:8]})")
        else:
            path = app_dir / f
            text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else "(deleted)"
            parts.append(f"(no earlier version of {f} recorded; current content)\n{text}")
    return "\n".join(p for p in parts if p.strip())


def _newest(app_dir: Path, shas: list[str]) -> str | None:
    """Of commits on one line of history, the newest (a descendant of the others)."""
    best = None
    for sha in shas:
        if best is None:
            best = sha
            continue
        if _git_ok(app_dir, "merge-base", "--is-ancestor", best, sha):
            best = sha
    return best


def _git_ok(cwd: Path, *args: str) -> bool:
    """True when a git command exits 0 (for checks that print nothing)."""
    return subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=cwd, capture_output=True).returncode == 0


# ---- update a node's spec from hand edits ---------------------------------------------------

SPEC_SCHEMA = {
    "type": "object",
    "properties": {
        "spec": {"type": "string", "description": "the updated node spec"},
        "changed": {"type": "boolean", "description": "false when the hand edits do not change behaviour the spec describes"},
        "explanation": {"type": "string", "description": "1-2 sentences: what the hand edits changed"},
    },
    "required": ["spec", "changed", "explanation"],
    "additionalProperties": False,
}

SPEC_SYSTEM = (
    "You keep graphcodegen node specs in step with code. A node spec is a short plain-language "
    "description of one part of an application that a code generator implements. A developer "
    "changed the node's code by hand; you rewrite the spec so regenerating it keeps their change."
)


def propose_spec(project: Project, node_id: str, llm: LLM) -> dict:
    """Ask Claude for a node spec that also describes the hand edits made to its files."""
    with project.lock:
        if not project.in_place:
            commit_hand_edits(project.app_dir)
        graph = project.load()
        node = graph.get(node_id)
        files = node_changes(project, graph).get(node_id, [])
        if not files:
            raise ValueError(f"{node.title} has no hand edits to describe")
        diff = diff_since_generation(project.app_dir, files, node.hand_ack)
    prompt = f"""Node: {node.id} ({node.title})
Current spec:
{node.spec}

Its contract (what other nodes rely on):
{node.contract or "(none recorded)"}

A developer edited these files by hand after they were generated: {", ".join(files)}
Diff from the generated version to the current code:
{diff[:60000]}

Rewrite the spec so it also describes the behaviour the hand edits introduced or changed. Keep the
style: 1-4 plain sentences, concrete (endpoints, fields, limits, rules), no code. Keep everything in
the current spec that is still true. If the edits are refactors, formatting or comments that do not
change behaviour, return the current spec unchanged with changed=false."""
    result = llm.structured(prompt, SPEC_SCHEMA, system=SPEC_SYSTEM)
    return {
        "node_id": node_id,
        "files": files,
        "spec": str(result.get("spec", "")).strip() or node.spec,
        "changed": bool(result.get("changed", True)),
        "explanation": str(result.get("explanation", "")),
    }


def apply_spec(project: Project, node_id: str, spec: str) -> Graph:
    """Adopt a spec that describes the current code: acknowledge the hand edits and mark the node generated."""
    with project.lock:
        if not project.in_place:
            commit_hand_edits(project.app_dir)
        graph = project.load()
        node = graph.get(node_id)
        was_generated = node.status() == "generated"
        commits = last_commits(project.app_dir)
        files = node_changes(project, graph).get(node_id, [])
        for f in files:
            if f in commits:
                node.hand_ack[f] = commits[f].sha
        # Deleted files are no longer the node's; the rest now match its text as they are on disk.
        node.owns = [f for f in node.owns if f not in files or (project.app_dir / f).is_file()]
        if has_manifest(project):
            record_files(project, files)
        node.spec = spec
        node.failed = False
        # The new spec describes the code as it now is, so a node that was in step stays in step.
        # A stale node keeps its stale status: its earlier text changes are still not generated.
        if was_generated:
            node.generated_from = node.spec_hash()
        project.save(graph)
        return graph
