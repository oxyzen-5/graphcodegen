"""Export a project to a folder / zip, and reopen an export by importing it."""

import io
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from graphcodegen.llm import FakeLLM
from graphcodegen.server import create_app
from graphcodegen.store import Workspace, git


def setup(tmp_path: Path):
    llm = FakeLLM()
    c = TestClient(create_app(Workspace(tmp_path / "home"), llm, background=False))
    slug = c.post("/api/projects", json={"name": "Calc", "description": "a calculator"}).json()["slug"]
    run = c.post(f"/api/projects/{slug}/nodes/app.items/generate").json()
    c.post(f"/api/projects/{slug}/runs/{run['id']}/accept")
    return c, slug, llm


def test_export_folder_and_reopen(tmp_path: Path):
    c, slug, llm = setup(tmp_path)
    dest = tmp_path / "out" / "calc"
    res = c.post(f"/api/projects/{slug}/export", json={"path": str(dest)})
    assert res.status_code == 200, res.text
    info = res.json()
    assert info["path"] == str(dest.resolve()) and info["code_files"] >= 4 and info["generated"] == 3

    assert (dest / "app/app/items.py").is_file() and (dest / "README.md").is_file()
    assert (dest / ".graphcodegen/graph.json").is_file() and (dest / ".graphcodegen/graph.mmd").read_text().startswith("flowchart")
    log = git(dest, "log", "--format=%s")
    assert "graphcodegen: generate app.items" in log and log.startswith("graphcodegen: export graph")
    assert not git(dest, "remote").strip()

    # Same folder again: refused, nothing overwritten.
    assert c.post(f"/api/projects/{slug}/export", json={"path": str(dest)}).status_code == 400

    # Importing the export reopens the project with its graph; no scan, no hand edits.
    calls = len(llm.calls)
    res = c.post("/api/projects/import", json={"name": "Calc again", "path": str(dest), "work_on_copy": True}).json()
    assert res["restored"] and res["job"]["status"] == "done"
    assert len(llm.calls) == calls
    before = {n["id"]: n for n in c.get(f"/api/projects/{slug}").json()["nodes"]}
    after = {n["id"]: n for n in c.get(f"/api/projects/{res['slug']}").json()["nodes"]}
    assert set(after) == set(before)
    assert all(after[i]["status"] == before[i]["status"] and after[i]["spec"] == before[i]["spec"] for i in before)
    assert all(not n["hand_edited"] for n in after.values())

    # A reopened project exports again (its repo already contains .graphcodegen).
    res = c.post(f"/api/projects/{res['slug']}/export", json={"path": str(tmp_path / "out2")})
    assert res.status_code == 200, res.text


def test_export_zip(tmp_path: Path):
    c, slug, _ = setup(tmp_path)
    res = c.get(f"/api/projects/{slug}/export.zip")
    assert res.status_code == 200 and res.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(res.content)).namelist()
    assert f"{slug}/app/app/items.py" in names and f"{slug}/.graphcodegen/graph.json" in names
    assert any(n.startswith(f"{slug}/.git/") for n in names)


def test_export_includes_uncommitted_hand_edits(tmp_path: Path):
    c, slug, _ = setup(tmp_path)
    project = Workspace(tmp_path / "home").project(slug)
    (project.app_dir / "NOTES.md").write_text("by hand\n")
    dest = tmp_path / "out"
    assert c.post(f"/api/projects/{slug}/export", json={"path": str(dest)}).status_code == 200
    assert (dest / "NOTES.md").read_text() == "by hand\n"
