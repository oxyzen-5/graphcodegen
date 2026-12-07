"""LLM backends. The real one drives Claude Code headless (`claude -p`), so it uses the
user's existing Claude Code login; no API key handling lives in graphcodegen.

Two operations:
- ``structured``: one prompt in, schema-validated JSON out, no tools (planning).
- ``agent``: Claude Code edits files inside ``cwd`` with file tools only (no shell),
  streaming progress events, and returns schema-validated JSON (generation).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable, Protocol

ProgressFn = Callable[[str], None]

# File tools only: generation may read and write inside its worktree but never run commands.
AGENT_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep"]
# Read-only tools, for scanning existing code.
READ_TOOLS = ["Read", "Glob", "Grep"]


def env(name: str) -> str | None:
    """GRAPHCODEGEN_<name>, falling back to the pre-rename GRAPHGEN_<name>."""
    return os.environ.get(f"GRAPHCODEGEN_{name}") or os.environ.get(f"GRAPHGEN_{name}")


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def structured(self, prompt: str, schema: dict, *, system: str | None = None) -> dict: ...

    def agent(
        self, prompt: str, *, cwd: Path, schema: dict, system: str | None = None, on_event: ProgressFn | None = None,
        tools: list[str] | None = None,
    ) -> dict: ...


class ClaudeCodeLLM:
    def __init__(self, binary: str | None = None, model: str | None = None, timeout: float = 1800):
        self.binary = binary or env("CLAUDE_BIN") or shutil.which("claude") or "claude"
        self.model = model or env("MODEL") or None
        self.timeout = timeout

    def _base_cmd(self, schema: dict, system: str | None) -> list[str]:
        # project,local only: keep the user's personal ~/.claude settings and CLAUDE.md (their own
        # habits, hooks, skills) out of planning and generation runs. Login still works.
        cmd = [
            self.binary, "-p", "--no-session-persistence", "--setting-sources", "project,local",
            "--json-schema", json.dumps(schema),
        ]  # fmt: skip
        if self.model:
            cmd += ["--model", self.model]
        if system:
            cmd += ["--append-system-prompt", system]
        return cmd

    @staticmethod
    def _extract(final: dict) -> dict:
        if final.get("is_error") or final.get("subtype") not in (None, "success"):
            raise LLMError(f"Claude Code run failed: {final.get('result') or final.get('subtype')}")
        out = final.get("structured_output")
        if isinstance(out, dict):
            return out
        try:
            parsed = json.loads(final.get("result") or "")
        except (TypeError, json.JSONDecodeError) as exc:
            raise LLMError("Claude Code returned no structured output") from exc
        if not isinstance(parsed, dict):
            raise LLMError("Claude Code returned non-object output")
        return parsed

    def structured(self, prompt: str, schema: dict, *, system: str | None = None) -> dict:
        cmd = self._base_cmd(schema, system) + ["--output-format", "json", "--tools", ""]
        try:
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError as exc:
            raise LLMError(f"Claude Code CLI not found ({self.binary}); install it or set GRAPHCODEGEN_CLAUDE_BIN") from exc
        except subprocess.TimeoutExpired as exc:
            raise LLMError(f"Claude Code timed out after {self.timeout:.0f}s") from exc
        try:
            final = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise LLMError(f"Claude Code exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:500]}") from exc
        return self._extract(final)

    def agent(
        self, prompt: str, *, cwd: Path, schema: dict, system: str | None = None, on_event: ProgressFn | None = None,
        tools: list[str] | None = None,
    ) -> dict:
        names = ",".join(tools or AGENT_TOOLS)
        cmd = self._base_cmd(schema, system) + [
            "--output-format", "stream-json", "--verbose",
            "--tools", names, "--allowedTools", names,
            "--permission-mode", "acceptEdits" if any(t in ("Write", "Edit") for t in tools or AGENT_TOOLS) else "default",
        ]  # fmt: skip
        emit = on_event or (lambda _msg: None)
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
        except FileNotFoundError as exc:
            raise LLMError(f"Claude Code CLI not found ({self.binary}); install it or set GRAPHCODEGEN_CLAUDE_BIN") from exc

        timer = threading.Timer(self.timeout, proc.kill)
        timer.start()
        final: dict | None = None
        try:
            assert proc.stdin and proc.stdout
            proc.stdin.write(prompt)
            proc.stdin.close()
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "result":
                    final = event
                elif event.get("type") == "assistant":
                    for block in event.get("message", {}).get("content", []):
                        msg = describe_block(block, cwd)
                        if msg:
                            emit(msg)
            proc.wait()
        finally:
            timer.cancel()
        if final is None:
            err = proc.stderr.read() if proc.stderr else ""
            raise LLMError(f"Claude Code exited {proc.returncode} without a result: {err.strip()[:500]}")
        return self._extract(final)


def describe_block(block: dict, cwd: Path) -> str | None:
    """One-line progress text for a streamed assistant content block."""
    if block.get("type") == "tool_use":
        inp = block.get("input") or {}
        target = inp.get("file_path") or inp.get("path") or inp.get("pattern") or ""
        if target:
            try:
                target = str(Path(target).resolve().relative_to(cwd.resolve()))
            except ValueError:
                pass
        if block.get("name") == "StructuredOutput":
            return "Reporting results"
        return f"{block.get('name')} {target}".strip()
    if block.get("type") == "text":
        text = " ".join((block.get("text") or "").split())
        return text[:200] or None
    return None


class FakeLLM:
    """Deterministic stand-in for tests and offline demos (GRAPHCODEGEN_FAKE_LLM=1)."""

    def __init__(self, structured_fn=None, agent_fn=None):
        self.structured_fn = structured_fn or default_fake_structured
        self.agent_fn = agent_fn or default_fake_agent
        self.calls: list[tuple[str, str]] = []

    def structured(self, prompt: str, schema: dict, *, system: str | None = None) -> dict:
        self.calls.append(("structured", prompt))
        return self.structured_fn(prompt, schema)

    def agent(
        self, prompt: str, *, cwd: Path, schema: dict, system: str | None = None, on_event: ProgressFn | None = None,
        tools: list[str] | None = None,
    ) -> dict:
        self.calls.append(("agent", prompt))
        emit = on_event or (lambda _m: None)
        if self.agent_fn is default_fake_agent and "root_files" in schema.get("properties", {}):
            return fake_import_scan(cwd, emit)
        if self.agent_fn is default_fake_agent and "children" in schema.get("properties", {}) and tools == READ_TOOLS:
            return fake_import_expand(prompt)
        return self.agent_fn(prompt, cwd, emit)


def default_fake_structured(prompt: str, schema: dict) -> dict:
    if "answer" in schema.get("properties", {}):
        return fake_search(prompt)
    if "explanation" in schema.get("properties", {}):
        return {"spec": "Spec rewritten offline to include the hand edits.", "changed": True,
                "explanation": "Fake explanation of the hand edits."}
    if "children" in schema.get("properties", {}) and "nodes" not in schema.get("properties", {}):
        return {
            "children": [
                {"key": "validate", "title": "Validate input", "spec": "Check the request fields.", "uses": []},
                {"key": "store", "title": "Store record", "spec": "Persist the record.", "uses": ["validate"]},
            ]
        }
    return {
        "app_spec": "A small demo app planned offline.",
        "nodes": [
            {
                "key": "items",
                "title": "Items",
                "spec": "CRUD API for items with a name and a done flag.",
                "uses": ["storage"],
                "children": [
                    {"key": "create_item", "title": "Create item", "spec": "POST /items creates an item.", "uses": []},
                    {"key": "list_items", "title": "List items", "spec": "GET /items lists items.", "uses": []},
                ],
            },
            {
                "key": "storage",
                "title": "Storage",
                "spec": "In-memory storage for items.",
                "uses": [],
                "children": [],
            },
        ],
    }


def default_fake_agent(prompt: str, cwd: Path, emit: ProgressFn) -> dict:
    """Writes one file per scope node listed in the prompt's SCOPE_IDS line."""
    ids: list[str] = []
    for line in prompt.splitlines():
        if line.startswith("SCOPE_IDS:"):
            ids = [x.strip() for x in line.split(":", 1)[1].split(",") if x.strip()]
    nodes = []
    for nid in ids:
        rel = "app/" + nid.replace(".", "/") + ".py"
        path = cwd / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# graphcodegen-node: {nid}\n\n\ndef run() -> str:\n    return {nid!r}\n", encoding="utf-8")
        emit(f"Write {rel}")
        nodes.append({"id": nid, "files": [rel], "contract": f"run() -> str  # {nid}"})
    # With a change request, append it to the head node's spec (the real generator rewrites the spec).
    updates = []
    if "CHANGE REQUEST" in prompt and ids:
        request = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0].strip()
        spec = next((line.split("spec:", 1)[1].strip() for line in prompt.splitlines()
                     if line.strip().startswith("spec:")), "")
        updates = [{"id": ids[0], "spec": f"{spec} {request}".strip()}]
    return {"nodes": nodes, "summary": f"Fake generation of {len(ids)} node(s).", "spec_updates": updates, "blocked_by": []}


