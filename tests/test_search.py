"""Finding nodes from a question."""

from pathlib import Path

from fastapi.testclient import TestClient

from graphcodegen.llm import FakeLLM
from graphcodegen.search import keywords
from graphcodegen.server import create_app
from graphcodegen.store import Workspace, git


def test_keywords():
    assert keywords("I want to change the background colour of the calculator app") == [
        "background", "colour", "color", "calculator"]
    assert keywords("where is the parser?") == ["parser"]


def test_search_uses_code_hits_and_graph(tmp_path: Path):
    llm = FakeLLM()
    ws = Workspace(tmp_path / "home")
    c = TestClient(create_app(ws, llm, background=False))
    slug = c.post("/api/projects", json={"name": "Calc", "description": "x"}).json()["slug"]
    run = c.post(f"/api/projects/{slug}/nodes/app.storage/generate").json()
    c.post(f"/api/projects/{slug}/runs/{run['id']}/accept")
    project = ws.project(slug)
    # A hand-written stylesheet owned by Storage (contrived, but it gives the code search something to find).
    (project.app_dir / "app/app/storage.py").write_text("BACKGROUND_COLOR = '#fff'\n")
    git(project.app_dir, "commit", "-qam", "hand edit")

    res = c.post(f"/api/projects/{slug}/search", json={"q": "change the background colour"}).json()
    assert res["keywords"] == ["background", "colour", "color"]
    assert res["code_hits"] == {"app.storage": ["app/app/storage.py"]}
    assert res["matches"][0]["id"] == "app.storage"
    prompt = llm.calls[-1][1]
    assert "- app.storage: app/app/storage.py" in prompt and "path: Calc > Storage" in prompt

    # Unknown ids from the model are dropped; empty queries are rejected.
    res = c.post(f"/api/projects/{slug}/search", json={"q": "items list"}).json()
    assert all(m["id"] in {"app.items", "app.items.list_items", "app.items.create_item", "app.storage", "app"} for m in res["matches"])
    assert res["matches"][0]["id"].startswith("app.items")
    assert c.post(f"/api/projects/{slug}/search", json={"q": ""}).status_code == 422
