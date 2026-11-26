"""Importing code in place: graphcodegen works in the folder itself and keeps a summary there."""

import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from graphcodegen.llm import FakeLLM
from graphcodegen.server import create_app
from graphcodegen.store import Workspace, git
from tests.test_importer import make_repo


def client(home: Path, llm=None):
    return TestClient(create_app(Workspace(home), llm or FakeLLM(), background=False))


def import_in_place(c, src: Path, name="Legacy") -> dict:
    res = c.post("/api/projects/import", json={"name": name, "path": str(src)})
    assert res.status_code == 201, res.text
    assert res.json()["job"]["status"] == "done", res.json()["job"]["error"]
    return res.json()


def by_id(c, slug):
    return {n["id"]: n for n in c.get(f"/api/projects/{slug}").json()["nodes"]}


def test_in_place_import_writes_summary_and_no_copy(tmp_path: Path):
    src = make_repo(tmp_path, with_git=True)  # on branch "trunk"
    c = client(tmp_path / "home")
    slug = import_in_place(c, src)["slug"]

    g = c.get(f"/api/projects/{slug}").json()
    assert g["in_place"] and g["branch"] == "trunk"
    assert g["code_dir"] == str(src.resolve())
    project = Workspace(tmp_path / "home").project(slug)
    assert project.app_dir == src.resolve() and not (project.path / "app").exists()

    summary = src / "graphcodegen_summary"
    graph = json.loads((summary / "graph.json").read_text())
    manifest = json.loads((summary / "files.json").read_text())
    assert {n["id"] for n in graph["nodes"]} >= {"app", "app.api", "app.models"}
    assert set(manifest) == {".gitignore", "main.py", "api/auth.py", "api/routes.py", "models/user.py"}
    assert {"mtime_ns", "size", "sha256"} <= set(manifest["main.py"])
    # The summary stays untracked and the repo is otherwise untouched.
    assert git(src, "status", "--porcelain") == "?? graphcodegen_summary/\n"

    # Editing a node's text updates the summary straight away.
    c.patch(f"/api/projects/{slug}/nodes/app.models", json={"spec": "Users have an email."})
    graph = json.loads((summary / "graph.json").read_text())
    assert next(n for n in graph["nodes"] if n["id"] == "app.models")["spec"] == "Users have an email."

    # Importing the same folder again reopens the same project.
    again = c.post("/api/projects/import", json={"name": "Other", "path": str(src)}).json()
    assert again["slug"] == slug and again["restored"]


def test_generate_commits_on_branch_and_blocks_dirty_repo(tmp_path: Path):
    src = make_repo(tmp_path, with_git=True)
    c = client(tmp_path / "home")
    slug = import_in_place(c, src)["slug"]
    c.patch(f"/api/projects/{slug}/nodes/app.models", json={"spec": "Users have an email."})

    # Uncommitted changes to tracked files block generation; graphcodegen never commits them.
    (src / "main.py").write_text("print('work in progress')\n")
    res = c.post(f"/api/projects/{slug}/nodes/app.models/generate")
    assert res.status_code == 409 and "uncommitted changes" in res.json()["detail"]
    assert git(src, "log", "-1", "--format=%s").strip() == "initial"
    git(src, "checkout", "-q", "--", "main.py")

    run = c.post(f"/api/projects/{slug}/nodes/app.models/generate").json()
    assert run["status"] == "review", run.get("error")
    res = c.post(f"/api/projects/{slug}/runs/{run['id']}/accept")
    assert res.status_code == 200, res.text

    log = git(src, "log", "-1", "--format=%an|%s").strip()
    assert log.startswith("graphcodegen|graphcodegen: generate app.models")
    assert git(src, "rev-parse", "--abbrev-ref", "HEAD").strip() == "trunk"
    assert (src / "app/app/models.py").is_file()  # the generated file is in the real folder
    assert "graphcodegen" not in (src / ".git" / "config").read_text()  # the user's git config is untouched
    assert git(src, "branch", "--list", "gen/*").strip() == ""  # staging branch cleaned up
    nodes = by_id(c, slug)
    assert nodes["app.models"]["status"] == "generated" and not nodes["app.models"]["hand_edited"]
    assert "app/app/models.py" in json.loads((src / "graphcodegen_summary/files.json").read_text())


