from pathlib import Path

import pytest

from graphcodegen.generator import ActiveRunError, Generator, build_prompt
from graphcodegen.llm import FakeLLM
from graphcodegen.models import Graph, Node, ProjectMeta
from graphcodegen.planner import expand_node, plan_app
from graphcodegen.store import Workspace, git


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "home")


def make_graph() -> Graph:
    g = Graph(project=ProjectMeta(slug="t", name="T", description="d"), nodes=[Node(id="app", title="T", spec="d")])
    tasks = g.add_child("app", "Tasks", "Task API")
    g.add_child(tasks.id, "Create task", "POST /tasks")
    return g


def test_status_transitions():
    n = Node(id="x", title="X", spec="one")
    assert n.status() == "draft"
    n.generated_from = n.spec_hash()
    assert n.status() == "generated"
    n.spec = "two"
    assert n.status() == "stale"
    n.failed = True
    assert n.status() == "failed"


def test_ids_subtree_and_remove():
    g = make_graph()
    assert [n.id for n in g.subtree("app")] == ["app", "app.tasks", "app.tasks.create_task"]
    dup = g.add_child("app", "Tasks", "again")
    assert dup.id == "app.tasks_2"
    assert [a.id for a in g.ancestors("app.tasks.create_task")] == ["app", "app.tasks"]
    removed = g.remove_subtree("app.tasks")
    assert removed == ["app.tasks", "app.tasks.create_task"]
    with pytest.raises(ValueError):
        g.remove_subtree("app")


def test_plan_and_expand(ws: Workspace):
    project = ws.create_project("Demo App", "items app")
    assert project.slug == "demo_app"
    assert git(project.app_dir, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"

    graph = plan_app(project, FakeLLM())
    ids = [n.id for n in graph.nodes]
    assert "app.items.create_item" in ids and "app.storage" in ids
    assert graph.get("app.items").links[0].to == "app.storage"
    assert graph.get("app.items").planned and not graph.get("app.items.create_item").planned

    graph = expand_node(project, "app.items.create_item", FakeLLM())
    kids = graph.get("app.items.create_item").children
    assert kids == ["app.items.create_item.validate", "app.items.create_item.store"]
    assert graph.get(kids[1]).links[0].to == kids[0]


def test_generate_accept_then_edit_marks_stale(ws: Workspace):
    project = ws.create_project("Demo", "items app")
    plan_app(project, FakeLLM())
    gen = Generator(FakeLLM())

    run = gen.start(project, "app.items", background=False)
    run = gen.get_run(project, run.id)
    assert run.status == "review", run.error
    assert "app/app/items/create_item.py" in run.files
    assert "+# graphcodegen-node: app.items.create_item" in run.diff
    # Nothing lands in main before acceptance.
    assert not (project.app_dir / "app/app/items.py").exists()

    with pytest.raises(ActiveRunError):
        gen.start(project, "app.storage", background=False)

    gen.accept(project, run.id)
    assert (project.app_dir / "app/app/items.py").exists()
    assert not (project.staging_dir / run.id).exists()
    graph = project.load()
    assert graph.get("app.items").status() == "generated"
    assert graph.get("app.items.list_items").owns == ["app/app/items/list_items.py"]
    assert graph.get("app.storage").status() == "draft"

    # Editing a node's text marks it stale; the next prompt says so.
    graph.get("app.items.list_items").spec = "GET /items lists items, newest first."
    project.save(graph)
    assert project.load().get("app.items.list_items").status() == "stale"
    run2 = gen.start(project, "app.items.list_items", background=False)
    prompt = gen.llm.calls[-1][1]
    assert "SCOPE_IDS: app.items.list_items" in prompt and "'stale'" in prompt
    gen.reject(project, run2.id)
    assert project.load().get("app.items.list_items").status() == "stale"
    assert "gen/" not in git(project.app_dir, "branch")


def test_failed_generation_marks_node(ws: Workspace):
    project = ws.create_project("Demo", "items app")
    plan_app(project, FakeLLM())

    def boom(prompt, cwd, emit):
        raise RuntimeError("model unavailable")

    gen = Generator(FakeLLM(agent_fn=boom))
    run = gen.start(project, "app.storage", background=False)
    run = gen.get_run(project, run.id)
    assert run.status == "failed" and "model unavailable" in run.error
    assert project.load().get("app.storage").status() == "failed"
    assert gen.active_run(project) is None


def test_build_prompt_lists_external_contracts():
    g = make_graph()
    storage = g.add_child("app", "Storage", "SQLite storage")
    storage.contract = "get_session() -> Session"
    storage.owns = ["app/core/db.py"]
    from graphcodegen.models import Link

    g.get("app.tasks").links.append(Link(to=storage.id))
    from graphcodegen.generator import Run

    run = Run(id="r", node_id="app.tasks", scope=["app.tasks", "app.tasks.create_task"], spec_hashes={})
    prompt = build_prompt(g, run)
    assert "get_session() -> Session" in prompt
    assert "app/core/db.py -> app.storage" in prompt
    assert "SCOPE_IDS: app.tasks, app.tasks.create_task" in prompt


def test_to_mermaid():
    g = make_graph()
    from graphcodegen.models import Link

    g.get("app.tasks.create_task").title = 'Create "task"'
    g.get("app.tasks.create_task").links.append(Link(to="app", kind="calls!"))
    text = g.to_mermaid()
    assert text.startswith("flowchart LR\n")
    assert '    n2["Create #quot;task#quot;"]:::draft' in text
    assert "    n0 --> n1" in text and "    n1 --> n2" in text
    assert "    n2 -. calls .-> n0" in text


def test_claude_cmd_excludes_user_settings():
    from graphcodegen.llm import ClaudeCodeLLM

    cmd = ClaudeCodeLLM(binary="claude")._base_cmd({"type": "object"}, None)
    assert cmd[cmd.index("--setting-sources") + 1] == "project,local"


def test_shared_test_files_are_not_flagged_out_of_scope(ws: Workspace):
    project = ws.create_project("Demo", "items app")
    plan_app(project, FakeLLM())
    graph = project.load()
    graph.get("app.items").owns = ["tests/test_items.py", "app/app/storage.py"]
    project.save(graph)

    def agent(prompt, cwd, emit):
        (cwd / "tests").mkdir(exist_ok=True)
        (cwd / "tests/test_items.py").write_text("def test_x():\n    pass\n")
        (cwd / "app/app").mkdir(parents=True, exist_ok=True)
        (cwd / "app/app/storage.py").write_text("x = 1\n")
        return {"nodes": [], "summary": "s"}

    gen = Generator(FakeLLM(agent_fn=agent))
    run = gen.get_run(project, gen.start(project, "app.storage", background=False).id)
    assert run.out_of_scope == ["app/app/storage.py"]


def test_check_reports_missing_claude(monkeypatch, capsys):
    from graphcodegen import check

    monkeypatch.setenv("GRAPHCODEGEN_CLAUDE_BIN", "/nonexistent/claude")
    assert check.main(call_claude=False) == 1
    out = capsys.readouterr().out
    assert "✗ Claude Code CLI: not found" in out and "install.sh" in out
