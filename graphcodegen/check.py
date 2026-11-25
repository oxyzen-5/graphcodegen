"""`graphcodegen check`: verify a machine is ready (Python, git, virtualenv, Claude Code installed and logged in)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys

from .llm import ClaudeCodeLLM, LLMError

OK, BAD, WARN = "✓", "✗", "!"


def _run(cmd: list[str]) -> tuple[bool, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    out = (proc.stdout or proc.stderr).strip().splitlines()
    return proc.returncode == 0, out[0] if out else ""


def run_checks(call_claude: bool = True) -> bool:
    ready = True

    def line(mark: str, what: str, detail: str = "", fix: str = "") -> None:
        print(f" {mark} {what}" + (f": {detail}" if detail else ""))
        if fix:
            print(f"     fix: {fix}")

    v = sys.version_info
    if v >= (3, 10):
        line(OK, "Python", f"{v.major}.{v.minor}.{v.micro}")
    else:
        ready = False
        line(BAD, "Python", f"{v.major}.{v.minor} is too old", "install Python 3.10 or newer")

    ok, out = _run(["git", "--version"]) if shutil.which("git") else (False, "not found")
    if ok:
        line(OK, "git", out)
    else:
        ready = False
        line(BAD, "git", out, "install git (https://git-scm.com/downloads)")

    if shutil.which("virtualenv") or importlib.util.find_spec("ensurepip"):
        line(OK, "virtualenv / venv", "can create the environments generated apps are tested in")
    else:
        line(WARN, "virtualenv / venv", "cannot create environments, so generated apps' tests will not run",
             "pip install virtualenv   (or install your OS's python3-venv package)")  # fmt: skip

    llm = ClaudeCodeLLM(timeout=180)
    ok, out = _run([llm.binary, "--version"]) if shutil.which(llm.binary) else (False, "not found")
    if ok:
        line(OK, "Claude Code CLI", f"{out} ({shutil.which(llm.binary)})")
    else:
        ready = False
        line(BAD, "Claude Code CLI", out,
             "install it: curl -fsSL https://claude.ai/install.sh | bash   (or see https://claude.com/claude-code)")  # fmt: skip
        return ready

    if not call_claude:
        line(WARN, "Claude Code login", "not checked (--offline)")
        return ready
    print("   … asking Claude Code for a one-word reply to confirm the login (a few seconds)")
    try:
        reply = llm.structured(
            "Reply with ok set to true.",
            {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False},
        )
        if reply.get("ok") is True:
            line(OK, "Claude Code login", "works: graphcodegen will use this account")
        else:
            ready = False
            line(BAD, "Claude Code login", f"unexpected reply {reply}", "run `claude` once and check it works")
    except LLMError as exc:
        ready = False
        line(BAD, "Claude Code login", str(exc)[:300], "run `claude` in a terminal and log in (type /login), then retry")
    return ready


def main(call_claude: bool = True) -> int:
    print("graphcodegen check\n")
    ready = run_checks(call_claude)
    print("\nReady: run `graphcodegen serve` and open http://127.0.0.1:8765" if ready else "\nNot ready yet: fix the ✗ items above.")
    return 0 if ready else 1
