# GraphCodeGen

> The name is written GraphCodeGen; the command, Python package and folders it creates are lowercase `graphcodegen`.

**Describe your app as a graph of plain-language cards, and Claude Code writes and updates the code.**

```mermaid
flowchart LR
    P[Prompt] -->|Claude plans| G["Graph of cards<br/>(each card = a prompt)"]
    G -->|Generate a card| C[Code]
    C -->|Import / Rescan changed| G
    G -->|Edit a card's text| G

    classDef prompt fill:#f3e8ff,stroke:#9333ea,stroke-width:2px,color:#3b0764
    classDef cards fill:#dbeafe,stroke:#2563eb,stroke-width:2px,color:#172554
    classDef code fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#052e16
    class P prompt
    class G cards
    class C code
    linkStyle 0 stroke:#9333ea,stroke-width:2px
    linkStyle 1 stroke:#16a34a,stroke-width:2px
    linkStyle 2 stroke:#ea580c,stroke-width:2px
    linkStyle 3 stroke:#2563eb,stroke-width:2px
```

Design an app as a drill-down graph of plain-language nodes, then generate code per node with Claude Code.

1. Describe your app (name + a sentence or two). Claude Code plans a first graph of nodes.
2. Each node is a text field saying what that part does. Open a node to see its subnodes; plan deeper levels on demand.
3. Edit any node's text, and which other nodes it **uses** (the chips under it). Changed text turns a node **stale**.
4. Click **Generate** on a node to build it and all its subnodes (on the root: the whole app).
   A project opens on the **Canvas** (switch to **Cards** top right for the list view): the whole graph, subnodes left to right, "uses" links as dashed
   arrows, collapse/expand, pan and zoom, live checks (empty specs, link cycles, failed nodes) and Mermaid export.
   **Maximize** (key M) gives the graph the whole browser window; **Full screen** (key F, Esc to leave) fills the
   screen. Both show the selected node in a card; **Edit** turns the card into the full node editor in place, so you
   can edit, link and generate without leaving full screen. The review panel and messages show on top of the graph.
5. Review the diff and the app's test results. **Fix with Claude** sends failing tests back for another pass;
   **Accept** merges it into the app's git repo, **Reject** discards it.

Design: [RFC 0001](docs/rfc/0001-graph-code-generator.md). This is the Phase 1 core loop MVP.

## Setup (new machine)

GraphCodeGen runs on your computer and uses **your own Claude Code login**: it starts the `claude` command
in the background, so there is no API key to configure. Tested on Linux; macOS should work the same; on Windows,
use WSL.

**1. Install the prerequisites**

