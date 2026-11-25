"""graphcodegen CLI: `graphcodegen serve` (the web UI) and `graphcodegen check` (is this machine ready?)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from .llm import env


def default_home() -> Path:
    """$GRAPHCODEGEN_HOME, else ~/.graphcodegen (or a pre-rename ~/.graphgen if that is all there is)."""
    if env("HOME"):
        return Path(env("HOME"))
    new, old = Path("~/.graphcodegen").expanduser(), Path("~/.graphgen").expanduser()
    return old if old.is_dir() and not new.exists() else new


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="graphcodegen", description="Graph-based code generator")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument(
        "--home",
        type=Path,
        default=default_home(),
        help="workspace folder (default ~/.graphcodegen, or $GRAPHCODEGEN_HOME)",
    )
    serve.add_argument("--fake-llm", action="store_true", help="offline demo mode: no Claude calls")
    serve.add_argument("--no-tests", action="store_true", help="do not run the generated app's pytest during review")
    check = sub.add_parser("check", help="check this machine is ready: Python, git, Claude Code installed and logged in")
    check.add_argument("--offline", action="store_true", help="skip the test call to Claude")
    args = parser.parse_args(argv)

    if args.command == "check":
        from .check import main as run_check

        raise SystemExit(run_check(call_claude=not args.offline))

    import uvicorn

    from .llm import ClaudeCodeLLM, FakeLLM
    from .server import create_app
    from .store import Workspace
    from .testrun import TestRunner

    fake = args.fake_llm or env("FAKE_LLM") == "1"
    llm = FakeLLM() if fake else ClaudeCodeLLM()
    workspace = Workspace(args.home)
    tester = None if args.no_tests or env("NO_TESTS") == "1" else TestRunner()
    print(
        f"graphcodegen: workspace {workspace.home} | LLM: {'fake (offline)' if fake else 'Claude Code CLI'}"
        f" | tests: {'off' if tester is None else 'on'}"
    )
    uvicorn.run(create_app(workspace, llm, tester=tester), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
