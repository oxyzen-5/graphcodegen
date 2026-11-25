# graphcodegen

Design an app as a drill-down graph of plain-language nodes, then generate code per node with Claude Code.

1. Describe your app (name + a sentence or two). Claude Code plans a first graph of nodes.
2. Each node is a text field saying what that part does. Open a node to see its subnodes; plan deeper levels on demand.
3. Edit any node's text, and which other nodes it **uses** (the chips under it). Changed text turns a node **stale**.
4. Click **Generate** on a node to build it and all its subnodes (on the root: the whole app).
   Switch to **Canvas** (top right) to see the whole graph: subnodes left to right, "uses" links as dashed
   arrows, collapse/expand, pan and zoom, live checks (empty specs, link cycles, failed nodes) and Mermaid export.
   **Maximize** (key M) gives the graph the whole browser window; **Full screen** (key F, Esc to leave) fills the
   screen. Both show the selected node in a card; **Edit** turns the card into the full node editor in place, so you
   can edit, link and generate without leaving full screen. The review panel and messages show on top of the graph.
5. Review the diff and the app's test results. **Fix with Claude** sends failing tests back for another pass;
   **Accept** merges it into the app's git repo, **Reject** discards it.

Design: [RFC 0001](docs/rfc/0001-graph-code-generator.md). This is the Phase 1 core loop MVP.

## Run

Requires Python 3.10+, git, and the [Claude Code](https://claude.com/claude-code) CLI logged in (`claude` on PATH).
graphcodegen calls `claude -p` headless, so it uses your existing Claude Code login.

```sh
virtualenv ~/.venvs/graphcodegen            # or: python3 -m venv ~/.venvs/graphcodegen
~/.venvs/graphcodegen/bin/pip install -e ".[dev]"
~/.venvs/graphcodegen/bin/python -m graphcodegen serve      # http://127.0.0.1:8765
```

Options: `--port`, `--home` (workspace, default `~/.graphcodegen`), `--fake-llm` (offline demo, no Claude calls),
`--no-tests` (skip running the generated app's tests).
Environment: `GRAPHCODEGEN_MODEL` (passed to `claude --model`), `GRAPHCODEGEN_CLAUDE_BIN`, `GRAPHCODEGEN_HOME`, `GRAPHCODEGEN_NO_TESTS=1`.

Generated apps live in `~/.graphcodegen/projects/<slug>/app/`, each its own git repo with one commit per accepted generation.

## How generation works

- Each run gets a git worktree on branch `gen/<run>`; Claude Code may only read and write files there (no shell).
- The prompt carries the whole plan as an outline, the full specs of the nodes in scope, and the contracts of nodes they use.
- The run reports which files implement each node and each node's contract; graphcodegen stores these on the nodes.
- Review shows the diff, a syntax check of changed Python files, and a warning when files owned by other nodes changed.
- Review also runs the app's pytest suite in the staging worktree. Each project has its own virtualenv at
  `~/.graphcodegen/projects/<slug>/venv`, created on first use (needs network for pip) and re-synced when
  `requirements.txt` changes. **Fix with Claude** runs a follow-up pass in the same worktree with the failure output,
  then re-tests; the diff stays one reviewable change.
- Only one generation per project can be running or awaiting review at a time.
- When tests fail because of code in a node outside scope, Claude names that node and review offers
  **Reject and generate <node>**.

## Search

The search box in the top bar (press **/**) finds nodes two ways:

- **As you type**: instant matches on node names, texts and file names.
- **Enter / Ask Claude**: ask in your own words, e.g. *"I want to change the background colour"* or *"the part that
  stops people typing very long expressions"*. graphcodegen searches the code for your keywords, then Claude picks the
  nodes to open and says why. Results are highlighted on the canvas; clicking one opens that node's editor (in
  place, in full screen).

## Export and reopen

**Export…** (on the app's top node, and in the canvas toolbar) saves a project to a folder of your choice, or as a
`.zip` download:

- the app's code as a git repository with its full history (branch `main`), including any hand edits;
- `.graphcodegen/graph.json`: every node's text, links, owned files and status; `.graphcodegen/graph.mmd`: a Mermaid diagram.

**Import existing code** on such a folder reopens the project with its graph instead of re-reading the code.

## Hand edits

You can edit the generated app in `~/.graphcodegen/projects/<slug>/app/` directly. graphcodegen treats any change it did
not make as a hand edit: the node that owns the file shows **✎ code edited by hand** (cards, canvas and Checks).

- Generate commits pending edits first (as `hand edit: …`), tells Claude which files were edited by hand and to
  keep those edits, and review warns when a run changes a hand-edited file.
- **Update text from code** asks Claude to rewrite the node's text so it describes your edits; review the proposal,
  then **Use this text**. The edits are then part of the node, and regenerating keeps them.
- If you edit a file while a run waits for review and the two conflict, Accept refuses; reject and generate again.

## Develop

```sh
~/.venvs/graphcodegen/bin/python -m pytest
```

Layout: `graphcodegen/models.py` (graph IR), `store.py` (workspace + git), `llm.py` (Claude Code runner + fake),
`planner.py`, `generator.py`, `testrun.py` (review-time pytest), `handedits.py` (hand-edit tracking and spec sync), `importer.py` (codebase import), `export.py` (export / reopen), `search.py` (find nodes from a question), `targets.py` (stack conventions), `server.py` (API), `static/` (UI: `app.js` cards view, `canvas.js` SVG canvas).
