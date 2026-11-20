# graphgen

Design an app as a drill-down graph of plain-language nodes, then generate code per node with Claude Code.

1. Describe your app (name + a sentence or two). Claude Code plans a first graph of nodes.
2. Each node is a text field saying what that part does. Open a node to see its subnodes; plan deeper levels on demand.
3. Edit any node's text. Changed nodes turn **stale**.
4. Click **Generate** on a node to build it and all its subnodes (on the root: the whole app).
5. Review the diff; **Accept** merges it into the app's git repo, **Reject** discards it.

Design: [RFC 0001](docs/rfc/0001-graph-code-generator.md). This is the Phase 1 core loop MVP.

## Run

Requires Python 3.10+, git, and the [Claude Code](https://claude.com/claude-code) CLI logged in (`claude` on PATH).
graphgen calls `claude -p` headless, so it uses your existing Claude Code login.

```sh
virtualenv ~/.venvs/graphgen            # or: python3 -m venv ~/.venvs/graphgen
~/.venvs/graphgen/bin/pip install -e ".[dev]"
~/.venvs/graphgen/bin/python -m graphgen serve      # http://127.0.0.1:8765
```

Options: `--port`, `--home` (workspace, default `~/.graphgen`), `--fake-llm` (offline demo, no Claude calls).
Environment: `GRAPHGEN_MODEL` (passed to `claude --model`), `GRAPHGEN_CLAUDE_BIN`, `GRAPHGEN_HOME`.

Generated apps live in `~/.graphgen/projects/<slug>/app/`, each its own git repo with one commit per accepted generation.

## How generation works

- Each run gets a git worktree on branch `gen/<run>`; Claude Code may only read and write files there (no shell).
- The prompt carries the whole plan as an outline, the full specs of the nodes in scope, and the contracts of nodes they use.
- The run reports which files implement each node and each node's contract; graphgen stores these on the nodes.
- Review shows the diff, a syntax check of changed Python files, and a warning when files owned by other nodes changed.
- Only one generation per project can be running or awaiting review at a time.

## Develop

```sh
~/.venvs/graphgen/bin/python -m pytest
```

Layout: `graphgen/models.py` (graph IR), `store.py` (workspace + git), `llm.py` (Claude Code runner + fake),
`planner.py`, `generator.py`, `targets.py` (stack conventions), `server.py` (API), `static/` (UI).
