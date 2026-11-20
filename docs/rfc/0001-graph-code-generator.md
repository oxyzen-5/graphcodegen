# RFC 0001: Graph-Based Code Generator (Mind Maps / Nodes & Edges)

- **Status:** Draft, open for comments
- **Date:** 2026-11-20

## Summary

We propose a code generator where developers design software as a graph of typed nodes and edges, and the tool emits runnable code from it. The same canvas supports a loose mind-map mode for ideation and a strict typed mode that compiles, and existing UML diagrams can be imported as a starting graph. The main workflow: describe the app in a prompt, get a drill-down graph where every node is an editable text spec, then generate code for any node and its subnodes; existing codebases can be imported into the same graph. A single graph intermediate representation (IR) sits between the editor and pluggable generators, so templates, rule-based emitters and LLM-assisted emitters can all target it.

Reviewers should focus on the graph model (Core concepts) and the IR proposal before the MVP scope is locked.

## Motivation, goals and non-goals

Software design is already drawn as boxes and arrows on whiteboards, but those drawings die before code is written. A graph that is both the design and the source of generated code keeps the two in sync.

**Goals**

- Turn a one-line app description into a drill-down graph of editable node specs, and generate the whole app or any single node from it.
- Import an existing codebase into the same graph, so editing a node's text changes that functionality in the real code. Also accept mind maps and UML diagrams as input.
- Keep the graph IR language-agnostic, with one generator plugin per target (Python, TypeScript, Go first).
- Store graphs as diff-friendly text so they live in git and go through code review.
- Support LLM-assisted generation for node bodies, constrained by the graph's types and edges.

**Non-goals (v1)**

- A full visual programming language replacing text code for logic-heavy functions.
- Lossless round-trip from arbitrary hand-written code back into a graph (import is best effort; node text summarises the code, it does not reproduce it).
- Real-time multi-user editing.

## Core workflow: prompt, graph, edit, generate

This is the primary way people use the tool. Every node is a small text field that says what that part of the app does, and that text is the source of truth for the code generated under it.

1. **Describe the app.** The user types the application name and a short description in a prompt, e.g. "TaskFlow: a team to-do app with projects, due dates and email reminders".
2. **Get a preliminary graph.** The generator plans the app and returns top-level nodes (e.g. Auth, Projects, Tasks, Reminders, Web UI, Database), each with a pre-filled text spec. Subnodes are planned too, so every node can be opened.
3. **Drill down.** Double-clicking a node opens it as its own board showing its subnodes, with a breadcrumb (TaskFlow › Tasks › Create task). Any subnode can be opened again; there is no depth limit.
4. **Edit the text.** The user rewrites a node's text, or adds, removes, renames or reconnects nodes. Nothing changes in the code until they click Generate.
5. **Generate a node.** Generate on a node produces the code for that node and all its subnodes. Generate on the root builds the whole app.
6. **Change behaviour by editing.** Editing a node that already has code marks that node and its subnodes as stale. The next Generate changes only the code those nodes own, shown as a diff to accept or reject.
7. **Import an existing codebase.** Pointing the tool at a repository builds the same kind of graph from the code, with node text written from what the code does. From then on, editing a node's text and clicking Generate changes that functionality in the existing code.

