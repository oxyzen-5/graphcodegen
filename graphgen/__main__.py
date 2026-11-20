"""graphgen CLI: `python -m graphgen serve`."""

from __future__ import annotations

import argparse
import os
from pathlib import Path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="graphgen", description="Graph-based code generator")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument(
        "--home",
        type=Path,
        default=Path(os.environ.get("GRAPHGEN_HOME", "~/.graphgen")),
        help="workspace folder (default ~/.graphgen, or $GRAPHGEN_HOME)",
    )
    serve.add_argument("--fake-llm", action="store_true", help="offline demo mode: no Claude calls")
    args = parser.parse_args(argv)

    import uvicorn

    from .llm import ClaudeCodeLLM, FakeLLM
    from .server import create_app
    from .store import Workspace

    fake = args.fake_llm or os.environ.get("GRAPHGEN_FAKE_LLM") == "1"
    llm = FakeLLM() if fake else ClaudeCodeLLM()
    workspace = Workspace(args.home)
    print(f"graphgen: workspace {workspace.home} | LLM: {'fake (offline)' if fake else 'Claude Code CLI'}")
    uvicorn.run(create_app(workspace, llm), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