- Python 3.10 or newer, with `venv` (on Debian/Ubuntu: `sudo apt install python3-venv`) or `pip install virtualenv`.
- git.
- Claude Code: `curl -fsSL https://claude.ai/install.sh | bash` (or see https://claude.com/claude-code).

**2. Log in to Claude Code once**

```sh
claude          # opens Claude Code; type /login and follow the browser sign-in, then /exit
```

**3. Install GraphCodeGen** (from the folder that contains this README)

```sh
python3 -m venv ~/.venvs/graphcodegen          # or: virtualenv ~/.venvs/graphcodegen
~/.venvs/graphcodegen/bin/pip install -e ".[dev]"
```

**4. Check everything is connected**

```sh
~/.venvs/graphcodegen/bin/graphcodegen check
```

It checks Python, git, virtualenv, that `claude` is installed, and makes one tiny Claude call to confirm the login.
Every line should show ✓; anything marked ✗ comes with the fix.

**5. Run it**

```sh
~/.venvs/graphcodegen/bin/graphcodegen serve   # then open http://127.0.0.1:8765
```

Usage counts against the Claude account `claude` is logged in to (plan limits apply as in Claude Code).

Options: `--port`, `--home` (workspace, default `~/.graphcodegen`), `--fake-llm` (offline demo, no Claude calls),
`--no-tests` (skip running the generated app's tests).
Environment: `GRAPHCODEGEN_MODEL` (passed to `claude --model`), `GRAPHCODEGEN_CLAUDE_BIN` (path to `claude` if it
is not on PATH), `GRAPHCODEGEN_HOME`, `GRAPHCODEGEN_NO_TESTS=1`.

Generated apps live in `~/.graphcodegen/projects/<slug>/app/`, each its own git repo with one commit per accepted
generation. The top node of each app shows the exact folder.

## How generation works

- Each run gets a git worktree on branch `gen/<run>`; Claude Code may only read and write files there (no shell).
- The prompt carries the whole plan as an outline, the full specs of the nodes in scope, and the contracts of nodes they use.
- The run reports which files implement each node and each node's contract; GraphCodeGen stores these on the nodes.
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
  stops people typing very long expressions"*. GraphCodeGen searches the code for your keywords, then Claude picks the
  nodes to open and says why. Results are highlighted on the canvas; clicking one opens that node's editor (in
  place, in full screen).

## Import existing code

**Import existing code** takes a folder on this computer. By default GraphCodeGen works **in place**:

- The folder itself is the app. Accepted diffs are committed to the branch that was checked out at import
  (author `graphcodegen`, subject `graphcodegen: generate <node>`); your git config is not changed.
  A folder that is not a git repository gets `git init` and a first commit (dependency and build folders are
  kept out through `.git/info/exclude`).
- **Generate** and **Accept** refuse while tracked files have uncommitted changes, or while another branch is
  checked out: GraphCodeGen never commits your work in progress.
- The graph is saved in `<folder>/graphcodegen_summary/` (left untracked; commit or ignore it as you like) after
  every change: `graph.json`, `graph.mmd`, and `files.json`, each owned file's modified time, size and content hash
  when the graph last matched it.
- Importing a folder that has a summary reopens that graph without re-reading the code. Importing a folder
  GraphCodeGen already works in reopens that project.
- A file whose content no longer matches `files.json` marks its node **✎ changed** (a new modified time alone, as
  after a clone or checkout, does not count). A banner lists changed cards and new files; **Rescan changed** has
  Claude re-read only those cards and update their text, and gives new files to the root card.

Tick **Work on a copy instead** for the old behaviour: the code is copied into the workspace and the original folder
only gets `graphcodegen_summary/`, written after the first scan.

## Export and reopen

**Export…** (on the app's top node, and in the canvas toolbar) saves a project to a folder of your choice, or as a
`.zip` download:

- the app's code as a git repository with its full history (branch `main`), including any hand edits;
- `.graphcodegen/graph.json`: every node's text, links, owned files and status; `.graphcodegen/graph.mmd`: a Mermaid diagram.

**Import existing code** on such a folder reopens the project with its graph instead of re-reading the code.

## Hand edits

You can edit the generated app in `~/.graphcodegen/projects/<slug>/app/` directly. GraphCodeGen treats any change it did
not make as a hand edit: the node that owns the file shows **✎ code edited by hand** (cards, canvas and Checks).

- Generate commits pending edits first (as `hand edit: …`), tells Claude which files were edited by hand and to
  keep those edits, and review warns when a run changes a hand-edited file.
- **Update text from code** asks Claude to rewrite the node's text so it describes your edits; review the proposal,
  then **Use this text**. The edits are then part of the node, and regenerating keeps them.
- If you edit a file while a run waits for review and the two conflict, Accept refuses; reject and generate again.

## Claude Code skill

`skills/graphcodegen/` is a Claude Code skill that lets Claude drive GraphCodeGen for you: start the server, create or
import a project, read and edit cards, generate, review the tests and diff, fix, and accept or reject (it asks before
accepting). It talks to the server's HTTP API through `scripts/gcg.py` (Python standard library only). Install it once:

```sh
ln -s "$PWD/skills/graphcodegen" ~/.claude/skills/graphcodegen    # or copy the folder there
```

Then type `/graphcodegen` in Claude Code, or just ask it to change one of your GraphCodeGen apps.

## Develop

```sh
~/.venvs/graphcodegen/bin/python -m pytest
```

Layout: `graphcodegen/models.py` (graph IR), `store.py` (workspace + git), `llm.py` (Claude Code runner + fake),
`planner.py`, `generator.py`, `testrun.py` (review-time pytest), `handedits.py` (hand-edit tracking and spec sync), `importer.py` (codebase import), `summary.py` (graphcodegen_summary and the changed-file manifest), `export.py` (export / reopen), `search.py` (find nodes from a question), `targets.py` (stack conventions), `server.py` (API), `static/` (UI: `app.js` cards view, `canvas.js` SVG canvas).