**Example drill-down (each line is one node's text field)**

- **TaskFlow** — Team to-do app with projects, due dates and email reminders.
    - **Tasks** — Create, edit, complete and list tasks inside a project.
        - **Create task** — POST /projects/{id}/tasks. Title required (max 200 chars), optional due date and assignee. Only project members may create.
        - **List tasks** — Filter by status and assignee, sorted by due date, 50 per page.
    - **Reminders** — Email the assignee 24 hours before a task is due.
        - **Scheduler** — Runs every 15 minutes and finds tasks due in the next 24 hours.
        - **Email sender** — Sends one email per task through the configured SMTP provider.

Changing "24 hours" to "2 hours" in the Reminders node and clicking Generate on it updates the Scheduler and Email sender code only; Tasks and the rest of the app are untouched.

**What a node holds**

| Field | Purpose |
| --- | --- |
| `title` | Short name shown on the canvas and in the breadcrumb |
| `spec` | The editable text describing the node's function; the source of truth for intent |
| `children` | Subnodes shown when drilling down |
| `links` | Uses / used-by connections to other nodes (calls, data, events) |
| `contract` | Derived interface other nodes rely on: function signatures, endpoints, data types. Written by the generator, can be pinned by the user |
| `owns` | Files and code regions this node generated or was mapped to on import |
| `status` | `draft`, `generated`, `stale`, `edited-in-code`, `failed` |
| `specHash` / `generatedFrom` | Hashes that detect when the text changed since the last generation |

**Rules that make node-level generation safe**

- **Scope:** Generate rewrites only the code regions owned by the selected node and its subnodes, so one edit cannot break unrelated parts.
- **Contracts:** a node may change its internals freely. If an edit changes its contract (e.g. a new required field), nodes that use it are flagged "check" and offered regeneration.
- **Context:** each generation call gets the node's text, a summary of its parent chain, its subnodes' text and the contracts of the nodes it links to; never the whole app.
- **Two-way sync:** if someone edits the generated code by hand, the node is marked `edited-in-code` and the tool offers to update the node's text from the code, so text and code don't drift apart.
- **Lazy planning:** the first graph is planned two levels deep; deeper subnodes are planned the first time a node is opened, to keep cost and noise down.

**How import works:** a scanner maps folders, modules, classes and functions to nodes and subnodes deterministically (Floorplan-style), then an LLM writes each node's text from its code. Each node's `owns` list starts as the code it was built from, which is what makes editing a node's text change the right code later.

```mermaid
flowchart LR
  Prompt["App prompt<br/>name + description"] --> Graph["Node graph<br/>text spec per node"]
  Codebase["Existing codebase<br/>scan + LLM specs"] -- import --> Graph
  Graph -- "open a node" --> Edit["Edit node text<br/>drill into subnodes"]
  Edit -- "save text, mark stale" --> Graph
  Graph --> Generate["Generate<br/>node + its subnodes"]
  Generate --> Diff["Diff review<br/>accept or reject"]
  Diff --> App["App code<br/>owned regions change"]
  App -. "hand edits sync back to text" .-> Graph
```

This text-first mode is the front end of the typed graph described below: node text is the sketch layer, and contracts and generated code are the structural and behavioural layers.

## Prior art

Node-based tools succeed when the graph has one clear meaning (dataflow or control flow) and fail when it tries to encode everything. Comparison from general knowledge, not freshly researched:

| Tool | Graph meaning | Output | Lesson for us |
| --- | --- | --- | --- |
| Unreal Blueprints | Control flow + data pins | Bytecode / C++ | Typed pins catch errors early; large graphs become spaghetti |
| Node-RED, n8n | Message / workflow flow | Runtime config | Great for integration glue; weak for general code |
| ComfyUI | Dataflow DAG | Runtime execution | Typed sockets plus a JSON graph format make sharing easy |
| UML / MDE (Eclipse EMF, Enterprise Architect) | Structural model | Code skeletons | Codegen works; round-trip and heavy tooling hurt adoption |
| Mermaid, PlantUML | Text-defined diagrams | Images only | Text-first graphs fit git and code review |
| XMind, Obsidian Canvas | Free-form mind map | None | Low-friction ideation, no semantics |

We take typed ports from Blueprints and ComfyUI, text-first storage from Mermaid, and a free-form entry point from mind-map tools.

## Core concepts: the graph model

One graph, three layers of strictness. A node starts as a free idea and gains a type, ports and constraints as the design firms up; only fully typed subgraphs are compiled.

**Strictness levels**

1. **Sketch (mind map):** untyped nodes with text, tree or free edges. Never generates code, but an LLM can propose a typed version.
2. **Structural:** typed nodes (Module, Entity, Service, Endpoint, Function) and relationship edges (contains, depends-on, implements, has-many).
3. **Behavioural:** dataflow or control-flow edges between typed ports, used inside a Function or Pipeline node.

**Node kinds (initial set)**

| Kind | Represents | Generates |
| --- | --- | --- |
| Module | A package or namespace | Folder + package manifest |
| Entity | Data model with fields | Class / struct / schema + migration |
| Service | Group of operations | Interface + implementation stub |
| Endpoint | HTTP / RPC operation | Route, handler, request/response types |
| Function | Unit of logic | Signature + body (template or LLM) |
| External | Third-party system or library | Client wrapper, dependency entry |
| Note | Free text (sketch layer) | Nothing; may become a docstring |

**Edge kinds**

| Edge | From → To | Meaning in code |
| --- | --- | --- |
| contains | Module → any | File and folder placement |
| depends-on | any → any | Import, constructor injection |
| has-one / has-many | Entity → Entity | Field, foreign key, relation |
| calls | Function → Function | Function call in body |
| data | output port → input port | Value passed between steps |
| implements | Service → Interface | Class implements interface |

**Ports** are typed inputs and outputs on a node. An edge is valid only when port types are compatible, which gives compile-time errors on the canvas instead of in generated code.

## UML diagrams as input

UML is a supported front end: each UML diagram type maps onto existing node and edge kinds in the IR, so UML-drawn designs generate the same code as canvas-drawn ones. UML is an input and output notation only; we do not adopt the heavy MDE toolchain.

| UML diagram | Maps to in the IR | Generates |
| --- | --- | --- |
| Class | Entity, Service, Interface nodes; association and composition → has-one / has-many; generalization → new `extends` edge; realization → implements | Models, interfaces, base classes |
| Component / package | Module and External nodes; dependency → depends-on | Folders, imports, dependency injection |
| Sequence | Ordered `calls` edges inside an Endpoint or Function | Call order in handler bodies, integration test stubs |
| State machine | New StateMachine node; states and transitions as child nodes and edges | State enum + transition function |
| Activity | Data and control-flow edges inside a Pipeline node | Workflow or pipeline code |
| Use case | Note nodes in the sketch layer | Nothing directly; feeds docs and LLM suggestions |
| Deployment | External nodes with infra hints | Dockerfile / compose files (later phase) |

**Input formats, in priority order**

1. PlantUML and Mermaid text (`classDiagram`, `sequenceDiagram`, `stateDiagram`): parsed deterministically, git-friendly.
2. XMI exported from Enterprise Architect, StarUML, Papyrus or MagicDraw: parsed with a mapping profile per tool.
3. draw.io files or whiteboard photos: LLM-assisted, best effort, imported into the sketch layer for the user to confirm.

**Output:** any typed subgraph can be rendered back as PlantUML or Mermaid, so the IR also produces up-to-date UML for documentation.

**Open question:** should UML stereotypes (e.g. `<<entity>>`, `<<service>>`) be the official way to pick node kinds on import, with a fallback heuristic when they are missing?

## Ideas borrowed from Floorplan

[Floorplan](https://github.com/haydenschmitty/floorplan) draws a map *from* existing code; we generate code *from* a map. We borrow its design ideas, not its code, and turn each one around so it fits a generator.

| Floorplan idea | How we adapt it |
| --- | --- |
| Scripts do the mechanical work; the LLM only names and describes things | Templates and validators produce the skeleton deterministically; the LLM only proposes typed nodes and fills marked function bodies |
| A hand-edited graph file is kept apart from generated files | `graph.json` (IR) is the only hand-edited source; generated code and build state live in separate, clearly marked locations |
| Nesting via `parent` with dotted ids (`api.orders`), capped at 3 levels | Same dotted-id scheme for nodes, but no depth cap: drilling down is the core interaction, so each board shows only one level at a time instead |
| Boundary guidance (3–9 parts on the top board, split anything over ~24 files) | Lint warnings when a Module grows too large or a board has too many nodes |
| A blueprint/plan mode with `assumptions` and `questions` fields | Nodes carry `assumptions` and open `questions`; generation is blocked on a node until its questions are answered, so missing requirements are never invented silently |
| Endpoints carry an `access` level (public, signed-in, team, webhook, internal) | Endpoint nodes need an `access` field; it drives the generated auth middleware, and "public" must be explained |
| Health checks with "What was checked" and a persisted "Not a problem" dismissal | Design lint before generation (no-auth endpoints, orphan nodes, cycles, unused entities), with dismissals stored next to the IR |
| Flows (ordered steps across nodes) and a starter tour | Flows become sequence specs: they generate integration tests and set call order in handlers |
| Inside view: Used by / Inside / Uses columns | Node detail panel shows dependents, contents and dependencies, plus a preview of the code the node will generate |
| Strict validation with field-path errors (`nodes[3].paths[0]`) and one LLM retry | Our validator reports errors by IR path, and the LLM gets one retry with those errors before a node is marked failed |
| Content fingerprints for incremental refresh | Fingerprint each node's IR; regenerate only nodes whose fingerprint or dependencies changed |
| "Recent work" highlighting of what the AI changed | After each generation, nodes whose output changed are highlighted, with a note linking to the diff |
| Ask: a question returns a mini-map of only the pieces involved | "Change" requests in plain words return a proposed graph diff for review before any code is regenerated |

**Where we deliberately differ**

- The graph is the source of truth and is committed to git. Floorplan's map is a derived, git-ignored view of the code.
- Node kinds are typed for code generation (Entity, Endpoint, Function with ports), not only for explanation.
- Reverse mapping (code → graph) is a later drift check, using an existing UML or scanner import, not the main loop.

This comes from Floorplan's README and design docs only; no Floorplan source code was read or reused.

## Architecture

Every component talks through the graph IR, so the editor, generators and LLM assist can be built and replaced independently.

```mermaid
flowchart LR
  Editor["Canvas editor<br/>mind map + typed"] --> IR["Graph IR<br/>JSON, stored in git"]
  UML["UML import<br/>PlantUML, Mermaid, XMI"] --> IR
  IR --> Validate["Validate, lower<br/>types, deps, order"]
  Validate --> Gen["Generators<br/>templates per target"]
  Gen --> Code["Generated code<br/>merge, keep edits"]
  Code --> Verify["Verify<br/>typecheck + tests"]
  Verify -. "errors shown on graph nodes" .-> Editor
  LLM["LLM assist<br/>opt-in, type-checked"] -. "sketch to typed suggestions" .-> Editor
  LLM -. "function bodies" .-> Gen
```

The main path runs left to right; dashed paths are the optional LLM assist, and verification errors loop back onto the canvas as node badges.

## Graph IR proposal

The IR is a versioned JSON (or YAML) document with flat `nodes` and `edges` arrays and stable string ids. Layout lives in a separate `layout` block so moving a box never creates a semantic diff.

```json
{
  "irVersion": "0.1",
  "project": { "name": "todo-api", "targets": ["python-fastapi"] },
  "nodes": [
    { "id": "mod.todo", "kind": "Module", "name": "todo" },
    { "id": "ent.task", "kind": "Entity", "name": "Task",
      "fields": [
        { "name": "id", "type": "uuid", "pk": true },
        { "name": "title", "type": "string", "max": 200 },
        { "name": "done", "type": "bool", "default": false }
      ] },
    { "id": "svc.tasks", "kind": "Service", "name": "TaskService" },
    { "id": "ep.create", "kind": "Endpoint", "method": "POST", "path": "/tasks",
      "in": { "body": "ent.task" }, "out": { "201": "ent.task" } },
    { "id": "note.1", "kind": "Note", "text": "Add due dates later?" }
  ],
  "edges": [
    { "from": "mod.todo", "to": "ent.task",  "kind": "contains" },
    { "from": "mod.todo", "to": "svc.tasks", "kind": "contains" },
    { "from": "ep.create", "to": "svc.tasks", "kind": "depends-on" },
    { "from": "svc.tasks", "to": "ent.task",  "kind": "depends-on" }
  ],
  "layout": { "ent.task": { "x": 320, "y": 140 } }
}
```

**Rules**

- Node and edge kinds come from a schema registry; plugins can add kinds (e.g. `KafkaTopic`).
- Each node may carry `codegen` hints (`template`, `llmPrompt`, `protected: true`) to steer or freeze output.
- A JSON Schema for the IR is the contract between editor, validator and generators.
- A text DSL (Mermaid-like) may be added later as an alternative serialisation of the same IR.

## Generation pipeline

Generation is deterministic first, LLM second: templates produce the skeleton, and an LLM only fills function bodies marked for it, inside type-checked signatures.

1. **Load and validate** the IR against the JSON Schema and kind rules (port types, cycles in `contains`, dangling edges).
2. **Resolve** the graph: topological sort on `depends-on`, compute imports and file placement from `contains`.
3. **Lower** to a target model, e.g. `python-fastapi` maps Entity → Pydantic + SQLAlchemy, Endpoint → router function.
4. **Emit** files through templates (Jinja2 / Handlebars) keyed by node kind and target.
5. **Fill bodies**: Function nodes with `llmPrompt` are sent to an LLM with their signature, neighbours and types as context.
6. **Merge** with existing files: regenerate only generated regions; user-edited regions (marked or `protected`) are preserved.
7. **Verify** by running the target's formatter, type checker and generated smoke tests; report errors back onto the graph nodes.

**Walkthrough with the IR above** (target `python-fastapi`)

```
todo/
  models.py        # class Task (from ent.task)
  service.py       # class TaskService(repo) (from svc.tasks)
  routes.py        # @router.post("/tasks") -> Task (from ep.create)
  __init__.py
tests/test_tasks.py  # smoke test per Endpoint
```

An error such as "field `title` has no type" is shown as a red badge on the `Task` node, not as a stack trace.

## Alternatives considered

The recommended path is a typed graph IR with a web canvas editor, template generators and opt-in LLM bodies.

| Option | Pros | Cons | Verdict |
| --- | --- | --- | --- |
| Typed graph IR + canvas (proposed) | Visual, validated, git-friendly, target-agnostic | Must build editor and generators | Recommended |
| Text DSL only (Mermaid-like) | Cheap to build, diff-friendly | Loses the visual, mind-map entry point | Add later as a second view of the IR |
| Pure LLM: mind map image or text → code | Fastest demo, zero schema work | Non-deterministic, no validation, hard to regenerate | LLM does the planning and generation, but always through node specs and contracts, never prompt straight to code |
| Extend an existing tool (Node-RED, ComfyUI) | Mature editor for free | Their runtime semantics do not match codegen | Reuse ideas, not the runtime |
| UML / MDE stack (EMF) | Proven codegen theory | Heavy toolchain, unpopular with developers | Reuse UML notation as import and export; reject the MDE toolchain |

**Editor library options:** React Flow (xyflow) for a node-and-port canvas, or a VS Code webview using the same component so the graph lives next to the generated code.

## Risks, open questions and roadmap

The biggest risk is graph sprawl: visual graphs become unreadable past roughly a hundred nodes, so nesting (Module as a collapsible subgraph) is required from v1.

**Risks**

- Spaghetti graphs: mitigate with nesting, auto-layout (ELK / dagre) and per-module views.
- Regeneration overwriting user code: mitigate with generated-region markers and `protected` nodes.
- LLM output drifting from types: mitigate by type-checking every body and retrying with errors as context.
- Scope creep into a visual programming language: keep logic inside Function bodies as text.

**Open questions**

- [ ] JSON or YAML as the canonical on-disk IR format?
- [ ] Web app, VS Code extension, or both for the first editor?
- [ ] Which first target: Python + FastAPI or TypeScript + Express?
- [ ] How deep should the first graph be planned: two levels (proposed) or the whole tree up front?
- [ ] Which LLM provider and how are prompts versioned per node?

**Phased roadmap**

1. **Phase 0, spec:** IR JSON Schema, node/edge kind registry, this RFC accepted.
2. **Phase 1, core loop MVP:** app prompt → preliminary graph of node specs, drill-down editor, Generate on a node and its subnodes for one target, stale tracking and diff review.
3. **Phase 2, canvas:** React Flow editor reading and writing the IR, live validation, mind-map sketch mode, PlantUML / Mermaid import and export.
4. **Phase 3, codebase import:** scan an existing repo into a node graph with LLM-written specs; editing a node changes the existing code through reviewed diffs; hand edits sync back to node text.
5. **Phase 4, ecosystem:** second target, XMI import from UML tools, plugin API for custom kinds and generators, text DSL view.
