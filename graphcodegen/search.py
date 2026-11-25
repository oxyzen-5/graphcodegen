"""Find the nodes a question is about: "where is the parser?", "I want to change the background colour".

Two signals go to Claude: the whole graph (each node's path, text, owned files and contract) and a
plain-text search of the app's code for the question's keywords, mapped to the nodes owning the
matching files. That finds behaviour the user can describe but not name.
"""

from __future__ import annotations

import re
from collections import Counter

from .llm import LLM
from .models import Graph
from .store import Project, git

MAX_MATCHES = 5
MAX_KEYWORDS = 8
_STOP = set(
    """a an and are as at be but by can could do does for from have how i if in into is it its make me my need of on
    or should so some that the their them then there these this to change want was we what when where which who why
    will with would you your app page node nodes code show find where's thing things please like get set add remove
    use using used able""".split()
)

SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "reason": {"type": "string", "description": "one sentence: what in this node relates to the question"},
                },
                "required": ["id", "reason"],
                "additionalProperties": False,
            },
        },
        "answer": {"type": "string", "description": "one or two sentences telling the user where to go and what to edit"},
    },
    "required": ["matches", "answer"],
    "additionalProperties": False,
}

SYSTEM = (
    "You help people find their way around a graphcodegen project: an application described as a tree of nodes, "
    "each with plain-language text and the code files it owns. Given a question or a change someone wants to "
    "make, you pick the nodes whose text they should open and edit."
)


def keywords(query: str) -> list[str]:
    words = re.findall(r"[a-zA-Z_][a-zA-Z0-9_\-]{2,}", query.lower())
    out: list[str] = []
    for w in words:
        if w not in _STOP and w not in out:
            out.append(w)
        # colour/color, centre/center: search both spellings
        alt = w.replace("colour", "color").replace("centre", "center")
        if alt != w and alt not in out:
            out.append(alt)
    return out[:MAX_KEYWORDS]


def code_hits(project: Project, graph: Graph, words: list[str]) -> dict[str, list[str]]:
    """node id -> files it owns whose content mentions one of the words (case-insensitive)."""
    if not words:
        return {}
    args = ["grep", "-l", "-i", "-I", "-F"]
    for w in words:
        args += ["-e", w]
    files = [f for f in git(project.app_dir, *args, "main", "--", check=False).splitlines() if f]
    files = [f.split(":", 1)[1] if f.startswith("main:") else f for f in files]
    owners = graph.owner_of()
    hits: dict[str, list[str]] = {}
    for f in files:
        if f in owners:
            hits.setdefault(owners[f], []).append(f)
    return hits


def local_rank(graph: Graph, words: list[str]) -> list[str]:
    """Keyword ranking over titles, texts and file names (fallback, and a hint for Claude)."""
    scores: Counter[str] = Counter()
    for n in graph.nodes:
        title, spec, files = n.title.lower(), n.spec.lower(), " ".join(n.owns).lower()
        for w in words:
            scores[n.id] += 3 * (w in title) + (w in spec) + 2 * (w in files)
    return [nid for nid, s in scores.most_common() if s > 0]


def search(project: Project, query: str, llm: LLM) -> dict:
    with project.lock:
        graph = project.load()
    words = keywords(query)
    hits = code_hits(project, graph, words)

    lines = []
    for n in graph.subtree(graph.root):
        path = " > ".join([a.title for a in graph.ancestors(n.id)] + [n.title])
        contract = " ".join(n.contract.split())[:300]
        lines.append(
            f"- id: {n.id}\n  path: {path}\n  text: {' '.join(n.spec.split())}\n"
            f"  files: {', '.join(n.owns) or 'none'}" + (f"\n  contract: {contract}" if contract else "")
        )
    hit_lines = [f"- {nid}: {', '.join(files[:8])}" for nid, files in sorted(hits.items(), key=lambda kv: -len(kv[1]))]
    prompt = f"""Question from the user: {query}

Nodes of the project "{graph.project.name}":
{chr(10).join(lines)}

Code search for {", ".join(words) or "(no keywords)"} found these files, by owning node:
{chr(10).join(hit_lines[:30]) or "- nothing"}

Return up to {MAX_MATCHES} nodes the user should open, best first. Prefer the most specific (deepest) node that
owns the relevant code or behaviour; include a parent only if the change is about the whole area. If the change
spans several nodes, list each. The reason names the concrete thing (a file, function, endpoint, style) that
relates. If nothing relates, return no matches and say so in the answer."""
    result = llm.structured(prompt, SEARCH_SCHEMA, system=SYSTEM)

    idx = graph.index()
    matches, seen = [], set()
    for m in result.get("matches", []) or []:
        nid = m.get("id") if isinstance(m, dict) else None
        if nid in idx and nid not in seen:
            seen.add(nid)
            matches.append({"id": nid, "reason": str(m.get("reason", "")).strip()})
    return {
        "query": query,
        "keywords": words,
        "matches": matches[:MAX_MATCHES],
        "answer": str(result.get("answer", "")).strip(),
        "code_hits": {nid: files for nid, files in hits.items()},
    }
