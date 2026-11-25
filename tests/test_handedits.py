"""Hand edits to generated code: detection, preservation in prompts, spec sync, merge conflicts."""

from pathlib import Path

from fastapi.testclient import TestClient

from graphcodegen.generator import Generator
from graphcodegen.handedits import hand_edited, last_commits
from graphcodegen.llm import FakeLLM
from graphcodegen.planner import plan_app
from graphcodegen.server import create_app
from graphcodegen.store import Workspace, git

ITEMS_FILE = "app/app/items.py"  # written by the fake agent for node app.items


def generated_client(tmp_path: Path, llm: FakeLLM | None = None):
    llm = llm or FakeLLM()
    ws = Workspace(tmp_path / "home")
    c = TestClient(create_app(ws, llm, background=False))
    slug = c.post("/api/projects", json={"name": "Shop", "description": "x"}).json()["slug"]
    run = c.post(f"/api/projects/{slug}/nodes/app.items/generate").json()
    assert c.post(f"/api/projects/{slug}/runs/{run['id']}/accept").json()["status"] == "accepted"
    return c, ws.project(slug), llm


def nodes(c, slug):
    return {n["id"]: n for n in c.get(f"/api/projects/{slug}").json()["nodes"]}


def test_hand_edit_detected_preserved_and_synced(tmp_path: Path):
    c, project, llm = generated_client(tmp_path)
    slug = project.slug
    assert nodes(c, slug)["app.items"]["hand_edited"] == []

    # Edit generated code by hand, without committing.
    path = project.app_dir / ITEMS_FILE
    path.write_text(path.read_text() + "\n\ndef archived() -> list:\n    return []\n")
    assert nodes(c, slug)["app.items"]["hand_edited"] == [ITEMS_FILE]  # seen before it is committed

    # Generating commits the edit as a hand edit and tells Claude to keep it.
    run = c.post(f"/api/projects/{slug}/nodes/app.items/generate").json()
    assert "hand edit" in git(project.app_dir, "log", "-1", "--format=%s")
    assert run["hand_edited"] == {"app.items": [ITEMS_FILE]}
    assert run["hand_touched"] == [ITEMS_FILE]  # the fake agent rewrites the file
    prompt = llm.calls[-1][1]
    assert f"edited by hand since generation: {ITEMS_FILE}" in prompt and "Keep those edits" in prompt
    c.post(f"/api/projects/{slug}/runs/{run['id']}/reject")
    assert nodes(c, slug)["app.items"]["hand_edited"] == [ITEMS_FILE]

    # Ask Claude for a spec describing the edit, then adopt it.
    job = c.post(f"/api/projects/{slug}/nodes/app.items/spec-from-code").json()["job"]
    assert job["status"] == "done", job["error"]
    proposal = job["result"]
    assert proposal["files"] == [ITEMS_FILE] and proposal["changed"]
    assert "+def archived() -> list:" in llm.calls[-1][1]
    res = c.post(f"/api/projects/{slug}/nodes/app.items/adopt-spec", json={"spec": proposal["spec"]}).json()
    assert res["status"] == "generated"
    n = nodes(c, slug)["app.items"]
    assert n["hand_edited"] == [] and n["spec"] == proposal["spec"]

    # No hand edits left: asking again is an error, not a Claude call.
    job = c.post(f"/api/projects/{slug}/nodes/app.items/spec-from-code").json()["job"]
    assert job["status"] == "failed" and "no hand edits" in job["error"]


def test_regenerating_clears_hand_edit_flag(tmp_path: Path):
    c, project, _ = generated_client(tmp_path)
    (project.app_dir / ITEMS_FILE).write_text("# rewritten by hand\n")
    run = c.post(f"/api/projects/{project.slug}/nodes/app.items/generate").json()
    c.post(f"/api/projects/{project.slug}/runs/{run['id']}/accept")
    assert nodes(c, project.slug)["app.items"]["hand_edited"] == []
    assert last_commits(project.app_dir)[ITEMS_FILE].by_graphcodegen


def test_accept_conflicting_with_new_hand_edit(tmp_path: Path):
    calls = []

    def agent(prompt, cwd, emit):
        calls.append(1)
        (cwd / ITEMS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (cwd / ITEMS_FILE).write_text(f"# generated version {len(calls)}\n")
        return {"nodes": [{"id": "app.items", "files": [ITEMS_FILE], "contract": ""}], "summary": "s", "blocked_by": []}

    c, project, _ = generated_client(tmp_path, FakeLLM(agent_fn=agent))
    slug = project.slug
    run = c.post(f"/api/projects/{slug}/nodes/app.items/generate").json()
    assert run["files"] == [ITEMS_FILE]

    # While the run waits for review, the developer rewrites the same file in the app.
    (project.app_dir / ITEMS_FILE).write_text("# conflicting hand edit\n")

    res = c.post(f"/api/projects/{slug}/runs/{run['id']}/accept")
    assert res.status_code == 409 and "conflicts with hand edits" in res.json()["detail"]
    assert (project.app_dir / ITEMS_FILE).read_text() == "# conflicting hand edit\n"
    assert not git(project.app_dir, "status", "--porcelain").strip()
    assert c.get(f"/api/projects/{slug}/runs/{run['id']}").json()["status"] == "review"
    assert c.post(f"/api/projects/{slug}/runs/{run['id']}/reject").json()["status"] == "rejected"
    assert hand_edited(project.load(), project.app_dir) == {"app.items": [ITEMS_FILE]}


def test_blocked_by_is_reported(tmp_path: Path):
    ws = Workspace(tmp_path / "home")
    project = ws.create_project("Demo", "x")
    plan_app(project, FakeLLM())

    def agent(prompt, cwd, emit):
        (cwd / "a.py").write_text("x = 1\n")
        return {
            "nodes": [], "summary": "s",
            "blocked_by": [{"id": "app.storage", "reason": "sorts wrong"}, {"id": "app.items", "reason": "in scope"},
                           {"id": "nope", "reason": "unknown"}],
        }  # fmt: skip

    gen = Generator(FakeLLM(agent_fn=agent))
    run = gen.get_run(project, gen.start(project, "app.items", background=False).id)
    assert run.blocked_by == [{"id": "app.storage", "title": "Storage", "reason": "sorts wrong"}]


def test_pre_rename_commits_and_exports_still_recognised(tmp_path: Path):
    """Projects made when the tool was called graphgen keep working."""
    c, project, _ = generated_client(tmp_path)
    git(project.app_dir, "commit", "-q", "--allow-empty", "-m", "graphgen: generate app.items")
    (project.app_dir / ITEMS_FILE).write_text("# regenerated by the old name\n")
    git(project.app_dir, "commit", "-qam", "graphgen: generate app.items")
    assert last_commits(project.app_dir)[ITEMS_FILE].by_graphcodegen
    assert hand_edited(project.load(), project.app_dir) == {}

    from graphcodegen.export import exported_graph

    old = tmp_path / "old_export"
    (old / ".graphgen").mkdir(parents=True)
    (old / ".graphgen/graph.json").write_text(project.graph_path.read_text())
    assert exported_graph(old) is not None
