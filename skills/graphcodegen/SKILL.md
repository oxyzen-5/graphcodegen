---
name: graphcodegen
description: "Drive graphcodegen (the user's graph-of-cards code generator) from Claude Code: start the server, create or import a project, read the graph of nodes, edit node specs and links, generate a node and its subtree, review the run (diff + pytest), fix, accept or reject. Use when the user says /graphcodegen, mentions graphcodegen / GraphCodeGen / 'the cards' / 'the graph' of one of its apps, or asks to change an app that lives in ~/.graphcodegen/projects or has a graphcodegen_summary/ folder."
---

# /graphcodegen

graphcodegen turns an app into a tree of plain-language **nodes** (cards). Each node's `spec` text drives
code generation; Claude Code (headless `claude -p`) writes the code. Full behaviour is in the README of
https://github.com/oxyzen-5/graphcodegen.

**The rule of this tool:** change the app by changing node text, then generating, not by editing the app's code
directly. Code edits made outside graphcodegen become "hand edits" that need syncing back into the specs.

## Helper

All operations go through the server's HTTP API with `scripts/gcg.py` (stdlib only):

```sh
G=~/.claude/skills/graphcodegen/scripts/gcg.py
python3 $G up                 # start the server if needed (port 8765, workspace ~/.graphcodegen, log ~/.graphcodegen/serve.log)
python3 $G --help             # all commands
```

`up` passes extra args to `graphcodegen serve` (e.g. `up --fake-llm` for an offline dry run, `up --no-tests`).
Set `GCG_URL` for another host/port. Raw API docs: `http://127.0.0.1:8765/api/docs`.
Commands that start Claude work (`new`, `import`, `expand`, `generate`, `fix`, `search`, `rescan`) wait until done
and can take minutes: run them with a long Bash timeout (up to 600000 ms) or `run_in_background`.

## Workflows

**Look at a project**
```sh
python3 $G projects
python3 $G show <slug>          # outline: id [status] title  uses[...]  (flags)
python3 $G node <slug> <id>     # full spec, links, contract, owned files
```
Statuses: `draft` (never generated), `generated`, `stale` (text changed since generation), `failed`.
`hand-edited` means someone edited that node's files by hand.

**New app from a description**: `python3 $G new "<Name>" "<one or two sentences>"`, then `show`, `expand` nodes
that need more detail, refine specs, then `generate <slug> app` (root = whole app).

**Import existing code**: `python3 $G import "<Name>" <folder>` works IN PLACE: accepted runs commit on the
checked-out branch, and Generate/Accept refuse while the folder has uncommitted tracked changes. Use `--copy`
to work on a copy in the workspace. Ask the user before importing in place a repo they did not name.

**Small, precise change (preferred for tweaks)**: `generate <slug> <id> --request "<the change>"` on the
smallest node that covers it. Claude makes just that change and proposes the card's new text
(`proposed text for ...` in the output). Review as below; `accept` saves the proposed text, or
`accept <slug> <run_id> --spec <id> <file>` saves your edited version. The UI has the same "Request a change"
box on every card.

**Change an app (the main loop)**
1. Find the nodes: `show`, or `search <slug> "<what the user wants>"`.
2. Edit the text: `edit <slug> <id> --spec-file /path/spec.txt` (write long specs to a scratch file first),
   `--title`, `--links a,b` (replaces all "uses" links). `add` / `rm` for structure. The node turns `stale`.
3. Generate the smallest node that covers the change: `generate <slug> <id>`. Only one run per project may be
   running or in review; an existing one must be accepted or rejected first.
4. Review what it prints: status, summary, files, `out_of_scope` (files owned by other nodes changed),
   `check_errors`, test counts and failure output. `run <slug> <run_id> --diff` for the diff.
5. Tests failed → `fix <slug> <run_id>` (repeat a couple of times at most). `blocked_by` names a node outside
   the scope that causes failures → reject, then generate that node.
6. Show the user the summary and test results and **ask before `accept`** (accept commits to the app's git repo;
   for in-place imports, to the user's branch). `reject` discards the run.

**Hand edits / code changed outside graphcodegen**: `rescan <slug>` has Claude re-read changed nodes and update
their text. For one node the UI has "Update text from code" (`POST .../nodes/<id>/spec-from-code`, then
`.../adopt-spec`).

**Other**: `mermaid <slug>` prints the graph as Mermaid; `export <slug> <folder>` writes the code (git repo with
history) plus `.graphcodegen/graph.json`.

## Notes

- Projects live in `~/.graphcodegen/projects/<slug>/` (`app/` = code, `venv/` = per-app test venv). In-place
  imports keep the graph in `<folder>/graphcodegen_summary/`.
- `generate`, `expand`, `new`, `search` spend the user's Claude plan usage; don't regenerate the whole app
  (`app`) when one node will do.
- If `up` fails, run `~/.venvs/graphcodegen/bin/graphcodegen check` and show the user its ✗ lines.
- The UI is at http://127.0.0.1:8765 if the user wants to look at the canvas themselves.
- Call the tool "graphcodegen" (lowercase command/package; "GraphCodeGen" as a display name).