def fake_import_scan(cwd: Path, emit: ProgressFn) -> dict:
    """Offline import: one node per top-level directory, owning the files inside it."""
    import subprocess

    files = subprocess.run(["git", "-c", "safe.directory=*", "ls-files"], cwd=cwd, capture_output=True, text=True).stdout.split()
    emit(f"Glob ** ({len(files)} files)")
    groups: dict[str, list[str]] = {}
    root_files = []
    for f in files:
        parts = f.split("/")
        if len(parts) == 1:
            root_files.append(f)
        else:
            groups.setdefault(parts[0], []).append(f)
    nodes = [
        {"key": d, "title": d.replace("_", " ").title(), "spec": f"The code in {d}/.", "uses": [], "files": fs,
         "contract": "", "children": []}
        for d, fs in sorted(groups.items())
    ]
    return {"app_spec": "An existing codebase imported offline.", "target": "existing code",
            "root_files": root_files, "nodes": nodes}


def fake_import_expand(prompt: str) -> dict:
    """Offline code-aware expansion: one child per owned file listed in the prompt."""
    files = []
    for line in prompt.splitlines():
        if line.startswith("OWNED_FILES:"):
            files = [f.strip() for f in line.split(":", 1)[1].split(",") if f.strip()]
    return {"children": [
        {"key": Path(f).stem, "title": Path(f).stem.replace("_", " ").title(), "spec": f"The code in {f}.",
         "uses": [], "files": [f], "contract": ""}
        for f in files
    ]}


def fake_search(prompt: str) -> dict:
    """Offline search: nodes with code hits first, then nodes whose block mentions a question word."""
    import re

    question = prompt.split("\n", 1)[0].removeprefix("Question from the user:").lower()
    words = [w for w in re.findall(r"[a-z]{3,}", question) if w not in {"the", "want", "change", "where", "how"}]
    blocks = re.split(r"\n(?=- id: )", prompt.split("Code search for", 1)[0])
    hits_part = prompt.split("by owning node:", 1)[1] if "by owning node:" in prompt else ""
    ordered = [m.group(1) for m in re.finditer(r"^- ([\w.]+): ", hits_part, re.M)]
    for block in blocks:
        m = re.match(r"- id: (\S+)", block)
        if m and any(w in block.lower() for w in words) and m.group(1) not in ordered:
            ordered.append(m.group(1))
    matches = [{"id": nid, "reason": f"Offline match for: {', '.join(words)}"} for nid in ordered[:5]]
    return {"matches": matches, "answer": "Offline search result." if matches else "Nothing matched."}
