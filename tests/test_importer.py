"""Importing an existing codebase into a graph."""

from pathlib import Path

from fastapi.testclient import TestClient

from graphcodegen.handedits import hand_edited
from graphcodegen.importer import record_scan
from graphcodegen.llm import FakeLLM
from graphcodegen.server import create_app
from graphcodegen.store import Workspace, git


def make_repo(root: Path, with_git: bool) -> Path:
    src = root / "src_repo"
    (src / "api").mkdir(parents=True)
    (src / "models").mkdir()
    (src / "node_modules" / "x").mkdir(parents=True)
    (src / "main.py").write_text("from api.routes import router\n")
    (src / "api/routes.py").write_text("router = 'r'\n")
    (src / "api/auth.py").write_text("def login(): ...\n")
    (src / "models/user.py").write_text("class User: ...\n")
    (src / "node_modules/x/index.js").write_text("junk\n")
    if with_git:
        (src / ".gitignore").write_text("node_modules/\n")
        git(src, "init", "-q", "-b", "trunk")
        git(src, "add", "-A")
        git(src, "-c", "user.name=dev", "-c", "user.email=d@x", "commit", "-q", "-m", "initial")
    return src


def client(tmp_path: Path, llm=None):
    return TestClient(create_app(Workspace(tmp_path / "home"), llm or FakeLLM(), background=False))


def test_import_git_repo_and_drill_down(tmp_path: Path):
    src = make_repo(tmp_path, with_git=True)
    c = client(tmp_path)
    res = c.post("/api/projects/import", json={"name": "Legacy", "path": str(src), "work_on_copy": True})
    assert res.status_code == 201, res.text
    slug, job = res.json()["slug"], res.json()["job"]
    assert job["status"] == "done", job["error"]
    assert job["progress"]  # scan progress is reported

    g = c.get(f"/api/projects/{slug}").json()
    by_id = {n["id"]: n for n in g["nodes"]}
    assert g["project"]["imported_from"] == str(src.resolve())
    assert by_id["app.api"]["owns"] == ["api/auth.py", "api/routes.py"]
    assert by_id["app"]["owns"] == [".gitignore", "main.py"]
    # Code and text start in step, and the imported history is not counted as hand edits.
    assert all(n["status"] == "generated" and not n["hand_edited"] for n in g["nodes"])

    project = Workspace(tmp_path / "home").project(slug)
    assert git(project.app_dir, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert not (project.app_dir / "node_modules").exists()
    # The original only gains the summary (untracked), so importing it again needs no scan.
    assert git(src, "status", "--porcelain") == "?? graphcodegen_summary/\n"
    assert (src / "graphcodegen_summary" / "graph.json").is_file()

    # Drill-down on imported code splits the node's files between subnodes.
    job = c.post(f"/api/projects/{slug}/nodes/app.api/expand").json()["job"]
    assert job["status"] == "done", job["error"]
    by_id = {n["id"]: n for n in c.get(f"/api/projects/{slug}").json()["nodes"]}
    assert by_id["app.api.auth"]["owns"] == ["api/auth.py"] and by_id["app.api"]["owns"] == []
    assert by_id["app.api.auth"]["status"] == "generated"

    # Editing a node, then generating, uses the import brief instead of the FastAPI template.
    llm = FakeLLM()
    c2 = client(tmp_path, llm)
    c2.patch(f"/api/projects/{slug}/nodes/app.models", json={"spec": "Users have an email."})
    run = c2.post(f"/api/projects/{slug}/nodes/app.models/generate").json()
    assert run["status"] == "review"
    prompt = llm.calls[-1][1]
    assert "imported from an existing codebase" in prompt and "app/main.py creates the FastAPI" not in prompt


def test_import_plain_directory(tmp_path: Path):
    src = make_repo(tmp_path, with_git=False)
    c = client(tmp_path)
    slug = c.post("/api/projects/import", json={"name": "Plain", "path": str(src), "work_on_copy": True}).json()["slug"]
    project = Workspace(tmp_path / "home").project(slug)
    assert not (project.app_dir / "node_modules").exists()
    assert hand_edited(project.load(), project.app_dir) == {}
    assert "graphcodegen: import" in git(project.app_dir, "log", "-1", "--format=%s")


def test_import_errors(tmp_path: Path):
    c = client(tmp_path)
    assert c.post("/api/projects/import", json={"name": "X", "path": str(tmp_path / "missing")}).status_code == 400
    assert c.get("/api/projects").json() == []


def test_record_scan_ownership_rules(tmp_path: Path):
    src = make_repo(tmp_path, with_git=True)
    from graphcodegen.importer import create_imported_project

    project = create_imported_project(Workspace(tmp_path / "home"), "L", src)
    result = {
        "app_spec": "An app.", "target": "python", "root_files": ["main.py", "nope.py"],
        "nodes": [{
            "key": "api", "title": "API", "spec": "s", "uses": ["models"], "files": ["api/routes.py", "./api/auth.py"],
            "contract": "c", "children": [{"key": "auth", "title": "Auth", "spec": "s", "uses": [], "files": ["api/auth.py"], "contract": ""}],
        }, {"key": "models", "title": "Models", "spec": "s", "uses": [], "files": ["api/routes.py"], "contract": "", "children": []}],
    }  # fmt: skip
    known = {"main.py", "api/routes.py", "api/auth.py", "models/user.py", ".gitignore"}
    g = record_scan(project, result, known)
    assert g.get("app.api.auth").owns == ["api/auth.py"]  # deepest node wins
    assert g.get("app.api").owns == ["api/routes.py"]
    assert g.get("app.models").owns == []  # already claimed
    assert g.get("app").owns == [".gitignore", "main.py", "models/user.py"]  # root + unclaimed
    assert g.get("app.api").links[0].to == "app.models"
    assert g.project.target == "python"