def test_reimport_from_summary_flags_changed_files_and_rescans(tmp_path: Path):
    src = make_repo(tmp_path, with_git=True)
    slug = import_in_place(client(tmp_path / "home1"), src)["slug"]

    # A new mtime with the same content (as after a clone or checkout) is not a change.
    os.utime(src / "main.py", ns=(1, 1))
    # Real changes: one edited file, one new file.
    (src / "api/auth.py").write_text("def login(): return 'changed'\n")
    (src / "api/extra.py").write_text("X = 1\n")
    git(src, "add", "api/extra.py")
    git(src, "-c", "user.name=dev", "-c", "user.email=d@x", "commit", "-q", "-m", "extra")

    # A fresh workspace: the graph comes from the summary, with no scan.
    llm = FakeLLM()
    c = client(tmp_path / "home2", llm)
    res = import_in_place(c, src)
    assert res["restored"] and not llm.calls
    slug = res["slug"]
    g = c.get(f"/api/projects/{slug}").json()
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["app.api"]["hand_edited"] == ["api/auth.py"]
    assert not nodes["app"]["hand_edited"]  # main.py only got a new modified time
    assert g["new_files"] == ["api/extra.py"]

    job = c.post(f"/api/projects/{slug}/rescan-changed").json()["job"]
    assert job["status"] == "done", job["error"]
    assert job["result"]["updated"] == ["app.api"] and job["result"]["new_files"] == ["api/extra.py"]
    g = c.get(f"/api/projects/{slug}").json()
    nodes = {n["id"]: n for n in g["nodes"]}
    assert not any(n["hand_edited"] for n in g["nodes"]) and g["new_files"] == []
    assert nodes["app.api"]["spec"].startswith("Spec rewritten offline")
    assert "api/extra.py" in nodes["app"]["owns"]


def test_plain_folder_gets_git_init_in_place(tmp_path: Path):
    src = make_repo(tmp_path, with_git=False)
    c = client(tmp_path / "home")
    slug = import_in_place(c, src, "Plain")["slug"]
    g = c.get(f"/api/projects/{slug}").json()
    assert g["in_place"] and g["branch"] == "main"
    tracked = git(src, "ls-files").split()
    assert "main.py" in tracked and not any(f.startswith("node_modules/") for f in tracked)
    assert "graphcodegen_summary/" not in tracked


def test_remove_project_keeps_the_code(tmp_path: Path):
    home = tmp_path / "home"
    c = client(home)

    # In place: the folder (and its summary) is untouched; reimporting reopens the graph.
    src = make_repo(tmp_path, with_git=True)
    slug = import_in_place(c, src)["slug"]
    c.patch(f"/api/projects/{slug}/nodes/app.models", json={"spec": "Users have an email."})
    run = c.post(f"/api/projects/{slug}/nodes/app.models/generate").json()  # left awaiting review
    res = c.delete(f"/api/projects/{slug}")
    assert res.status_code == 200 and res.json()["kept_code"] is None
    assert c.get("/api/projects").json() == [] and not (home / "projects" / slug).exists()
    assert (src / "main.py").is_file() and (src / "graphcodegen_summary/graph.json").is_file()
    assert git(src, "branch", "--list", "gen/*").strip() == ""  # the pending run's branch is cleaned up
    assert git(src, "worktree", "list").count("\n") == 1
    assert run["id"]
    again = import_in_place(c, src)
    assert again["restored"]

    # Workspace code (a planned app): moved aside, not deleted.
    new = c.post("/api/projects", json={"name": "Notes", "description": "A notes app."}).json()["slug"]
    res = c.delete(f"/api/projects/{new}").json()
    kept = Path(res["kept_code"])
    assert kept.parent == home / "removed" and (kept / "README.md").is_file()
    assert [p["slug"] for p in c.get("/api/projects").json()] == [again["slug"]]
    assert c.delete("/api/projects/nope").status_code == 404
