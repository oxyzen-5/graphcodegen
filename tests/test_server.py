from pathlib import Path

from fastapi.testclient import TestClient

from graphcodegen.llm import FakeLLM
from graphcodegen.server import create_app
from graphcodegen.store import Workspace


def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(Workspace(tmp_path / "home"), FakeLLM(), background=False))


def test_full_loop_over_http(tmp_path: Path):
    c = client(tmp_path)
    res = c.post("/api/projects", json={"name": "Shop", "description": "sells things"})
    assert res.status_code == 201
    slug = res.json()["slug"]
    assert res.json()["job"]["status"] == "done"

    g = c.get(f"/api/projects/{slug}").json()
    by_id = {n["id"]: n for n in g["nodes"]}
    assert by_id["app"]["pending_below"] == 4
    assert by_id["app.items"]["status"] == "draft"

    r = c.patch(f"/api/projects/{slug}/nodes/app.items.create_item", json={"spec": "POST /items, name required"})
    assert r.json()["status"] == "draft"

    added = c.post(f"/api/projects/{slug}/nodes", json={"parent": "app.items", "title": "Delete item"}).json()
    assert added["id"] == "app.items.delete_item"

    run = c.post(f"/api/projects/{slug}/nodes/app.items/generate").json()
    assert run["status"] == "review"
    assert c.post(f"/api/projects/{slug}/nodes/app.storage/generate").status_code == 409
    assert c.get(f"/api/projects/{slug}").json()["active_run"]["id"] == run["id"]

    done = c.post(f"/api/projects/{slug}/runs/{run['id']}/accept").json()
    assert done["status"] == "accepted"
    assert c.post(f"/api/projects/{slug}/runs/{run['id']}/accept").status_code == 409

    g = c.get(f"/api/projects/{slug}").json()
    by_id = {n["id"]: n for n in g["nodes"]}
    assert by_id["app.items.delete_item"]["status"] == "generated"
    assert by_id["app"]["pending_below"] == 1  # app.storage still draft
    assert g["active_run"] is None

    r = c.patch(f"/api/projects/{slug}/nodes/app.items", json={"title": "Products"})
    assert r.json()["status"] == "stale"

    assert c.delete(f"/api/projects/{slug}/nodes/app").status_code == 400
    assert c.delete(f"/api/projects/{slug}/nodes/app.storage").json()["removed"] == ["app.storage"]


def test_expand_and_404s(tmp_path: Path):
    c = client(tmp_path)
    slug = c.post("/api/projects", json={"name": "A", "description": "b"}).json()["slug"]
    job = c.post(f"/api/projects/{slug}/nodes/app.items.list_items/expand").json()["job"]
    assert job["status"] == "done"
    g = c.get(f"/api/projects/{slug}").json()
    assert any(n["id"] == "app.items.list_items.validate" for n in g["nodes"])

    assert c.get("/api/projects/nope").status_code == 404
    assert c.get("/api/projects/..").status_code == 404
    assert c.patch(f"/api/projects/{slug}/nodes/missing", json={"spec": "x"}).status_code == 404
    assert c.get("/").status_code == 200
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/static/canvas.js").headers["cache-control"] == "no-cache"


def test_folder_browser_lists_subfolders_only(tmp_path: Path):
    c = client(tmp_path)
    root = tmp_path / "code"
    (root / "billing" / ".git").mkdir(parents=True)
    (root / "notes" / "graphcodegen_summary").mkdir(parents=True)
    (root / ".hidden").mkdir()
    (root / "readme.txt").write_text("x")
    res = c.get("/api/fs/dirs", params={"path": str(root)}).json()
    assert res["path"] == str(root.resolve()) and res["parent"] == str(root.resolve().parent)
    assert res["dirs"] == [{"name": "billing", "git": True, "graph": False},
                           {"name": "notes", "git": False, "graph": True}]
    shown = c.get("/api/fs/dirs", params={"path": str(root), "hidden": "true"}).json()
    assert [d["name"] for d in shown["dirs"]] == [".hidden", "billing", "notes"]
    assert c.get("/api/fs/dirs", params={"path": str(root / "nope")}).status_code == 404
    assert c.get("/api/fs/dirs", params={"path": str(root / "readme.txt")}).status_code == 400


def test_folder_browser_refuses_remote_clients(tmp_path: Path):
    app = create_app(Workspace(tmp_path / "home"), FakeLLM(), background=False)
    remote = TestClient(app, client=("192.168.1.20", 5000))
    assert remote.get("/api/fs/dirs").status_code == 403


def _generated_shop(c: TestClient) -> tuple[str, dict]:
    slug = c.post("/api/projects", json={"name": "Shop", "description": "sells things"}).json()["slug"]
    run = c.post(f"/api/projects/{slug}/nodes/app.storage/generate").json()
    c.post(f"/api/projects/{slug}/runs/{run['id']}/accept")
    return slug, {n["id"]: n for n in c.get(f"/api/projects/{slug}").json()["nodes"]}


def test_change_request_rewrites_the_spec_on_accept(tmp_path: Path):
    c = client(tmp_path)
    slug, by_id = _generated_shop(c)
    old = by_id["app.storage"]["spec"]
    run = c.post(f"/api/projects/{slug}/nodes/app.storage/generate", json={"request": "Keep a backup copy."}).json()
    assert run["request"] == "Keep a backup copy."
    assert run["spec_updates"] == [{"id": "app.storage", "title": by_id["app.storage"]["title"], "old": old,
                                    "spec": f"{' '.join(old.split())} Keep a backup copy."}]
    done = c.post(f"/api/projects/{slug}/runs/{run['id']}/accept",
                  json={"specs": {"app.storage": "Stores records, and keeps a backup copy."}}).json()
    assert done["status"] == "accepted" and done["spec_skipped"] == []
    node = {n["id"]: n for n in c.get(f"/api/projects/{slug}").json()["nodes"]}["app.storage"]
    assert node["spec"] == "Stores records, and keeps a backup copy." and node["status"] == "generated"


def test_change_request_keeps_text_edited_during_review(tmp_path: Path):
    c = client(tmp_path)
    slug, _ = _generated_shop(c)
    run = c.post(f"/api/projects/{slug}/nodes/app.storage/generate", json={"request": "Keep a backup copy."}).json()
    c.patch(f"/api/projects/{slug}/nodes/app.storage", json={"spec": "Edited while the run waited."})
    done = c.post(f"/api/projects/{slug}/runs/{run['id']}/accept").json()
    assert done["spec_skipped"] == ["app.storage"]
    node = {n["id"]: n for n in c.get(f"/api/projects/{slug}").json()["nodes"]}["app.storage"]
    assert node["spec"] == "Edited while the run waited." and node["status"] == "stale"


def test_generate_without_request_proposes_no_spec(tmp_path: Path):
    c = client(tmp_path)
    slug, _ = _generated_shop(c)
    run = c.post(f"/api/projects/{slug}/nodes/app.storage/generate", json={}).json()
    assert run["request"] == "" and run["spec_updates"] == []
